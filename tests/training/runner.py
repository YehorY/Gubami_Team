"""Task 43: run one training case (or the practice copy) through the real chain, offline, in THIS process.

    uv run python -m tests.training.runner <case_id> <work dir> <result.json>
    uv run python -m tests.training.runner practice <work dir with a copied data/practice> <result.json>

The chain: ingest -> opening report -> leads -> selector plan within the case's unit budget, the documents served from
the case's fixture by a mocked document endpoint (httpx.MockTransport; nothing leaves the machine) -> reader with
parsers only (no Gemini: llm=None) -> cross-checks -> case files and gate (accomplices run inside build_cases) ->
for every ready case and every strong candidate (auto-promoted with a fixed auditor reason) the reasoning text and
payload. Then an "oracle" pass requests the culprits' deciding entries the selector did not buy, to tell a selector
miss from a downstream miss. chDB binds one path per process: run one case per process.

Nothing here changes the pipeline. The result JSON is what scripts/training_benchmark.py tabulates.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

import httpx

REASON = "Interviewed the person with the department head present; the booking was made to reach the target."
ORDER = {"ready": 0, "strong_candidate": 1, "held": 2, "open": 3, "cleared": 4}


class FixturePbc:
    """The organiser's PBC endpoint, answered from a training world's documents (one unit per entry)."""

    def __init__(self, world):
        self.world = world
        self.requested: list[str] = []
        self.files: dict[str, bytes] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/accuse" in path:
            return httpx.Response(500, json={"error": "the benchmark never accuses"})
        if path == "/api/practice/pbc":
            ids = json.loads(request.content)["transaction_ids"]
            unknown = [i for i in ids if i not in self.world.by_number]
            if unknown:
                return httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": f"unknown {unknown[0]}"})
            self.requested += ids
            docs = []
            for entry in ids:
                for doc_id, filename, ctype, text in self.world.documents(entry):
                    data = text.encode("utf-8")
                    self.files[doc_id] = data
                    docs.append({"document_id": doc_id, "download_path": f"/api/practice/documents/{doc_id}",
                                 "filename": filename, "content_type": ctype,
                                 "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
            return httpx.Response(200, json={"documents": docs, "unavailable": [], "dataset_version": "training",
                                             "request_id": f"r-{len(self.requested)}",
                                             "metered": {"transaction_units": len(ids)},
                                             "usage": {"transaction_units": len(self.requested)}})
        if path.startswith("/api/practice/documents/"):
            return httpx.Response(200, content=self.files[path.rsplit("/", 1)[1]])
        return httpx.Response(404, json={"error": "unknown"})


class CachePbc:
    """Practice: serve the documents already held in the copied data dir (no network); unknown entries are refused."""

    def __init__(self, case_root: Path):
        self.log = {}
        for line in (case_root / "state" / "pbc.jsonl.orig").read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if len(row.get("entry_ids", [])) == 1:
                    self.log[row["entry_ids"][0]] = row
        self.docs_dir = case_root / "documents"
        self.requested: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/accuse" in path:
            return httpx.Response(500, json={"error": "never"})
        if path == "/api/practice/pbc":
            ids = json.loads(request.content)["transaction_ids"]
            if len(ids) != 1 or ids[0] not in self.log:
                return httpx.Response(404, json={"error": "not in the practice cache (the benchmark buys nothing)"})
            self.requested += ids
            row = self.log[ids[0]]
            return httpx.Response(200, json={"documents": row.get("documents", []), "unavailable": row.get("unavailable", []),
                                             "dataset_version": "cache", "request_id": f"c-{len(self.requested)}",
                                             "metered": {"transaction_units": 1}, "usage": {"transaction_units": 1}})
        return httpx.Response(404, json={"error": "document should be on disk"})


def best(cases, pid):
    mine = [c for c in cases if c.person_id == pid]
    return min(mine, key=lambda c: (ORDER[c.status], c.hypothesis_id)) if mine else None


def status_of(cases, pid) -> str:
    c = best(cases, pid)
    if c is None:
        return "invisible"
    if c.accomplice_of and c.status == "strong_candidate":
        return "accomplice_candidate"
    return c.status


def texts(inv, cases_for_text):
    """Reasoning text and payload for each ready person and each strong candidate (auto-promoted)."""
    from auditclue import accuse

    received = {f.document_id for f in inv.facts}
    ledger = accuse.DbLedger(inv.db)
    facts = {f.fact_id: f for f in inv.facts}
    out = {}
    for case in cases_for_text:
        pid = case.person_id
        try:
            promotion = None
            if case.status == "strong_candidate":
                p = accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=pid,
                                     case_fingerprint=accuse.case_fingerprint(case), promoted_by="Avery Q. Ledgerwood",
                                     reason=REASON, acknowledged_checks=accuse.promotion_checks(case),
                                     at="2026-11-29T09:00:00Z")
                refusals = accuse.promotion_refusals(case, inv.people)
                promotion = accuse.promotion_for(case, {(case.hypothesis_id, pid): p}, inv.people)
                if promotion is None:
                    out[pid] = {"status": case.status, "text": None, "refusals": refusals}
                    continue
            around = [c for c in inv.cases if c.hypothesis_id == case.hypothesis_id and c.person_id != pid]
            text = accuse.write_reasoning(case, inv.people, None, facts=facts, around=around, ledger=ledger,
                                          received=received, promotion=promotion)
            payload = accuse.build_payload(case, inv.people, text, facts=facts, received=received, ledger=ledger,
                                           promotion=promotion)
            out[pid] = {"status": case.status, "hypothesis": case.hypothesis_id, "scheme": case.hypothesis.scheme,
                        "text": text, "entry_ids": payload.get("entry_ids") or payload.get("transaction_ids"),
                        "promoted": promotion is not None}
        except Exception as exc:  # noqa: BLE001 - a text failure is a finding, not a crash
            out[pid] = {"status": case.status, "text": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    return out


def diagnose(inv, truth, status, held, downstream=False):
    """The first stage where a culprit was lost (`downstream`: after the deciding documents were requested, so the
    lead and selector stages are skipped)."""
    pid = truth["pid"]
    entries = set(truth["entries"])
    if status in ("ready", "strong_candidate", "accomplice_candidate"):
        return None
    lead = [l for l in inv.leads if entries & set(l.entry_ids) or pid in (l.candidate_person_ids or [])]
    if not lead and not downstream:
        return {"stage": "no finder lead", "missing": "no ledger finder touches the scheme entries "
                                                      + ", ".join(sorted(entries)[:4])}
    missing_entries = [e for e in truth["deciding"] if e not in held]
    if missing_entries and not downstream:
        return {"stage": "selector never requested the deciding entry", "missing": ", ".join(missing_entries),
                "leads": sorted({l.pattern for l in lead})}
    kinds = {(f.doc_kind, f.label) for f in inv.facts} | {(f.doc_kind, k) for f in inv.facts for k in (f.details or {})}
    unread = [f"{k}/{l}" for k, l in truth["fields"] if (k, l) not in kinds]
    if unread:
        return {"stage": "document kind/field not read", "missing": ", ".join(unread)}
    mm = [m for m in inv.mismatches if pid in (getattr(m, "persons", []) or []) or entries & set(m.entry_ids)]
    if not mm:
        return {"stage": "cross-check missing", "missing": "no cross-check finding names the person or the scheme entries"}
    case = best(inv.cases, pid)
    if case is None:
        return {"stage": "gate element missing", "missing": "no case file for the person",
                "checks": sorted({m.check for m in mm})}
    gaps = sorted(case.gaps, key=lambda g: (not g.startswith("missing"), g))
    return {"stage": "gate element missing", "missing": "; ".join(gaps[:4]) or "; ".join(case.reasons[:3]),
            "reasons": case.reasons[:3],
            "components": sorted(f"{c.name}:{c.route}" for c in case.components), "status": case.status,
            "checks": sorted({m.check for m in mm})}


def snapshot(inv, truth, innocents, downstream=False):
    held = {e for r in inv.gateway.log() for e in r.get("entry_ids", [])}
    culprits = []
    for t in truth:
        st = status_of(inv.cases, t["pid"])
        culprits.append({"pid": t["pid"], "status": st, "diagnosis": diagnose(inv, t, st, held, downstream)})
    named = {t["pid"] for t in truth}
    wrong = []
    for c in inv.cases:
        if c.status in ("ready", "strong_candidate") and c.person_id not in named:
            inn = next((i for i in innocents if i["pid"] == c.person_id), None)
            wrong.append({"pid": c.person_id, "name": c.person_name, "status": c.status, "scheme": c.hypothesis.scheme,
                          "planted_lookalike": bool(inn), "why_innocent": inn["why"] if inn else "not part of the scheme",
                          "reasons": c.reasons[:3]})
    statuses = {}
    for c in inv.cases:
        statuses[c.status] = statuses.get(c.status, 0) + 1
    return {"culprits": culprits, "wrong": wrong, "statuses": statuses, "held": sorted(held),
            "units": inv.gateway.units_used()}


class MessageStub:
    """A stand-in for Gemini's correspondence reading (as tests/test_loop.py FakeLlm): each message body becomes one
    statement by its sender. Used only in the last pass, to show which misses a real run's Gemini step could close."""

    def extract(self, parts, schema):
        import re

        text = "\n".join(p for p in parts if isinstance(p, str))
        facts = [{"kind": "statement", "quote": body.strip(), "value": body.strip(), "message_index": int(index)}
                 for index, body in re.findall(r"Message (\d+)\n(?:.*\n)*?Body: (.*)", text)]
        try:
            return schema.model_validate({"facts": facts})
        except Exception:  # noqa: BLE001
            return schema()


def rebuild(inv):
    inv._load_motives()  # the loop loads motives in prepare() only; documents bought later (incentive statements) count here
    inv.facts = inv._read()
    inv.mismatches = inv._crosscheck()
    inv.cases = inv._build()


def opening_summary(db, case_root):
    from auditclue import opening

    try:
        report = opening.build(db, case_root)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    worlds = report["verdict"]["worlds"]
    part9 = next(p for p in report["parts"] if p.get("key") == "verdict")
    return {"worlds": {w: {"fired": v["fired"], "available": v["available"], "of": v["of"],
                           "signals": [s for s in v["signals"]]} for w, v in worlds.items()},
            "split": report["verdict"]["split"], "interpretation": part9.get("interpretation")}


def run_case(case_id: str, work: Path) -> dict:
    from auditclue.config import Settings

    work = Path(work)
    os.environ["AUDIT_CLUE_DATA_DIR"] = str(work / "data")
    case_root = work / "data" / "practice"
    t0 = time.perf_counter()
    if case_id in ("practice", "practice_warm"):
        world, truth, innocents = None, PRACTICE_TRUTH, PRACTICE_INNOCENTS
        state = case_root / "state"
        shutil.copy(state / "pbc.jsonl", state / "pbc.jsonl.orig")
        if case_id == "practice":  # cold start: the log is emptied, the cache answers what it holds
            for name in ("pbc.jsonl", "pbc.pending.jsonl", "steps.jsonl", "refused.jsonl"):
                (state / name).unlink(missing_ok=True)
            budget = 60
        else:  # warm: every document bought over the practice rounds is held; no request is made
            budget = 0
        pbc = CachePbc(case_root)
        meta = {"lines": 107930, "format": "practice as delivered"}
    else:
        from tests.training import cases as C

        if case_root.exists():
            shutil.rmtree(case_root)
        world = C.build(case_id)
        world.write(case_root)
        tj = world.truth_json()
        truth, innocents, budget = tj["culprits"], tj["innocents"], world.budget
        meta = {k: tj[k] for k in ("lines", "entries", "format", "notes")}
        pbc = FixturePbc(world)
    from auditclue.ingest import ingest
    from auditclue.loop import Investigation

    ingest("practice")  # practice: the copy has no db/ (a copied chDB directory does not reopen), rebuilt from raw/
    settings = Settings(token="training", gemini_keys=[], base_url="https://training.invalid")
    inv = Investigation("practice", settings, unit_cap=budget, transport=httpx.MockTransport(pbc.handler), llm=None,
                        batch=5, sweep_budget=max(1, budget // 5), dry_batches=3,
                        **({"cover_budget": int(os.environ["TRAINING_COVER"])} if os.environ.get("TRAINING_COVER")
                           else {}),  # unset: the loop's default (task 39: automatic)
                        **({"rest_budget": int(os.environ["TRAINING_REST"])} if os.environ.get("TRAINING_REST")
                           else {}))
    result = {"case": case_id, "budget": budget, **meta}
    try:
        inv.prepare()
        result["opening"] = opening_summary(inv.db, case_root)
        first_found: dict[str, int] = {}
        named = [t["pid"] for t in truth]

        def on_step(step):
            for pid in named:
                if pid not in first_found and status_of(inv.cases, pid) in ("ready", "strong_candidate",
                                                                            "accomplice_candidate"):
                    first_found[pid] = step.units_used

        for pid in named:  # found before any unit (a held document, practice cache)
            if status_of(inv.cases, pid) in ("ready", "strong_candidate", "accomplice_candidate"):
                first_found[pid] = 0
        if budget:
            inv.run(on_step=on_step)
        result["stop_reason"] = inv.stop_reason
        result["leads"] = sorted({l.pattern for l in inv.leads})
        result["lead_detail"] = sorted({(l.pattern, tuple(sorted(l.candidate_person_ids or []))[:3], round(l.strength, 2))
                                        for l in inv.leads}, key=lambda x: -x[2])[:12]
        result["sweep"] = [{"name": r.get("name"), "payments": r.get("payments"), "lookalike": r.get("lookalike"),
                            "person_prepared": r.get("person_prepared")} for r in inv.sweep[:10]]
        result["lead_notes"] = inv.lead_notes[:8]
        result["budgeted"] = snapshot(inv, truth, innocents)
        for c in result["budgeted"]["culprits"]:
            c["units_until_found"] = first_found.get(c["pid"])
        result["checks"] = sorted({m.check for m in inv.mismatches})
        result["texts"] = texts(inv, [best(inv.cases, pid) for pid in dict.fromkeys(
            [c.person_id for c in inv.cases if c.status in ("ready", "strong_candidate")])])
        # oracle: the deciding entries the selector did not buy
        if world is not None:
            held = set(result["budgeted"]["held"])
            want = sorted({e for t in truth for e in t["deciding"]} - held)
            inv.gateway.unit_cap = 10 ** 6
            for e in want:
                inv.gateway.request([e])
            rebuild(inv)
            result["oracle"] = snapshot(inv, truth, innocents, downstream=True)
            result["oracle"]["extra_units"] = len(want)
            result["oracle_texts"] = texts(inv, [best(inv.cases, pid) for pid in dict.fromkeys(
                [c.person_id for c in inv.cases if c.status in ("ready", "strong_candidate")])])
            inv.llm = MessageStub()
            rebuild(inv)
            result["messages"] = snapshot(inv, truth, innocents, downstream=True)
            result["messages_texts"] = texts(inv, [best(inv.cases, pid) for pid in dict.fromkeys(
                [c.person_id for c in inv.cases if c.status in ("ready", "strong_candidate")])])
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()[-3000:]
    finally:
        inv.close()
    result["truth"] = truth
    result["innocents"] = innocents
    result["seconds"] = round(time.perf_counter() - t0, 1)
    return result


# The practice oracle's six confirmed culprits and its confirmed look-alikes (README "Practice result"; the IDs are
# the ones the six ready payloads carry, task 26 report). Deciding entries: the entries of those payloads are not
# re-derived here; a practice culprit counts as found when the person's best case is ready.
PRACTICE_TRUTH = [{"pid": pid, "scheme": "practice", "entries": [], "deciding": [], "fields": [], "expect": "ready",
                   "cash": True, "note": "practice oracle"}
                  for pid in ("p-00019", "p-00343", "p-00293", "p-00105", "p-00339", "p-00326")]
PRACTICE_INNOCENTS = []


def main(argv):
    case_id, work, out = argv[0], Path(argv[1]), Path(argv[2])
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    result = run_case(case_id, work)
    out.write_text(json.dumps(result, indent=1, sort_keys=True, default=str, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"case": case_id, "error": result.get("error"),
                      "culprits": [(c["pid"], c["status"]) for c in result.get("budgeted", {}).get("culprits", [])],
                      "wrong": len(result.get("budgeted", {}).get("wrong", [])), "seconds": result["seconds"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
