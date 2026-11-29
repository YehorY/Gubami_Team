"""Adapter: the investigation's state -> a run directory the API server serves (contract 0.3).

`export(inv, out_dir)` writes, from a prepared `auditclue.loop.Investigation`:
- `snapshot.json` (atomic: temp file + rename, validated against `auditclue.contract` first);
- `run.jsonl` (append-only; rebuilt from `state/pbc.jsonl` and `state/steps.jsonl`, plus what the current
  state adds: findings verified, hypothesis states changed, accusations sent, reviews recorded);
- `documents/` (every served document the snapshot lists, copied byte for byte) and `records/` (the records
  `index.csv` and every file it lists), so the run directory stands on its own.

Nothing here calls the network or sends anything. Every text shown comes from the pipeline: evidence summaries
from `auditclue.gate_evidence` / the counter-facts, gaps and reasons from the case files, the not-to-blame
sentence from the gate, the accusation exactly as `auditclue.accuse.build_payload` builds it (through
`auditclue.run.ready_payloads`, the same path `accuse --send` rebuilds at send time), and quotes verbatim from
the documents. Ledger data comes from the dataset's database, record refs from the records files.

State mapping (case-file status -> contract state; also in API_CONTRACT.md):

| Hypothesis has ...                                                   | hypothesis state          |
|----------------------------------------------------------------------|---------------------------|
| a finding whose person has a standing accusation                     | ACCUSED                   |
| a finding authorised in approvals.jsonl for its current fingerprint  | APPROVED_FOR_SUBMISSION   |
| a finding (a `ready` case with a buildable accusation)               | READY_FOR_REVIEW          |
| only `cleared` cases (at least one)                                  | CLEARED_FOR_HYPOTHESIS    |
| anything else (`open`, `strong_candidate`, `held`, no case yet)       | SUSPICION                 |

A person (node) and a person-subject edge take the strongest state of their own cases on the same scale, with
`strong_candidate` / `held` / an `open` case that has evidence components -> SUSPICION, only cleared cases ->
CLEARED_FOR_HYPOTHESIS, and everything else (a clerk who only keyed the entries) -> UNFLAGGED.
`strong_candidate` and `held` cases never become findings by themselves: they carry no sendable accusation. The one
exception (task 19a) is a strong candidate with a standing auditor promotion in approvals.jsonl that still matches its
evidence: it becomes a finding flagged `promoted: true` with its `missing_elements`; every strong candidate is listed
in `candidates[]` with what promoting it needs and why it may never be promoted.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from auditclue.contract import (
    CONTRACT_VERSION,
    EVENT_ADAPTER,
    RunLog,
    Snapshot,
    check_record_path,
    check_references,
    dump_snapshot,
    passage_found,
    read_records_csv,
    record_text,
    records_view_url,
    write_snapshot,
)

ROLE_ORDER = ("preparer", "approver", "beneficiary", "interested_party")
STATE_RANK = {"UNFLAGGED": 0, "CLEARED_FOR_HYPOTHESIS": 1, "SUSPICION": 2, "EVIDENCE_REQUESTED": 2,
              "READY_FOR_REVIEW": 3, "APPROVED_FOR_SUBMISSION": 4, "ACCUSED": 5,
              "WITHDRAWN": 2.5}  # task 46: an active finding on the same hypothesis outranks a withdrawn one
MANUAL_REASON = "Requested outside the investigation loop (no selection reason was recorded)."
EMPLOYEE_ID_PROBLEM = re.compile(r"^finding (?P<fid>\S+): accusation\.employee_id (?P<eid>'[^']*'|\"[^\"]*\") != person_id$")
ABSOLUTE_PATH = re.compile(r"(?<![\w.:/-])/(?:home|tmp|Users|root|var|etc|mnt|private)/|\b[A-Za-z]:\\\\")


class ExportError(RuntimeError):
    """The export would not validate; nothing was written."""


@dataclass
class ExportResult:
    out_dir: Path
    snapshot_written: bool
    events_appended: int
    seconds: float
    counts: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- small helpers


def _ts(value: Any) -> str | None:
    """An ISO timestamp as `YYYY-MM-DDTHH:MM:SSZ` (UTC), or None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(value: Any) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _digest(*parts: Any, n: int = 12) -> str:
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
    return hashlib.sha1(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode(), usedforsecurity=False).hexdigest()[:n]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_name(name: str) -> str:
    """Same as `auditclue.pbc._safe_name`: how the gateway names a document on disk."""
    try:
        from auditclue.pbc import _safe_name as gateway_name

        return gateway_name(name)
    except ImportError:  # pragma: no cover
        cleaned = re.sub(r"[/\\\x00-\x1f]", "_", name).lstrip(".")
        return cleaned or "document"


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _copy_into(source: Path, target: Path) -> bool:
    """Put `source` at `target` (a regular file, never a symlink) atomically; False when already identical."""
    if target.is_file() and not target.is_symlink() and target.stat().st_size == source.stat().st_size \
            and _sha256(target) == _sha256(source):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".copy.", suffix=".tmp", dir=target.parent)
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


# ---------------------------------------------------------------- records


class Records:
    """The records root: index.csv, register rows, and how a pipeline registry ref maps to a records row."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.paths: list[str] = []
        self.kinds: dict[str, str] = {}
        self._rows: dict[str, list[list[str]]] = {}
        self._preamble: dict[str, dict[str, str]] = {}
        self._header: dict[str, int | None] = {}
        self._text: dict[str, str | None] = {}
        index = self.root / "index.csv"
        if index.is_file():
            try:
                _, header, rows = read_records_csv(index.read_bytes().decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                header, rows = [], []
            kind_col = header.index("kind") if "kind" in header else None
            for row in rows:
                if not row or not row[0]:
                    continue
                try:
                    check_record_path(row[0])
                except ValueError:
                    continue
                self.paths.append(row[0])
                if kind_col is not None and kind_col < len(row):
                    self.kinds[row[0]] = row[kind_col]

    def path_for(self, name: str) -> str | None:
        """A records path for a pipeline file name: the path itself, or the register of that kind
        (`disclosures` -> `disclosures/all.csv`)."""
        if name in self.paths:
            return name
        same = [p for p in self.paths if self.kinds.get(p) == name or p.split("/", 1)[0] == name]
        same.sort(key=lambda p: (not p.endswith("/all.csv"), not p.endswith(".csv"), p))
        return same[0] if same else None

    def rows(self, path: str) -> list[list[str]]:
        if path not in self._rows:
            try:
                preamble, _, rows = read_records_csv((self.root / path).read_bytes().decode("utf-8"))
                self._preamble[path] = {r[0]: (r[1] if len(r) > 1 else "") for r in preamble if r}
            except (OSError, UnicodeDecodeError, ValueError):
                rows = []
            self._rows[path] = rows
        return self._rows[path]

    def preamble(self, path: str) -> dict[str, str]:
        self.rows(path)
        return self._preamble.get(path, {})

    def header_line(self, path: str) -> int | None:
        if path not in self._header:
            self._header[path] = header_line(self.root / path)
        return self._header[path]

    def text(self, path: str) -> str | None:
        if path not in self._text:
            try:
                self._text[path] = record_text(self.root / path)
            except Exception:  # noqa: BLE001 - an unreadable file gives no quote
                self._text[path] = None
        return self._text[path]

    def locate(self, path: str, row: int | None, values: list[str] | None) -> int | None:
        """The 1-based data row of `path` holding `values` (the register row the pipeline read), trying the
        pipeline's own row number first; without values, `row` if it exists. None when not found."""
        rows = self.rows(path)
        if values is None:
            return row if row is not None and 1 <= row <= len(rows) else None
        want = [str(v).strip() for v in values]

        def same(r: list[str]) -> bool:
            cells = [c.strip() for c in r] + [""] * max(0, len(want) - len(r))
            return cells[:len(want)] == want

        if row is not None and 1 <= row <= len(rows) and same(rows[row - 1]):
            return row
        for i, r in enumerate(rows, start=1):
            if same(r):
                return i
        return None


# ---------------------------------------------------------------- context


@dataclass
class _Ctx:
    inv: Any
    records: Records
    facts: dict[str, Any]
    docs: dict[str, dict]  # document_id -> snapshot document (served ones)
    entries: set[str]
    persons: set[str]
    notes: list[str]
    dropped_refs: Counter = field(default_factory=Counter)
    texts: Any = None  # _Texts of the served documents (2026-11-28: ref.quote)


def _registry_values(people, name: str, row: int | None) -> list[str] | None:
    """The register row the pipeline read (people graph rows are in file order, 1-based)."""
    table = {"disclosures": getattr(people, "disclosures", None), "delegations": getattr(people, "delegations", None)}
    rows = table.get(name)
    if rows is None or row is None or not 1 <= row <= len(rows):
        return None
    return [str(v) for v in rows[row - 1].values()]


def _cited_fact(raw: dict, ctx: _Ctx, held: list[str], summary: str | None):
    """The fact a document ref points at: among its facts on a served document, the first whose text the summary
    quotes (its value, or its quote with or without the "Label:" prefix), else the first; None without facts."""
    facts = [ctx.facts[i] for i in raw.get("fact_ids") or [] if i in ctx.facts and ctx.facts[i].document_id in held]
    said = " ".join((summary or "").split()).casefold()

    def quoted(f) -> int:
        """The length of the longest text of the fact the summary quotes (0: none); the longest quote wins."""
        quote, label = " ".join((f.quote or "").split()), (f.label or "").strip()
        texts = [quote, quote[len(label) + 1:].strip() if label and quote.startswith(label + ":") else "",
                 str(f.value or "").strip(), (f.subject_name or "").strip() if f.kind in PERSON_VALUED else ""]
        hits = [len(t) for t in (t.casefold().rstrip(".") for t in texts if t)
                if len(t) >= 4 and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", said)]
        return max(hits, default=0)

    if not facts:
        return None
    best = max(quoted(f) for f in facts)
    return next(f for f in facts if quoted(f) == best)


def _contract_ref(raw: Any, ctx: _Ctx, summary: str | None = None) -> dict | None:
    """A pipeline ref dict -> a contract ref that resolves, or None (the item is then left out)."""
    if not isinstance(raw, dict):
        ctx.dropped_refs["not a ref"] += 1
        return None
    kind = raw.get("type")
    entry_ids = [e for e in raw.get("entry_ids") or [] if e in ctx.entries]
    if kind == "entries":
        if not entry_ids:
            ctx.dropped_refs["entries ref without a known entry"] += 1
            return None
        return {"type": "entries", "entry_ids": list(dict.fromkeys(entry_ids))}
    if kind == "document":
        docs = [d for d in [raw.get("document_id"), *(raw.get("document_ids") or [])] if d]
        held = [d for d in dict.fromkeys(docs) if d in ctx.docs]
        if not held:
            if entry_ids:
                return {"type": "entries", "entry_ids": list(dict.fromkeys(entry_ids))}
            ctx.dropped_refs["document ref without a served document"] += 1
            return None
        # task 40: the document, locator and quote all come from ONE fact (the one the step's summary quotes, else
        # the first): a component lists several documents, and its locator is its first fact's, not the first doc's
        own = _cited_fact(raw, ctx, held, summary)
        doc = own.document_id if own is not None else held[0]
        held = [doc, *(d for d in held if d != doc)]
        quote, first, verbatim = None, None, None
        for fid in [own.fact_id] if own is not None else raw.get("fact_ids") or []:
            fact = ctx.facts.get(fid)
            if fact is not None and fact.document_id == doc and fact.quote:
                if quote is None:
                    quote, first = fact.quote, fact
                if ctx.texts is not None:
                    verbatim = verbatim_quote(fact, ctx.texts.text(doc))
                if verbatim or ctx.texts is None:
                    break
        locator = own.locator if own is not None else raw.get("locator") or ""
        name = locator or "document"
        column = CSV_COLUMN.search(locator)
        key = CSV_KEY.match(locator)
        if ctx.docs[doc]["filename"].lower().endswith(".csv"):  # the CSV column header itself
            name = column.group(1) if column else key.group(1) if key else (
                (first.label if first is not None and first.label else None) or name)
        page = PAGE.match(locator)
        ref = {"type": "field", "document_id": doc, "page": int(page.group(1)) if page else None, "field": name,
               "document_value": quote, "registry_value": None}
        if verbatim:
            ref["quote"] = verbatim
        if ctx.docs[doc]["filename"].lower().endswith(".csv") and ctx.texts is not None:
            ref |= csv_cell(ctx.texts.files.get(doc), locator, first)  # task 40: the row and cell, read from the file
        if len(held) > 1:
            ref["note"] = "Also in " + ", ".join(held[1:])
        return ref
    if kind == "row":
        name = str(raw.get("file") or "")
        path = ctx.records.path_for(name)
        if path is None:
            ctx.dropped_refs["row ref to a file not in the records index"] += 1
            return None
        pipeline_row = raw.get("row") if isinstance(raw.get("row"), int) else None
        values = _registry_values(ctx.inv.people, name, pipeline_row) if path != name else None
        row = ctx.records.locate(path, pipeline_row, values) if pipeline_row is not None else None
        if pipeline_row is not None and row is None:
            ctx.dropped_refs["row ref whose register row was not found in the file"] += 1
            return None
        ref = {"type": "row", "file": path, "row": row, "view_url": records_view_url(path)}
        if row is not None:
            ref["row_key"] = ctx.records.rows(path)[row - 1][0]
        if path.lower().endswith(".csv"):
            line = ctx.records.header_line(path)
            if line is not None:
                ref["header_line"] = line
        if raw.get("note"):
            ref["note"] = str(raw["note"])
        return ref
    if kind == "passage":
        path = ctx.records.path_for(str(raw.get("file") or ""))
        if path is None or not raw.get("passage"):
            ctx.dropped_refs["passage ref to a file not in the records index"] += 1
            return None
        ref = {"type": "passage", "file": path, "page": raw.get("page"), "passage": str(raw["passage"]),
               "view_url": records_view_url(path)}
        text = ctx.records.text(path)
        if text is not None and passage_found(str(raw["passage"]), text):
            ref["quote"] = str(raw["passage"]).strip().removesuffix("…").strip()
        return ref
    ctx.dropped_refs[f"ref of type {kind!r}"] += 1
    return None


# ---------------------------------------------------------------- ledger


def _ledger(db, entry_ids: list[str]) -> dict[str, dict]:
    """entry id -> {date, source, invoice_no, memo, amount, preparer_id, approver_id, lines}; one query."""
    from auditclue.leads import sql_list

    if not entry_ids:
        return {}
    from auditclue.crosschecks.base import _content_key, cached_answer

    out: dict[str, dict] = {}
    # task 45: answered from the cross-check answer cache while the data is unchanged (key and invalidation:
    # auditclue.crosschecks.base._ANSWERS); parsed as query_rows parses
    rows = [json.loads(line) for line in cached_answer(db, _content_key(db), (
        "SELECT entry_number, line, line_id, toString(posting_date) AS d, toString(source) AS source, "
        "document_number, memo, toString(account) AS account, toString(debit) AS debit, "
        "toString(credit) AS credit, preparer_id, approver_id FROM ledger_lines "
        f"WHERE entry_number IN {sql_list(sorted(set(entry_ids)))} ORDER BY entry_number, line")).splitlines()]
    for r in rows:
        e = out.setdefault(r["entry_number"], {"date": r["d"][:10], "source": r["source"],
                                               "invoice_no": r["document_number"].strip() or None, "memo": r["memo"],
                                               "preparer_id": r["preparer_id"].strip(),
                                               "approver_id": r["approver_id"].strip(), "lines": [], "amount": 0.0})
        debit, credit = _num(r["debit"]), _num(r["credit"])
        e["amount"] = round(e["amount"] + debit, 2)
        e["lines"].append({"line_id": r["line_id"], "account": r["account"], "debit": debit or None,
                           "credit": credit or None})
    return out


def _known_ids(db, table: str, column: str) -> set[str]:
    from auditclue.leads import query_rows
    from auditclue.people import table_columns

    if column not in table_columns(db).get(table, set()):
        return set()
    return {str(r["v"]).strip() for r in query_rows(db, f"SELECT DISTINCT toString(`{column}`) AS v FROM `{table}`")}


# ---------------------------------------------------------------- the run's requests


@dataclass
class _Request:
    request_id: str
    api_request_id: str | None
    step: int
    entry_ids: list[str]
    record: dict
    loop_step: dict | None
    choice_reason: str
    choice_hyps: list[str]
    budget_spent: int
    units: int  # the record's units on its first chunk, 0 on the others


def _loop_steps(state_dir: Path) -> list[dict]:
    """Completed loop steps from steps.jsonl (old lines have no `type`)."""
    steps = []
    for row in _jsonl(state_dir / "steps.jsonl"):
        if row.get("type", "step") != "step" or not isinstance(row.get("step"), int):
            continue
        choices = [c for c in (row.get("choices") or [row.get("choice") or {}]) if isinstance(c, dict) and c]
        requested = row.get("requested")
        entries = list(requested) if isinstance(requested, list) else [c.get("entry_id") for c in choices]
        steps.append({**row, "_choices": choices, "_entries": [e for e in entries if e]})
    return steps


def _requests(state_dir: Path) -> list[_Request]:
    """One request per pbc.jsonl record (append-only, so `R-nnn` is stable), grouped into run steps: the
    records of one loop step share a step; every request made outside the loop is its own step."""
    from auditclue.pbc import _server_total

    records = [r for r in _jsonl(state_dir / "pbc.jsonl") if isinstance(r.get("entry_ids"), list) and r["entry_ids"]]
    steps = _loop_steps(state_dir)
    out: list[_Request] = []
    step_no, last_loop, local = 0, None, 0
    for n, rec in enumerate(records, start=1):
        at = _ts(rec.get("at")) or ""
        loop = next((s for s in steps if set(rec["entry_ids"]) & set(s["_entries"])
                     and (_ts(s.get("at")) or "") >= at), None)
        if loop is None or loop is not last_loop:
            step_no += 1
        last_loop = loop
        local += int(rec.get("units") or 0)
        server = _server_total(rec.get("server_usage"))
        spent = max(local, server or 0)
        reason, hyps = MANUAL_REASON, []
        if loop is not None:
            for c in loop["_choices"]:
                if c.get("entry_id") in rec["entry_ids"]:
                    reason = c.get("reason") or reason
                    hyps = list(c.get("hypothesis_ids") or [c.get("hypothesis_id")])
                    break
        chunks = [rec["entry_ids"][i:i + 3] for i in range(0, len(rec["entry_ids"]), 3)]
        for k, chunk in enumerate(chunks):
            rid = f"R-{n:03d}" if len(chunks) == 1 else f"R-{n:03d}-{k + 1}"
            out.append(_Request(rid, rec.get("request_id"), step_no, chunk, rec, loop, reason,
                                [h for h in hyps if h], spent, int(rec.get("units") or 0) if k == 0 else 0))
    return out


# ---------------------------------------------------------------- snapshot


def _subject_ids(hyps: list, people, persons_known: set[str], lead_map: dict) -> dict[str, tuple[str, str, str]]:
    """hypothesis id -> (subject node id, label, subject kind)."""
    from auditclue.selector import subject_key

    out = {}
    for h in hyps:
        kind = h.subject_kind if h.subject_kind in ("supplier", "customer", "employee", "landlord", "lender",
                                                   "internal", "unknown") else "unknown"
        if h.subject_id and h.subject_id not in persons_known:
            out[h.hypothesis_id] = (h.subject_id, h.subject_name or h.subject_id, kind)
            continue
        key = f"person:{h.subject_id}" if h.subject_id else subject_key(h, lead_map)
        if key.startswith("person:"):
            pid = key.removeprefix("person:")
            person = people.by_id(pid) if people is not None else None
            out[h.hypothesis_id] = (key, person.name if person else pid, "employee")
        elif key.startswith("subject:"):
            text = key.removeprefix("subject:")
            out[h.hypothesis_id] = (key, text, "employee" if text.lower().startswith("employee") else kind)
        else:
            out[h.hypothesis_id] = (f"subject:{h.hypothesis_id}", "no counterparty named in the ledger", kind)
    return out


def _all_hypotheses(inv) -> list:
    """Every hypothesis: those with case files, then those the ledger raised that have no candidate yet."""
    from auditclue.cases import attach_mismatches, group_leads
    from auditclue.gate import MismatchRef

    by_id = {}
    for c in inv.cases:
        by_id.setdefault(c.hypothesis_id, c.hypothesis)
    try:
        extra = attach_mismatches(group_leads(inv.leads, inv.people), [MismatchRef.of(m) for m in inv.mismatches],
                                  inv.people)
    except Exception:  # noqa: BLE001 - the case files' hypotheses stand on their own
        extra = []
    for h in extra:
        by_id.setdefault(h.hypothesis_id, h)
    return list(by_id.values())


def _scores(inv) -> dict[str, float]:
    from auditclue.selector import ranking

    try:
        # task 52: with the loop's own signals (`Investigation._rank`), so the board shows the score and order the
        # loop buys by; without its `top` cut, so every hypothesis keeps its score
        signals = inv.signals() if callable(getattr(inv, "signals", None)) else None
        rows = ranking(inv.leads, inv.cases, inv._held(), held_kinds=inv.held_kinds(),
                       person_entries=inv.person_entries, parked=getattr(inv, "parked", {}), signals=signals)
    except Exception:  # noqa: BLE001
        return {}
    return {r["hypothesis_id"]: float(r["score"]) for r in rows}


def _contract_roles(cases) -> list[str]:
    roles = {r for c in cases for r in c.contract_roles()}
    return [r for r in ROLE_ORDER if r in roles]


def _evidence_for_hypothesis(h, cases, ctx: _Ctx) -> tuple[list[dict], list[dict], dict, dict]:
    """(supporting, counter, counter id -> evidence id, (person, fact id) -> evidence id)."""
    from auditclue.cases import CaseFile

    seen: dict[str, dict] = {}
    supporting, counter = [], []
    counter_ids: dict[str, str] = {}
    by_doc: dict[tuple[str, str], str] = {}

    def add(kind: str, source: str, level: int, summary: str, raw: Any) -> str | None:
        ref = _contract_ref(raw, ctx, summary)
        if ref is None or not summary:
            return None
        eid = "EV-" + _digest(h.hypothesis_id, kind, summary, ref)
        if eid not in seen:
            item = {"evidence_id": eid, "kind": kind, "source": source, "level": max(1, min(4, int(level))),
                    "summary": summary, "ref": ref}
            seen[eid] = item
            (supporting if kind == "supporting" else counter).append(item)
        return eid

    sources = list(cases) or [CaseFile(person_id="", hypothesis_id=h.hypothesis_id, lead_id="", hypothesis=h)]
    for case in sources:
        for item in case.evidence():
            if item.kind != "supporting":
                continue
            eid = add("supporting", item.source, item.level, item.summary, item.ref)
            doc = item.ref.get("document_id") if isinstance(item.ref, dict) else None
            if eid and doc and case.person_id:
                by_doc.setdefault((case.person_id, doc), eid)
        for c in case.counter:
            eid = add("counter", c.source, c.level, c.question + (f" (answered: {c.answer})" if c.answered_by else ""),
                      c.ref)
            if eid:
                counter_ids[f"{case.person_id}|{c.counter_id}"] = eid
    for m in h.mismatches:
        docs = [d for d in m.document_ids if d in ctx.docs]
        raw = {"type": "document", "document_id": docs[0], "document_ids": docs, "fact_ids": m.fact_ids,
               "entry_ids": m.entry_ids,
               "locator": next((ctx.facts[i].locator for i in m.fact_ids if i in ctx.facts
                                and ctx.facts[i].document_id == docs[0]), "")} if docs else \
            {"type": "entries", "entry_ids": m.entry_ids}
        add("supporting", "document" if docs else "history", 2, m.description, raw)
    return supporting, counter, counter_ids, by_doc


def _person_state(cases, findings_state: dict[str, str], pid: str) -> str:
    state = findings_state.get(pid)
    if state:
        return state
    statuses = [c.status for c in cases]
    if any(s in ("strong_candidate", "held", "ready") for s in statuses) or \
            any(c.status == "open" and c.components for c in cases):
        return "SUSPICION"
    if statuses and all(s == "cleared" for s in statuses):
        return "CLEARED_FOR_HYPOTHESIS"
    return "UNFLAGGED"


def _max_state(states) -> str:
    states = list(states)
    return max(states, key=lambda s: STATE_RANK[s]) if states else "UNFLAGGED"


def approvals_file(inv, out_dir: Path) -> Path:
    """Task 56: the run's approvals file: the one the sender reads (`run --serve --approvals`), else the run
    directory's approvals.jsonl (the API server's default)."""
    custom = getattr(inv, "approvals_path", None)
    return Path(custom) if custom else Path(out_dir) / "approvals.jsonl"


def _server_approvals(path: Path, run_id: str, notes: list[str]) -> list:
    """The server's authorisations as the sender reads them (`accuse.load_approvals`); a damaged file approves
    nothing (fails closed, with a note)."""
    from auditclue import accuse

    if not path.exists():
        return []
    try:
        return accuse.load_approvals(approvals_path=path, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 - a damaged file approves nothing (fails closed)
        notes.append(f"approvals.jsonl not used: {type(exc).__name__}")
        return []


def _approval_counts(approvals: list, payload: dict, cases: list) -> bool:
    """Task 52: the sender's rule (`accuse.check_send`): the approval `approved_for` picks for this exact payload,
    which acknowledged each of the finding's current review notes (`accuse.review_notes`)."""
    from auditclue import accuse

    approval = accuse.approved_for(payload, cases[0], cases[1:], approvals)
    return approval is not None and set(accuse.review_notes(cases)) <= set(approval.acknowledged_notes)


def _promotions(path: Path, run_id: str, notes: list[str]) -> dict:
    """Standing auditor promotions in the run's approvals file (task 19a); a damaged file promotes nothing."""
    from auditclue import accuse

    if not path.exists():
        return {}
    try:
        return accuse.load_promotions(path, run_id)
    except Exception as exc:  # noqa: BLE001 - fails closed, like the approvals
        notes.append(f"approvals.jsonl promotions not used: {type(exc).__name__}")
        return {}


def _standing(dataset: str) -> list[dict]:
    from auditclue import accuse

    try:
        return accuse.accusations(dataset)
    except Exception:  # noqa: BLE001
        return []


def _withdrawn(dataset: str) -> list[dict]:
    """Accusations we sent and the organisers have since withdrawn (task 34)."""
    from auditclue import accuse

    try:
        return accuse.withdrawn_accusations(dataset)
    except Exception:  # noqa: BLE001
        return []


def _accusation_of(records: list[dict], pid: str, employee_no: str, name: str) -> dict | None:
    """The latest standing accusation of this person (same rule as `accuse._same_person`)."""
    hits = []
    for r in records:
        payload = r.get("payload") or {}
        if (r.get("person_id") and r["person_id"] == pid) or \
                (employee_no and payload.get("employee_id") == employee_no) or \
                (name and payload.get("name") == name):
            hits.append(r)
    return hits[-1] if hits else None


def _practice_result(response: dict, payload: dict) -> dict | None:
    if not isinstance(response.get("correct"), bool):
        return None
    ints = {}
    for key in ("found", "culprits", "wrong"):
        value = response.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            return None
        ints[key] = value
    matched, cited = response.get("entries_matched"), response.get("entries_cited")
    ints["entries_matched"] = matched if isinstance(matched, int) and not isinstance(matched, bool) else 0
    ints["entries_cited"] = cited if isinstance(cited, int) and not isinstance(cited, bool) \
        else len(payload.get("transaction_ids") or [])
    out = {"correct": response["correct"], **ints}
    if isinstance(response.get("message"), str) and response["message"]:
        out["message"] = response["message"]
    return out


def _currency(records: Records) -> str:
    counts: Counter = Counter()
    for path in records.paths:
        if not path.endswith((".csv", ".html")):
            continue
        try:
            text = (records.root / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        counts.update(re.findall(r"\b(USD|EUR|GBP|CHF|CAD|AUD|JPY)\b", text))
    return counts.most_common(1)[0][0] if counts else ""


def _policies(records: Records) -> list[dict]:
    """Approval limits from the authority matrix (registry rows, verbatim)."""
    path = records.path_for("authority_matrix") or records.path_for("company/authority-matrix.csv")
    if path is None:
        return []
    try:
        _, header, rows = read_records_csv((records.root / path).read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    lower = [h.strip().lower() for h in header]
    if "approval limit" not in lower:
        return []
    limit_col = lower.index("approval limit")
    out, seen = [], set()
    for i, row in enumerate(rows, start=1):
        if not row or not row[0].strip() or limit_col >= len(row):
            continue
        pid = f"approval_limit:{row[0].strip()}"
        if pid in seen:
            continue
        seen.add(pid)
        text = row[limit_col].strip()
        try:
            value: Any = float(text.replace(",", ""))
        except ValueError:
            value = text or None
        out.append({"policy_id": pid, "value": value, "source": "registry",
                    "ref": {"type": "row", "file": path, "row": i, "view_url": records_view_url(path),
                            "row_key": row[0]}})
    return out


def _stage0(inv) -> dict:
    """Stage 0 from the database and the finder registry."""
    from auditclue.leads import FINDERS, missing_requirements, query_rows
    from auditclue.people import table_columns

    db = inv.db
    columns = table_columns(db)
    lines = entries = 0
    sources: dict[str, float] = {}
    if "ledger_lines" in columns:
        rows = query_rows(db, "SELECT toString(source) AS s, count() AS n, uniqExact(entry_number) AS e "
                              "FROM ledger_lines GROUP BY s ORDER BY s")
        lines = sum(int(r["n"]) for r in rows)
        entries = int(query_rows(db, "SELECT uniqExact(entry_number) AS e FROM ledger_lines")[0]["e"])
        # ingest refuses a ledger with any malformed value, so every loaded line parsed
        sources = {r["s"]: 1.0 for r in rows if r["s"]}
    active, disabled = [], []
    for name, spec in FINDERS.items():
        missing = missing_requirements(spec.requires, columns)
        if missing:
            disabled.append({"rule_id": name, "missing": list(missing)})
        else:
            active.append(name)
    stage0 = {"ledger_lines": lines, "entries": entries, "parse_rate_by_source": sources, "active_rules": active,
              "disabled_rules": disabled, "engine": ENGINE}
    timing = getattr(inv, "timing", None) or {}
    timings = {k: round(float(timing[k]), 3) for k in ("leads",) if isinstance(timing.get(k), (int, float))}
    if timings:
        stage0["timings_seconds"] = timings
    return stage0


# ---------------------------------------------------------------- additions 2026-11-28 (severity, frontend keys)

ENGINE = "chDB, embedded ClickHouse"
BANDS = ("low", "medium", "high", "very_high")
# The organiser's Datasets page (28 Nov 2026): "Practice has 6 people to find, the Final has 20." A dataset brief can
# override it with data/<dataset>/brief.json {"people_to_find": n}.
STATED_PEOPLE_TO_FIND = {"practice": 6, "final": 20}
EXTENT_COUNT = re.compile(r"the ledger shows (\d+) further entr")
CLAIM_EXCESS = re.compile(r"exceeds its receipt by (-?[0-9][0-9,]*(?:\.[0-9]+)?)")
PAGE = re.compile(r"^page (\d+)\b")
CSV_COLUMN = re.compile(r'\bcol "([^"]+)"')
FIELD_KINDS_LEFT_OUT = {"line", "person_mention"}
# task 40: facts whose label names a person's column (Changed by, Name, From, To, Contact): the value shown is the
# person (subject_name); the fact's `value` holds another column (the changed field, the share, the subject line)
PERSON_VALUED = {"changed_by", "owner_of", "director", "household_contact", "sent_message", "received_message"}
MAX_DOCUMENT_FIELDS = 60
# One plain sentence per scheme value (wording from research/SCHEMES.md where the scheme is listed there).
SCHEME_DESCRIPTIONS = {
    "auditor_authored": "Authored by the auditor: not produced by the evidence gate. Read every cited document.",
    "fast_payment": "A supplier is paid unusually fast after it was set up or invoiced, which a supplier the payer "
                    "controls would allow.",
    "duplicate_payments": "The same invoice is paid twice, sometimes into a different account.",
    "split_purchases": "One purchase is split into several smaller orders so each stays under an approval limit.",
    "expense_claims": "An expense claim states more than the receipt shows, or claims cluster just under a limit.",
    "ghost_payroll": "Pay goes to someone who does not work there: a made-up person or a leaver still on the payroll.",
    "payroll_outliers": "Pay that stands out from the person's grade or history, or goes to an account that is not "
                        "the employee's own.",
    "phantom_supplier": "A supplier that does not really exist, or is secretly controlled by an employee, bills for "
                        "goods or services never delivered.",
    "price_drift": "Prices from one supplier creep up over time, approved by the same person.",
    "unregistered_payee": "Money is paid to a payee that is on no supplier, customer or staff list.",
    "payee_account_tied_to_employee": "A payee is paid into an account or at an address that belongs to an employee.",
    "self_approval": "A person approves their own payment without a valid delegation.",
    "manual_approval_band": "Payments are approved by hand, outside the normal workflow, for one payee.",
    "period_shift": "Sales are booked in the wrong period, usually just before year-end, and reversed or credited "
                    "just after.",
    "period_end_sales": "Sales are booked in the wrong period, usually just before year-end, and reversed or credited "
                        "just after.",
    "costs_as_assets": "Everyday running costs are booked as equipment or projects, so profit looks higher than it is.",
    "writeoffs": "Stock or equipment is written off as scrapped, damaged or lost, with thin paperwork.",
    "manual_topside": "Manual journal entries near period end bypass normal controls to change the results.",
    "self_funded_customer": "Company money goes out through a third party and comes back as a customer payment, so "
                            "fake sales look paid.",
    "claim_above_receipt": "An expense claim states more than the receipt shows.",
    "possible_relative_or_alias": "A supplier's owner or director may be an employee or a relative under another "
                                  "name.",
}
DISPLAY_GROUP = {"ACCUSED": 0, "APPROVED_FOR_SUBMISSION": 1, "READY_FOR_REVIEW": 2}


def _money(value: float) -> str:
    return f"{value:,.2f}"


def _month_range(first: str | None, last: str | None) -> str:
    if not first or not last:
        return ""
    a, b = date.fromisoformat(first), date.fromisoformat(last)
    if (a.year, a.month) == (b.year, b.month):
        return a.strftime("%b %Y")
    if a.year == b.year:
        return f"{a.strftime('%b')}–{b.strftime('%b %Y')}"
    return f"{a.strftime('%b %Y')}–{b.strftime('%b %Y')}"


def counted_once(rows: dict[str, dict]) -> list[str]:
    """The entries whose amounts are summed, so money is counted once: an entry is left out when another entry of the
    set, from a different ledger source, names its document number in its memo (a payment settling that invoice: the
    payment is the money that left)."""
    out = []
    for e in sorted(rows):
        number = (rows[e].get("invoice_no") or "").strip()
        settled = len(number) >= 4 and any(
            o != e and rows[o].get("source") != rows[e].get("source")
            and re.search(rf"(?<![0-9A-Za-z]){re.escape(number)}(?![0-9A-Za-z])", rows[o].get("memo") or "")
            for o in rows)
        if not settled:
            out.append(e)
    return out


def _sum_once(rows: dict[str, dict]) -> float:
    return round(sum(rows[e]["amount"] for e in counted_once(rows)), 2)


def band_for(amount: float, median: float | None, limit: float | None) -> tuple[str, str]:
    """(band, basis). Two scales of the company's own, the higher wins: the median entry of the source (below one
    median: low; below 10: medium; below 100: high; else very high) and the person's approval limit (at least the
    limit: high; at least 10 times it: very high; below it: no raise)."""
    level, parts = 0, []
    if median and median > 0:
        ratio = amount / median
        level = 0 if ratio < 1 else 1 if ratio < 10 else 2 if ratio < 100 else 3
        parts.append(f"{ratio:.1f} times the company's median entry of that source ({_money(median)})")
    if limit and limit > 0 and limit != float("inf"):
        ratio = amount / limit
        level = max(level, 3 if ratio >= 10 else 2 if ratio >= 1 else 0)
        parts.append(f"{ratio:.2f} times the person's approval limit ({_money(limit)})")
    basis = f"{_money(amount)} is " + " and ".join(parts) if parts else \
        f"{_money(amount)}; no median entry or approval limit is known, so the band is low by default"
    return BANDS[level], basis


def _gain(cases, rows: dict[str, dict]) -> tuple[float | None, str | None]:
    """What the documents show the person gained: the gate's own claim excess, or the payments of the scheme entries
    the gate tied to an account of the person or their household (`arranged_routing`)."""
    excess, routed = [], set()
    seen = set()
    for c in cases:
        for comp in c.components:
            if comp.name != "own_benefit" or comp.summary in seen:
                continue
            seen.add(comp.summary)
            if comp.route == "own_claim":
                m = CLAIM_EXCESS.search(comp.summary)
                if m:
                    excess.append(float(m.group(1).replace(",", "")))
            elif comp.route == "arranged_routing":
                routed |= {e for e in comp.scheme_entry_ids if e in rows}
    parts, total = [], 0.0
    if excess:
        total += sum(excess)
        parts.append("own claim above its receipt")
    if routed:
        total += _sum_once({e: rows[e] for e in routed})
        parts.append("payments into an account the documents tie to the person or their household")
    return (round(total, 2), "; ".join(parts)) if parts else (None, None)


def _medians(db, sources: set[str]) -> dict[str, float]:
    from auditclue.leads import query_rows, sql_list

    if not sources:
        return {}
    rows = query_rows(db, "SELECT toString(source) AS s, toString(quantileExact(0.5)(amount)) AS m FROM entries "
                          f"WHERE source IN {sql_list(sorted(sources))} GROUP BY s ORDER BY s")
    return {r["s"]: _num(r["m"]) for r in rows}


def case_severity(inv, cases: list, cited: list[str], by_id: dict, medians: dict | None = None) -> dict:
    """The severity of one finding (its cases) or strong candidate, deterministic, from the ledger and the case."""
    from auditclue import accuse

    people = inv.people
    primary, also = cases[0], list(cases[1:])
    cited = list(dict.fromkeys(cited))
    extent = accuse.extent_entries(primary, people, by_id, cited, also=also, ledger=accuse.DbLedger(inv.db))
    hyp_entries = list(dict.fromkeys(e for c in cases for e in c.hypothesis.entry_ids))
    rows = _ledger(inv.db, sorted(set(cited) | set(extent) | set(hyp_entries)))
    documented = {e: rows[e] for e in cited if e in rows}
    further = {e: rows[e] for e in extent if e in rows}
    scheme = {**documented, **further}
    exposure_rows = {**{e: rows[e] for e in hyp_entries if e in rows}, **scheme}
    doc_amount = _sum_once(documented)
    scheme_amount = _sum_once(scheme)
    extent_amount = round(scheme_amount - doc_amount, 2) if further else 0.0
    dates = sorted(r["date"] for r in scheme.values())
    gain, gain_basis = _gain(cases, rows)
    by_source: Counter = Counter()
    for e in counted_once(documented):
        by_source[documented[e]["source"]] += documented[e]["amount"]
    source = min(by_source, key=lambda s: (-by_source[s], s)) if by_source else None
    if medians is None or (source and source not in medians):
        medians = {**(medians or {}), **_medians(inv.db, {source} if source else set())}
    median = medians.get(source) if source else None
    person = people.by_id(primary.person_id) if people is not None else None
    raw_limit = people.approval_limit(person.title) if person is not None and people is not None else None
    limit = float(raw_limit) if raw_limit is not None and raw_limit.is_finite() and raw_limit > 0 else None
    band, basis = band_for(scheme_amount, median, limit)
    exposure = _sum_once(exposure_rows)
    n_doc = len(documented)
    sentence = f"Documented {_money(doc_amount)} over {n_doc} entr{'y' if n_doc == 1 else 'ies'}"
    span = _month_range(min(r["date"] for r in documented.values()), max(r["date"] for r in documented.values())) \
        if documented else ""
    sentence += f" ({span})" if span else ""
    if further:
        sentence += (f"; the ledger shows {_money(extent_amount)} more over {len(further)} further "
                     f"entr{'y' if len(further) == 1 else 'ies'} of the same kind")
    if exposure > scheme_amount:
        sentence += (f"; {_money(exposure)} in all over {len(exposure_rows)} entries of the same payee or pattern "
                     "(exposure, not shown to be loss)")
    if gain is not None:
        sentence += f"; the documents show {_money(gain)} gained by the person"
    out = {"documented_amount": doc_amount, "documented_entries": sorted(documented),
           "extent_amount": extent_amount, "extent_entries": sorted(further),
           "gain_to_person": gain, "gain_basis": gain_basis,
           "exposure": exposure, "exposure_entry_count": len(exposure_rows),
           "period_first": dates[0] if dates else None, "period_last": dates[-1] if dates else None,
           "entry_count": len(scheme), "band": band, "band_basis": basis, "scale_source": source,
           "median_entry": median, "approval_limit": limit, "sentence": sentence + "."}
    return {k: v for k, v in out.items() if v is not None or k in ("period_first", "period_last")}


def people_to_find(dataset: str, case_root: Path | None) -> int | None:
    """The stated number of people to find: data/<dataset>/brief.json, else the organiser's stated number."""
    if case_root is not None:
        try:
            value = json.loads((case_root / "brief.json").read_text(encoding="utf-8")).get("people_to_find")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        except (OSError, ValueError, AttributeError):
            pass
    return STATED_PEOPLE_TO_FIND.get(dataset)


def header_line(path: Path) -> int | None:
    """The 0-based physical line of a records CSV's header row (the first record after the first blank line, or the
    first record when there is no blank line); None when the file has no header."""
    import csv
    import io

    try:
        text = path.read_bytes().decode("utf-8").removeprefix("﻿")
    except (OSError, UnicodeDecodeError):
        return None
    reader = csv.reader(io.StringIO(text, newline=""))
    records, starts, last = [], [], 0
    for record in reader:
        starts.append(last)
        records.append(record)
        last = reader.line_num
    cut = records.index([]) + 1 if [] in records else 0
    for i in range(cut, len(records)):
        if records[i]:
            return starts[i]
    return None


NOT_TO_BLAME = "Not to blame: "
NAMED_ID = re.compile(r"\(([A-Za-z0-9][\w.-]*)\)")  # "(p-00012)", or a staff id of another shape (task 52)
SOURCES = re.compile(r"\[([^\]\n]+)\]")
RECORD_SOURCE = re.compile(r"^(?P<file>[\w./-]+\.\w+)(?: row (?P<row>\d+))?$")


def not_to_blame(reasoning: str, accused: str, people, ctx: _Ctx) -> list[dict]:
    """Task 40: who the accusation text itself clears, one row per sentence of its "Not to blame:" line, as the text
    says it: {"text" (the sentence, verbatim), "person_ids" (staff it names: "Name (p-id)" or a staff name, never the
    accused), "refs" (its bracketed sources as contract refs: a document, or a records file and row)}. Read from the
    finished reasoning, so the board and the text sent cannot disagree; accuse.py decides who is named and why."""
    from auditclue.accuse import _sentences

    line = next((ln for ln in reasoning.splitlines() if ln.startswith(NOT_TO_BLAME)), "")
    named: dict[str, set[str]] = {}
    for p in people.persons() if people is not None else []:
        if p.name:
            named.setdefault(p.name, set()).add(p.person_id)
    staff_ids = {pid for pids in named.values() for pid in pids}
    # task 52: a name two staff share names neither (only its "(id)" does); an id of any shape when it is staff's
    staff = {name: next(iter(pids)) for name, pids in named.items() if len(pids) == 1}
    out = []
    for sentence in _sentences(line[len(NOT_TO_BLAME):].strip()):
        ids = [i for i in NAMED_ID.findall(sentence) if i.startswith("p-") or i in staff_ids]
        ids += [pid for name, pid in staff.items()  # task 45: a name must be in the sentence before its pattern is
                if name in sentence and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", sentence)]  # compiled
        ids = [i for i in dict.fromkeys(ids) if i != accused and i in ctx.persons]  # a person node of the snapshot
        if not ids:
            continue
        refs = []
        for group in SOURCES.findall(sentence):
            for source in (x.strip() for x in group.split(",")):
                m = RECORD_SOURCE.match(source)
                raw = {"type": "document", "document_id": source} if re.fullmatch(r"doc-[A-Za-z0-9]+", source) \
                    else {"type": "row", "file": m.group("file"), "row": int(m.group("row")) if m.group("row")
                          else None} if m else None
                ref = _contract_ref(raw, ctx) if raw else None
                if ref is not None and ref not in refs:
                    refs.append(ref)
        out.append({"text": sentence.strip(), "person_ids": ids, "refs": refs})
    return out


CSV_KEY = re.compile(r'^header "([^"]+)"$')  # a key of a CSV document's key/value preamble
CSV_TABLE = re.compile(r'^table (?:(?P<n>\d+)|"(?P<title>[^"]*)") row (?P<row>\d+)(?: col "(?P<col>[^"]*)")?$')


def csv_cell(path: Path | None, locator: str, fact=None) -> dict:
    """Task 40: where a CSV document's reader locator (`table N row R col "X"`, `table "Title" row R ...`) stands in
    the file, as viewer keys: {"header_line" (0-based physical line of that table's header), "row" (1-based data row
    after it), "row_key" (the row's first cell), "quote" (the cell, else the person the fact names)}; for a preamble
    key (`header "K"`) only {"quote": its value}. The blocks are
    split as auditclue.reader_csv splits them: blank lines end a block, a first block of key/value pairs is the
    preamble, a one-cell first line is a table's title. {} when the locator or the file does not resolve."""
    import csv
    import io

    m, key = CSV_TABLE.match(locator or ""), CSV_KEY.match(locator or "")
    if (m is None and key is None) or path is None:
        return {}
    try:
        text = path.read_bytes().decode("utf-8").removeprefix("\ufeff")
    except (OSError, UnicodeDecodeError):
        return {}
    reader = csv.reader(io.StringIO(text, newline=""))
    blocks: list[list[tuple[int, list[str]]]] = [[]]
    start = 0
    for record in reader:
        cells = [" ".join(c.split()) for c in record]
        if not any(cells):
            if blocks[-1]:
                blocks.append([])
        else:
            blocks[-1].append((start, cells))
        start = reader.line_num
    blocks = [b for b in blocks if b]
    if key is not None:  # the preamble's value for that key; no row (rows count from a table's header)
        preamble = blocks[0] if blocks and all(len(cells) <= 2 for _, cells in blocks[0]) else []
        value = next((cells[1] for _, cells in preamble if len(cells) > 1 and cells[0] == key.group(1)), "")
        return {"quote": value} if value else {}
    tables = []
    for number, block in enumerate(blocks):
        if number == 0 and all(len(cells) <= 2 for _, cells in block):
            continue
        title = None
        if len(block) > 1 and len([c for c in block[0][1] if c]) == 1 and len(block[1][1]) > 1:
            title, block = block[0][1][0], block[1:]
        tables.append((title, block))
    if m.group("title") is not None:
        table = next((b for t, b in tables if t == m.group("title")), None)
    else:
        table = tables[int(m.group("n")) - 1][1] if 0 < int(m.group("n")) <= len(tables) else None
    row = int(m.group("row"))
    if table is None or not 0 < row < len(table):
        return {}
    (line, header), (_, cells) = table[0], table[row]
    out: dict = {"header_line": line, "row": row, "row_key": cells[0] if cells else ""}
    col = m.group("col")
    if col is not None and col in header and header.index(col) < len(cells) and cells[header.index(col)]:
        out["quote"] = cells[header.index(col)]
    elif fact is not None and fact.kind in PERSON_VALUED and fact.subject_name \
            and fact.subject_name in " ".join(cells):
        out["quote"] = fact.subject_name
    return out


class _Texts:
    """The searchable text of served documents (contract.record_text), read once each."""

    def __init__(self, files: dict[str, Path]):
        self.files, self._text = files, {}

    def text(self, document_id: str) -> str | None:
        if document_id not in self._text:
            path = self.files.get(document_id)
            try:
                self._text[document_id] = _record_text(path) if path is not None else None
            except Exception:  # noqa: BLE001 - an unreadable file gives no quote
                self._text[document_id] = None
        return self._text[document_id]


# Task 45: file -> its contract.record_text, kept across exports (every export re-extracted every served PDF and HTML).
# Invalidation: keyed on the absolute path and the file's (device, inode, size, mtime_ns, ctime_ns); any write to or
# replacement of the file changes the stat, so the text is extracted again. Bounded; cleared when full.
_RECORD_TEXTS: dict[tuple, str] = {}
_RECORD_TEXTS_MAX = 20_000


def _record_text(path: Path) -> str:
    from auditclue.contract import record_text

    st = os.stat(path)
    key = (str(Path(path).resolve()), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    text = _RECORD_TEXTS.get(key)
    if text is None:
        text = record_text(path)
        if len(_RECORD_TEXTS) >= _RECORD_TEXTS_MAX:
            _RECORD_TEXTS.clear()
        _RECORD_TEXTS[key] = text
    return text


def verbatim_quote(fact, text: str | None) -> str | None:
    """The part of a fact's stored quote that stands in the document's text (`passage_found`): the whole quote, the
    quote after its "Label: " prefix, or the raw value; None when none is found."""
    from auditclue.contract import passage_found

    if not text:
        return None
    quote = (fact.quote or "").strip()
    candidates = [quote]
    label = (fact.label or "").strip()
    if label and quote.startswith(label + ":"):
        candidates.append(quote[len(label) + 1:].strip())
    if fact.kind in PERSON_VALUED and fact.subject_name:  # task 40: the person, not the other column's value
        candidates.append(fact.subject_name.strip())
    elif fact.value:
        candidates.append(str(fact.value).strip())
    for c in candidates:
        if c and passage_found(c, text):
            return c
    return None


def document_fields(facts: list) -> list[dict]:
    """[{field, value, page}] from a document's established facts, in file order, once each."""
    out, seen = [], set()
    for f in facts:
        if f.needs_review or f.unverified_quote or f.kind in FIELD_KINDS_LEFT_OUT:
            continue
        value = (((f.subject_name or f.value) if f.kind in PERSON_VALUED else (f.value or f.subject_name)) or "").strip()
        name = (f.label or f.kind).strip()
        if not value or not name:
            continue
        m = PAGE.match(f.locator or "")
        item = {"field": name, "value": value, "page": int(m.group(1)) if m else None}
        key = (item["field"], item["value"], item["page"])
        if key not in seen:
            seen.add(key)
            out.append(item)
        if len(out) >= MAX_DOCUMENT_FIELDS:
            break
    return out


def display_order(hyp_rows: list[dict], severity_of: dict[str, tuple]) -> None:
    """Sets `display_order` 1..n: accused, approved, ready (each most serious first), strong candidate, held, open by
    score, cleared."""

    def key(r: dict):
        group = DISPLAY_GROUP.get(r["state"])
        if group is not None:
            return (group, *severity_of.get(r["hypothesis_id"], (0, 0.0)), 0.0, r["hypothesis_id"])
        statuses = r.get("_statuses", set())
        group = 6 if r["state"] == "CLEARED_FOR_HYPOTHESIS" else 3 if "strong_candidate" in statuses else \
            4 if "held" in statuses else 5
        return (group, 0, 0.0, -float(r["topsis_score"] or 0.0), r["hypothesis_id"])

    for i, r in enumerate(sorted(hyp_rows, key=key), start=1):
        r.pop("_statuses", None)
        r["display_order"] = i


def build(inv, out_dir: Path, *, run_id: str, records: Records, notes: list[str]) -> tuple[dict, dict]:
    """(snapshot dict without `generated_at`, context for the run log)."""
    from auditclue.run import ready_payloads

    people = inv.people
    dataset = inv.dataset
    state_dir = Path(inv.state_dir)
    staff = {p.person_id for p in people.persons()} if people is not None else set()
    facts = {f.fact_id: f for f in inv.facts}
    for c in inv.cases:
        for f in c.component_facts:
            facts.setdefault(f.fact_id, f)
    lead_map = {lead.lead_id: lead for lead in inv.leads}

    # documents: every document the PBC log lists, once, with its first request
    requests = _requests(state_dir)
    sources: dict[str, set[str]] = {}
    for f in inv.facts:
        sources.setdefault(f.document_id, set()).add(f.source)
    documents_dir = state_dir.parent / "documents"
    docs: dict[str, dict] = {}
    doc_files: dict[str, Path] = {}
    unavailable: list[dict] = []
    seen_unavailable: set[tuple[str, str]] = set()
    for req in requests:
        for raw in req.record.get("documents") or []:
            did = raw.get("document_id")
            if not did or did in docs or did in doc_files:
                continue
            filename = f"{_safe_name(did)}__{_safe_name(raw.get('filename') or 'document')}"
            path = documents_dir / filename
            if not path.is_file():
                notes.append(f"document {did} is listed in the PBC log but not on disk; left out")
                continue
            ext = path.suffix.lower()
            src = sources.get(did, set())
            parsed = "gemini" if "llm" in src else ({".csv": "csv", ".html": "html", ".htm": "html",
                                                     ".pdf": "pdf_text"}.get(ext, "none") if "parser" in src else "none")
            doc_files[did] = path
            docs[did] = {"document_id": did, "request_id": req.request_id, "entry_id": req.record["entry_ids"][0],
                         "filename": filename, "content_type": raw.get("content_type") or "application/octet-stream",
                         "status": "served", "parsed_by": parsed, "sha256": _sha256(path),
                         "view_url": f"/documents/{did}"}
        for item in req.record.get("unavailable") or []:
            entry = (item.get("entry_id") or item.get("transaction_id")) if isinstance(item, dict) else str(item)
            entry = entry or req.entry_ids[0]
            if entry not in req.entry_ids or (req.request_id, entry) in seen_unavailable:
                continue
            seen_unavailable.add((req.request_id, entry))
            reason = (item.get("reason") if isinstance(item, dict) else None) or None
            unavailable.append({"document_id": None, "request_id": req.request_id, "entry_id": entry,
                                "filename": None, "content_type": None, "status": "unavailable",
                                "parsed_by": "none", **({"reason": str(reason)} if reason else {})})

    facts_of_doc: dict[str, list] = {}
    for f in inv.facts:
        facts_of_doc.setdefault(f.document_id, []).append(f)
    for did, doc in docs.items():
        listed = document_fields(facts_of_doc.get(did, []))
        if listed:
            doc["fields"] = listed

    # hypotheses, findings and the entries they cite
    hyps = _all_hypotheses(inv)
    cases_by_h: dict[str, list] = {}
    for c in inv.cases:
        cases_by_h.setdefault(c.hypothesis_id, []).append(c)
    promotions = _promotions(approvals_file(inv, out_dir), run_id, notes)
    built = ready_payloads(inv, llm=None, promotions=promotions)
    for cases, _ in built:  # task 78: an auditor-authored finding carries its own (synthetic) hypothesis
        if cases[0].hypothesis.scheme == "auditor_authored":
            hyps.append(cases[0].hypothesis)
            cases_by_h[cases[0].hypothesis_id] = list(cases)
    severities: dict[str, dict] = {}  # finding person id, or "hypothesis|person" for a candidate -> severity
    medians: dict[str, float] = {}
    for cases, payload in built:
        severities[cases[0].person_id] = case_severity(inv, list(cases), list(payload["transaction_ids"]), facts,
                                                       medians)
    from auditclue import accuse as _accuse

    for c in sorted((c for c in inv.cases if c.status == _accuse.PROMOTABLE and c.person_id),
                    key=lambda c: (c.hypothesis_id, c.person_id)):
        cited = [e.entry_id for e in _accuse.select_entries(c, facts, people, ledger=_accuse.DbLedger(inv.db))]
        severities[f"{c.hypothesis_id}|{c.person_id}"] = case_severity(inv, [c], cited, facts, medians)
    entry_ids: set[str] = set()
    for sev in severities.values():
        entry_ids |= set(sev["documented_entries"]) | set(sev["extent_entries"])
    for h in hyps:
        entry_ids |= set(h.entry_ids)
        for m in h.mismatches:
            entry_ids |= set(m.entry_ids)
    for c in inv.cases:
        entry_ids |= set(c.scheme_entry_ids)
        for comp in c.components:
            entry_ids |= set(comp.scheme_entry_ids)
    for req in requests:
        entry_ids |= set(req.entry_ids)
    for _, payload in built:
        entry_ids |= set(payload["transaction_ids"])
    ledger = _ledger(inv.db, sorted(entry_ids))
    known_entries = set(ledger)

    # persons: candidates, findings, and whoever keyed or approved a shown entry (on the staff list)
    person_ids = {c.person_id for c in inv.cases if c.person_id} | {cases[0].person_id for cases, _ in built}
    person_ids |= {e[k] for e in ledger.values() for k in ("preparer_id", "approver_id") if e[k] in staff}
    ctx = _Ctx(inv=inv, records=records, facts=facts, docs=docs, entries=known_entries, persons=person_ids,
               notes=notes, texts=_Texts(doc_files))
    subjects = _subject_ids(hyps, people, staff, lead_map)

    # findings (one per person with ready cases and a buildable accusation)
    standing = _standing(dataset)
    withdrawn = _withdrawn(dataset)
    approvals = _server_approvals(approvals_file(inv, out_dir), run_id, notes)
    from auditclue import accuse

    unknowns = accuse.unresolved_unknowns(dataset)  # task 56: sends whose outcome is unknown block the person

    findings, accusation_rows, finding_state, finding_of_hyp = [], [], {}, {}
    finding_cases: dict[str, list] = {}
    findings_of_hyp: dict[str, list[str]] = {}
    promoted_keys: set[tuple[str, str]] = set()
    ready_people = {c.person_id for c in inv.cases if c.status == "ready"}
    for cases, payload in built:
        primary = cases[0]
        pid = primary.person_id
        person = people.by_id(pid)
        fid = f"F-{pid}"
        amounts = sum(ledger[e]["amount"] for e in payload["transaction_ids"] if e in ledger)
        preview = {"name": payload["name"], "employee_id": payload.get("employee_id", ""),
                   "transaction_ids": list(payload["transaction_ids"]), "document_ids": list(payload["document_ids"]),
                   "reasoning": payload["reasoning"]}
        fingerprint = accuse.approval_fingerprint(primary.hypothesis_id, pid, payload)
        sent = _accusation_of(standing, pid, person.employee_no if person else "", payload["name"])
        # task 34: no standing accusation, but one we sent was withdrawn at the organisers
        gone = _accusation_of(withdrawn, pid, person.employee_no if person else "", payload["name"]) \
            if sent is None else None
        response = (sent or gone or {}).get("response") or {}
        since = accuse.last_withdrawal(dataset, primary, payload) if gone is not None else None
        if sent is not None:
            state = "ACCUSED"
        elif gone is not None:  # task 46: approved again after the withdrawal, it waits to be sent once more
            # (task 46: only server authorisations recorded after the withdrawal, `accuse.approvals_after`)
            state = "APPROVED_FOR_SUBMISSION" if since and _approval_counts(
                accuse.approvals_after(approvals, since), payload, cases) else "WITHDRAWN"
        elif _approval_counts(approvals, payload, cases):
            state = "APPROVED_FOR_SUBMISSION"
        else:
            state = "READY_FOR_REVIEW"
        finding_state[pid] = state
        finding_cases[fid] = cases
        for c in cases:
            finding_of_hyp.setdefault(c.hypothesis_id, []).append(state)
            findings_of_hyp.setdefault(c.hypothesis_id, []).append(fid)  # task 40: merged cases point to it
        finding = {
            "finding_id": fid, "hypothesis_id": primary.hypothesis_id, "person_id": pid,
            "responsibility_basis": _contract_roles(cases), "verification_status": "passed", "failed_checks": [],
            "suspected_exposure": round(amounts, 2), "verified_loss": None, "policy_refs": [], "accusation": preview,
            "review": {"decision": None, "reason": None, "at": None},
            "external_status": "accused" if sent is not None else "withdrawn" if gone is not None else "not_accused",
            "accusation_id": response.get("accusation_id") if sent is not None or gone is not None else None,
            "severity": severities[pid],
        }
        if gone is not None and _ts(since):  # task 46: only decisions recorded after this count (server and sender)
            finding["withdrawn_at"] = _ts(since)
        blocked = [r for r in unknowns if accuse._same_person(r, primary, payload)]
        if blocked and sent is None:  # task 56
            finding["send_blocked"] = {
                "reason": "an earlier send's outcome is unknown (no answer, an error, or the sender stopped during it): "
                          "not sent again until GET /accuse settles it or the operator marks it not sent",
                "since": _ts(blocked[-1].get("at"))}
        if state == "READY_FOR_REVIEW" and sent is None and gone is None:
            older = [a for a in approvals if a.finding_id == fid and a.fingerprint != fingerprint]
            if older:  # task 56: authorised, but the text changed since (a batch rebuilt the case)
                finding["authorization_stale"] = {
                    "reason": "authorised for an earlier text; the text changed since, so that authorisation no "
                              "longer counts: review and authorise the current text", "since": _ts(older[-1].at)}
        cleared = not_to_blame(payload["reasoning"], pid, people, ctx)
        if cleared:  # task 40: the people the text clears, with its sources, for the board
            finding["not_to_blame"] = cleared
        # (task 40: not `notes`, which is build()'s export-notes list and is appended to after this loop)
        instructed = list(dict.fromkeys(q for c in cases for q in c.open_checks if q.startswith("instruction from ")))
        if instructed:  # task 37: acted on a superior's written instruction; review who is responsible
            finding["review_notes"] = instructed
        if primary.status != "ready":  # a strong candidate an auditor promoted (ready_payloads checked it holds)
            holds = promotions[(primary.hypothesis_id, pid)]
            promoted_keys.add((primary.hypothesis_id, pid))
            finding |= {"promoted": True, "missing_elements": accuse.missing_elements(primary, people),
                        "promotion": {"promoted_by": holds.promoted_by, "reason": holds.reason, "at": _ts(holds.at),
                                      "case_fingerprint": holds.case_fingerprint}}
        findings.append(finding)
        approval = (sent or gone or {}).get("approval") or {}
        accusation_rows.append({
            "accusation_id": response.get("accusation_id") if sent is not None or gone is not None else None,
            "finding_id": fid, "status": "sent" if sent is not None else "withdrawn" if gone is not None else "not_sent",
            "sent_at": _ts((sent or gone).get("at")) if sent is not None or gone is not None else None,
            "twofa_mode": "vonage" if approval.get("source") == "server" and approval.get("offline") is False
            else "offline",
            "practice_result": _practice_result(response, sent.get("payload") or {})
            if sent is not None and dataset == "practice" else None,
            "_record": sent or gone,
        })
        if sent is not None or gone is not None:  # task 40: was the payload sent the one on screen now?
            was = (sent or gone).get("payload") or {}
            accusation_rows[-1]["sent_payload_current"] = all(
                was.get(k) == preview[k] for k in ("name", "employee_id", "transaction_ids", "document_ids", "reasoning"))
    unbuilt = ready_people - set(finding_state)
    for pid in sorted(unbuilt):
        notes.append(f"{pid} has a ready case but no accusation could be built for it; shown as a candidate")

    # strong candidates (task 19a): what an auditor promoting one must see, and why some never can be
    candidates = []
    for c in sorted((c for c in inv.cases if c.status == accuse.PROMOTABLE and c.person_id),
                    key=lambda c: (c.hypothesis_id, c.person_id)):
        person = people.by_id(c.person_id) if people is not None else None
        refusals = accuse.promotion_refusals(c, people)
        if c.person_id in ready_people:
            refusals.append("the person already has a case that passed the evidence check (no promotion needed)")
        key = (c.hypothesis_id, c.person_id)
        if key in promotions and key not in promoted_keys and accuse.promotion_for(c, promotions, people) is not None:
            notes.append(f"{c.person_id} on {c.hypothesis_id}: promoted, but no accusation could be built for it")
        candidates.append({"hypothesis_id": c.hypothesis_id, "person_id": c.person_id,
                           "employee_no": person.employee_no if person else "", "status": c.status,
                           "case_fingerprint": accuse.case_fingerprint(c),
                           "missing_elements": accuse.missing_elements(c, people),
                           "checks": accuse.promotion_checks(c), "refusals": refusals, "promotable": not refusals,
                           "promoted": key in promoted_keys and not refusals,
                           "severity": severities[f"{c.hypothesis_id}|{c.person_id}"]})
        if c.accomplice_of:  # task 37: a second person of a pair, linked to the primary's hypothesis
            candidates[-1] |= {"kind": "accomplice", "accomplice_of": {
                "person_id": c.accomplice_of["person_id"], "hypothesis_id": c.accomplice_of["hypothesis_id"],
                "relation": c.accomplice_of.get("kind") or "peer"}}

    # hypotheses
    scores = _scores(inv)
    hyp_rows, hidden_links = [], {}
    for h in hyps:
        cases = cases_by_h.get(h.hypothesis_id, [])
        supporting, counter, counter_ids, by_doc = _evidence_for_hypothesis(h, cases, ctx)
        entries = [e for e in dict.fromkeys(h.entry_ids) if e in known_entries]
        dates = sorted(ledger[e]["date"] for e in entries)
        statuses = {c.status for c in cases}
        if finding_of_hyp.get(h.hypothesis_id):
            state = _max_state(finding_of_hyp[h.hypothesis_id])
        elif statuses and statuses == {"cleared"}:
            state = "CLEARED_FOR_HYPOTHESIS"
        else:
            state = "SUSPICION"
        from auditclue.gate import unanswered

        persons, gaps = [], []
        accused_here = {f["person_id"] for f in findings if f["hypothesis_id"] == h.hypothesis_id}
        ev_refs = {e["evidence_id"]: e["ref"] for e in supporting + counter}
        for c in sorted(cases, key=lambda c: c.person_id):
            row: dict[str, Any] = {"person_id": c.person_id, "roles": _contract_roles([c])}
            if c.status == "cleared" and c.not_to_blame and c.not_to_blame.strip() and c.person_id not in accused_here:
                ids = [counter_ids.get(f"{c.person_id}|{k.counter_id}") for k in unanswered(c) if k.clears]
                ids = [i for i in dict.fromkeys(ids) if i and ev_refs.get(i, {}).get("type") in ("field", "row",
                                                                                                 "passage")]
                if ids:
                    row["not_responsible_reason"] = c.not_to_blame.strip()
                    row["not_responsible_evidence_ids"] = ids
            persons.append(row)
            who = c.person_name or c.person_id
            if c.status in ("strong_candidate", "held") or (c.status == "ready" and c.person_id in unbuilt):
                label = {"strong_candidate": "strong candidate, not ready to accuse", "held": "held for review",
                         "ready": "passed the evidence check, but no accusation could be built"}[c.status]
                if (c.hypothesis_id, c.person_id) in promoted_keys:
                    label = "strong candidate, promoted by the auditor (part of the finding rests on their judgement)"
                gaps.append(f"{who} ({c.person_id}): {label}" + (f": {'; '.join(c.reasons)}" if c.reasons else ""))
            gaps += list(c.gaps)
            for req in c.document_requests:
                if isinstance(req, dict):
                    gaps.append(f"document needed: {req.get('kind') or 'document'}"
                                + (f" about {req['subject_person']}" if req.get("subject_person") else "")
                                + (f": {req['reason']}" if req.get("reason") else ""))
            gaps += [f"open check: {q}" for q in c.open_checks]
            gaps += [f"counter-fact with no citable source: {k.question}" for k in c.counter
                     if f"{c.person_id}|{k.counter_id}" not in counter_ids]
            # hidden links on this person's edge to the subject
            for k in c.counter:
                eid = counter_ids.get(f"{c.person_id}|{k.counter_id}")
                ref = ev_refs.get(eid or "", {})
                if k.kind == "declared_interest" and ref.get("type") == "row" and ref.get("row") is not None \
                        and ref["file"].startswith("disclosures/"):
                    link = {"type": "declared_interest", "evidence_id": eid, "declared": True,
                            "declared_on": ref.get("row_key")}
                    if dates:
                        link["declared_late"] = ref.get("row_key", "") > dates[0]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(ref.get("row_key"))):
                        hidden_links.setdefault((c.person_id, h.hypothesis_id), []).append(link)
            if any(r.role == "undeclared_interest" for r in c.roles):
                interest = [r for r in c.roles if r.role in ("owner_or_director", "account_holder")]
                for r in interest:
                    for fid in r.fact_ids:
                        f = facts.get(fid)
                        eid = by_doc.get((c.person_id, f.document_id)) if f is not None else None
                        if eid:
                            hidden_links.setdefault((c.person_id, h.hypothesis_id), []).append(
                                {"type": "undeclared_interest" if r.role == "owner_or_director"
                                 else "shares_pay_account", "evidence_id": eid, "declared": False})
        evidence_points = max([c.evidence_points() for c in cases if c.status != "cleared"] or
                              [c.evidence_points() for c in cases] or [0])
        disclosure = [e["evidence_id"] for e in supporting + counter
                      if e["ref"]["type"] == "row" and e["ref"]["file"].startswith("disclosures/")]
        delegation = [e["evidence_id"] for e in supporting + counter
                      if e["ref"]["type"] == "row" and e["ref"]["file"].startswith("delegations/")]
        duration = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days if len(dates) > 1 else 0
        hyp_rows.append({
            "hypothesis_id": h.hypothesis_id, "subject_id": subjects[h.hypothesis_id][0], "scheme": h.scheme,
            "entry_ids": entries, "state": state, "topsis_score": round(scores.get(h.hypothesis_id, 0.0), 4),
            "rank": 0, "evidence_points": int(evidence_points),
            "severity": {"suspected_exposure": round(sum(ledger[e]["amount"] for e in entries), 2),
                         "verified_loss": None, "duration_days": duration, "flagged_entry_count": len(entries)},
            "persons": persons, "supporting_evidence": supporting, "counter_evidence": counter,
            "gaps": list(dict.fromkeys(g for g in gaps if g)), "policy_refs": [],
            "disclosure_refs": disclosure, "delegation_refs": delegation,
            **({"scheme_description": SCHEME_DESCRIPTIONS[h.scheme]} if h.scheme in SCHEME_DESCRIPTIONS else {}),
            **({"finding_ids": findings_of_hyp[h.hypothesis_id]} if h.hypothesis_id in findings_of_hyp else {}),
            "_statuses": statuses,
        })
    hyp_rows.sort(key=lambda r: (-r["topsis_score"], r["hypothesis_id"]))
    for i, row in enumerate(hyp_rows, start=1):
        row["rank"] = i
    severity_of: dict[str, tuple] = {}
    for f in findings:
        rank = (-BANDS.index(f["severity"]["band"]), -f["severity"]["documented_amount"] - f["severity"]["extent_amount"])
        for c in finding_cases[f["finding_id"]]:
            severity_of[c.hypothesis_id] = min(severity_of.get(c.hypothesis_id, rank), rank)
    display_order(hyp_rows, severity_of)
    hyp_index = {r["hypothesis_id"]: r for r in hyp_rows}

    # entries
    rules: dict[str, list[str]] = {}
    for h in hyps:
        for e in h.entry_ids:
            rules.setdefault(e, [])
            if h.scheme not in rules[e]:
                rules[e].append(h.scheme)
    entry_subjects: dict[str, set[str]] = {}
    for h in hyps:
        for e in h.entry_ids:
            entry_subjects.setdefault(e, set()).add(subjects[h.hypothesis_id][0])
    first_request: dict[str, str] = {}
    for req in requests:
        for e in req.entry_ids:
            first_request.setdefault(e, req.request_id)
    entry_rows = []
    for e in sorted(known_entries):
        led = ledger[e]
        subj = entry_subjects.get(e, set())
        row = {"entry_id": e, "date": led["date"], "source": led["source"],
               "subject_id": next(iter(subj)) if len(subj) == 1 else None, "invoice_no": led["invoice_no"],
               "amount": led["amount"], "preparer_id": led["preparer_id"] if led["preparer_id"] in person_ids else None,
               "approver_id": led["approver_id"] if led["approver_id"] in person_ids else None,
               "rule_ids": rules.get(e, []), "requested": e in first_request, "request_id": first_request.get(e),
               "lines": led["lines"]}
        if led["memo"]:
            row["memo"] = led["memo"]
        entry_rows.append(row)

    # nodes and edges
    cases_by_person: dict[str, list] = {}
    for c in inv.cases:
        cases_by_person.setdefault(c.person_id, []).append(c)
    person_rows = []
    for pid in sorted(person_ids):
        person = people.by_id(pid) if people is not None else None
        own = cases_by_person.get(pid, [])
        risk = max([c.evidence_points() for c in own if c.status != "cleared"] or [0])
        person_rows.append({"node_id": pid, "kind": "person", "label": person.name if person else pid,
                            "person_id": pid, "employee_no": person.employee_no if person else "",
                            "title": person.title if person else "", "risk_points": int(risk),
                            "state": _person_state(own, finding_state, pid)})
    suppliers = _known_ids(inv.db, "suppliers", "supplier_id")
    customers = _known_ids(inv.db, "customers", "customer_id")
    subject_rows: dict[str, dict] = {}
    for h in hyps:
        sid, label, kind = subjects[h.hypothesis_id]
        row = subject_rows.setdefault(sid, {"node_id": sid, "kind": "subject", "subject_kind": kind, "label": label,
                                            "subject_id": sid, "in_registry": sid in suppliers or sid in customers
                                            or sid.removeprefix("person:") in staff,
                                            "risk_points": 0, "state": "UNFLAGGED", "_states": []})
        row["risk_points"] = max(row["risk_points"], hyp_index[h.hypothesis_id]["evidence_points"])
        row["_states"].append(hyp_index[h.hypothesis_id]["state"])
    for row in subject_rows.values():
        states = row.pop("_states")
        row["state"] = "CLEARED_FOR_HYPOTHESIS" if states and all(s == "CLEARED_FOR_HYPOTHESIS" for s in states) \
            else _max_state(s for s in states if s != "CLEARED_FOR_HYPOTHESIS")

    edges: dict[str, dict] = {}
    for h in hyps:
        sid = subjects[h.hypothesis_id][0]
        entries = [e for e in h.entry_ids if e in known_entries]
        for c in cases_by_h.get(h.hypothesis_id, []):
            edge = edges.setdefault(f"{c.person_id}|{sid}", {"person_id": c.person_id, "subject_id": sid, "cases": [],
                                                              "entries": set(), "benefit": set(), "links": []})
            edge["cases"].append(c)
            edge["entries"] |= {e for e in entries if c.person_id in (ledger[e]["preparer_id"], ledger[e]["approver_id"])}
            if "beneficiary" in c.contract_roles():
                edge["benefit"] |= {e for e in c.scheme_entry_ids if e in known_entries}
            edge["links"] += hidden_links.get((c.person_id, h.hypothesis_id), [])
        for e in entries:
            for key in ("preparer_id", "approver_id"):
                pid = ledger[e][key]
                if pid in person_ids:
                    edge = edges.setdefault(f"{pid}|{sid}", {"person_id": pid, "subject_id": sid, "cases": [],
                                                              "entries": set(), "benefit": set(), "links": []})
                    edge["entries"].add(e)
    edge_rows = []
    for eid in sorted(edges):
        edge = edges[eid]
        pid = edge["person_id"]
        entries = edge["entries"] | edge["benefit"]
        links = list({link["evidence_id"]: link for link in edge["links"]}.values())
        state = _person_state(edge["cases"], {}, pid)
        if finding_state.get(pid) and any(c.status == "ready" or (c.hypothesis_id, c.person_id) in promoted_keys
                                          for c in edge["cases"]):
            state = finding_state[pid]
        edge_rows.append({
            "edge_id": eid, "person_id": pid, "subject_id": edge["subject_id"],
            "roles": {"preparer": sum(1 for e in edge["entries"] if ledger[e]["preparer_id"] == pid),
                      "approver": sum(1 for e in edge["entries"] if ledger[e]["approver_id"] == pid),
                      "beneficiary": len(edge["benefit"]),
                      "interested_party": "interested_party" in _contract_roles(edge["cases"])},
            "entry_count": len(entries), "total_amount": round(sum(ledger[e]["amount"] for e in entries), 2),
            "state": state, "hidden_links": links})

    # budget
    from auditclue.pbc import _server_total

    pbc = _jsonl(state_dir / "pbc.jsonl")
    local = sum(int(r.get("units") or 0) for r in pbc)
    server = max([_server_total(r.get("server_usage")) or 0 for r in pbc] or [0])
    spent = max(local, server)
    caps = [int(r["unit_cap"]) for r in _jsonl(state_dir / "steps.jsonl") if isinstance(r.get("unit_cap"), int)]
    cap = getattr(getattr(inv, "gateway", None), "unit_cap", 0) or (caps[-1] if caps else 0)
    culprits = max([int((r.get("response") or {}).get("culprits") or 0) for r in standing] or [0])
    floor = max(culprits, len(findings), people_to_find(dataset, state_dir.parent) or 0)
    budget = {"unit": "entries", "cap": max(cap, spent), "spent": spent, "control_spent": 0}
    if floor > 0:
        budget["floor"] = floor
    metered = [_server_total(r.get("server_usage")) for r in pbc]
    metered = [m for m in metered if isinstance(m, int)]
    if metered:
        budget["metered_units"] = max(metered)
    stage0 = _stage0(inv)
    company = ""
    staff_path = records.path_for("company/staff-directory.csv")
    if staff_path:
        company = records.preamble(staff_path).get("Source", "")

    for row in accusation_rows:
        row.pop("_record", None)
    hyps_by_entry = _hyps_by_entry(hyps)  # task 45: for _request_hyps below
    snapshot = {
        "contract_version": CONTRACT_VERSION, "run_id": run_id, "generated_at": None,
        "profile": "final" if dataset == "final" else "practice", "dataset": dataset,
        "step": max([r.step for r in requests] or [0]),
        "labels": {"company": company, "person_label": "Employee", "subject_label": "Counterparty",
                   "currency": _currency(records), "person_level": True},
        "budget": budget,
        "stage0": stage0, "policies": _policies(records),
        "nodes": person_rows + [subject_rows[k] for k in sorted(subject_rows)],
        "edges": edge_rows, "entries": entry_rows, "hypotheses": hyp_rows,
        "documents": sorted(docs.values(), key=lambda d: d["document_id"]) + unavailable,
        "findings": findings,
        "requests": [{"request_id": r.request_id, "api_request_id": r.api_request_id, "step": r.step,
                      "entry_ids": r.entry_ids,
                      "hypothesis_ids": _request_hyps(r, hyp_index, hyps, hyps_by_entry),
                      "selection_reason": r.choice_reason, "units": r.units, "charged": r.units > 0,
                      "cache_hit": False, "is_control": False}
                     for r in requests],
        "accusations": accusation_rows,
        "candidates": candidates,
    }
    if ctx.dropped_refs:
        notes.append("evidence left out because its ref does not resolve: " +
                     ", ".join(f"{k} ({v})" for k, v in sorted(ctx.dropped_refs.items())))
    log_ctx = {"requests": requests, "docs": docs, "doc_files": doc_files, "hyps": hyps, "hyp_index": hyp_index,
               "findings": findings, "finding_cases": finding_cases, "standing": standing, "withdrawn": withdrawn,
               "stage0": stage0,
               "cap": max(cap, spent), "spent": spent}
    return snapshot, log_ctx


def _request_hyps(req: _Request, hyp_index: dict, hyps: list,
                  by_entry: dict[str, list[int]] | None = None) -> list[str]:
    """`by_entry`: `_hyps_by_entry(hyps)` of this same list, when the caller asks for many requests (task 45: every
    hypothesis was tested against every request); the same hypotheses in the same order."""
    out = [h for h in req.choice_hyps if h in hyp_index]
    if by_entry is None:
        out += [h.hypothesis_id for h in hyps if set(req.entry_ids) & set(h.entry_ids)]
    else:
        out += [hyps[i].hypothesis_id for i in sorted({i for e in req.entry_ids for i in by_entry.get(e, ())})]
    return list(dict.fromkeys(out))


def _hyps_by_entry(hyps: list) -> dict[str, list[int]]:
    """Entry id -> positions of the hypotheses naming it. Built per call site, never kept (no invalidation needed)."""
    out: dict[str, list[int]] = {}
    for i, h in enumerate(hyps):
        for e in dict.fromkeys(h.entry_ids):
            out.setdefault(e, []).append(i)
    return out


# ---------------------------------------------------------------- run log


def _event_keys(lines: list[dict]) -> dict[str, Any]:
    """What the existing run log already holds."""
    keys = {"requests": set(), "verified": set(), "accused": set(), "withdrawn": set(), "reviews": Counter(),
            "state": {}, "points": {},
            "has_start": False, "ranking_steps": set(), "last_type": None}
    for e in lines:
        t = e.get("type")
        keys["last_type"] = t
        if t == "run_start":
            keys["has_start"] = True
        elif t == "request":
            keys["requests"].add(e.get("request_id"))
        elif t == "verify":
            for f in e.get("finding_ids") or []:
                keys["verified"].add((e.get("hypothesis_id"), f))
        elif t == "accusation":
            keys["accused"].add((e.get("finding_id"), e.get("accusation_id")))
        elif t == "withdrawal":
            keys["withdrawn"].add((e.get("finding_id"), e.get("accusation_id")))
        elif t == "review_decision":
            keys["reviews"][(e.get("finding_id"), e.get("decision"), e.get("reason"))] += 1
        elif t == "state_change":
            keys["state"][e.get("hypothesis_id")] = e.get("to")
            if isinstance(e.get("evidence_points_after"), int):
                keys["points"][e.get("hypothesis_id")] = e["evidence_points_after"]
        elif t == "ranking":
            keys["ranking_steps"].add(e.get("step"))
    return keys


def _ranking_items(rows: Any, hyp_index: dict) -> list[dict]:
    items = []
    for i, r in enumerate(rows or [], start=1):
        if isinstance(r, dict) and r.get("hypothesis_id") in hyp_index and isinstance(r.get("score"), (int, float)):
            items.append({"hypothesis_id": r["hypothesis_id"], "topsis_score": float(r["score"]), "rank": i})
    return items


def _events(inv, snapshot: dict, log_ctx: dict, existing: list[dict], approvals_path: Path) -> list[tuple[dict, str]]:
    """The events to append (event dict, ts), derived from the inputs and what the log already holds."""
    keys = _event_keys(existing)
    hyp_index = log_ctx["hyp_index"]
    hyps_by_entry = _hyps_by_entry(log_ctx["hyps"])  # task 45: for _request_hyps below
    requests: list[_Request] = log_ctx["requests"]
    now = _now()
    out: list[tuple[dict, str]] = []
    first_ts = min([_ts(r.record.get("at")) for r in requests if _ts(r.record.get("at"))] or [now])
    if not keys["has_start"]:
        out.append(({"type": "run_start", "profile": snapshot["profile"], "dataset": snapshot["dataset"],
                     "config_hash": _digest(snapshot["dataset"], getattr(inv, "strategy", ""), getattr(inv, "seed", 0),
                                            getattr(inv, "batch", 1), n=16),
                     "unit_cap": log_ctx["cap"],
                     "dry_run": bool(getattr(inv, "dry_run", False)) and not requests}, first_ts))
        stage0 = log_ctx["stage0"]
        out.append(({"type": "stage0", "entries": stage0["entries"], "parse_rate_by_source": stage0["parse_rate_by_source"],
                     "active_rules": stage0["active_rules"], "disabled_rules": stage0["disabled_rules"],
                     "person_level": True, "ledger_lines": stage0["ledger_lines"], "engine": ENGINE}, first_ts))
        per_rule: dict[str, set[str]] = {}
        for lead in inv.leads:
            per_rule.setdefault(lead.pattern, set()).update(lead.entry_ids)
        hyps_per_rule = Counter()
        for h in log_ctx["hyps"]:
            for pattern in {lr.pattern for lr in h.leads}:
                hyps_per_rule[pattern] += 1
        for rule in sorted(per_rule):
            out.append(({"type": "rule_result", "rule_id": rule, "flags": len(per_rule[rule]),
                         "hypotheses": hyps_per_rule.get(rule, 0)}, first_ts))
    state = dict(keys["state"])
    points = dict(keys["points"])
    ranked = set(keys["ranking_steps"])
    last_was_ranking = keys["last_type"] == "ranking"
    groups: list[list[_Request]] = []
    for req in requests:
        if req.request_id in keys["requests"]:
            continue
        if groups and groups[-1][0].step == req.step:
            groups[-1].append(req)
        else:
            groups.append([req])
    for group in groups:
        loop = group[0].loop_step
        step = group[0].step
        ts = _ts(group[0].record.get("at")) or now
        if loop is not None and step not in ranked and not last_was_ranking:
            top = _ranking_items(loop.get("ranking_before"), hyp_index)
            if top:
                out.append(({"type": "ranking", "step": step, "top": top, "dropped_criteria": []}, ts))
                ranked.add(step)
        for req in group:
            rts = _ts(req.record.get("at")) or now
            units = req.units
            out.append(({"type": "request", "step": step, "request_id": req.request_id, "entry_ids": req.entry_ids,
                         "hypothesis_ids": _request_hyps(req, hyp_index, log_ctx["hyps"], hyps_by_entry),
                         "selection_reason": req.choice_reason, "units": units, "charged": units > 0,
                         "cache_hit": False, "is_control": False, "budget_spent": req.budget_spent}, rts))
            served = []
            for raw in req.record.get("documents") or []:
                doc = log_ctx["docs"].get(raw.get("document_id"))
                if doc is not None:
                    served.append({"document_id": doc["document_id"], "entry_id": req.entry_ids[0],
                                   "content_type": doc["content_type"], "parsed_by": doc["parsed_by"]})
            missing = []
            for item in req.record.get("unavailable") or []:
                entry = (item.get("entry_id") or item.get("transaction_id")) if isinstance(item, dict) else str(item)
                entry = entry or req.entry_ids[0]
                if entry in req.entry_ids:
                    reason = item.get("reason") if isinstance(item, dict) else None
                    missing.append({"entry_id": entry, "status": "unavailable", "reason": reason})
            out.append(({"type": "documents", "step": step, "request_id": req.request_id, "served": served,
                         "unavailable": missing}, rts))
        if loop is not None:
            for change in loop.get("status_changes") or []:
                hid = change.get("hypothesis_id")
                if change.get("to") == "ready" and hid in hyp_index and state.get(hid, "SUSPICION") != "READY_FOR_REVIEW":
                    out.append(({"type": "state_change", "step": step, "hypothesis_id": hid,
                                 "from": state.get(hid, "SUSPICION"), "to": "READY_FOR_REVIEW"}, ts))
                    state[hid] = "READY_FOR_REVIEW"
            top = _ranking_items(loop.get("ranking_after"), hyp_index)
            if top:
                out.append(({"type": "ranking", "step": step + 1, "top": top, "dropped_criteria": []},
                            _ts(loop.get("at")) or ts))
                ranked.add(step + 1)
                last_was_ranking = True
                continue
        last_was_ranking = False
    step_now = snapshot["step"]
    for f in snapshot["findings"]:
        for c in log_ctx["finding_cases"][f["finding_id"]]:
            if (c.hypothesis_id, f["finding_id"]) not in keys["verified"] and c.hypothesis_id in hyp_index:
                out.append(({"type": "verify", "hypothesis_id": c.hypothesis_id, "finding_ids": [f["finding_id"]],
                             "verification_status": "passed", "failed_checks": []}, now))
                keys["verified"].add((c.hypothesis_id, f["finding_id"]))
    for h in snapshot["hypotheses"]:
        hid, current = h["hypothesis_id"], h["state"]
        before = state.get(hid, "SUSPICION")
        if before != current:
            event = {"type": "state_change", "step": step_now, "hypothesis_id": hid, "from": before, "to": current,
                     "evidence_points_after": h["evidence_points"]}
            if hid in points:
                event["evidence_points_before"] = points[hid]
            out.append((event, now))
            state[hid] = current
    by_id = {f["finding_id"]: f for f in snapshot["findings"]}
    for a in snapshot["accusations"]:
        if a["status"] not in ("sent", "withdrawn"):
            continue
        key = (a["finding_id"], a["accusation_id"])
        records = log_ctx["standing"] if a["status"] == "sent" else log_ctx.get("withdrawn", [])
        record = _accusation_of(records, by_id[a["finding_id"]]["person_id"],
                                "", by_id[a["finding_id"]]["accusation"]["name"]) or {}
        if key not in keys["accused"]:
            approval = record.get("approval") or {}
            out.append(({"type": "accusation", "finding_id": a["finding_id"], "accusation_id": a["accusation_id"],
                         "twofa_mode": a["twofa_mode"],
                         "twofa_verified": approval.get("source") == "server" and approval.get("offline") is False,
                         "http_status": int(record.get("http") or 200), "practice_result": a["practice_result"]},
                        a["sent_at"] or now))
        if a["status"] == "withdrawn" and key not in keys["withdrawn"]:  # task 34
            row = record.get("withdrawal") or {}
            out.append(({"type": "withdrawal", "finding_id": a["finding_id"], "accusation_id": a["accusation_id"],
                         "http_status": int(row.get("http") or 200), "reason": row.get("settled_by")},
                        _ts(row.get("withdrawn_at")) or now))
    out += _review_events(approvals_path, snapshot, keys["reviews"])
    return out


def _review_events(path: Path, snapshot: dict, logged: Counter) -> list[tuple[dict, str]]:
    from auditclue import accuse

    if not path.exists():
        return []
    try:
        rows = accuse.read_server_approvals(path)
    except Exception:  # noqa: BLE001 - a damaged approvals file adds nothing
        return []
    findings = {f["finding_id"] for f in snapshot["findings"]}
    seen: Counter = Counter()
    out = []
    for row in rows:
        if row["type"] != "review" or row["run_id"] != snapshot["run_id"] or row["finding_id"] not in findings:
            continue
        key = (row["finding_id"], row["decision"], row["reason"])
        seen[key] += 1
        if seen[key] > logged.get(key, 0):
            out.append(({"type": "review_decision", "finding_id": row["finding_id"], "decision": row["decision"],
                         "reason": row["reason"]}, _ts(row.get("at")) or _now()))
    return out


# ---------------------------------------------------------------- validation and export


def problems(snapshot: Snapshot, records_root: Path | None) -> list[str]:
    """`check_references`, less one rule the real API contradicts: `accusation.employee_id` is the employee
    number the accuse endpoint wants (what `build_payload` sends and the approval hash covers), not the person
    id the golden mocks used. That problem is dropped only when the value is exactly the person's employee no."""
    numbers = {n.person_id: n.employee_no for n in snapshot.nodes if n.kind == "person"}
    by_id = {f.finding_id: f for f in snapshot.findings}
    out = []
    for p in check_references(snapshot, records_root=records_root):
        m = EMPLOYEE_ID_PROBLEM.match(p)
        f = by_id.get(m.group("fid")) if m else None
        if f is not None and f.accusation.employee_id in (numbers.get(f.person_id), "") and \
                (f.accusation.employee_id or not numbers.get(f.person_id)):
            continue
        out.append(p)
    return out


def _run_id(out_dir: Path, dataset: str) -> str:
    for source in (out_dir / "snapshot.json",):
        try:
            value = json.loads(source.read_text(encoding="utf-8")).get("run_id")
            if isinstance(value, str) and value:
                return value
        except (OSError, ValueError):
            pass
    for line in RunLog(out_dir).read():
        if isinstance(line.get("run_id"), str) and line["run_id"]:
            return line["run_id"]
    return f"{dataset}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def _secrets(settings) -> list[str]:
    if settings is None:
        return []
    values = [getattr(settings, k, "") for k in ("token", "tavily_key", "vonage_api_key", "vonage_api_secret",
                                                  "vonage_verify_to")]
    values += list(getattr(settings, "gemini_keys", []) or [])
    phone = re.sub(r"\D", "", getattr(settings, "vonage_verify_to", "") or "")
    return [v for v in [*values, phone] if v and len(v) >= 6]


def _scan(text: str, secrets: list[str], where: str) -> None:
    for s in secrets:
        if s in text:
            raise ExportError(f"{where} would carry a secret or the 2FA phone number; nothing written")
    if ABSOLUTE_PATH.search(text):
        raise ExportError(f"{where} would carry an absolute path ({ABSOLUTE_PATH.search(text).group(0)!r})")


def export(inv, out_dir: Path, *, force: bool = False, secrets_from=None) -> ExportResult:
    """Write the run directory for a prepared investigation. Idempotent: an unchanged state rewrites nothing
    and appends no event. Raises ExportError (writing nothing) when the snapshot would not validate."""
    start = time.perf_counter()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    state_dir = Path(inv.state_dir)
    records = Records(state_dir.parent / "records")
    run_id = _run_id(out_dir, inv.dataset)
    data, log_ctx = build(inv, out_dir, run_id=run_id, records=records, notes=notes)
    from auditclue import board  # task 64: open alerts, operator notes, next batch, opening verdict (optional)

    data.update(board.snapshot_fields(inv.dataset, out_dir))

    # validate before anything is written
    data["generated_at"] = _now()
    snapshot = Snapshot.model_validate(data)
    root = records.root if (records.root / "index.csv").is_file() else None
    if root is None:
        notes.append("no records index.csv: record files are not checked or copied")
    found = problems(snapshot, root)
    if found:
        raise ExportError(f"the snapshot does not resolve ({len(found)} problems), e.g. {found[:3]}")
    fresh = dump_snapshot(snapshot)  # task 45: dumped once (was three times); json.dumps and the writer only read it
    text = json.dumps(fresh, ensure_ascii=False)
    secrets = _secrets(getattr(inv, "settings", None)) + _secrets(secrets_from)
    _scan(text, secrets, "snapshot.json")

    # documents and records first, so the server never lists a file it cannot serve
    for did, path in log_ctx["doc_files"].items():
        _copy_into(path, out_dir / "documents" / log_ctx["docs"][did]["filename"])
    for rel in ["index.csv", *records.paths]:
        source = records.root / rel
        if source.is_file() and not source.is_symlink():
            _copy_into(source, out_dir / "records" / rel)

    target = out_dir / "snapshot.json"
    written = False
    try:
        old = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if force or old is None or {k: v for k, v in old.items() if k != "generated_at"} != \
            {k: v for k, v in fresh.items() if k != "generated_at"}:
        write_snapshot(snapshot, out_dir, dumped=fresh)
        written = True

    log = RunLog(out_dir, run_id=run_id)
    existing = log.read()
    events = _events(inv, fresh, log_ctx, existing, approvals_file(inv, out_dir))
    events += board.run_log_events(inv.dataset, existing)  # task 64: operator notes and alerts
    for event, ts in events:
        event = {**event, "run_id": run_id, "seq": 0, "ts": ts}
        EVENT_ADAPTER.validate_python(event)
        _scan(json.dumps(event, ensure_ascii=False), secrets, "run.jsonl")
    for event, ts in events:
        log.append({**event, "run_id": run_id}, ts=ts)

    states = Counter(h.state for h in snapshot.hypotheses)
    counts = {"persons": sum(1 for n in snapshot.nodes if n.kind == "person"),
              "subjects": sum(1 for n in snapshot.nodes if n.kind == "subject"), "edges": len(snapshot.edges),
              "entries": len(snapshot.entries), "documents": len(snapshot.documents),
              "hypotheses": len(snapshot.hypotheses), "hypotheses_by_state": dict(states),
              "findings": len(snapshot.findings), "requests": len(snapshot.requests),
              "accusations_sent": sum(1 for a in snapshot.accusations if a.status == "sent"),
              "snapshot_bytes": target.stat().st_size if target.exists() else 0,
              "run_log_events": len(existing) + len(events)}
    return ExportResult(out_dir=out_dir, snapshot_written=written, events_appended=len(events),
                        seconds=round(time.perf_counter() - start, 3), counts=counts, notes=notes)


def export_dataset(dataset: str, out_dir: Path, *, settings=None, db=None, secrets_from=None,
                   approvals_path: Path | None = None) -> ExportResult:
    """Prepare `dataset` offline (no request, no download, no LLM) and export it. `secrets_from`: settings whose
    secrets must never appear in the exported files (only used to scan them)."""
    from auditclue.config import Settings
    from auditclue.loop import Investigation

    settings = settings or Settings(token="", gemini_keys=[], base_url="https://offline.invalid")
    inv = Investigation(dataset, settings, unit_cap=0, dry_run=True, db=db)
    inv.approvals_path = approvals_path
    try:
        inv.prepare()
        return export(inv, out_dir, secrets_from=secrets_from)
    finally:
        inv.close()
