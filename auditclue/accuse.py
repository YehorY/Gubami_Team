"""Accusations: the payload, its reasoning, guarded sending, withdrawal and the practice score.

Only a `ready` case file (see `auditclue.gate`) is ever accused. The payload cites:

- entries the case's established component facts tie to the scheme, then the hypothesis' own ledger
  pattern, then the ledger repetition of a staff record the person arranged (later entries of the same
  kind naming that record); never an entry where the person is the rightful payee (their own pay or
  claim, merely paid into an account that also matters) unless their own claim on it is contradicted;
- the documents holding the component facts, most decisive first, all received from the PBC gateway.

The reasoning is a deterministic template built only from the case's established facts. An LLM may
reword it for readability, and the rewording is used only if it keeps exactly the same IDs and names and
stays in range. Sending refuses anything but a ready case, refuses `final` without both `allow_final`
and `confirm`, never repeats a (person, hypothesis), and treats a person already accused (in our log or
in the hand-kept `accusations_manual.jsonl`) as a new claim only when the entries differ, with `confirm`.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Protocol

import httpx
from pydantic import BaseModel, Field

from auditclue.cases import CaseFile
from auditclue.config import Settings, case_dir
from auditclue.facts import Fact
from auditclue.people import PeopleGraph
from auditclue.roles import established

MAX_ENTRIES = 100
MAX_DOCUMENTS = 20
MIN_REASONING, MAX_REASONING = 50, 4000
LOG_NAME = "accusations.jsonl"
MANUAL_LOG_NAME = "accusations_manual.jsonl"
COMPONENT_WEIGHT = {"contradiction": 4.0, "own_benefit": 3.0, "knowledge": 2.0, "decision": 2.0, "motive": 1.0}
COMPONENT_ORDER = ("contradiction", "own_benefit", "knowledge", "decision", "motive")
LEAD_WEIGHT = 1.0
REPEAT_WEIGHT = 0.5
ACT_KINDS = {"changed_by", "entered_by", "onboarded_by", "claimed_by", "requested_by", "received_by", "sent_message",
             "statement", "overridden_by", "approved_by", "released_by"}
RECORD_ACTS = {"changed_by", "entered_by", "onboarded_by"}
OWN_PAY_KINDS = {"payee_account"}
DUPLICATE = re.compile(r"duplicate", re.IGNORECASE)
OWN_CLAIM_ROLES = {"claimed_by", "payee"}
FORBIDDEN = re.compile(r"confiden|probe|calibrat|\btool\b|score|strength|cross-?check|hypothes|\bgate\b|\bLLM\b|"
                       r"\bmodel\b|probabil|likel(y|ihood)", re.IGNORECASE)
ID_TOKEN = re.compile(r"\b(?:doc-[A-Za-z0-9]+|[A-Za-z]{1,6}-[A-Za-z0-9-]*[0-9][A-Za-z0-9]*)\b")
NAME_TOKEN = re.compile(r"\b[A-Z][a-z]+(?: [A-Z]\.)? [A-Z][a-z]+(?:-[A-Z][a-z]+)?\b")
SNAKE = re.compile(r"\(\s*[a-z]+(?:_[a-z]+)+\s*\)|\b[a-z]+(?:_[a-z]+)+\b")
SCHEME_TEXT = {
    "duplicate_payments": "had the same invoices paid twice",
    "expense_claims": "claimed more than the receipts show",
    "payee_account_held_by_other": "had payments sent to an account held by someone other than the payee",
    "payee_account_vs_master": "had payments sent to an account other than the one on the master record",
    "ghost_payroll": "had pay sent for an employee who should not have been paid",
    "leaver_paid_or_reactivated": "had pay sent for a leaver",
    "fast_payment": "had invoices paid unusually fast",
    "split_purchases": "had purchases split under an approval limit",
    "phantom_supplier": "had goods accepted that stores never logged",
    "payroll_outliers": "had unusual payroll payments made",
}


class AccuseRefused(RuntimeError):
    """The accusation is not sent: the rules forbid it (nothing reached the API)."""


class AccuseError(RuntimeError):
    """The API refused or failed the call (logged)."""


# ---------------------------------------------------------------- the ledger (free)


class LedgerLike(Protocol):
    def rows(self, entry_ids: Iterable[str]) -> dict[str, dict]: ...

    def naming(self, token: str) -> list[dict]: ...


class ListLedger:
    """Ledger entries from a list of rows (entry_number, posting_date, source, document_number, memo, ...)."""

    def __init__(self, rows: list[dict]):
        self._rows = {r["entry_number"]: {k: str(v) for k, v in r.items()} for r in rows}

    def rows(self, entry_ids: Iterable[str]) -> dict[str, dict]:
        return {e: self._rows[e] for e in entry_ids if e in self._rows}

    def naming(self, token: str) -> list[dict]:
        pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(token)}(?![0-9A-Za-z])")
        return [r for r in self._rows.values()
                if pattern.search(r.get("memo", "")) or pattern.search(r.get("document_number", ""))]


class DbLedger:
    """The same queries on the case's chDB `entries` table."""

    COLUMNS = "entry_number, toString(posting_date) AS posting_date, source, document_number, memo, " \
              "toString(amount) AS amount, toString(preparer_id) AS preparer_id, toString(approver_id) AS approver_id"

    def __init__(self, db):
        self.db = db

    def rows(self, entry_ids: Iterable[str]) -> dict[str, dict]:
        from auditclue.leads import query_rows, sql_list

        ids = sorted(set(entry_ids))
        if not ids:
            return {}
        found = query_rows(self.db, f"SELECT {self.COLUMNS} FROM entries WHERE entry_number IN {sql_list(ids)}")
        return {r["entry_number"]: r for r in found}

    def naming(self, token: str) -> list[dict]:
        from auditclue.leads import query_rows, sql_str

        if not re.fullmatch(r"[A-Za-z0-9-]{3,}", token or ""):
            return []
        regex = sql_str(rf"(^|[^0-9A-Za-z]){token}([^0-9A-Za-z]|$)")
        return query_rows(self.db, f"SELECT {self.COLUMNS} FROM entries WHERE match(memo, {regex}) "
                                   f"OR match(document_number, {regex})")


# ---------------------------------------------------------------- entries


@dataclass
class CitedEntry:
    entry_id: str
    weight: float
    why: str


def _facts_by_id(facts: Iterable[Fact] | dict[str, Fact]) -> dict[str, Fact]:
    return dict(facts) if isinstance(facts, dict) else {f.fact_id: f for f in facts}


def component_entries(comp) -> list[str]:
    """The entries a component ties to the scheme (`scheme_entry_ids` in newer gates, `entry_ids` before)."""
    return list(getattr(comp, "scheme_entry_ids", None) or getattr(comp, "entry_ids", None) or [])


CONTRADICTION_CHECKS = {"claim_above_receipt", "amount_vs_bank_or_ledger", "payment_account_vs_bank",
                        "payee_account_vs_master", "payee_account_held_by_other", "leaver_paid_or_reactivated",
                        "duplicate_payment", "same_invoice_paid_twice"}


def _is_contradiction(m, pid: str) -> bool:
    """Whether a mismatch contradicts the booking for this person, read defensively across gate versions."""
    flag = getattr(m, "is_contradiction", None)
    if isinstance(flag, bool):
        return flag
    per_person = m.components_for(pid) if hasattr(m, "components_for") else None
    for components in (per_person, getattr(m, "severity_components", None)):
        if isinstance(components, dict) and components.get("contradiction") is not None:
            try:
                return float(components["contradiction"]) >= 0.5
            except (TypeError, ValueError):
                pass
    return m.check in CONTRADICTION_CHECKS


def _with_case_facts(by_id: dict[str, Fact], cases: Iterable[CaseFile]) -> dict[str, Fact]:
    """Add the facts newer case files carry for their components (`component_facts`)."""
    out = dict(by_id)
    for c in cases:
        for f in getattr(c, "component_facts", None) or []:
            out.setdefault(f.fact_id, f)
    return out


def _component_facts(case: CaseFile, by_id: dict[str, Fact]) -> list[tuple[str, Fact]]:
    return [(c.name, by_id[i]) for c in case.components for i in c.fact_ids if i in by_id and established(by_id[i])]


def _docs_about(pid: str, facts: Iterable[Fact]) -> set[str]:
    """Documents about this person: they carry the person's own `Person ID` row."""
    return {f.document_id for f in facts
            if f.kind == "field" and (f.label or "").strip().lower() == "person id" and (f.value or "").strip() == pid}


def rightful_entries(case: CaseFile, facts: Iterable[Fact]) -> set[str]:
    """Entries that pay the person their own due (own payslip or claim) and where no contradiction
    names them as claimant or payee of that very entry."""
    facts = list(facts)
    pid = case.person_id
    about = _docs_about(pid, facts)
    own = {e for f in facts if f.document_id in about and f.kind in OWN_PAY_KINDS and f.person_id == pid
           and established(f) for e in f.entry_ids}
    by_id = _facts_by_id(facts)
    contradicted_own = {e for c in case.components if c.name == "own_benefit" for i in c.fact_ids if i in by_id
                        and by_id[i].kind == "claimed_by" and by_id[i].person_id == pid for e in by_id[i].entry_ids}
    for m in case.hypothesis.mismatches:
        if _is_contradiction(m, pid) and set(m.person_roles.get(pid, [])) & OWN_CLAIM_ROLES:
            contradicted_own |= set(m.entry_ids)
    return own - contradicted_own


def _arranged_records(case: CaseFile, comp_facts: list[tuple[str, Fact]], people: PeopleGraph) -> list[tuple[Fact, str]]:
    """Staff records (other than the person) whose data this person created or changed, per component facts."""
    out = []
    for name, f in comp_facts:
        if name not in ("contradiction", "own_benefit") or f.kind not in RECORD_ACTS or f.person_id != case.person_id:
            continue
        record = (f.counterparty or "").strip()
        person = people.by_id(record)
        if person is not None and record != case.person_id and person.employee_no:
            out.append((f, record))
    return out


def select_entries(case: CaseFile, facts: Iterable[Fact] | dict[str, Fact], people: PeopleGraph, *,
                   also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> list[CitedEntry]:
    """Entries to cite, most strongly tied first, each with why; at most MAX_ENTRIES."""
    cases = [case, *also]
    by_id = _with_case_facts(_facts_by_id(facts), cases)
    all_facts = list(by_id.values())
    scored: dict[str, CitedEntry] = {}

    def add(entry: str, weight: float, why: str) -> None:
        if not entry:
            return
        found = scored.get(entry)
        if found is None:
            scored[entry] = CitedEntry(entry, weight, why)
        elif weight > found.weight:
            found.weight, found.why = weight + found.weight / 10, why
        else:
            found.weight += weight / 10

    excluded: set[str] = set()
    for c in cases:
        excluded |= rightful_entries(c, all_facts)
        comp_facts = _component_facts(c, by_id)
        for name, f in comp_facts:  # an entry the component's own facts name
            for e in f.entry_ids:
                if e in c.hypothesis.entry_ids or e in {x for comp in c.components for x in component_entries(comp)}:
                    add(e, COMPONENT_WEIGHT.get(name, 1.0), f"{name.replace('_', ' ')}: {f.doc_kind} {f.document_id}")
        for comp in c.components:
            for e in component_entries(comp):
                add(e, COMPONENT_WEIGHT.get(comp.name, 1.0) / 2, f"{comp.name.replace('_', ' ')}: {_clean(comp.summary)}")
        reasons = getattr(c, "scheme_entry_reasons", None) or {}
        for e in getattr(c, "scheme_entry_ids", None) or []:
            add(e, COMPONENT_WEIGHT["contradiction"], f"tied by the documents: {_clean(reasons.get(e, 'a payment fact'))}")
        direct = {e for _, f in comp_facts for e in f.entry_ids}
        for ref in sorted(c.hypothesis.leads, key=lambda r: -r.strength):
            if ledger is not None and DUPLICATE.search(ref.pattern):
                excluded |= _originals(ref.entry_ids, ledger) - direct
            for e in ref.entry_ids:
                add(e, LEAD_WEIGHT, f"the ledger pattern ({_words(ref.pattern)}) on "
                                    f"{c.hypothesis.subject_name or c.hypothesis.subject_id or 'these entries'}")
        if ledger is not None:
            for act, record in _arranged_records(c, comp_facts, people):
                person = people.by_id(record)
                tied = [e for e in scored if e not in excluded]
                sources = {r.get("source") for r in ledger.rows(
                    [e for e in tied if any(e in f.entry_ids for _, f in comp_facts if f.counterparty == record
                                            or f.person_id == record)] or tied).values()}
                since = (act.date or "")[:10]
                for row in ledger.naming(person.employee_no):
                    if row.get("source") in sources and (not since or str(row.get("posting_date", ""))[:10] >= since):
                        add(row["entry_number"], REPEAT_WEIGHT,
                            f"repetition: {row.get('source')} entry for {person.name} (employee {person.employee_no}), "
                            f"whose record {case.person_name or case.person_id} changed on {since or 'record'}")
    rows = [r for r in scored.values() if r.entry_id not in excluded]
    if ledger is not None:
        known = ledger.rows([r.entry_id for r in rows])
        if known:  # only entries the ledger has (the API rejects others)
            rows = [r for r in rows if r.entry_id in known]
    rows.sort(key=lambda r: (-r.weight, r.entry_id))
    return rows[:MAX_ENTRIES]


def _originals(entry_ids: list[str], ledger: LedgerLike) -> set[str]:
    """In a duplicate-payment pattern, the first booking of each (source, amount) group is the original
    and legitimate one; the later copies are what the scheme added."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in ledger.rows(entry_ids).values():
        groups.setdefault((row.get("source", ""), str(row.get("amount", ""))), []).append(row)
    out = set()
    for rows in groups.values():
        if len(rows) >= 2 and all(r.get("amount") not in (None, "") for r in rows):
            first = min(rows, key=lambda r: (str(r.get("posting_date", "")), r["entry_number"]))
            out.add(first["entry_number"])
    return out


# ---------------------------------------------------------------- documents


def select_documents(case: CaseFile, facts: Iterable[Fact] | dict[str, Fact], received: set[str], *,
                     also: Iterable[CaseFile] = ()) -> list[str]:
    """Documents holding the component facts, most decisive first (component weight x facts), received only."""
    by_id = _with_case_facts(_facts_by_id(facts), [case, *also])
    weight: dict[str, float] = {}
    for c in [case, *also]:
        for comp in c.components:
            w = COMPONENT_WEIGHT.get(comp.name, 1.0)
            docs = [by_id[i].document_id for i in comp.fact_ids if i in by_id and established(by_id[i])]
            for d in docs or comp.document_ids:
                weight[d] = weight.get(d, 0.0) + w
    ranked = sorted((d for d in weight if d in received), key=lambda d: (-weight[d], d))
    return ranked[:MAX_DOCUMENTS]


# ---------------------------------------------------------------- reasoning


def _words(pattern: str) -> str:
    return pattern.removeprefix("crosscheck:").replace("_", " ")


def _clean(text: str) -> str:
    """Component summaries in plain words: no internal check names."""
    text = re.sub(r"the cross-?check shows( knowledge:)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"cross-?checks?", "comparison", text, flags=re.IGNORECASE)
    text = SNAKE.sub(lambda m: "" if m.group(0).startswith("(") else m.group(0).replace("_", " "), text)
    text = re.sub(r"\s+", " ", text).replace(" ,", ",").replace("( ", "(").strip()
    return text


def _restore_ids(text: str, facts: Iterable[Fact]) -> str:
    """The gate lower-cases account numbers; write them as the documents do."""
    originals = {}
    for f in facts:
        for value in (f.value, f.counterparty):
            if value and ID_TOKEN.fullmatch(value.strip()):
                originals[value.strip().lower()] = value.strip()
    return ID_TOKEN.sub(lambda m: originals.get(m.group(0).lower(), m.group(0)), text)


def _docs_text(doc_ids: list[str], by_doc_kind: dict[str, str]) -> str:
    parts = [f"{by_doc_kind.get(d, 'document').replace('_', ' ')} {d}" for d in doc_ids]
    return ", ".join(parts)


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith(".") else text + "."


def _template(case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], entries: list[CitedEntry],
              docs: list[str], around: list[CaseFile], also: list[CaseFile], ledger: LedgerLike | None,
              compact: bool = False) -> str:
    cases = [case, *also]
    person = people.by_id(case.person_id)
    name = person.name if person else case.person_name or case.person_id
    title = (person.title if person else case.title) or ""
    doc_kind = {f.document_id: f.doc_kind for f in by_id.values()}
    facts = list(by_id.values())
    limit = 1 if compact else 3
    schemes = list(dict.fromkeys(SCHEME_TEXT.get(c.hypothesis.scheme, f"is responsible for the {_words(c.hypothesis.scheme)}")
                                 for c in cases))
    subjects = list(dict.fromkeys(c.hypothesis.subject_name or c.hypothesis.subject_id for c in cases
                                  if c.hypothesis.subject_name or c.hypothesis.subject_id))
    out = [f"{name} ({case.person_id}{', ' + title if title else ''}) {' and '.join(schemes)}"
           f"{' (' + ', '.join(subjects[:3]) + ')' if subjects else ''}."]
    ids = [e.entry_id for e in entries]
    shown = ids[:4 if compact else 8]
    booking = f"The ledger books {len(ids)} entr{'y' if len(ids) == 1 else 'ies'} for this: {', '.join(shown)}"
    if len(ids) > len(shown):
        booking += f" and {len(ids) - len(shown)} more"
    row = (ledger.rows(ids[:1]).get(ids[0]) if ledger is not None and ids else None) or {}
    if row:
        booking += (f"; {ids[0]} is booked as {row.get('source', '')} on {str(row.get('posting_date', ''))[:10]}, "
                    f"\"{row.get('memo', '')}\"")
        if row.get("amount"):
            booking += f", {row['amount']}"
    out.append(_sentence(booking))
    seen: set[str] = set()

    def components(name_: str) -> list:
        found = []
        for c in cases:
            for comp in c.components:
                key = _clean(comp.summary)
                if comp.name == name_ and key not in seen:
                    for earlier in sorted(seen, key=len, reverse=True):
                        if len(earlier) > 40 and earlier in key:
                            key = key.replace(earlier, "the discrepancy described above")
                    seen.add(_clean(comp.summary))
                    found.append(comp.model_copy(update={"summary": key}))
        return found[:limit]

    for comp in components("contradiction"):
        out.append(_sentence(f"The documents show otherwise: {_clean(comp.summary)} "
                             f"({_docs_text(comp.document_ids[:4], doc_kind)})"))
    acts = []
    for c in cases:
        for _, f in _component_facts(c, by_id):
            if f.person_id == case.person_id and f.kind in ACT_KINDS and \
                    (f.document_id, f.quote.strip()) not in {(a.document_id, a.quote.strip()) for a in acts}:
                acts.append(f)
    if acts:
        did = "; ".join(f"{f.doc_kind.replace('_', ' ')} {f.document_id} records \"{f.quote.strip()[:160]}\""
                        for f in acts[:limit])
        out.append(_sentence(f"What {name} did: {did}"))
    for comp in components("own_benefit"):
        out.append(_sentence(f"How {name} benefits: {_clean(comp.summary)} ({_docs_text(comp.document_ids[:4], doc_kind)})"))
    for comp in components("knowledge"):
        out.append(_sentence(f"How we know {name} knew: {_clean(comp.summary)} "
                             f"({_docs_text(comp.document_ids[:4], doc_kind)})"))
    for name_ in ("motive", "decision"):
        for comp in components(name_):
            out.append(_sentence(f"{name_.capitalize()}: {_clean(comp.summary)} ({_docs_text(comp.document_ids[:3], doc_kind)})"))
    blameless = _not_to_blame(case, around, people, set(ids))
    if blameless:
        out.append(blameless)
    text = " ".join(out)
    missing = [d for d in docs if d not in text]
    if missing:
        text += " " + _sentence(f"Further documents cited: {_docs_text(missing, doc_kind)}")
    return _restore_ids(text, facts)


def _not_to_blame(case: CaseFile, around: list[CaseFile], people: PeopleGraph, entries: set[str]) -> str:
    lines = []
    for other in around:
        if other.person_id == case.person_id or not other.not_to_blame or other.status not in ("open", "cleared"):
            continue
        roles = {r.role for r in other.roles}
        if not roles & {"preparer", "approver"}:
            continue
        person = people.by_id(other.person_id)
        who = person.name if person else other.person_name or other.person_id
        line = f"{who} {other.not_to_blame}"
        if line not in lines:
            lines.append(line)
    if not lines:
        return ""
    return _sentence("The people who keyed or approved these entries are not to blame on these documents: "
                     + "; ".join(lines[:3]))


class Reworded(BaseModel):
    text: str
    document_ids: list[str] = Field(default_factory=list)
    entry_ids: list[str] = Field(default_factory=list)


REWORD_PROMPT = """Reword the audit finding below so that a judge can read it easily. Keep every fact, every
document ID, every ledger entry ID, every account number and every person's name exactly as written; add no
new fact, ID or name, and do not comment on how sure anyone is. Plain text, at most 3500 characters. Return the
text and the lists of document IDs and entry IDs it mentions."""


def _tokens(text: str, people: PeopleGraph | None = None) -> tuple[set[str], set[str]]:
    ids = set(ID_TOKEN.findall(text))
    names = set(NAME_TOKEN.findall(text))
    if people is not None:
        names |= {p.name for p in people.persons() if p.name and p.name in text}
    return ids, names


def _acceptable(template: str, reworded: Reworded, people: PeopleGraph) -> bool:
    text = (reworded.text or "").strip()
    if not MIN_REASONING <= len(text) <= MAX_REASONING or FORBIDDEN.search(text):
        return False
    if _tokens(text, people) != _tokens(template, people):
        return False
    ids = set(ID_TOKEN.findall(text))
    declared = set(reworded.document_ids) | set(reworded.entry_ids)
    return declared <= ids and {i for i in ids if i.startswith("doc-")} <= set(reworded.document_ids) | declared


def write_reasoning(case: CaseFile, people: PeopleGraph, llm=None, *, facts: Iterable[Fact] | dict[str, Fact],
                    around: Iterable[CaseFile] = (), also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None,
                    received: set[str] | None = None) -> str:
    """The reasoning judges read: a deterministic template from the case's established facts, optionally
    reworded by `llm` (kept only if it carries exactly the same IDs and names and stays in range)."""
    also, around = list(also), list(around)
    by_id = _with_case_facts(_facts_by_id(facts), [case, *also])
    received = set(case.received) if received is None else set(received)
    for c in also:
        received |= set(c.received)
    entries = select_entries(case, by_id, people, also=also, ledger=ledger)
    docs = select_documents(case, by_id, received, also=also)
    text = _template(case, people, by_id, entries, docs, around, also, ledger)
    if len(text) > MAX_REASONING:
        text = _template(case, people, by_id, entries, docs, around, also, ledger, compact=True)
    if len(text) > MAX_REASONING:
        text = text[:MAX_REASONING - 1].rsplit(" ", 1)[0] + "."
    if FORBIDDEN.search(text):  # a document quote may carry such a word; drop that wording, keep the facts
        text = FORBIDDEN.sub("", text)
    if llm is not None:
        try:
            result = llm.extract([REWORD_PROMPT, text], Reworded)
        except Exception:  # noqa: BLE001 - the template stands on its own
            return text
        if isinstance(result, Reworded) or hasattr(result, "text"):
            reworded = Reworded(text=result.text, document_ids=list(getattr(result, "document_ids", []) or []),
                                entry_ids=list(getattr(result, "entry_ids", []) or []))
            if _acceptable(text, reworded, people):
                return reworded.text.strip()
    return text


# ---------------------------------------------------------------- payload


def build_payload(case: CaseFile, people: PeopleGraph, reasoning: str, *, facts: Iterable[Fact] | dict[str, Fact],
                  received: set[str], also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> dict:
    """The API body for one person (their ready case, plus `also`: their other ready cases)."""
    also = list(also)
    for c in [case, *also]:
        if c.status != "ready":
            raise ValueError(f"case {c.person_id}/{c.hypothesis_id} is {c.status}, not ready")
        if c.person_id != case.person_id:
            raise ValueError("every merged case must be about the same person")
    person = people.by_id(case.person_id)
    if person is None or not person.name:
        raise ValueError(f"{case.person_id} is not in the staff directory")
    reasoning = (reasoning or "").strip()
    if not MIN_REASONING <= len(reasoning) <= MAX_REASONING:
        raise ValueError(f"reasoning must be {MIN_REASONING}-{MAX_REASONING} characters, got {len(reasoning)}")
    by_id = _facts_by_id(facts)
    entries = [e.entry_id for e in select_entries(case, by_id, people, also=also, ledger=ledger)]
    docs = select_documents(case, by_id, set(received), also=also)
    if not entries:
        raise ValueError("no entry ties this person to the scheme")
    if not docs:
        raise ValueError("no received document holds the case's facts")
    payload = {"name": person.name, "transaction_ids": entries[:MAX_ENTRIES], "document_ids": docs[:MAX_DOCUMENTS],
               "reasoning": reasoning}
    if person.employee_no:
        payload = {"name": person.name, "employee_id": person.employee_no, **{k: v for k, v in payload.items()
                                                                              if k != "name"}}
    return payload


def entry_reasons(case: CaseFile, people: PeopleGraph, *, facts, also=(), ledger=None) -> dict[str, str]:
    """Why each cited entry is included (for the auditor; not sent)."""
    return {e.entry_id: e.why for e in select_entries(case, facts, people, also=also, ledger=ledger)}


# ---------------------------------------------------------------- logs


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_records(path: Path) -> list[dict]:
    """JSON objects from a log, tolerating several objects on one line and broken lines."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    decoder = json.JSONDecoder()
    out, i = [], 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        try:
            obj, i = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            nl = text.find("\n", i)
            i = len(text) if nl < 0 else nl + 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _log_path(dataset: str) -> Path:
    return case_dir(dataset) / "state" / LOG_NAME


def _append(dataset: str, record: dict) -> None:
    path = _log_path(dataset)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def accusations(dataset: str) -> list[dict]:
    """Every recorded accusation (ours and the manual log), oldest first, each with its source file."""
    root = case_dir(dataset) / "state"
    out = []
    for name in (MANUAL_LOG_NAME, LOG_NAME):
        for record in read_records(root / name):
            response = record.get("response") if isinstance(record.get("response"), dict) else \
                (record if "accusation_id" in record else None)
            if not response or record.get("refused") or record.get("withdrawn_at"):
                continue
            out.append({**record, "response": response, "source": name})
    out.sort(key=lambda r: r.get("at") or "")
    return out


def _same_person(record: dict, case: CaseFile, payload: dict) -> bool:
    old = record.get("payload") or {}
    if record.get("person_id") and record["person_id"] == case.person_id:
        return True
    if old.get("employee_id") and old.get("employee_id") == payload.get("employee_id"):
        return True
    return bool(old.get("name")) and old.get("name") == payload.get("name")


# ---------------------------------------------------------------- sending


def _client(settings: Settings, transport) -> httpx.Client:
    return httpx.Client(base_url=settings.base_url, transport=transport, timeout=60.0,
                        headers={"Authorization": f"Bearer {settings.token}"})


def _hypothesis_ids(case: CaseFile, also: Iterable[CaseFile]) -> list[str]:
    return list(dict.fromkeys([case.hypothesis_id, *(c.hypothesis_id for c in also)]))


def check_send(dataset: str, payload: dict, case: CaseFile, *, also: Iterable[CaseFile] = (),
               allow_final: bool = False, confirm: bool = False) -> None:
    """Raise AccuseRefused when the rules forbid sending this payload now."""
    also = list(also)
    for c in [case, *also]:
        if c.status != "ready":
            raise AccuseRefused(f"case {c.person_id}/{c.hypothesis_id} is {c.status}; only a ready case is accused")
    if dataset == "final" and not (allow_final and confirm):
        raise AccuseRefused("dataset final needs both allow_final and confirm")
    hyps = set(_hypothesis_ids(case, also))
    entries = set(payload.get("transaction_ids") or [])
    previous = [r for r in accusations(dataset) if _same_person(r, case, payload)]
    for record in previous:
        if set(record.get("hypothesis_ids") or []) & hyps and record.get("person_id") == case.person_id:
            raise AccuseRefused(f"{payload.get('name')} was already accused on this hypothesis "
                                f"({record['response'].get('accusation_id')})")
        old = set((record.get("payload") or {}).get("transaction_ids") or [])
        if entries <= old:
            raise AccuseRefused(f"{payload.get('name')} was already accused citing these entries "
                                f"({record['response'].get('accusation_id')})")
    if previous and not confirm:
        raise AccuseRefused(f"{payload.get('name')} already has a recorded accusation; these entries differ, so this "
                            "is a new claim: send again with confirm")


def send(dataset: str, payload: dict, settings: Settings, *, case: CaseFile, also: Iterable[CaseFile] = (),
         allow_final: bool = False, confirm: bool = False, transport: httpx.BaseTransport | None = None) -> dict:
    """POST one accusation after `check_send`; every attempt is appended to state/accusations.jsonl."""
    also = list(also)
    meta = {"person_id": case.person_id, "hypothesis_ids": _hypothesis_ids(case, also),
            "statuses": [c.status for c in [case, *also]], "dataset": dataset}
    try:
        check_send(dataset, payload, case, also=also, allow_final=allow_final, confirm=confirm)
    except AccuseRefused as exc:
        _append(dataset, {"at": _now(), **meta, "refused": str(exc), "payload": payload})
        raise
    record = {"at": _now(), **meta, "payload": payload}
    try:
        with _client(settings, transport) as client:
            response = client.post(f"/api/{dataset}/accuse", json=payload)
    except httpx.HTTPError as exc:
        _append(dataset, {**record, "error": f"{type(exc).__name__}: outcome unknown; check before resending"})
        raise AccuseError(f"accuse call failed ({type(exc).__name__}); the outcome is unknown") from None
    try:
        body = response.json()
    except ValueError:
        body = {"text": response.text[:500]}
    record |= {"http": response.status_code}
    if response.status_code != 200:
        _append(dataset, {**record, "error": body})
        raise AccuseError(f"accuse refused by the API: HTTP {response.status_code} {str(body)[:300]}")
    _append(dataset, {**record, "response": body})
    return body


def withdraw(dataset: str, accusation_id: str, settings: Settings, *, allow_final: bool = False,
             confirm: bool = False, transport: httpx.BaseTransport | None = None) -> dict:
    """Withdraw a standing Final accusation (DELETE). Practice accusations cannot be withdrawn."""
    if dataset != "final":
        raise AccuseRefused("only final accusations can be withdrawn")
    if not (allow_final and confirm):
        raise AccuseRefused("withdrawing on final needs both allow_final and confirm")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", accusation_id or ""):
        raise AccuseRefused(f"not an accusation id: {accusation_id!r}")
    with _client(settings, transport) as client:
        response = client.delete(f"/api/{dataset}/accuse/{accusation_id}")
    try:
        body = response.json()
    except ValueError:
        body = {"text": response.text[:500]}
    _append(dataset, {"at": _now(), "withdrawn_at": _now(), "accusation_id": accusation_id,
                      "http": response.status_code, "response_body": body})
    if response.status_code != 200:
        raise AccuseError(f"withdraw failed: HTTP {response.status_code} {str(body)[:300]}")
    return body


# ---------------------------------------------------------------- score


def score(dataset: str, settings: Settings | None = None) -> dict:
    """found / wrong / culprits from the API responses in both logs, units from the PBC log, and each result."""
    from auditclue.pbc import PbcGateway

    records = accusations(dataset)
    withdrawn = {r.get("accusation_id") for r in read_records(_log_path(dataset)) if r.get("withdrawn_at")}
    found = max((r["response"].get("found") or 0 for r in records), default=0)
    wrong = max((r["response"].get("wrong") or 0 for r in records), default=0)
    culprits = max((r["response"].get("culprits") or 0 for r in records), default=None)
    gateway = PbcGateway(dataset, settings or Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    rows = []
    for r in records:
        payload, response = r.get("payload") or {}, r["response"]
        rows.append({"accusation_id": response.get("accusation_id"), "at": r.get("at"), "source": r["source"],
                     "name": payload.get("name"), "entries": len(payload.get("transaction_ids") or []),
                     "documents": len(payload.get("document_ids") or []), "correct": response.get("correct"),
                     "entries_matched": response.get("entries_matched"), "entries_cited": response.get("entries_cited"),
                     "message": response.get("message"), "withdrawn": response.get("accusation_id") in withdrawn})
    return {"dataset": dataset, "found": found, "wrong": wrong, "culprits": culprits, "units": gateway.units_used(),
            "accusations": rows}
