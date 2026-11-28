"""Task 43: run the training suite (tests/training) and the practice case through the real chain, offline.

    uv run python scripts/training_benchmark.py [--cases T01,T02] [--no-practice] [--jobs 4] [--out docs/TRAINING_RESULTS.md]

Each case runs in its own process (`python -m tests.training.runner`; chDB binds one path per process) under
<scratch>/training/<case>/. Practice runs on a scratch COPY of data/practice (AUDIT_CLUE_DATA_DIR), cold: the PBC log
is emptied and the cached documents are served by a mocked endpoint, so nothing is bought and nothing leaves the
machine. Writes docs/TRAINING_RESULTS.md and <scratch>/training/results.json.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = Path(os.environ.get("TRAINING_SCRATCH") or "/tmp/claude-1000/-home-aaron-gubami-team/"
               "8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t43")
FOUND = ("ready", "strong_candidate", "accomplice_candidate")
MARKER = "<!-- hand-written analysis below: kept when the benchmark regenerates the tables above -->"
TIERS = ["ready", "strong_candidate", "accomplice_candidate", "only a lead", "invisible"]


def run_one(case: str) -> dict:
    work = SCRATCH / "training" / case
    out = SCRATCH / "training" / f"{case}.json"
    work.mkdir(parents=True, exist_ok=True)
    if case.startswith("practice"):
        target = work / "data" / "practice"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(ROOT / "data" / "practice", target,
                        ignore=shutil.ignore_patterns("clickhouse_queries.jsonl*", "clickhouse_stats.json", "db"))
    env = {**os.environ, "PYTHONPATH": str(ROOT), "AUDIT_CLUE_DATA_DIR": str(work / "data")}
    for key in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK", "AUDIT_CLUE_TOKEN", "TAVILY_API_KEY"):
        env.pop(key, None)  # offline: no key reaches the run
    proc = subprocess.run([sys.executable, "-m", "tests.training.runner", case, str(work), str(out)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=3600)
    if not out.exists():
        return {"case": case, "error": f"runner exit {proc.returncode}: {proc.stderr[-1500:]}"}
    result = json.loads(out.read_text())
    result["stderr_tail"] = proc.stderr[-600:]
    return result


def tier(c: dict, result: dict) -> str:
    st = c["status"]
    if st in FOUND:
        return st
    d = c.get("diagnosis") or {}
    return "invisible" if d.get("stage") == "no finder lead" else "only a lead"


def truth_worlds(result: dict) -> set[str]:
    worlds = set()
    for t in result.get("truth", []):
        worlds.add("cash" if t["cash"] else "books")
    if len(result.get("truth", [])) > 1:
        worlds.add("group")
    return worlds


def opening_cell(result: dict) -> tuple[str, str, bool | None]:
    op = result.get("opening") or {}
    if "worlds" not in op:
        return ("not run: " + str(op.get("error", "?"))[:80], "", None)
    shares = {w: (v["fired"] / v["available"] if v["available"] else 0.0) for w, v in op["worlds"].items()}
    fired = {w: [s["id"] for s in v["signals"] if s["fired"]] for w, v in op["worlds"].items()}
    na = {w: [s["id"] for s in v["signals"] if s["fired"] is None] for w, v in op["worlds"].items()}
    lead = max(shares, key=lambda w: (shares[w], w))
    ranked = sorted(shares.values())
    lean = None if ranked[-1] == 0 or ranked[-1] == ranked[-2] else lead
    cell = "; ".join(f"{w} {op['worlds'][w]['fired']}/{op['worlds'][w]['available']}"
                     + (f" ({', '.join(fired[w])})" if fired[w] else "") for w in ("cash", "books", "group"))
    na_text = "; ".join(f"{w}: {', '.join(v)}" for w, v in na.items() if v)
    match = None if lean is None else lean in truth_worlds(result)
    return (cell + f" -> {'leans ' + lean if lean else 'no world stands out'}", na_text, match)


def render(results: list[dict], head: str) -> str:
    out = [f"# Training benchmark results (Task 43)\n", head, ""]
    training = [r for r in results if not r["case"].startswith("practice")]
    practice_rows = [r for r in results if r["case"].startswith("practice")]
    names = {}
    cases_md = ROOT / "docs" / "TRAINING_CASES.md"
    if cases_md.exists():
        for line in cases_md.read_text(encoding="utf-8").splitlines():
            if line.startswith("## T"):
                names[line[3:6]] = line[3:].strip()
    out += ["## Summary", "",
            "| Case | Culprit (expected) | Budgeted run | Units until found | Oracle: deciding documents held | "
            "Oracle + message reading | Wrongly ready | Wrongly strong | Opening (fired/available) | Opening matches truth |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    budget_tiers, oracle_tiers, msg_tiers, units, wrong_ready, wrong_strong = {}, {}, {}, [], [], []
    for r in training + practice_rows:
        if "error" in r and "budgeted" not in r:
            out.append(f"| {r['case']} | error | {r['error'][:120]} | | | | | | | |")
            continue
        cell, _, match = opening_cell(r)
        orc = {c["pid"]: c for c in r.get("oracle", {}).get("culprits", [])}
        msc = {c["pid"]: c for c in r.get("messages", {}).get("culprits", [])}
        wr = [x for x in r["budgeted"]["wrong"] if x["status"] == "ready"]
        ws = [x for x in r["budgeted"]["wrong"] if x["status"] == "strong_candidate"]
        if not r["case"].startswith("practice"):
            seen = {y["pid"] for y in wr}
            wrong_ready += [(r["case"], x) for x in wr]
            for x in r.get("oracle", {}).get("wrong", []) + r.get("messages", {}).get("wrong", []):
                if x["status"] == "ready" and x["pid"] not in seen:
                    seen.add(x["pid"])
                    wrong_ready.append((r["case"], x))
            wrong_strong += [(r["case"], x) for x in ws]
        for i, c in enumerate(r["budgeted"]["culprits"]):
            t = next(t for t in r["truth"] if t["pid"] == c["pid"])
            b = tier(c, r)
            if not r["case"].startswith("practice"):
                budget_tiers.setdefault(t["expect"], []).append(b)
                if c["pid"] in orc:
                    oracle_tiers.setdefault(t["expect"], []).append(tier(orc[c["pid"]], r))
                if c["pid"] in msc:
                    msg_tiers.setdefault(t["expect"], []).append(tier(msc[c["pid"]], r))
                if c.get("units_until_found") is not None:
                    units.append(c["units_until_found"])
            o = tier(orc[c["pid"]], r) if c["pid"] in orc else "-"
            mo = tier(msc[c["pid"]], r) if c["pid"] in msc else "-"
            first = i == 0
            out.append(f"| {r['case'] if first else ''} | {c['pid']} ({t['expect']}) | {b} | "
                       f"{c.get('units_until_found') if c.get('units_until_found') is not None else '-'} | {o} | {mo} | "
                       f"{len(wr) if first else ''} | {len(ws) if first else ''} | {cell if first else ''} | "
                       f"{({True: 'yes', False: 'no', None: 'no verdict'}[match]) if first else ''} |")
    out += ["", "## Totals (training cases only)", ""]
    for label, tiers in (("Budgeted run (selector chooses within the unit budget)", budget_tiers),
                         ("Oracle (the culprits' deciding entries requested as well)", oracle_tiers),
                         ("Oracle + a stand-in for Gemini's message reading (each message body a statement)", msg_tiers)):
        out.append(f"**{label}**")
        out.append("")
        out.append("| Expected | n | " + " | ".join(TIERS) + " | recall at the expected tier or better |")
        out.append("|---|---|" + "---|" * len(TIERS) + "---|")
        for exp in ("ready", "strong_candidate", "accomplice"):
            got = tiers.get(exp, [])
            ok = {"ready": {"ready"}, "strong_candidate": {"ready", "strong_candidate"},
                  "accomplice": {"ready", "strong_candidate", "accomplice_candidate"}}[exp]
            out.append(f"| {exp} | {len(got)} | " + " | ".join(str(got.count(tn)) for tn in TIERS)
                       + f" | {sum(g in ok for g in got)}/{len(got)} |")
        out.append("")
    out.append(f"- Wrongly ready (budgeted + oracle runs, training): **{len(wrong_ready)}**"
               + "".join(f"\n  - {case}: {x['name']} ({x['pid']}), {x['scheme']}: {x['why_innocent']}" for case, x in wrong_ready))
    out.append(f"- Wrongly strong candidate (budgeted, training): **{len(wrong_strong)}**"
               + "".join(f"\n  - {case}: {x['name']} ({x['pid']}), {x['scheme']}; planted look-alike: {x['planted_lookalike']}; "
                         f"{x['why_innocent']}" for case, x in wrong_strong))
    out.append(f"- Median units until a culprit was found (found ones only): "
               f"**{statistics.median(units) if units else 'n/a'}** (n={len(units)})")
    out += ["", "## Per case", ""]
    for r in training + practice_rows:
        out += case_section(r, names.get(r["case"], r["case"]))
    return "\n".join(out) + "\n"


def case_section(r: dict, title: str) -> list[str]:
    out = [f"### {title}", ""]
    if "budgeted" not in r:
        return out + [f"Error: {r.get('error')}", "```", str(r.get("traceback", ""))[-1500:], "```", ""]
    out.append(f"- Ledger: {r.get('lines')} lines, {r.get('entries')} entries; formats: {r.get('format')}")
    out.append(f"- Unit budget {r['budget']}; used {r['budgeted']['units']}; stop: {r.get('stop_reason', '')[:240]}")
    out.append(f"- Leads: {', '.join(r.get('leads', []))}; cross-checks fired: {', '.join(r.get('checks', []))}")
    cell, na, match = opening_cell(r)
    out.append(f"- Opening: {cell}; not available: {na or 'none'}; truth worlds {sorted(truth_worlds(r))}; "
               f"match: {match}")
    if r.get("oracle"):
        out.append(f"- Oracle pass: {r['oracle']['extra_units']} extra unit(s); statuses {r['oracle']['statuses']}")
    for c in r["budgeted"]["culprits"]:
        t = next(t for t in r["truth"] if t["pid"] == c["pid"])
        o = next((x for x in r.get("oracle", {}).get("culprits", []) if x["pid"] == c["pid"]), None)
        mo = next((x for x in r.get("messages", {}).get("culprits", []) if x["pid"] == c["pid"]), None)
        out.append(f"- **{c['pid']}** ({t['scheme']}; expected {t['expect']}): budgeted **{c['status']}**"
                   + (f" after {c['units_until_found']} unit(s)" if c.get("units_until_found") is not None else "")
                   + (f"; oracle **{o['status']}**" if o else "") + (f"; with message reading **{mo['status']}**" if mo else ""))
        for label, x in (("lost at", c.get("diagnosis")), ("oracle lost at", (o or {}).get("diagnosis")),
                         ("with message reading lost at", (mo or {}).get("diagnosis"))):
            if x:
                out.append(f"  - {label}: **{x['stage']}** — {x.get('missing', '')[:600]}"
                           + (f" (components: {', '.join(x['components'])})" if x.get("components") else "")
                           + (f" (checks: {', '.join(x['checks'])})" if x.get("checks") else ""))
    for x in r["budgeted"]["wrong"] + [y for y in r.get("oracle", {}).get("wrong", []) + r.get("messages", {}).get("wrong", [])
                                       if y["status"] == "ready"]:
        out.append(f"- WRONG {x['status']}: {x['name']} ({x['pid']}) on {x['scheme']} — innocent because: {x['why_innocent']}")
    for pid, tx in sorted({**r.get("messages_texts", {}), **r.get("oracle_texts", {}), **r.get("texts", {})}.items()):
        if tx.get("text") and any(c["pid"] == pid for c in r["budgeted"]["culprits"]):
            out += [f"<details><summary>Reasoning text for {pid} ({tx['status']}{', promoted' if tx.get('promoted') else ''})"
                    f"</summary>", "", "```", tx["text"][:4000], "```", "</details>"]
        elif tx.get("refusals") and any(c["pid"] == pid for c in r["budgeted"]["culprits"]):
            out.append(f"- promotion of {pid} refused: {tx['refusals']}")
    out.append("")
    return out


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="")
    ap.add_argument("--no-practice", action="store_true")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "TRAINING_RESULTS.md")
    args = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from tests.training.cases import CASES

    cases = [c for c in (args.cases.split(",") if args.cases else sorted(CASES))]
    if not args.no_practice:
        cases += ["practice", "practice_warm"]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(run_one, cases))
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no", "auditclue"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    head = (f"Measured on commit `{commit}`" + (" plus uncommitted changes of other agents in auditclue/ (working tree)"
                                                 if dirty else "") +
            ". Offline: documents served from the fixtures by a mocked endpoint, reader with parsers only (llm=None), "
            "no network. Regenerate with `uv run python scripts/training_benchmark.py`. Practice row: a cold start on a "
            "scratch copy of data/practice whose PBC log was emptied; only entries in the practice cache can be served "
            "(any other choice is refused, costs no unit, and is a lost choice); stored Gemini readings of practice "
            "correspondence are reused from the fact cache, which the training cases do not have.")
    (SCRATCH / "training").mkdir(parents=True, exist_ok=True)
    (SCRATCH / "training" / "results.json").write_text(json.dumps(results, indent=1, default=str) + "\n")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    kept = ""  # the hand-written analysis after the marker survives a regeneration
    if args.out.exists() and MARKER in args.out.read_text(encoding="utf-8"):
        kept = args.out.read_text(encoding="utf-8").split(MARKER, 1)[1]
    args.out.write_text(render(results, head) + "\n" + MARKER + kept, encoding="utf-8")
    for r in results:
        print(r["case"], r.get("error", "")[:200] if "budgeted" not in r else
              [(c["pid"], c["status"]) for c in r["budgeted"]["culprits"]], f"wrong={len(r.get('budgeted', {}).get('wrong', []))}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
