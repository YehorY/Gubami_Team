"""Accusations: the payload, its reasoning, approval-bound sending, reconciliation, withdrawal and the score.

Only a `ready` case file (see `auditclue.gate`) is ever accused, or a strong candidate an auditor promoted by a
recorded decision that still matches its evidence (see "auditor promotion" below). The payload cites the case files'
`scheme_entry_ids` only (entries an established payment fact ties to the scheme; never the requested entry,
lead entries or ledger look-alikes) and the received documents holding the component facts, most decisive first.

The reasoning is a deterministic template built only from the case's established facts; an LLM may reword it at
preview time only, and the rewording is kept only if it carries exactly the same IDs and names.

Sending rests on an approval: the SHA-256 fingerprint of (hypothesis, person, exact payload), the same definition
as `auditclue.api.fingerprint`, from the API server's approvals.jsonl or from a preview file the auditor passed
back. The payload is rebuilt at send time and sent only if its fingerprint was approved. One standing accusation
per person, always (replacing is an explicit `replace` on final). An attempt whose outcome is unknown (timeout,
5xx) blocks that person until GET /accuse settles it; `send` reconciles first. `final` also needs `allow_final`
and `confirm`, and a server approval without a real second factor needs `accept_offline_approval`.
"""

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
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
ACT_KINDS = {"changed_by", "entered_by", "onboarded_by", "claimed_by", "requested_by", "received_by", "sent_message",
             "statement", "overridden_by", "approved_by", "released_by"}
OWN_PAY_KINDS = {"payee_account"}
DUPLICATE = re.compile(r"duplicate", re.IGNORECASE)
OWN_CLAIM_ROLES = {"claimed_by", "payee", "claimed_same_receipt"}  # task 46: a receipt on two claims is not own pay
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
    # task 26: the field guide's other schemes (no money taken, or a judgement finding)
    "period_shift": "had revenue booked in a period before the goods were shipped",
    "revenue_before_delivery": "had revenue booked in a period before the goods were shipped",
    "credit_after_period_no_return": "had revenue booked that was credited back after the period",
    "costs_as_assets": "had running costs booked as assets",
    "costs_booked_as_asset": "had running costs booked as assets",
    "split_orders_under_limit": "had purchases split under an approval limit",
    "receipt_claimed_twice": "claimed the same receipt on two expense claims",
    "writeoffs": "had stock written off without a count",
    "writeoff_without_count": "had stock written off without a count",
    "count_not_supported": "signed a stock count that the stock movements do not support",
    "self_funded_customer": "had sales booked to a customer whose payments the company itself funded",
    "manual_topside": "made manual journal entries that the documents do not support",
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

    def mentioning(self, text: str) -> list[dict]:
        return _mentioning_rows(self._rows.values(), text)


def _mentioning_rows(rows, text: str) -> list[dict]:
    needle = text.casefold()
    return [r for r in rows if needle in str(r.get("memo", "")).casefold()]


class DbLedger:
    """The same queries on the case's chDB `entries` table."""

    COLUMNS = "entry_number, toString(posting_date) AS posting_date, source, document_number, memo, " \
              "toString(amount) AS amount, toString(preparer_id) AS preparer_id, toString(approver_id) AS approver_id"

    def __init__(self, db):
        self.db = db
        self._key: tuple | None = None
        self._keyed = False

    def _rows(self, sql: str) -> list[dict]:
        """`query_rows`, answered from the cross-check answer cache while the data is unchanged (task 45; see
        `auditclue.crosschecks.base._ANSWERS` for the key and its invalidation; the key is read once per DbLedger)."""
        from auditclue.crosschecks.base import _content_key, cached_answer

        if not self._keyed:
            self._key, self._keyed = _content_key(self.db), True
        return [json.loads(line) for line in cached_answer(self.db, self._key, sql).splitlines()]

    def rows(self, entry_ids: Iterable[str]) -> dict[str, dict]:
        from auditclue.leads import sql_list

        ids = sorted(set(entry_ids))
        if not ids:
            return {}
        found = self._rows(f"SELECT {self.COLUMNS} FROM entries WHERE entry_number IN {sql_list(ids)} "
                           f"ORDER BY entry_number")
        return {r["entry_number"]: r for r in found}

    def naming(self, token: str) -> list[dict]:
        from auditclue.leads import sql_str

        if not re.fullmatch(r"[A-Za-z0-9-]{3,}", token or ""):
            return []
        regex = sql_str(rf"(^|[^0-9A-Za-z]){token}([^0-9A-Za-z]|$)")
        return self._rows(f"SELECT {self.COLUMNS} FROM entries WHERE match(memo, {regex}) "
                          f"OR match(document_number, {regex}) ORDER BY entry_number")

    def mentioning(self, text: str) -> list[dict]:
        from auditclue.leads import query_rows, sql_str

        if len((text or "").strip()) < 3:
            return []
        return query_rows(self.db, f"SELECT {self.COLUMNS} FROM entries "
                                   f"WHERE positionCaseInsensitiveUTF8(memo, {sql_str(text.strip())}) > 0 "
                                   f"ORDER BY entry_number")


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


def select_entries(case: CaseFile, facts: Iterable[Fact] | dict[str, Fact], people: PeopleGraph, *,
                   also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> list[CitedEntry]:
    """Entries to cite: the case files' `scheme_entry_ids` only (the gate's entries that an established payment
    fact ties to the scheme), each with the gate's reason. The requested entry, the entry_ids a served document
    carries, lead entries and ledger look-alikes never add an entry. Rightful-payee entries are dropped as a
    second line of defence; so are entries the ledger does not know. At most MAX_ENTRIES, in the gate's order."""
    cases = [case, *also]
    by_id = _with_case_facts(_facts_by_id(facts), cases)
    excluded: set[str] = set()
    rows: dict[str, CitedEntry] = {}
    for c in cases:
        excluded |= rightful_entries(c, list(by_id.values()))
        scheme = list(getattr(c, "scheme_entry_ids", None) or [])
        if not scheme and not hasattr(c, "scheme_entry_ids"):  # an older gate: the components' own entries
            scheme = [e for comp in c.components for e in component_entries(comp)]
        reasons = getattr(c, "scheme_entry_reasons", None) or {}
        for e in scheme:
            if e and e not in rows:
                rows[e] = CitedEntry(e, 1.0, f"tied by the documents: {_clean(reasons.get(e, 'a payment fact on this entry'))}")
    out = [r for e, r in rows.items() if e not in excluded]
    if ledger is not None:
        known = ledger.rows([r.entry_id for r in out])
        if known:  # only entries the ledger has (the API rejects others)
            out = [r for r in out if r.entry_id in known]
    return out[:MAX_ENTRIES]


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


def _id_originals(facts: Iterable[Fact]) -> dict[str, str]:
    originals = {}
    for f in facts:
        for value in (f.value, f.counterparty):
            if value and ID_TOKEN.fullmatch(value.strip()):
                originals[value.strip().lower()] = value.strip()
    return originals


def _restore_ids(text: str, facts: Iterable[Fact], originals: dict[str, str] | None = None) -> str:
    """The gate lower-cases account numbers; write them as the documents do. `originals`: `_id_originals(facts)`,
    when the caller restores several texts from the same facts (task 45)."""
    originals = _id_originals(facts) if originals is None else originals
    return ID_TOKEN.sub(lambda m: originals.get(m.group(0).lower(), m.group(0)), text)


def _sentence(text: str) -> str:
    text = re.sub(r'([.!?])"\.\s*\(', r'\1" (', text.strip())
    return text if text.endswith(".") else text + "."


STAFF_OR_PARTY_ID = re.compile(r"(?<![(\w-])((?:p|supplier|customer|vendor|landlord|lender)-\d+)\b(?!\))")


def _originals(entry_ids: list[str], ledger: LedgerLike) -> set[str]:
    """In a duplicate pattern, the first booking of each (source, amount) group: the legitimate original."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in ledger.rows(entry_ids).values():
        groups.setdefault((row.get("source", ""), str(row.get("amount", ""))), []).append(row)
    return {min(rows, key=lambda r: (str(r.get("posting_date", "")), r["entry_number"]))["entry_number"]
            for rows in groups.values() if len(rows) >= 2 and all(r.get("amount") not in (None, "") for r in rows)}


def _id_names(people: PeopleGraph, cases: list[CaseFile], facts: list[Fact]) -> dict[str, str]:
    """Internal IDs (staff, suppliers, customers) -> names, from the staff directory and the documents' own
    "Name (id)" references."""
    names: dict[str, str] = {}
    for p in people.persons():
        names[p.person_id] = p.name
    for c in cases:
        if c.hypothesis.subject_id and c.hypothesis.subject_name and c.hypothesis.subject_name != c.hypothesis.subject_id:
            names.setdefault(c.hypothesis.subject_id, c.hypothesis.subject_name)
    for f in facts:
        for text in (f.quote, f.value or "", f.counterparty or ""):
            if text and "(" in text:  # a reference has one; the same result, without a lookup per text
                for name, rid in _name_refs(text):
                    names.setdefault(rid, name.strip())
    return names


NAME_REF = re.compile(r"([A-Z][^()|;:]{1,80}?)\s*\(((?:p|supplier|customer|vendor|landlord|lender)-\d+)\)")


@lru_cache(maxsize=1 << 18)
def _name_refs(text: str) -> tuple[tuple[str, str], ...]:
    """The "Name (id)" references in one text (task 45: `_id_names` ran this regex over every fact for every case and
    every quotation segment). A pure function of `text`, so the cache needs no invalidation; it is bounded."""
    return tuple(NAME_REF.findall(text))


def _with_names(text: str, names: dict[str, str]) -> str:
    """People and companies by name: a bare internal ID becomes "Name (ID)"; "Name (ID)" is left alone."""
    def put(m: re.Match) -> str:
        rid = m.group(1)
        name = names.get(rid)
        if not name:
            return rid
        start = max(0, m.start() - len(name) - 2)
        if text[start:m.start()].strip().endswith(name):
            return rid
        return f"{name} ({rid})"
    return STAFF_OR_PARTY_ID.sub(put, text)


def _quote(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text.strip())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def _plain(text: str, name: str) -> str:
    """The gate's and cross-checks' wording made unambiguous for a reader who never saw the tool."""
    text = re.sub(r"held by ([^,;()]+), their household contact \(([^)]+)\)", r"held by \1, a household contact of \2",
                  text)
    text = re.sub(r"held by ([^,;()]+), their household contact", rf"held by \1, a household contact of {name}", text)
    text = re.sub(r"established as their own account \(([^)]+)\)", r"established as \1's own account", text)
    text = re.sub(r"established as their own account", f"established as {name}'s own account", text)
    text = re.sub(r"\s*\(a name not on the staff list\)", "", text)
    text = re.sub(r"\s*\(the holder is given as '[^']*', which is not a name\)", "", text)
    text = text.replace("is on file or paid for", "is recorded for")
    text = re.sub(r"\bthemself\b", "themselves", text)
    return text


ACCOUNT = re.compile(r"\bACCT-[0-9A-Za-z-]+", re.IGNORECASE)
REASON_PAYS = re.compile(r"^(\w+) (doc-\w+) pays (\S+)(?: for (.+))?$")


# ---------------------------------------------------------------- reasoning in the organiser's style (task 22)
#
# The shape of the organiser's worked example (docs/cortea/field_guide.txt): one opening sentence saying who did what,
# then short sentences, one established fact each, in the order an auditor tells it (the act, where the money went,
# how it ties to the person, what they said), each ending with its document; why it is not an error; the entries;
# the extent; who is not to blame and the innocent look-alike. Built only from the case's established facts, in list
# order with explicit sort keys (never set order), so the same case gives the same text in every process.

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
TARGET_REASONING = 2000
PARTY_ID = r"(?:p|supplier|customer|vendor|landlord|lender)-\d+"
PARTY_REF = re.compile(rf"^\s*(?P<name>[^()|]+?)\s*\((?P<id>{PARTY_ID})\)\s*$")
BARE_ID = re.compile(rf"(?<![\w(-])({PARTY_ID})\b(?!\))")
NOT_A_NAME = re.compile(r"as keyed|not given|unknown|^\W*$", re.IGNORECASE)
WORD_KINDS = ("statement", "sent_message")
ACT_ORDER = ("onboarded_by", "requested_by", "received_by", "claimed_by", "entered_by", "prepared_and_approved",
             "prepared_by", "approved_by", "approval_recorded_by", "released_by", "overridden_by")
ACT_VERB = {"onboarded_by": "onboarded", "requested_by": "requested", "received_by": "accepted the goods on",
            "claimed_by": "submitted", "entered_by": "entered", "prepared_and_approved": "both prepared and approved",
            "prepared_by": "prepared", "approved_by": "approved", "approval_recorded_by": "recorded the approval of",
            "released_by": "released", "overridden_by": "overrode"}
# task 54: the preparer's own act on the booking, in the order a document shows it (an instructed preparer)
BOOKING_VERB = {"prepared_by": "prepared", "changed_by": "posted", "entered_by": "entered"}
# task 54: route-B knowledge by repetition, what the person did on each entry (gate: "... by their own act on N entries")
REPEAT_VERB = {"sent_message": "gave a written instruction for", "statement": "gave a written instruction for",
               "prepared_by": "prepared", "changed_by": "posted", "overridden_by": "overrode",
               "released_by": "released", "approved_by": "approved", "requested_by": "requested"}
OWN_ACT_REPEAT = re.compile(r"by their own act on (\d+) entries, each on its own document")
RECORD_WORDS = {"people": "staff record", "vendors": "supplier record", "suppliers": "supplier record",
                "customers": "customer record"}


def _day_text(value) -> str:
    """'2025-02-04T09:55' -> '4 Feb 2025' ('' when it is not a date)."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not m or not 1 <= int(m.group(2)) <= 12:
        return ""
    return f"{int(m.group(3))} {MONTHS[int(m.group(2)) - 1]} {m.group(1)}"


def _join(items: Iterable[str]) -> str:
    items = _distinct(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _distinct(items: Iterable[str]) -> list[str]:
    """Task 74: each name once, first seen kept: "X (supplier-1)" and a later "X" are one; two ids are two people."""
    out: list[tuple[str, str, str]] = []
    for item in items:
        if not item:
            continue
        m = re.fullmatch(rf"(?P<name>.+?)\s*\((?P<id>{PARTY_ID})\)\s*", item)
        name, ident = " ".join((m.group("name") if m else item).split()).casefold(), m.group("id") if m else ""
        if not any(n == name and (i == ident or not i or not ident) for _, n, i in out):
            out.append((item, name, ident))
    return [item for item, _, _ in out]


def _days(values: Iterable[str]) -> str:
    return _join(_day_text(v) for v in sorted({str(v)[:10] for v in values if _day_text(v)}))


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _many(word: str, n: int) -> str:
    if n == 1:
        return word
    if word.endswith("y") and not word.endswith("ey"):
        return word[:-1] + "ies"
    return word + ("es" if word.endswith(("s", "x", "ch")) else "s")


def _kind(doc_kind: str) -> str:
    return (doc_kind or "document").replace("_", " ")


def _title(title: str) -> str:
    """'Department manager' -> 'department manager'; 'HR business partner' stays."""
    return title[0].lower() + title[1:] if len(title) > 1 and title[1].islower() else title


def _money(value) -> str:
    """'1695.4' -> '1,695.40' (task 63: thousands separators; as written when it is not a number)."""
    from decimal import Decimal, InvalidOperation

    try:
        number = Decimal(str(value).replace(',', ''))
        return f"{number:,.2f}" if number.is_finite() else str(value or "").strip()
    except (InvalidOperation, ValueError):
        return str(value or "").strip()


def _decimal(value):
    """Task 74: a number as written ('31,014.83'), or None."""
    from decimal import Decimal, InvalidOperation

    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _addr(value) -> str:
    """Task 63: an address as a reader writes it ('7454 Quarry Lane; Eastmere' -> '7454 Quarry Lane, Eastmere')."""
    return re.sub(r"\s*;\s*", ", ", str(value or "").strip())


def _entry_kind(row: dict | None) -> str:
    """What a ledger entry is, from its source and memo: invoice, payment, payroll, claim, or '' (unknown)."""
    if not row:
        return ""
    source, memo = str(row.get("source") or "").lower(), str(row.get("memo") or "")
    if "payroll" in source:
        return "payroll"
    if "expense" in source:
        return "claim"
    if ("payable" in source or "purchas" in source) and not re.match(r"\s*AP pymt\b", memo, re.IGNORECASE):
        return "invoice"
    if re.search(r"\bsales?\b", source):  # task 26: a sales invoice or a credit note
        return "credit" if re.search(r"\bcredit\b", memo, re.IGNORECASE) else "sale"
    if re.search(r"disburse|payment|bank|cash", source + " " + memo, re.IGNORECASE):
        return "payment"
    return ""


def _paid_pairs(rows: dict[str, dict], kinds: dict[str, str]) -> tuple[set[str], set[str]]:
    """(the cited invoice ENTRIES a cited payment settles, the cited payments that settle one): an invoice and its own
    payment are one transaction (task 46: shared by the amount line and "It happened"). Review 4: each invoice number a
    payment's memo names settles one invoice entry, the first not yet settled, so an invoice booked twice under the
    same number is a second obligation, not a second invoice the one payment paid."""
    paid: set[str] = set()
    paying: set[str] = set()
    invoices = [e for e in rows if kinds.get(e) == "invoice"]
    for e in rows:
        if kinds.get(e) != "payment":
            continue
        memo = str(rows[e].get("memo") or "")
        numbers = list(dict.fromkeys(str(rows[i].get("document_number") or "") for i in invoices))
        for number in numbers:
            if not number or not re.search(rf"(?<![\w-]){re.escape(number)}(?![\w-])", memo):
                continue
            open_ = next((i for i in invoices if i not in paid
                          and str(rows[i].get("document_number") or "") == number), None)
            if open_ is not None:
                paid.add(open_)
                paying.add(e)
    return paid, paying


def _span(days: list[str]) -> str:
    """'(7 Apr–8 Jul 2025)', '(on 2 Apr 2025)' or '(3 Dec 2024–8 Jan 2025)' for ISO dates."""
    days = sorted(d[:10] for d in days if _day_text(d))
    if not days:
        return ""
    first, last = _day_text(days[0]), _day_text(days[-1])
    if first == last:
        return f" (on {first})"
    if days[0][:4] == days[-1][:4]:
        first = first.rsplit(" ", 1)[0]
    return f" ({first}–{last})"


def _surname(name: str, others: Iterable[str] = ()) -> str:
    """Task 63: 'Callum E. Northwood' -> 'Northwood'; the full name when another person the text can name (`others`)
    has that surname."""
    parts = (name or "").split()
    if len(parts) < 2:
        return name or ""
    last = parts[-1]
    if any((o or "").split()[-1:] == [last] and not _same(o, name) for o in others):
        return name
    return last


def _poss(name: str) -> str:
    return name + ("'" if name.endswith("s") else "'s")


def _after_colon(text: str) -> str:
    return text.split(":", 1)[1].strip() if ":" in (text or "") else (text or "").strip()


def _same(a, b) -> bool:
    return bool(a) and bool(b) and " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def _acct_of(text) -> str:
    return re.sub(r"\s+", "", str(text or "")).upper()


def _outside_quotes(text: str, change) -> str:
    """Apply `change` to the text outside quotations only (a person's own words are never edited)."""
    parts = text.split('"')
    if len(parts) % 2 == 0:  # an unbalanced quotation mark: leave everything as it is
        return text
    return '"'.join(change(p) if i % 2 == 0 else p for i, p in enumerate(parts))


def _ids_once(text: str) -> str:
    """Each internal id once, in brackets after the first mention of its name; later mentions by name only."""
    seen: set[str] = set()

    def strip(segment: str) -> str:
        def repl(m: re.Match) -> str:
            if m.group(1) not in seen:
                seen.add(m.group(1))
                return m.group(0)
            return "" if m.group(2) == ")" else " ("
        return re.sub(rf" \(({PARTY_ID})(\)|, )", repl, segment)
    return _outside_quotes(text, strip)


@dataclass
class _Line:
    text: str
    docs: list[str]
    weight: int = 0  # 0 the case itself (never dropped for length), 1 supporting, 2 detail
    words: bool = False  # the person's own words: never dropped
    tie: bool = False  # the tie between the person and the money: its documents are never dropped
    records: str = ""  # a free record cited by its records-zip path and row

    def render(self) -> str:
        refs = [*self.docs, *([self.records] if self.records else [])]
        cite = f" [{', '.join(refs)}]" if refs else ""
        return f"{self.text}{cite}."


class _Story:
    """The established facts of one person's cases, deduplicated across document copies, in a stable order."""

    def __init__(self, case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], docs: list[str],
                 also: list[CaseFile], entries: list[str], ledger: LedgerLike | None,
                 received: set[str] | None = None):
        self.case, self.people, self.ledger, self.entries = case, people, ledger, entries
        self.allowed = set(received) if received is not None else \
            {d for c in [case, *also] for d in c.received}  # only documents the payload can list are cited
        self.pid = case.person_id
        person = people.by_id(self.pid)
        self.name = (person.name if person else "") or case.person_name or self.pid
        self.title = _title((person.title if person else case.title) or "")
        self.cases = [case, *also]
        self.rank = {d: i for i, d in enumerate(docs)}
        self.names = _id_names(people, self.cases, list(by_id.values()))
        raw: list[Fact] = []
        self.subject: dict[str, str] = {}
        self.routes: dict[str, set[str]] = {}
        for c in self.cases:
            for comp in c.components:
                for i in comp.fact_ids:
                    f = by_id.get(i)
                    if f is None or not established(f):
                        continue
                    self.routes.setdefault(i, set()).add(getattr(comp, "route", "") or "")
                    if i not in self.subject:
                        self.subject[i] = c.hypothesis.subject_name or self.who(c.hypothesis.subject_id)
                        raw.append(f)
        # task 63: the surname after the first mention, unless another person of these facts shares it
        named = [self.names.get(f.person_id or "", "") for f in raw] + [f.subject_name or "" for f in raw]
        self.short = _surname(self.name, named)
        self.on_doc: dict[str, list[Fact]] = {}
        for f in raw:
            self.on_doc.setdefault(f.document_id, []).append(f)
        self.doc_of_fact: dict[str, str] = {}
        self.held: dict[str, list[Fact]] = {}  # every established fact of the held documents, by document
        self.by_ref: dict[str, list[Fact]] = {}  # ... and by the reference they are about (counterparty)
        self.alone: dict[str, list[Fact]] = {}  # ... and by entry, for facts of a document requested for one entry
        for f in by_id.values():
            if established(f):
                self.held.setdefault(f.document_id, []).append(f)
                self.doc_of_fact[f.fact_id] = f.document_id
                if f.counterparty:
                    self.by_ref.setdefault(f.counterparty, []).append(f)
                if len(f.entry_ids) == 1:
                    self.alone.setdefault(f.entry_ids[0], []).append(f)
        groups: dict[tuple, list[Fact]] = {}
        for f in raw:
            key = (f.kind, f.person_id or "", " ".join(f.quote.split()), f.value or "", (f.date or "")[:10],
                   f.counterparty or "", f.label or "")
            groups.setdefault(key, []).append(f)
        self.copies: dict[str, list[str]] = {}
        self.facts: list[Fact] = []
        for copies in groups.values():
            best = min(copies, key=lambda f: (self.doc_rank(f.document_id), f.document_id, f.fact_id))
            self.facts.append(best)
            self.copies[best.fact_id] = sorted({f.document_id for f in copies}, key=lambda d: (self.doc_rank(d), d))
        self.facts.sort(key=lambda f: ((f.date or "")[:16], self.doc_rank(f.document_id), f.document_id, f.locator,
                                       f.fact_id))
        self.used: set[str] = set()
        self.tie_of: dict[str, str] = {}  # account -> own / household / home
        self.holder_of: dict[str, tuple[str, str]] = {}  # account -> (holder, relationship)

    def doc_rank(self, doc: str) -> tuple[int, str]:
        return (self.rank.get(doc, len(self.rank)), doc)

    def who(self, ref) -> str:
        """'Name (id)' for an id or a 'Name (id)' reference; anything else as written."""
        ref = (ref or "").strip()
        m = PARTY_REF.match(ref)
        if m:
            return f"{m.group('name').strip()} ({m.group('id')})"
        if ref in self.names:
            return f"{self.names[ref]} ({ref})"
        return ref

    def named(self, text: str) -> str:
        return BARE_ID.sub(lambda m: self.who(m.group(1)), text or "")

    def mine(self, *kinds: str) -> list[Fact]:
        return [f for f in self.facts if f.kind in kinds and f.person_id == self.pid]

    def docs(self, facts: Iterable[Fact], limit: int = 3) -> list[str]:
        out = list(dict.fromkeys(f.document_id for f in facts))
        return out[:limit]

    # -------------------------------------------------- the act

    def acts(self) -> list[_Line]:
        out = self.changes()
        acts = [f for f in self.facts if f.person_id == self.pid and f.kind in ACT_VERB]
        prepared = {f.document_id for f in acts if f.kind == "prepared_by"}
        approved = {f.document_id for f in acts if f.kind == "approved_by"}
        groups: dict[tuple[str, str], list[Fact]] = {}
        for f in acts:
            kind = f.kind
            if kind in ("prepared_by", "approved_by") and f.document_id in prepared & approved:
                if kind == "approved_by":
                    self.used.add(f.fact_id)
                    continue
                kind = "prepared_and_approved"
            groups.setdefault((kind, f.doc_kind), []).append(f)
        for (kind, doc_kind), facts in sorted(groups.items(), key=lambda kv: (ACT_ORDER.index(kv[0][0]), kv[0][1])):
            facts = sorted(facts, key=lambda f: (f.counterparty or "", f.document_id))
            refs = list(dict.fromkeys(f.counterparty for f in facts if f.counterparty))
            if kind == "onboarded_by":
                what = _join(self.subject.get(f.fact_id, "") for f in facts) or "the supplier"
            elif kind == "entered_by":
                # task 26: 'Beneficiary account keyed manually by' refers to the payment, not to the account: the
                # account is the beneficiary account the same document gives
                accts = list(dict.fromkeys(
                    r if ACCOUNT.match(r) else next((g.value for g in self.held.get(f.document_id, [])
                                                     if g.kind == "payee_account" and g.value), r)
                    for f in facts for r in [f.counterparty or ""] if r))
                what = f"{_many('account', len(accts))} {_join(accts)} on the {_kind(doc_kind)}"
            elif kind in ("received_by", "requested_by") and refs and all(r.upper().startswith("PO") for r in refs):
                what = f"{_many('order', len(refs))} {_join(refs)}"
            elif kind == "overridden_by":  # task 26: "Duplicate check overridden by", "Billing release overridden by"
                thing = re.sub(r"\s*overridden by\s*$", "", facts[0].label or "", flags=re.IGNORECASE).strip().lower()
                what = f"the {thing or 'control'} on the {_many(_kind(doc_kind), max(1, len(refs)))} {_join(refs)}".strip()
                self.used.update(f.fact_id for f in facts)
                out.append(_Line(f"{self.name} overrode {what}", self.docs(facts)))
                continue
            else:
                what = f"{_many(_kind(doc_kind), max(1, len(refs)))} {_join(refs)}".strip()
            self.used.update(f.fact_id for f in facts)
            out.append(_Line(f"{self.name} {ACT_VERB[kind]} {what}", self.docs(facts)))
        return out

    def changes(self) -> list[_Line]:
        """Change-log rows as sentences, grouped by what changed to what."""
        groups: dict[tuple[str, str, str, str], list[tuple[str, str, Fact]]] = {}
        for f in self.mine("changed_by"):
            d = dict(f.details)
            cells = [c.strip() for c in f.quote.split("|")]
            if not d and len(cells) == 7:
                d = {"Changed at": cells[0], "Record": cells[2], "Record type": cells[3], "Field": cells[4],
                     "Old value": cells[5], "New value": cells[6]}
            field = d.get("Field") or f.value or ""
            record = d.get("Record") or f.counterparty or ""
            if not field or not record:
                continue
            key = (d.get("Record type", ""), field, d.get("Old value", "").strip(), d.get("New value", "").strip())
            groups.setdefault(key, []).append((d.get("Changed at") or f.date or "", record, f))
        out = []
        for (rtype, field, old, new), rows in groups.items():
            rows.sort(key=lambda r: (r[0], r[1]))
            facts = [r[2] for r in rows]
            records = list(dict.fromkeys(r[1] for r in rows))
            when = _days(r[0] for r in rows)
            on = f"On {when} " if when else ""
            old = "" if old in ("", "-") else old
            new = "" if new in ("", "-") else self.named(new)
            noun = _many(RECORD_WORDS.get(rtype, "record"), len(records))
            whose = _join(self.who(r) for r in records)
            if field == "record" and new.lower() == "created":
                text = f"{on}{self.name} created the {noun} of {whose}"
            elif "bank" in field.lower():
                what = ("the expense bank account of" if "expense" in field.lower() else  # task 46
                        "the payroll bank account of") if rtype == "people" else f"the bank account on the {noun} of"
                text = f"{on}{self.name} changed {what} {whose}" + (f" from {old}" if old else "") + \
                       (f" to {new}" if new else "")
            elif field == "approval":
                text = f"{on}{self.name} changed the approval of {_many('entry', len(records))} {_join(records)}" + \
                       (f" from {old}" if old else "") + (f" to {new}" if new else "")
            else:
                text = f"{on}{self.name} changed the {field.replace('_', ' ')} of {whose}" + \
                       (f" from {self.named(old)}" if old else "") + (f" to {new}" if new else "")
            self.used.update(f.fact_id for f in facts)
            out.append(_Line(text, self.docs(facts)))
        return out

    # -------------------------------------------------- where the money went

    def payee(self, f: Fact) -> str:
        if f.doc_kind == "payslip" and f.person_id:
            return self.who(f.person_id)
        for g in self.on_doc.get(f.document_id, []):
            if g.kind == "party" and g.value and re.fullmatch(PARTY_ID, g.value):
                self.used.add(g.fact_id)
                return self.who(g.value) if g.value in self.names else self.who(_after_colon(g.quote))
        for g in self.on_doc.get(f.document_id, []):
            if g.kind in ("party", "beneficiary"):
                self.used.add(g.fact_id)
                return self.who(_after_colon(g.quote))
        return self.subject.get(f.fact_id, "")

    def payments(self) -> list[Fact]:
        pays = [f for f in self.facts if f.kind == "payee_account" and f.value and f.person_id != self.pid]
        instructed = {(f.counterparty, _acct_of(f.value)) for f in pays if f.doc_kind != "payment_confirmation"}
        return [f for f in pays if f.doc_kind != "payment_confirmation"
                or (f.counterparty, _acct_of(f.value)) not in instructed]

    def accounts(self) -> list[str]:
        found = [_acct_of(f.value) for f in self.payments()]
        found += [_acct_of(f.value) for f in self.facts if f.kind == "bank_account" and f.doc_kind == "bank_statement"
                  and f.value and not self.own_row(f)]
        found += [account for account, _ in self.reason_pays()]
        return list(dict.fromkeys(a for a in found if a))

    def reason_pays(self) -> list[tuple[str, str]]:
        """(account, payee) from the reasons that tie the cited entries: a payment document paying an account."""
        out = []
        for c in self.cases:
            for e in self.entries:
                m = REASON_PAYS.match((c.scheme_entry_reasons or {}).get(e, "").strip())
                if m:
                    party = m.group(4) or ""
                    out.append((_acct_of(m.group(3)), self.who(party) if party in self.names else ""))
        return out

    def own_row(self, f: Fact) -> bool:
        return bool(re.search(rf"\({re.escape(self.pid)}\)", f.details.get("Counterparty", "") or "")) or \
            f.person_id == self.pid

    def money(self) -> list[_Line]:
        out = []
        by_account: dict[tuple[str, str], list[Fact]] = {}
        for f in self.payments():
            by_account.setdefault((_acct_of(f.value), f.doc_kind), []).append(f)
        for (account, doc_kind), facts in by_account.items():
            facts = sorted(facts, key=lambda f: (f.counterparty or "", f.document_id))
            refs = list(dict.fromkeys(f.counterparty for f in facts if f.counterparty))[:3]
            shown = [f for f in facts if f.counterparty in refs] or facts[:3]
            payees = _join(self.payee(f) for f in shown)
            if not payees.strip() or _acct_of(payees) == account:  # task 63: no name, or the account as its name
                payees = "an unlisted payee"
            n = len(refs)
            self.used.update(f.fact_id for f in shown)
            if doc_kind == "payslip":
                verb = "send" if n > 1 else "sends"
                text = f"The {_many('payslip', n)} {_join(refs)} of {payees} {verb} the pay to {account}"
            else:
                text = f"{_many(_kind(doc_kind), n).capitalize()} {_join(refs)} " \
                       f"{'send the payments' if n > 1 else 'sends the payment'} for {payees} to {account}"
            out.append(_Line(re.sub(r"\s+", " ", text), self.docs(shown)))
        out += self.claims()
        return out

    def claims(self) -> list[_Line]:
        from decimal import Decimal, InvalidOperation

        claimed = [f for f in self.mine("amount") if f.doc_kind == "claim_form"]
        receipts = [f for f in self.facts if f.kind == "amount" and f.doc_kind == "expense_receipt"]
        out = []
        claim_ids = [g.counterparty for g in self.mine("claimed_by") if g.counterparty]
        for f in claimed:
            d = f.details
            line = f" line {d['Line']}" if d.get("Line") else ""
            merchant = f" for {d['Merchant']}" if d.get("Merchant") else ""
            day = _day_text(d.get("Expense date") or f.date)
            own = next((g.counterparty for g in self.held.get(f.document_id, []) if g.kind == "claimed_by"
                        and g.counterparty), "")  # task 46: the number of this line's own claim
            claim = f"Claim {own or claim_ids[0]}" if own or claim_ids else "The claim"
            on = f" on {day}" if day else ""
            copies = self.copies.get(f.fact_id, [f.document_id])
            if not self.gains() and len(copies) > 1 and len(claim_ids) > 1:  # task 26: one line on several claims
                out.append(_Line(f"Claims {_join(claim_ids)} each ask for {f.value}{merchant}{on}", copies))
            else:
                out.append(_Line(f"{claim}{line} asks for {f.value}{merchant}{on}", [f.document_id]))
            self.used.add(f.fact_id)
        for f in receipts:
            text = f"The receipt {f.counterparty or ''} shows a total of {_after_colon(f.quote)}".replace("  ", " ")
            if len(claimed) == 1 and len(receipts) == 1:
                try:
                    diff = Decimal(claimed[0].value) - Decimal(f.value)
                    if diff > 0:
                        text += f", {diff} less than claimed"
                except (InvalidOperation, TypeError):
                    pass
            out.append(_Line(text, [f.document_id]))
            self.used.add(f.fact_id)
        return out

    # -------------------------------------------------- how it ties to the person

    def ties(self) -> list[_Line]:
        out = []
        home = [f for f in self.mine("address") if "home" in (f.label or "").lower()]
        household = [f for f in self.facts if f.kind == "household_contact" and (f.counterparty or "") == self.pid]
        for account in self.accounts():
            holder, holder_addr, lines = "", "", []
            for f in self.facts:
                if f.kind == "account_holder" and _acct_of(f.counterparty) == account:
                    name = _after_colon(f.quote)
                    if NOT_A_NAME.search(name):
                        continue
                    addr = next((g for g in self.on_doc.get(f.document_id, []) if g.kind == "address"
                                 and _acct_of(g.counterparty) == account), None)
                    holder, holder_addr = name, (addr.value if addr else "")
                    self.used.update([f.fact_id] + ([addr.fact_id] if addr else []))
                    lines.append(_Line(f"The account holder record for {account} names {self.who(name)}"
                                       + (f", at {_addr(holder_addr)}" if holder_addr else ""), [f.document_id]))
                    break
            keyed_name, keyed_addr, keyed = "", "", []
            for f in self.facts:
                if f.doc_kind == "payee_setup" and _acct_of(f.counterparty) == account \
                        and f.kind in ("payee_name", "address"):
                    value = _after_colon(f.quote) if f.kind == "payee_name" else f.value or ""
                    if f.kind == "payee_name" and not NOT_A_NAME.search(value):
                        keyed_name = keyed_name or value
                        keyed.append(f)
                    elif f.kind == "address" and value:
                        keyed_addr = keyed_addr or value
                        keyed.append(f)
            tie = ""
            for f in household:
                contact = f.details.get("Contact") or f.subject_name or f.quote.split("|")[0].strip()
                addr = f.details.get("Address") or (f.quote.split("|")[2].strip() if f.quote.count("|") >= 2 else "")
                if not (_same(contact, holder) or _same(contact, keyed_name) or _same(addr, holder_addr)
                        or _same(addr, keyed_addr)):
                    continue
                where = ", at the same address" if _same(addr, holder_addr) or _same(addr, keyed_addr) else \
                    (f", at {_addr(addr)}" if addr else "")
                rel = f.value or "household contact"
                self.used.add(f.fact_id)
                lines.append(_Line(f"{self.name}'s personnel file names {contact} as {rel}{where}", [f.document_id]))
                self.holder_of.setdefault(account, (contact, rel))
                tie = tie or "household"
                break
            if keyed and (not holder or keyed_addr and not _same(keyed_addr, holder_addr)):
                parts = ([f"the name {keyed_name}"] if keyed_name and not _same(keyed_name, holder) else []) + \
                        ([f"the address {_addr(keyed_addr)}"] if keyed_addr else [])
                if parts:
                    self.used.update(f.fact_id for f in keyed)
                    lines.append(_Line(f"The payee setup for {account} gives {_join(parts)}", self.docs(keyed),
                                       weight=1 if tie else 0))
            for f in home:
                if _same(f.value, holder_addr) or _same(f.value, keyed_addr):
                    self.used.add(f.fact_id)
                    lines.append(_Line(f"{self.name}'s personnel file gives {_addr(f.value)} as their home address",
                                       [f.document_id], weight=2 if tie else 0))  # with a household tie: detail
                    tie = tie or "home"
                    break
            if tie == "home":
                registered = [f for f in self.facts if f.kind == "address" and "registered" in (f.label or "").lower()]
                payees = list(dict.fromkeys(self.payee(f) for f in self.payments() if _acct_of(f.value) == account))
                for f in registered[:1]:
                    self.used.add(f.fact_id)
                    whose = _poss(payees[0]) if len(payees) == 1 else "the payee's"
                    lines.append(_Line(f"The {_kind(f.doc_kind)} gives {whose} registered address as {_addr(f.value)}",
                                       [f.document_id]))
            setup = self.setup_line(account)
            pay_lines: list[tuple[_Line, str]] = []  # task 63: the former payroll account's records, said once
            if setup is not None:
                lines.append(setup)
                pay_lines.append((setup, setup.text.replace(f"The payee setup record for {account} gives",
                                                            "its payee setup record gives", 1)
                                  .replace("; the first payment into the account", ", and the first payment into it")))
            own = [f for f in self.mine("payee_account") if _acct_of(f.value) == account and f.doc_kind == "payslip"]
            if own:
                refs = [f.counterparty for f in own if f.counterparty]
                self.used.update(f.fact_id for f in own)
                lines.append(_Line(f"{self.name}'s own {_many('payslip', len(own))} {_join(refs)} sent their pay to "
                                   f"{account}".replace("  ", " "), self.docs(own)))
                said = setup is not None and refs and all(r in setup.text for r in refs)
                pay_lines.append((lines[-1], "" if said else  # the setup clause already names that payslip
                                  f"{_poss(self.short)} own {_many('payslip', len(own))} {_join(refs)} "
                                  f"paid into it".replace("  ", " ")))
                tie = tie or "own"
            for f in self.mine("bank_account"):
                if f.doc_kind != "bank_change_history" or _acct_of(f.value) != account:
                    continue
                d, day = f.details, _day_text(f.details.get("Changed on"))
                if _acct_of(d.get("Old account")) == account:
                    text = f"{self.name}'s bank change history shows {account} as their payroll account" + \
                           (f" until {day}" if day else "")
                    self.former = True
                elif _acct_of(d.get("New account")) == account:
                    text = f"{self.name}'s bank change history shows their payroll account changed to {account}" + \
                           (f" on {day}" if day else "")
                else:
                    text = f"{self.name}'s bank change history lists {account} as their account"
                self.used.add(f.fact_id)
                lines.append(_Line(text, [f.document_id]))
                pay_lines.append((lines[-1], text.replace(f"{self.name}'s bank change history",
                                                          f"{_poss(self.short)} bank change history", 1)
                                  .replace(f" {account} ", " it ", 1)))
                tie = tie or "own"
            rows = [f for f in self.facts if f.kind == "bank_account" and f.doc_kind == "bank_statement"
                    and _acct_of(f.value) == account and self.own_row(f)]
            if rows:
                self.used.update(f.fact_id for f in rows)
                self.used.update(g.fact_id for f in rows for g in self.on_doc.get(f.document_id, [])
                                 if g.kind == "bank_counterparty" and g.person_id == self.pid)
                verb = "show" if len(rows) > 1 else "shows"
                when = _days(f.details.get("Date") or f.date for f in rows)
                lines.append(_Line(f"The bank {_many('statement', len(rows))} {verb} {self.name}'s own pay paid into "
                                   f"{account} on {when}", self.docs(rows), weight=1))
                pay_lines.append((lines[-1], f"the bank {_many('statement', len(rows))} {verb} {_poss(self.short)} "
                                             f"own pay arriving in it on {when}"))
                tie = tie or "own"
            if sum(1 for _, c in pay_lines if c) >= 2:  # task 63: one sentence, all their citations, in the same order
                merged = _Line(f"{account} is tied to {_poss(self.name)} own pay: " + "; ".join(c for _, c in pay_lines
                                                                                           if c),
                               list(dict.fromkeys(d for ln, _ in pay_lines for d in ln.docs)))
                first = lines.index(pay_lines[0][0])
                lines = [ln for ln in lines if all(ln is not p for p, _ in pay_lines)]
                lines.insert(first, merged)
            if tie:
                self.tie_of[account] = tie
            for ln in lines:
                ln.tie = ln.weight == 0
            out += lines
        for f in self.facts:
            if f.kind in ("owner_of", "director") and (f.person_id == self.pid or any(
                    _same(f.subject_name, c) for c, _ in self.holder_of.values())):
                self.used.add(f.fact_id)
                owner = self.name if f.person_id == self.pid else f.subject_name
                out.append(_Line(f"The company registry names {owner} as {f.kind.replace('_of', '')} of "
                                 f"{self.who(f.counterparty)}", [f.document_id]))
        return out

    def setup_line(self, account: str) -> _Line | None:
        """A held payee setup record for the account that gives no address: how it was set up and its first payment
        (the person's own payslip when a held payslip of theirs is that payment)."""
        docs = sorted({f.document_id for f in self.by_ref.get(account, []) if f.doc_kind == "payee_setup"},
                      key=self.doc_rank)
        for doc in docs:
            facts = self.held.get(doc, [])
            if any(f.kind == "address" for f in facts):
                continue
            label = {(f.label or "").lower(): f for f in facts}
            source = label.get("set up from")
            if source is None or not source.value:
                continue
            text = f"The payee setup record for {account} gives no address and was set up from a {source.value}"
            cited = [doc]
            first, on = label.get("first payment"), label.get("first paid on")
            day = _day_text(on.value if on else "")
            if first is not None and first.value:
                slip = next((f for f in self.held_payslips() if first.value in f.entry_ids
                             and _acct_of(f.value) == account), None)
                when = f", on {day}," if day else ""
                if slip is not None:
                    text += f"; the first payment into the account{when} was {self.name}'s own payslip " \
                            f"{slip.counterparty or ''}".rstrip()
                    cited.append(slip.document_id)
                else:
                    text += f"; the first payment into the account{when} was entry {first.value}"
            return _Line(text, cited)
        return None

    def held_payslips(self) -> list[Fact]:
        return sorted((f for d in self.held.values() for f in d if f.doc_kind == "payslip" and f.kind == "payee_account"
                       and f.person_id == self.pid), key=lambda f: (self.doc_rank(f.document_id), f.fact_id))

    def registered(self, payee: str) -> bool:
        """A real registered party: an id from the supplier, customer or staff lists, a staff name, or a held registry
        extract or supplier master record that names it."""
        if not payee:
            return False
        if PARTY_REF.match(payee) or payee in self.names.values() or \
                any(_same(p.name, payee) for p in self.people.persons()):
            return True
        if not hasattr(self, "_registers"):
            self._registers = [f.quote.casefold() for d in self.held.values() for f in d
                               if f.doc_kind in ("registry_extract", "vendor_master")]
        return any(payee.casefold() in q for q in self._registers)

    # -------------------------------------------------- what they said

    def messages(self) -> list[Fact]:
        out = []
        for f in self.facts:
            if f.kind not in WORD_KINDS or not f.person_id:
                continue
            if f.person_id == self.pid or "told_or_asserted" in self.routes.get(f.fact_id, set()) or \
                    self.pid in (f.counterparty or ""):
                out.append(f)
        out.sort(key=lambda f: ((f.date or "")[:10], f.details.get("At", ""), f.person_id == self.pid,  # task 46
                                self.doc_rank(f.document_id), f.fact_id))
        once, kept = set(), []
        for f in out:
            key = (f.person_id, (f.date or "")[:10], self.body(f))
            if key not in once:
                once.add(key)
                kept.append(f)
        return kept

    def body(self, f: Fact) -> str:
        """The whole message a statement was taken from (same sender and day, same document), when the document
        holds it and it is at most 300 characters; otherwise the stored quote."""
        quote = " ".join(f.quote.split())
        for g in sorted(self.held.get(f.document_id, []), key=lambda g: (g.details.get("At", ""), g.fact_id)):
            text = " ".join(g.quote.split())
            if g.kind == "sent_message" and g.person_id == f.person_id and quote in text and len(text) <= 300 \
                    and (not f.date or not (g.date or g.details.get("At")) or
                         (g.date or g.details.get("At", ""))[:10] == f.date[:10]):
                return text
        return quote

    def words(self) -> list[_Line]:
        out, seen, again, previous = [], set(), [], None
        self.asked, pending = 0, 0  # task 46: a question counts as asked once the person wrote after it
        for f in self.messages():
            key = (f.person_id, self.body(f))
            if f.person_id != self.pid:
                pending += 1
            else:
                self.asked, pending = self.asked + pending, 0
            self.used.add(f.fact_id)
            if key in seen:
                again.append(f)
                continue
            seen.add(key)
            day = _day_text(f.date)
            on = f"On {day} " if day else ""
            said = f'"{self.body(f)}"'
            mine = f.person_id == self.pid
            speaker = self.name if mine else self.who(f.person_id)
            replied = mine and previous is not None and previous.person_id != self.pid and (
                self.pid in (previous.counterparty or "")
                or bool(set(self.copies[previous.fact_id]) & set(self.copies[f.fact_id])))
            if replied:
                text = f"{on}{speaker} replied: {said}"
            elif f.counterparty and (PARTY_REF.match(f.counterparty) or f.counterparty in self.names):
                text = f"{on}{speaker} wrote to {self.who(f.counterparty)}: {said}"
            else:
                text = f"{on}{speaker} wrote: {said}"
            out.append(_Line(text, [f.document_id], words=mine))
            previous = f
        if again:
            out.append(_Line(f"The same messages were sent again on {_days(f.date for f in again)}",
                             self.docs(again), weight=1))
        self.spoke = any(f.person_id == self.pid for f in self.messages())
        return out

    def gains(self) -> bool:
        """A personal gain is part of the case (route A): the money sentences carry it."""
        return any(comp.name == "own_benefit" for c in self.cases for comp in c.components)

    def evidence(self) -> list[_Line]:
        """Task 26: the documents' own facts that a cross-check found contradicting the booking, for a case with no
        personal gain (route B, judgement): without them the text would not say what is wrong. Grouped by document
        kind and label, in neutral words; never the person's own facts (`acts`, `words`, `others` say those)."""
        if self.gains():
            return []
        contra = {i for c in self.cases for comp in c.components if comp.name == "contradiction" for i in comp.fact_ids}
        groups: dict[tuple[str, str, str], list[Fact]] = {}
        for f in self.facts:
            if f.fact_id in self.used or f.person_id == self.pid or f.kind in ("person_mention",) + WORD_KINDS:
                continue
            if f.doc_kind == "entry_correspondence" and f.kind == "field":  # task 50: the archive's own header
                self.used.add(f.fact_id)
                continue
            groups.setdefault((f.doc_kind, (f.label or _kind(f.kind)).strip(), f.kind), []).append(f)
        out = []
        for (doc_kind, label, kind), facts in groups.items():
            facts = sorted(facts, key=lambda f: (self.doc_rank(f.document_id), f.counterparty or "", f.fact_id))
            refs = list(dict.fromkeys(f.counterparty for f in facts if f.counterparty and not f.counterparty
                                      .startswith(self.pid)))
            if any(f.person_id for f in facts):  # a person in a role on the document: their name
                values = list(dict.fromkeys(self.who(f.person_id) for f in facts if f.person_id))
            elif kind == "line":  # a table row: its value with the row's other cells
                values = list(dict.fromkeys(
                    (f.value or "").strip() + (" (" + ", ".join(f"{k.lower()} {v}" for k, v in f.details.items()
                                                               if v and v != f.value and k.lower() != label.lower())
                                               + ")" if len(f.details) > 1 else "")
                    for f in facts if (f.value or "").strip()))
            else:
                values = list(dict.fromkeys(_day_text(f.value) or (f.value or "").strip() for f in facts
                                            if (f.value or "").strip()))
            if not values:
                continue
            noun = _many(_kind(doc_kind), max(1, len(refs)))
            verb = "give" if len(refs) > 1 else "gives"
            text = f"The {noun} {_join(refs)} {verb} {label.lower()} {_join(values)}".replace("  ", " ")
            self.used.update(f.fact_id for f in facts)
            docs = list(dict.fromkeys(d for f in facts for d in self.copies.get(f.fact_id, [f.document_id])))
            out.append(_Line(re.sub(r"\s+", " ", text), docs,
                             weight=0 if contra & {f.fact_id for f in facts} else 1))
        return out

    def others(self) -> list[_Line]:
        """The person's own established facts that no sentence above covers, in neutral words."""
        out = []
        for f in self.facts:
            if f.fact_id in self.used or f.person_id != self.pid or f.kind in ("field", "person_mention"):
                continue
            label = (f.label or _kind(f.kind)).strip()
            ref = f" {f.counterparty}" if f.counterparty and not f.counterparty.startswith(self.pid) else ""
            if f.value and f.value != self.pid:
                text = f"The {_kind(f.doc_kind)}{ref} gives {label.lower()} {f.value} for {self.name}"
            else:
                text = f"The {_kind(f.doc_kind)}{ref} names {self.name} as {label.lower()}"
            self.used.add(f.fact_id)
            out.append(_Line(text, [f.document_id], weight=2))
        return out

    # -------------------------------------------------- why it is not an error

    def why(self) -> list[str]:
        """Task 63: the deliberate act (a bypassed control first) and where the money or goods went, then what shows
        the person knew (their own words, an interest not declared); the repetition only after those, with the count
        of distinct occurrences (an invoice and its own payment once; entries of different checks are not one)."""
        out = []
        tie = next((self.tie_of[a] for a in self.tie_of), "")
        mine = {f.kind for f in self.facts if f.person_id == self.pid}
        change_fields = " ".join(f.details.get("Field", "") or f.value or "" for f in self.mine("changed_by")).lower()
        acts = []
        other = self.recorded_as()
        if other:
            acts.append(f"recorded the approvals in {_poss(other)} name")
        if "created" in " ".join(f.quote for f in self.mine("changed_by")):
            acts.append("created the records")
        elif "bank" in change_fields:
            acts.append("changed the bank details")
        elif any(c == "count_not_supported" for _, c, _ in self.ledger_findings()):
            acts.append("raised the counted quantity after the count was signed")
        if "entered_by" in mine:
            acts.append("entered the account")
        if {"prepared_by", "approved_by"} <= mine or {"prepared_by", "approval_recorded_by"} <= mine and not other:
            prepared = self.mine("prepared_by")
            n = len({f.document_id for f in prepared})
            # review 4 (carbon): a payment only when one is cited or the document is a payment document; a personal
            # gain alone (a related party's unpaid invoice) is no payment
            paying = bool(self.paid_entries(self.entries)) or \
                any(re.search(r"pay|wire|cheque|remit", f.doc_kind or "") for f in prepared)
            acts.append(f"prepared and approved the {_many('payment' if paying else 'entry', n)}")  # task 46
        elif {"requested_by", "received_by"} <= mine:
            acts.append("requested the orders and accepted the goods")
        elif "overridden_by" in mine:  # task 26
            thing = re.sub(r"\s*overridden by\s*$", "", self.mine("overridden_by")[0].label or "",
                           flags=re.IGNORECASE).strip().lower()
            acts.append(f"overrode the {thing or 'control'}")
        elif "requested_by" in mine and len(self.mine("requested_by")) > 1:
            acts.append("requested each of the orders")
        elif "requested_by" in mine:
            acts.append("requested the order")
        elif not self.gains() and len({f.document_id for f in self.mine("claimed_by")}) > 1:
            acts.append("submitted both claims")
        elif "prepared_by" in mine and not acts:
            prepared = self.mine("prepared_by")
            n = len({f.document_id for f in prepared})
            # review 4 (carbon): a payment only when one is cited or the document is a payment document; a personal
            # gain alone (a related party's unpaid invoice) is no payment
            paying = bool(self.paid_entries(self.entries)) or \
                any(re.search(r"pay|wire|cheque|remit", f.doc_kind or "") for f in prepared)
            acts.append(f"prepared the {_many('payment' if paying else 'entry', n)}")
        elif "approved_by" in mine and not acts:
            approved = self.mine("approved_by")
            kinds = list(dict.fromkeys(_kind(f.doc_kind) for f in approved))
            n = len({f.document_id for f in approved})
            acts.append(f"approved the {_many(kinds[0], n)}" if len(kinds) == 1 else "approved the entries")
        elif "released_by" in mine and not acts:
            acts.append("released the goods")
        where = {"own": "their own account", "household": "an account of their household",
                 "home": "an account at their home address"}.get(tie, "")
        if not where and any(_same(h, self.name) for h in self.account_holders()):
            where = "an account held in their own name"
        went = "the money went to"
        related = next((m for _, c, m in self.ledger_findings() if c == "undisclosed_related_party"), None)
        if not where and related is not None:
            short = self.check_words("undisclosed_related_party", 1).split("company ", 1)[-1]
            if self.paid_entries(e for e, c, _ in self.ledger_findings() if c == "undisclosed_related_party"):
                where = f"a company {short}"
            else:
                went, where = "the supplier is", f"a company {short}"
        home_goods = any(re.search(rf"home address of {re.escape(self.name)}", m.description or "")
                         for _, c, m in self.ledger_findings() if c == "scrapped_stock_issued_out")
        if not where and home_goods:
            went, where = "the goods went to", "their home address"
        act = _join(acts)
        if where == "their home address" and not act:
            where = f"{_poss(self.short)} home address"
        lead = f"{self.name} personally {act}" if " after " in act else f"{self.name} {act} personally"
        if act and where:
            out.append(f"{lead}, and {went} {where}.")
        elif act:
            out.append(f"{lead}.")
        elif where:
            out.append(f"{went[0].upper()}{went[1:]} {where}.")
        instructed = any(INSTRUCTION.search(f.quote or "") or IMPERATIVE.match((f.quote or "").strip())
                         for f in self.messages() if f.person_id == self.pid)
        if getattr(self, "spoke", False) and instructed and not self.gains() and not self.asked:
            out.append(f"{self.name} gave the instruction in writing.")
        elif getattr(self, "spoke", False):
            out.append(f"{self.name} was asked about it {_times(self.asked)} and stood by it each time."
                       if self.asked > 1 else f"{self.name} was asked about it and stood by it." if self.asked
                       else f"{self.name} vouched for it in writing.")
        if related is not None:
            party = re.search(r"of (?P<entity>[^;]+?), who is", related.description or "")
            if party:
                out.append(f"{self.name} made no timely declaration of the interest in {party.group('entity').strip()}.")
        repeat = self.repeated()
        if repeat:  # task 54: the count and the period are said once, by the repetition itself
            return (out[:2] + [repeat]) if out else [repeat]
        if not out:  # task 63: a repetition alone says nothing about intent
            return out
        times = len(self.entries)
        groups = self.check_groups(list(self.entries))
        if times > 1 and self.ledger is not None:  # task 46: an invoice and its own payment happened once
            rows = self.ledger.rows(self.entries)
            times -= len(_paid_pairs(rows, {e: _entry_kind(r) for e, r in rows.items()})[1])
        if times > 1 and len(groups) == 1:  # task 63: entries of different checks are not one thing repeated
            days = []
            if self.ledger is not None:
                days = [str(r.get("posting_date", ""))[:10] for r in self.ledger.rows(self.entries).values()]
            days = sorted(d for d in days if _day_text(d))
            span = f" between {_day_text(days[0])} and {_day_text(days[-1])}" if len(days) > 1 and days[0] != days[-1] \
                else ""
            out.append(f"It happened {_times(times)}{span}.")
        return out[:3]

    def account_holders(self) -> list[str]:
        """The names the held account-holder records give for the accounts paid."""
        accounts = set(self.accounts())
        return [_after_colon(f.quote) for f in self.facts if f.kind == "account_holder"
                and _acct_of(f.counterparty) in accounts and not NOT_A_NAME.search(_after_colon(f.quote))]

    def repeated(self) -> str:
        """Task 54: route-B knowledge by repetition (gate, task 49): the person's own act on N contradicted entries,
        each on its own document; the count, the period and up to three of those documents."""
        for c in self.cases:
            for comp in c.components:
                m = OWN_ACT_REPEAT.search(comp.summary or "") if (comp.name, comp.route) == ("knowledge", "repetition") \
                    else None
                if not m:
                    continue
                acts = [f for fs in self.held.values() for f in fs if f.fact_id in set(comp.fact_ids)]
                kinds = list(dict.fromkeys(REPEAT_VERB.get(f.kind, "") for f in acts))
                verb = kinds[0] if len(kinds) == 1 and kinds[0] else "made or instructed"
                days: list[str] = []
                if self.ledger is not None and comp.scheme_entry_ids:
                    days = [str(r.get("posting_date", ""))[:10] for r in self.ledger.rows(comp.scheme_entry_ids).values()]
                days = sorted(d for d in days if _day_text(d)) or sorted(
                    (f.date or "")[:10] for f in acts if _day_text((f.date or "")[:10]))
                span = f" between {_day_text(days[0])} and {_day_text(days[-1])}" if len(days) > 1 and \
                    days[0] != days[-1] else f" on {_day_text(days[0])}" if days else ""
                docs = [d for d in dict.fromkeys(comp.document_ids) if d in self.allowed][:3]
                return (f"{self.name} {verb} each of the {m.group(1)} contradicted entries{span}, each on its own "
                        f"document" + (f" [{', '.join(docs)}]" if docs else "") + ".")
        return ""

    # -------------------------------------------------- the entries

    def entry_clause(self, entry: str, reason: str, docs: set[str]) -> str:
        """What the entry is, from the ledger (an invoice, a payment, a payroll entry, an expense claim; otherwise
        "the entry for <party>"), with a document of that entry itself, never one of another entry."""
        row = (self.ledger.rows([entry]).get(entry) if self.ledger is not None else None) or {}
        number = str(row.get("document_number") or "").strip()
        memo = str(row.get("memo") or "")
        kind = _entry_kind(row)
        amount = _money(row.get("amount"))
        day = _day_text(row.get("posting_date"))
        statement = next((f for f in self.facts if f.kind == "bank_account" and f.doc_kind == "bank_statement"
                          and f.details.get("Journal entry") == entry), None)
        party = self.entry_party(entry, reason, memo, statement)
        self.entry_doc = self.entry_document(entry, number, statement)
        cite = ""  # the entry's own document is cited by the caller, within the document limit
        if kind == "payroll":
            person = next((self.who(f.person_id) for f in self.by_ref.get(number, []) if f.doc_kind == "payslip"
                           and f.person_id), "") or party
            return f"the payroll entry of {amount} for {person}" + (f" on {day}" if day else "") + cite
        if kind == "claim":  # task 46: the claimant the claim form names, else the employee number in the memo
            claimant = next((self.who(f.person_id) for f in self.by_ref.get(number, []) if number
                             and f.doc_kind == "claim_form" and f.kind == "claimed_by" and f.person_id), "")
            staff = re.search(r"\bemployee (\d+)\b", memo)
            claimant = claimant or next((self.who(p.person_id) for p in self.people.persons() if staff
                                         and p.employee_no == staff.group(1) and p.person_id != self.pid), "")
            return f"the expense claim {number} of {claimant or self.name} for {amount}{cite}"
        if kind == "invoice":
            return f"the invoice {number} of {party} for {amount}{cite}" if party else \
                f"the invoice {number} for {amount}{cite}"
        if kind == "payment":
            return f"the payment of {amount} to {party}" + (f" on {day}" if day else "") + cite if party else \
                f"the payment of {amount}" + (f" on {day}" if day else "") + cite
        if kind == "sale":
            customer = re.match(r"^(.+?) inv\b", memo)
            to = f" to {customer.group(1).strip()}" if customer else ""
            return f"the sales invoice {number}{to} for {amount}" + (f", booked on {day}" if day else "")
        if kind == "credit":
            return f"the credit note {number} for {amount}" + (f", booked on {day}" if day else "")
        if row and not kind and amount and str(row.get("document_number") or "").lower().startswith("not applicable"):
            # task 50: a manual journal: what the ledger says it is
            return f"the journal entry of {amount}" + (f" on {day}" if day else "") + (f" ('{memo.strip()}')" if memo.strip()
                                                                                        else "")
        if statement is not None and not row:
            d = statement.details
            paid = _money(d.get("Paid out") or d.get("Paid in"))
            when = _day_text(d.get("Date") or statement.date)
            return f"the payment of {paid} to {party or _acct_of(statement.value)}" + (f" on {when}" if when else "") \
                + cite
        return f"the entry for {party}{cite}" if party else f"the entry{cite}"

    def entry_party(self, entry: str, reason: str, memo: str, statement: Fact | None) -> str:
        m = REASON_PAYS.match(reason.strip())
        if m and m.group(4):
            party = m.group(4)
            if party in self.names:
                return self.who(party)
            named = next((c.hypothesis.subject_name for c in self.cases if _same(c.hypothesis.subject_name, party)), "")
            if named:
                return named
        if statement is not None and statement.details.get("Counterparty"):
            return self.named(statement.details["Counterparty"])
        if m:
            payee = next((self.payee(f) for f in self.payments() if f.document_id == m.group(2)), "")
            if payee:
                return payee
        lead = re.match(r"^(?:AP pymt - )?(.+?) inv\b", memo)
        if lead:
            return lead.group(1).strip()
        return self.case.hypothesis.subject_name or ""

    def entry_document(self, entry: str, number: str, statement: Fact | None) -> str:
        """A held document of this entry: the one whose own reference is the entry's document number, else its bank
        statement row, else a document requested for this entry alone."""
        order = ("supplier_invoice", "wire_instruction", "payment_instruction", "payslip", "claim_form",
                 "journal_voucher", "bank_statement")
        def rank(doc: str, kind: str) -> tuple:
            return (order.index(kind) if kind in order else len(order), self.doc_rank(doc))
        if re.search(r"\d", number):  # task 46: never a placeholder ("-", "N/A"); this entry's own document first
            held = [f for f in self.by_ref.get(number, []) if f.document_id in self.allowed]
            mine = [f for f in held if entry in f.entry_ids] or [f for f in held if f.doc_kind in order]
            own = sorted({(f.document_id, f.doc_kind) for f in mine}, key=lambda dk: rank(*dk))
            if own:
                return own[0][0]
        if statement is not None and statement.document_id in self.allowed:
            return statement.document_id
        alone = sorted({(f.document_id, f.doc_kind) for f in self.alone.get(entry, []) if f.doc_kind in order
                        and f.document_id in self.allowed},
                       key=lambda dk: rank(*dk))
        return alone[0][0] if alone else ""

    def controls(self) -> list[str]:
        """Task 63: the controls the person's own facts show bypassed (self-approval, an approval recorded in another's
        name, a duplicate check or billing release overridden, an account keyed manually, a count changed after it was
        signed), in that order; [] when no fact shows one."""
        out = []
        acts = [f for f in self.facts if f.person_id == self.pid]
        kinds = {f.kind for f in acts}
        prepared = {f.document_id for f in acts if f.kind == "prepared_by"}
        if prepared & {f.document_id for f in acts if f.kind == "approved_by"}:
            out.append("self-approval")
        other = self.recorded_as()
        if other:
            out.append(f"approval recorded in {_poss(other)} name")
        elif "approval_recorded_by" in kinds:
            out.append("approval recorded by the person themselves")
        for f in (f for f in acts if f.kind == "overridden_by"):
            thing = re.sub(r"\s*overridden by\s*$", "", f.label or "", flags=re.IGNORECASE).strip().lower()
            out.append(f"{thing or 'control'} overridden")
        if any(f.kind == "entered_by" and re.search(r"manual|keyed", f.label or "", re.IGNORECASE) for f in acts):
            out.append("payee account keyed manually")
        if any(c == "count_not_supported" for _, c, _ in self.ledger_findings()):
            out.append("count changed after it was signed")
        return list(dict.fromkeys(out))

    def recorded_as(self) -> str:
        """Task 63: the other person in whose name the person recorded an approval (a change-log row), or ''."""
        for f in self.mine("changed_by"):
            if (f.details.get("Field") or f.value) != "approval":
                continue
            for pid in re.findall(PARTY_ID, f.details.get("New value", "") or f.quote or ""):
                if pid != self.pid and pid in self.names:
                    return self.names[pid]
        return ""

    def documented(self, entries: list[str]) -> tuple[object, str, str, int] | None:
        """Task 63 (review 4): (total, what it is over, period, cited entries without a readable ledger amount) of
        `entries`. The total is the sum of the distinct obligations cited: an invoice and the payment that settles it
        once, a second booking of the same invoice as a second obligation, an entry that moves no money (a sale, a
        journal) by its absolute amount; a credit note is named with its amount and not added (nor netted)."""
        from decimal import Decimal, InvalidOperation

        if self.ledger is None or not entries:
            return None
        found = self.ledger.rows(entries)
        amounts = {}
        for e in dict.fromkeys(entries):
            r = found.get(e)
            try:
                a = abs(Decimal(str((r or {}).get("amount")).replace(",", "")))
            except (InvalidOperation, ValueError):
                continue
            if a.is_finite():
                amounts[e] = a
        missing = len(dict.fromkeys(entries)) - len(amounts)
        rows = {e: found[e] for e in amounts}
        if not rows:
            return None
        kinds = {e: _entry_kind(r) for e, r in rows.items()}
        paid, paying = _paid_pairs(rows, kinds)
        credits = [e for e in rows if kinds[e] == "credit"]
        total = sum(a for e, a in amounts.items() if e not in paid and e not in credits)
        names = {"invoice": "invoice", "payment": "payment", "payroll": "payroll entry", "claim": "expense claim",
                 "sale": "sales invoice"}
        count: dict[str, int] = {}
        for e, k in kinds.items():
            if k == "credit":
                continue
            noun = names.get(k) or ("journal entry" if str(rows[e].get("document_number") or "").lower()
                                    .startswith("not applicable") else "entry")
            count[noun] = count.get(noun, 0) + 1
        parts = []
        if paid:
            n = len(paid)
            pays = "their payments" if len(paying) > 1 else "their payment" if n > 1 else "its payment"
            parts.append(f"{n} {_many('invoice', n)} and {pays}")
            count["invoice"] = count.get("invoice", 0) - n
            count["payment"] = count.get("payment", 0) - len(paying)
        parts += [f"{n} {_many(noun, n) if noun != 'entry' else ('entry' if n == 1 else 'entries')}"
                  for noun, n in count.items() if n > 0]
        over = _join(parts)
        if credits:
            amount = sum(amounts[e] for e in credits)
            over += f"{', plus ' if over else ''}{len(credits)} {_many('credit note', len(credits))} of {amount:,.2f} " \
                    f"that {'is' if len(credits) == 1 else 'are'} not added"
        days = [str(r.get("posting_date") or "") for r in rows.values()]
        return total, over, _span(days).strip(), missing

    def scale_line(self, further: list[str]) -> str:
        """Task 63: directly under the opening, how large the case is, from the numbers it already has: the documented
        amount over the cited entries and their period, the further ledger entries of the same pattern (not examined),
        the person's role and the control a fact shows bypassed."""
        from decimal import Decimal, InvalidOperation

        parts = []
        found = self.documented(self.entries)
        claims = [f for f in self.mine("amount") if f.doc_kind == "claim_form"]
        receipts = [f for f in self.facts if f.kind == "amount" and f.doc_kind == "expense_receipt"]
        if found:
            total, over, span, missing = found
            rows = self.ledger.rows(self.entries)
            if len(rows) == 1 and len(claims) == 1 and len(receipts) == 1 and \
                    {_entry_kind(r) for r in rows.values()} == {"claim"}:
                try:
                    excess = Decimal(claims[0].value) - Decimal(receipts[0].value)
                except (InvalidOperation, TypeError):
                    excess = Decimal(0)
                if excess > 0:
                    number = next(iter(rows.values())).get("document_number") or ""
                    parts.append(f"{excess:,.2f} claimed above the receipt, on expense claim {number} of {total:,.2f}"
                                 + (f" {span}" if span else ""))
            if not parts:
                parts.append(f"{total:,.2f} documented over {over}" + (f" {span}" if span else ""))
            if missing:  # review 4: said, never dropped silently
                parts.append(f"the amount of {missing} further cited {'entry is' if missing == 1 else 'entries are'} "
                             "not available")
        elif self.entries:
            n = len(self.entries)
            parts.append(f"{n} {'entry' if n == 1 else 'entries'} cited, "
                         f"{'its amount' if n == 1 else 'their amounts'} not available" if self.ledger is not None
                         else f"{n} {'entry' if n == 1 else 'entries'} cited")
        more = [e for e in further if e not in self.entries]
        extra = self.documented(more) if more else None
        if more:
            n = len(more)
            parts.append(f"the ledger has {n} further {'entry' if n == 1 else 'entries'} of the same pattern, "
                         + (f"{extra[0]:,.2f} in all, " if extra else "") + "whose documents were not examined")
        if self.title:
            parts.append(f"role: {self.title}")
        bypassed = self.controls()
        if bypassed:
            parts.append(f"control bypassed: {_join(bypassed)}")
        return "Scale: " + "; ".join(parts) + "." if parts else ""

    def amount_line(self) -> str:
        """The documented total of the cited entries that represent money leaving (an invoice and its own payment
        once), or for an overclaim the excess and the claim total; '' when the ledger amounts cannot be read."""
        from decimal import Decimal, InvalidOperation

        if self.ledger is None or not self.entries:
            return ""
        rows = self.ledger.rows(self.entries)
        if len(rows) != len(set(self.entries)):
            return ""
        try:
            amounts = {e: Decimal(str(r.get("amount")).replace(",", "")) for e, r in rows.items()}
        except (InvalidOperation, ValueError):
            return ""
        kinds = {e: _entry_kind(r) for e, r in rows.items()}
        if not all(kinds.values()) or not all(a.is_finite() for a in amounts.values()):
            return ""
        if set(kinds.values()) - {"invoice", "payment", "payroll", "claim"}:
            return ""  # task 26: sales and credit notes move no money out; no amount line
        days = [str(r.get("posting_date") or "") for r in rows.values()]
        if set(kinds.values()) == {"claim"}:
            return ""  # task 63: a claim's total and its excess over the receipt are the scale line's
        paid, paying = _paid_pairs(rows, kinds)
        amounts = {e: abs(a) for e, a in amounts.items()}
        total = sum(a for e, a in amounts.items() if e not in paid)
        count = {k: sum(1 for v in kinds.values() if v == k) for k in ("invoice", "payment", "payroll", "claim")}
        parts = []
        if paid:  # task 46: one payment can pay several cited invoices (a batch): count each side as it is
            n = len(paid)
            pays = "their payments" if len(paying) > 1 else "their payment" if n > 1 else "its payment"
            parts.append(f"{n} {_many('invoice', n)} and {pays}")
        if count["invoice"] - len(paid):
            parts.append(f"{count['invoice'] - len(paid)} {_many('invoice', count['invoice'] - len(paid))}")
        if count["payment"] - len(paying):
            parts.append(f"{count['payment'] - len(paying)} {_many('payment', count['payment'] - len(paying))}")
        if count["payroll"]:
            parts.append(f"{count['payroll']} {_many('payroll entry', count['payroll'])}")
        if count["claim"]:
            parts.append(f"{count['claim']} {_many('expense claim', count['claim'])}")
        line = f"Amount: {total:,.2f} documented over {_join(parts)}{_span(days)}."
        groups = self.check_groups(list(rows))  # task 50: entries of different checks are not one scheme's total
        if len(groups) > 1 and all(groups):  # task 63: the total is the scale line's; this line only splits it
            # review 4: an invoice and the payment that settles it are one amount, counted at the invoice (the
            # obligation each check is about); the split must sum to the Scale amount, or it is not printed
            parts, split = [], Decimal(0)
            for checks, es in groups.items():
                part = sum(amounts[e] for e in es if e not in paying)
                split += part
                tails = self.entry_tails(next((e for e in es if e not in paying), es[0]))
                parts.append(f"{part:,.2f} ({_join(es)}) " + (_join(tails) if tails else "the rest"))
            found = self.documented(list(rows))
            if found is None or found[0] != split:
                return ""
            return "Of the amount: " + "; ".join(parts) + "."
        return ""

    def check_groups(self, entries: list[str]) -> dict[tuple, list[str]]:
        """Review 4: the cited entries by the ledger checks that found them (an invoice and its payment under one
        check are one group, whatever "billed" or "paid" their phrases say)."""
        groups: dict[tuple, list[str]] = {}
        for e in entries:
            key = tuple(dict.fromkeys(c for x, c, _ in self.ledger_findings() if x == e))
            groups.setdefault(key, []).append(e)
        return groups

    def motive_lines(self) -> list[_Line]:
        """A documented target the cited entries were needed to reach (route B), cited by its records path and row
        when the case's reference carries one; no brackets otherwise."""
        out = []
        for c in self.cases:
            for comp in c.components:
                if comp.name != "motive" or getattr(comp, "route", "") != "target_motive":
                    continue
                m = re.match(r"^.+? certifies, is measured by or paid on (?P<what>.+?); without the contradicted "
                             r"entries the threshold would have been missed \((?P<ref>[^;)]*)", comp.summary or "")
                if not m:
                    continue
                ref = re.match(r"^(?P<path>[\w./-]+\.\w+)(?:\s+(?P<where>.+))?$", m.group("ref").strip())
                where = (ref.group("where") or "").split(":")[0].strip() if ref else ""  # "line 6", not the row's cells
                held = re.match(r"^(doc-[0-9a-f]+)__", ref.group("path")) if ref else None
                # task 46: a statement held as a document (documents/<doc_id>__<name>) is cited by its document ID
                docs = [held.group(1)] if held and held.group(1) in self.allowed else []
                records = f"{ref.group('path')} {where}".strip() if ref and not held else ""
                out.append(_Line(f"{self.name} is measured against {m.group('what')}; without the "
                                 f"cited entries the threshold would have been missed", docs, records=records))
        return out

    # -------------------------------------------------- who is not to blame

    def not_to_blame(self, around: list[CaseFile], body: str, short: bool) -> str:
        verdicts = self.verdicts(around)  # task 37: never clear an accomplice candidate or a person not examined
        if verdicts is not None:
            around = [o for o in around if verdicts.get(o.person_id, {}).get("classification", "cleared") == "cleared"]
        keyed, approved, changed = [], [], []
        for other in around:
            if other.person_id == self.pid or other.status not in ("open", "cleared"):
                continue
            roles = {r.role for r in other.roles}
            who = self.who(other.person_id) if other.person_id in self.names else other.person_name or other.person_id
            if "preparer" in roles:
                keyed.append(who)
            elif "approver" in roles:
                approved.append(who)
            elif "changed_master_data" in roles:
                changed.append(who)
        keyed, approved = list(dict.fromkeys(keyed)), [a for a in dict.fromkeys(approved) if a not in keyed]
        changed = [c for c in dict.fromkeys(changed) if c not in keyed and c not in approved]
        out = []
        trap, trapped = self.trap(approved)
        if trap:
            out.append(trap)
            approved = [a for a in approved if a != trapped]
        cleared = self.cleared(around, body)
        base: dict[str, str] = {}  # task 63: plain reason -> the reason it was written from (one group, one reason)
        if verdicts is not None:  # task 37: the others only with the reason the documents give, never "their job"
            for pid, row in sorted(verdicts.items()):
                who = self.who(pid) if pid in self.names else row.get("name") or pid
                if row["classification"] == "cleared" and row.get("source") != "gate" and row.get("reason") \
                        and row.get("source") and who != trapped:  # task 50: a cleared reason is always cited
                    reason = self.plain_reason(pid, row["reason"], row["source"])
                    if not reason:  # task 63: a reason the documents do not let us say unambiguously is left out
                        continue
                    base.setdefault(reason, row["reason"])
                    names, source = cleared.setdefault(reason, ([], row["source"]))
                    new = [x for x in row["source"].split(", ") if x not in source.split(", ")]
                    if new:  # each person's own source, not only the first one's
                        cleared[reason] = (names, ", ".join([source, *new]))
                    if who not in names:
                        names.append(who)
            keyed, approved, changed = [], [], []
        cleared = {k: v for k, v in cleared.items() if v[1]}  # task 50: no citation, no clearing sentence
        printed, first = 0, None
        for because, (names, source) in cleared.items():
            # task 57: named, never "and N others"; else the group is left out. Task 63: people cleared by one reason,
            # each said with their own order or record, stay together (at most two)
            if short and (len(names) > 2 or printed >= 2 or printed and (first is None or base.get(because) != first)):
                continue
            first = base.get(because) if not printed else first
            printed += 1
            sep = " " if ACT_START.match(because) else ": "  # task 63: "X approved within ...", "X: the stores log ..."
            out.append(f"{_join(names)}{sep}{because}" + (f" [{source}]." if source else "."))
        named = {n for names, _ in cleared.values() for n in names}
        keyed, approved, changed = ([n for n in group if n not in named] for group in (keyed, approved, changed))
        if short:  # the detail goes first: one name per group and no look-alike
            keyed, approved, changed = keyed[:1], approved[:1], changed[:1]
        parts = []
        if keyed:
            parts.append(f"{_join(keyed[:3])} keyed the entries as their job")
        if approved:
            parts.append(f"{_join(approved[:3])} approved {'them' if keyed else 'the entries'} in the ordinary chain")
        if changed:
            parts.append(f"{_join(changed[:2])} updated the staff records as their job")
        holders = [h for h, _ in self.holder_of.values() if not _same(h, self.name)]
        if verdicts is not None:  # task 50: never "only holds the account" for staff examined as other than cleared
            staff = {p.person_id: p.name for p in self.people.persons()}
            holders = [h for h in holders if not any(_same(staff.get(pid, ""), h) and row["classification"] != "cleared"
                                                     for pid, row in verdicts.items())]
        if parts:
            people = "any of them" if len(keyed + approved + changed) > 1 else "them"
            if self.gains():
                what = "the payments" if self.paid_entries(self.entries) or self.payments() else "them"
                out.append(_join(parts) + f"; no document shows {people} arranging {what}.")
            else:  # task 26: no money moved to anyone; what clears them is that they did not make or ask for it
                out.append(_join(parts) + f"; no document shows {people} making or instructing them.")
        if holders:  # task 63: the holder did receive the money; what no document shows is that they knew
            out.append(f"{holders[0]} only holds the account; no document shows them arranging the payments or "
                       f"knowing of them.")
        look = "" if short else self.look_alike(around, body)
        if look:
            out.append(look)
        return " ".join(out)

    def plain_reason(self, pid: str, reason: str, source: str) -> str:
        """Task 63: a clearing reason as what the person did, in plain words: "updated the bank details of X on X's
        written request of 28 Feb 2025", "logged the delivery on order PO-1 for stores on 3 Jun 2025"; '' when the
        documents do not say what the person did or which delivery it was (the clearing is then left out)."""
        docs = [d for d in source.split(", ") if d]
        asked = re.match(r"^acted on (?P<who>.+?)'s written request(?: of (?P<day>[\w-]+))?$", reason.strip())
        if asked:
            # review 4: only an act the clearing's own cited documents show (never one from another held document)
            acts = sorted((f for d in docs for f in self.held.get(d, []) if f.person_id == pid
                           and f.kind in ("changed_by", "entered_by", "prepared_by", "approved_by")),
                          key=lambda f: ((f.date or "")[:16], f.fact_id))
            day = _day_text(asked.group("day") or "")
            did = ""
            for f in acts:
                d = dict(f.details)
                cells = [c.strip() for c in f.quote.split("|")]
                if not d and len(cells) == 7:
                    d = {"Record": cells[2], "Field": cells[4]}
                field = (d.get("Field") or f.value or "").lower()
                record = self.who(d.get("Record") or f.counterparty or "")
                record = re.sub(rf"\s*\({PARTY_ID}\)", "", record)
                record = "" if re.fullmatch(PARTY_ID, record) else record  # an id with no name is no one to name
                if f.kind == "changed_by" and "bank" in field:
                    what = "expense bank details" if "expense" in field else "bank details"
                    did = f"updated the {what}" + (f" of {record}" if record else " on a staff record")
                elif f.kind == "changed_by" and field and record:
                    did = f"updated the {field.replace('_', ' ')} of {record}"
                elif f.kind in ("entered_by", "prepared_by") and f.counterparty:
                    did = f"{'keyed' if f.kind == 'entered_by' else 'prepared'} the {_kind(f.doc_kind)} {f.counterparty}"
                if did:
                    break
            if not did:
                return ""
            asker = re.sub(rf"\s*\({PARTY_ID}\)", "", asked.group("who")).strip()
            if asker in did:  # "... of Emil K. Merwood on Merwood's written request"
                asker = _surname(asker)
            return f"{did} on {_poss(asker)} written request" + (f" of {day}" if day else "")
        if reason.strip() == "logged the delivery for stores":
            logs = [f for d in docs for f in self.held.get(d, []) if f.person_id == pid and f.kind == "logged_by"]
            refs = list(dict.fromkeys(f.counterparty for f in logs if f.counterparty))
            days = _days((f.date or "")[:10] for f in logs)
            if not refs:
                return ""
            return f"logged the delivery on {_many('order', len(refs))} {_join(refs)} for stores" + \
                (f" on {days}" if days else "")
        within = re.fullmatch(r"approved within (?P<where>.+) \((?P<limit>no limit|[\d,]+(?:\.\d+)?)\)", reason.strip())
        if within:  # task 74: only for the entries of this text the person approved, each amount within the limit
            approved = self.approved_entries(pid)
            limit = None if within.group("limit") == "no limit" else _decimal(within.group("limit"))
            if not approved or (limit is None and within.group("limit") != "no limit"):
                return ""
            for entry in approved:
                amounts = self.entry_amounts(entry)
                if not amounts or (limit is not None and max(amounts) > limit):
                    return ""
            return f"approved the {_many('entry', len(approved))} {_join(approved)} within {within.group('where')} " \
                   f"({within.group('limit')})"
        return reason

    def approved_entries(self, pid: str) -> list[str]:
        """Task 74: the entries of this text `pid` approved, by a held approval or the ledger's approver."""
        held = {e for fs in self.held.values() for f in fs if f.kind == "approved_by" and f.person_id == pid
                for e in f.entry_ids}
        rows = self.ledger.rows(self.entries) if self.ledger is not None else {}
        return [e for e in self.entries if e in held or str((rows.get(e) or {}).get("approver_id") or "") == pid]

    def entry_amounts(self, entry: str) -> list:
        """Task 74: every amount of the entry its held documents (amount labels as the examination reads them, never a
        contract value or a limit) and its ledger line give (none: nothing to compare)."""
        from auditclue.accomplices import AMOUNT_LABEL, LIMIT_LABEL

        values = [f.value for fs in self.held.values() for f in fs if f.kind == "amount" and entry in f.entry_ids
                  and not f.details and AMOUNT_LABEL.search(f.label or "") and not LIMIT_LABEL.search(f.label or "")
                  and f.doc_kind != "personnel_file"]
        row = (self.ledger.rows([entry]).get(entry) if self.ledger is not None else None) or {}
        values.append(row.get("amount"))
        return [abs(v) for v in map(_decimal, values) if v is not None]

    def verdicts(self, around: list[CaseFile] = ()) -> dict[str, dict] | None:
        """Task 37 (`auditclue.accomplices`): person -> the strictest verdict of the pair examination on these cases
        and the primaries around them (accomplice_candidate, then not_examined, then cleared); None when none ran."""
        examined = [c for c in [*self.cases, *around] if getattr(c, "accomplices", None) is not None]
        if not examined:
            return None
        rows = [r for c in examined for r in c.accomplices]
        rank = {"cleared": 0, "not_examined": 1, "accomplice_candidate": 2}
        out: dict[str, dict] = {}
        for r in rows:
            if r["person_id"] not in out or rank[r["classification"]] > rank[out[r["person_id"]]["classification"]]:
                out[r["person_id"]] = r
        return out

    def pair(self) -> list[_Line]:
        """Task 37: an accomplice candidate's own act, the record contradicting it, and the person they acted with."""
        link = getattr(self.case, "accomplice_of", None) or {}
        return [_Line(link["sentence"], list(link.get("document_ids") or [])[:3])] if link.get("sentence") else []

    def booked(self, pid: str, entries: Iterable[str]) -> tuple[str, list[str], str, dict[str, str]]:
        """Task 54: how `pid` booked `entries` by their own act on a held document: (verb, the entries they acted on,
        the noun for them, entry -> the document of the act)."""
        entries = list(dict.fromkeys(entries))
        acts = sorted((f for fs in self.held.values() for f in fs if f.person_id == pid and f.kind in BOOKING_VERB
                       and set(f.entry_ids) & set(entries) and f.document_id in self.allowed),
                      key=lambda f: (list(BOOKING_VERB).index(f.kind), self.doc_rank(f.document_id), f.fact_id))
        verb = BOOKING_VERB[acts[0].kind] if acts else "booked"
        doc_of: dict[str, str] = {}
        for f in acts:
            for e in f.entry_ids:
                doc_of.setdefault(e, f.document_id)
        acted = [e for e in entries if e in doc_of] or entries
        noun = "journal entry" if acts and all(f.doc_kind == "journal_voucher" for f in acts) else "entry"
        return verb, acted, noun, doc_of

    def instruction_cite(self, boss: str, acted: list[str], doc_of: dict[str, str], extra: Iterable[str] = (),
                         limit: int = 4) -> list[str]:
        """Task 54: the superior's written instruction and the booking document, entry by entry (instruction first)."""
        said = sorted((f for fs in self.held.values() for f in fs if f.person_id == boss and f.kind in WORD_KINDS
                       and f.document_id in self.allowed),
                      key=lambda f: ((f.date or "")[:16], self.doc_rank(f.document_id), f.fact_id))
        out: list[str] = []
        for e in acted:
            out += [f.document_id for f in said if e in f.entry_ids][:1] + ([doc_of[e]] if e in doc_of else [])
        out += [d for d in extra if d in self.allowed]
        return list(dict.fromkeys(out))[:limit]

    def instructed(self) -> list[_Line]:
        """Task 54: for the superior (the primary), each accomplice candidate who booked the contradicted entry on their
        written instruction (`accomplices` rows of kind instructed_preparer)."""
        if getattr(self.case, "accomplice_of", None):
            return []
        out, seen = [], set()
        for c in self.cases:
            for row in getattr(c, "accomplices", None) or []:
                if row.get("kind") != "instructed_preparer" or row.get("classification") != "accomplice_candidate" \
                        or row["person_id"] in seen:
                    continue
                seen.add(row["person_id"])
                found = row.get("contradiction") or {}
                verb, acted, noun, doc_of = self.booked(row["person_id"], found.get("entry_ids") or self.entries)
                docs = self.instruction_cite(self.pid, acted, doc_of, found.get("document_ids") or ())
                out.append(_Line(f"{self.who(row['person_id'])} {verb} the {_many(noun, len(acted))} {_join(acted)} "
                                 f"on {_poss(self.name)} written instruction", docs))
        return out

    def cleared(self, around: list[CaseFile], body: str) -> dict[str, tuple[list[str], str]]:
        """People around the case whom the gate cleared with a documented reason (a valid delegation, an outside
        owner, a passive holder, a clerk who keyed on request): reason -> (names, source). Declared interests are
        the look-alike sentence instead. Only for cases whose subject the text names."""
        out: dict[str, tuple[list[str], str]] = {}
        for other in around:
            subject = other.hypothesis.subject_name or other.hypothesis.subject_id
            if other.person_id == self.pid or other.status != "cleared" or not subject or subject not in body:
                continue
            for c in other.counter:
                if not c.clears or c.answered_by or not c.because or c.kind in ("declared_interest", "outside_owner"):
                    continue  # task 57: the outside-owner reason is about the supplier's owners, not about this person
                because = c.because.strip().rstrip(".")
                who = self.who(other.person_id) if other.person_id in self.names else other.person_name
                names, source = out.setdefault(because, ([], self.source_of(c)))
                if who not in names:
                    names.append(who)
                break  # one reason per person
        return out

    def source_of(self, c) -> str:
        """Where a clearing fact stands: its document (when it can be listed) or its records-zip path and row."""
        ref = c.ref or {}
        path, row = str(ref.get("file") or ""), ref.get("row")
        if ref.get("type") == "row" and "/" in path and re.fullmatch(r"[\w./-]+\.\w+", path):
            return f"{path} row {row}" if row else path
        docs = [ref.get("document_id")] if ref.get("document_id") else []
        docs += [self.doc_of_fact[i] for i in c.fact_ids if i in self.doc_of_fact]
        docs = [d for d in dict.fromkeys(docs) if d in self.allowed]
        return ", ".join(docs[:2])

    def trap(self, approved: list[str]) -> tuple[str, str]:
        """An approver whose name the person put on the approvals themselves (a change-log row)."""
        rows = [f for f in self.mine("changed_by") if (f.details.get("Field") or f.value) == "approval"]
        for who in approved:
            pid = PARTY_REF.match(who).group("id") if PARTY_REF.match(who) else ""
            hits = [f for f in rows
                    if pid and re.search(rf"\b{re.escape(pid)}\b", f.details.get("New value", "") or f.quote)]
            if hits:
                name = PARTY_REF.match(who).group("name")
                return (f"{_poss(name)} name is on the approvals, but the change log shows {self.name} recorded them "
                        f"[{', '.join(self.docs(hits))}].", who)
        return "", ""

    def look_alike(self, around: list[CaseFile], body: str) -> str:
        """The innocent version that was checked and excluded: a declared interest on the register."""
        for other in around:
            if other.person_id == self.pid:
                continue
            for c in other.counter:
                subject = other.hypothesis.subject_name or other.hypothesis.subject_id
                if c.kind != "declared_interest" or not c.clears or not subject or subject not in body:
                    continue
                ref = c.ref or {}
                day = _day_text(ref.get("filed_on"))
                on = f" on {day}" if day else ""
                who = self.who(other.person_id) if other.person_id in self.names else other.person_name
                text = f"{who} also has an interest in {subject}, but declared it on the disclosures register{on}"
                path, row = str(ref.get("file") or ""), ref.get("row")
                if ref.get("type") == "row" and "/" in path and re.fullmatch(r"[\w./-]+\.\w+", path):
                    return f"{text} [{path}" + (f" row {row}]." if row else "].")
                if ref.get("type") == "document" and ref.get("document_id") in self.allowed:
                    return f"{text} [{ref['document_id']}]."
                return f"{text}" + (f" (row {row})." if row else ".")
        return ""

    # -------------------------------------------------- task 50: contradictions the ledger shows

    def ledger_findings(self) -> list[tuple[str, str, object]]:
        """(entry, check, mismatch) for each cited entry whose contradiction is a LEDGER_CHECKS finding naming this
        person (a contradiction component of that check ties the entry); in the order of the cited entries. A count
        finding counts only when this person raised the count (not when they signed it)."""
        if not hasattr(self, "_ledger_findings"):
            tied = {(e, comp.route) for c in self.cases for comp in c.components if comp.name == "contradiction"
                    for e in component_entries(comp)}
            out = []
            for e in self.entries:
                for c in self.cases:
                    for m in c.hypothesis.mismatches:
                        if m.check in LEDGER_CHECKS and self.pid in m.persons and e in m.entry_ids \
                                and (e, m.check) in tied and (m.check != "count_not_supported" or any(
                                    "raised" in r for r in m.person_roles.get(self.pid, []))):
                            if not any(x[1] == m.check and x[2] is m for x in out if x[0] == e):
                                out.append((e, m.check, m))
            self._ledger_findings = out
        return self._ledger_findings

    def paid_entries(self, entries: Iterable[str]) -> set[str]:
        """Task 63: the cited entries that are payments (a payment or payroll entry in the ledger): only for these is
        money said to be paid; an invoice is billed."""
        if self.ledger is None:
            return set()
        rows = self.ledger.rows([e for e in entries if e in self.entries])
        return {e for e, r in rows.items() if _entry_kind(r) in ("payment", "payroll")}

    def check_words(self, check: str, which: int, entry: str = "") -> str:
        """The opening phrase (0) or the entry phrase (1) of a LEDGER_CHECKS check, with the related party named.
        Task 63: "paid" only where a payment entry is cited (the check's entries for the opening, `entry` for its
        phrase); otherwise "billed"."""
        text = LEDGER_CHECKS[check][which]
        on = [entry] if which == 1 and entry else [e for e, c, _ in self.ledger_findings() if c == check]
        if not self.paid_entries(on):
            text = text.replace("billed and paid a second time", "billed a second time") \
                .replace("had the company pay {party}", "had the company buy from {party}") \
                .replace("paid to a company {short}", "billed by a company {short}")
        if "{" in text:
            m = next((RELATED_OWNER.search(x.description) for _, c, x in self.ledger_findings() if c == check), None)
            party = m.group("entity").strip() if m else (self.case.hypothesis.subject_name or "the payee")
            rel = re.search(r"listed as (\w[\w ]*?) in their personnel file", m.group("who")) if m else None
            role = (m.group("role").strip() if m else "owner")
            role = "owned" if role == "owner" else f"with a {role}"
            owned = (f"which the registry shows is {role} by their {rel.group(1)}" if rel and role == "owned" else
                     f"which the registry shows is a company {role} who is their {rel.group(1)}" if rel else
                     f"which the registry shows is {role} by them" if role == "owned" else
                     f"which the registry shows is a company {role} who is them")
            short = owned.removeprefix("which the registry shows is ").removeprefix("a company ")
            text = text.format(party=party, owned=owned, short=short)
        return text

    def ledger_lines(self) -> list[_Line]:
        """Each ledger finding as the check states it, per entry, in plain words, cited by the documents its facts
        come from on that entry (the ledger itself is not a document)."""
        out, seen = [], set()
        for entry, check, m in self.ledger_findings():
            text = " ".join(m.description.split())
            text = re.split(r"\. (?:Written instruction|No written instruction|Told in writing)|; tie to ", text)[0]
            head, _, rest = text.partition(": ")
            if rest and re.match(r"(?:[A-Za-z]{1,6}-[\w-]*\d[\w-]*) on ", rest) or head == entry:
                text = rest
            clauses = re.split(rf"; (?=(?:{'|'.join(map(re.escape, m.entry_ids))}) on )", text)
            mine = [c for c in clauses if c.startswith(entry)] or ([text] if len(clauses) == 1 else [])
            for clause in self.reworded(check, mine, m):
                clause = re.sub(r"\s*\((p-\d+), [^()]*\)", r" (\1)", clause)
                inline = re.findall(r"\s*\([a-z_]+ (doc-[0-9a-f]+)\)", clause)  # "(personnel_file doc-…)" -> a citation
                clause = re.sub(r"\s*\([a-z_]+ doc-[0-9a-f]+\)", "", clause)
                clause = re.sub(r"\b([A-Z][\w.]*(?: [A-Z][\w.]*)+(?: \(p-\d+\))?), \1(?![\w(])", r"\1", clause)
                clause = re.sub(r"\((\d+) day\(s\) (before|after) the (\S+) end [\d-]+\)", lambda x:
                                f"(the last day of {x.group(3)})" if x.group(1) == "0" else
                                f"({x.group(1)} {_many('day', int(x.group(1)))} {x.group(2)} the end of {x.group(3)})",
                                clause)
                clause = re.sub(r"\b(\d{4}-\d{2}-\d{2})\b(?![\w.-])", lambda x: _day_text(x.group(1)) or x.group(1),
                                clause).strip().rstrip(".")
                key = (check, clause)
                if not clause or key in seen:
                    continue
                seen.add(key)
                docs = [i for i in m.fact_ids if i in self.doc_of_fact]
                on_entry = [self.doc_of_fact[i] for i in docs if any(f.fact_id == i and entry in f.entry_ids
                                                                    for f in self.held.get(self.doc_of_fact[i], []))]
                marker = clause.split(" ", 1)[0]
                ranked = on_entry + [self.doc_of_fact[i] for i in docs] + inline
                if marker in LINE_KINDS:  # a reworded line cites only the documents of its own statement
                    ranked = [d for d in ranked if self.kind_of(d) in LINE_KINDS[marker]]
                cited = [d for d in dict.fromkeys(ranked) if d in self.allowed]
                text = clause.split(" ", 1)[1] if clause.split(" ", 1)[0] in LINE_KINDS else clause
                cited = list(dict.fromkeys(cited[:3] + [d for d in inline if d in self.allowed]))  # named inline: cited
                records = (getattr(self.people, "register_paths", None) or {}).get("disclosures", "") \
                    if marker == "@declared" else ""  # task 63: the register by its records-zip path
                out.append(_Line(text[0].upper() + text[1:], cited, records=records))
                self.used.update(i for i in m.fact_ids if self.doc_of_fact.get(i) in cited)  # said by this line
        return out

    def entry_tails(self, entry: str) -> list[str]:
        tails = list(dict.fromkeys(self.check_words(c, 1, entry) for e, c, _ in self.ledger_findings() if e == entry))
        billed = sorted((t for t in tails if t.startswith("billed ")), key=lambda t: "second time" not in t)
        if len(billed) > 1:  # task 63: "billed a second time by a company owned by ...", one verb
            merged = "billed " + " ".join(t.removeprefix("billed ") for t in billed)
            tails = [merged if t == billed[0] else t for t in tails if t not in billed[1:]]
        return tails

    def kind_of(self, doc: str) -> str:
        return next((f.doc_kind for f in self.held.get(doc, [])), "")

    def reworded(self, check: str, clauses: list[str], m) -> list[str]:
        """The organiser's worked-example wording where the check's own sentence is a chain of clauses: an
        undisclosed related party as the payment on the person's act, the registry's owner and the missing
        declaration, each its own line (a leading marker word picks the documents it cites, see LINE_KINDS)."""
        if check != "undisclosed_related_party":
            return clauses
        out = []
        for c in clauses:
            x = re.match(r"^(?P<entity>.+?) is paid(?: (?P<amount>[\d,.]+))? on (?P<who>.+?)'s own act \((?P<act>.+?) on "
                         r"the (?P<doc>[\w ]+)\); the registry extract names (?P<owner>.+?) as (?P<role>[\w ]+?) of .+?, "
                         r"who is (?P<rel>.+?); the disclosures register holds no timely declaration", c)
            if not x:
                out.append(c)
                continue
            who = re.sub(r"\s*\(p-\d+[^)]*\)", "", x.group("who")).strip()
            act = x.group("act").strip().lower()
            amount = f" {x.group('amount')}" if x.group("amount") else ""
            verb = re.sub(r"\s*by$", "", act)
            # task 63: the figure is the act document's own (an order or voucher), never a payment unless one is cited
            out.append(f"@act The {x.group('doc')} that {who} {verb} gives{amount} for {x.group('entity')}"
                       if amount else f"@act {who} {verb} the {x.group('doc')} for {x.group('entity')}")
            rel = re.search(r"listed as (\w[\w ]*?) in their personnel file", x.group("rel"))
            owner = x.group("owner").strip()
            out.append(f"@registry The company registry names {owner} as {x.group('role')} of {x.group('entity')}"
                       + (f"; {_poss(who)} personnel file lists {owner} as {rel.group(1)}" if rel else
                          f"; {owner} is {who}" if _same(owner, who) else ""))
            path = (getattr(self.people, "register_paths", None) or {}).get("disclosures", "")
            out.append(f"@declared The disclosures register holds no timely declaration by {who} of an interest in "
                       f"{x.group('entity')}" if path else
                       f"@declared The disclosures register in the company records has no timely entry for {who} "
                       f"declaring an interest in {x.group('entity')}")
        return out

    # -------------------------------------------------- the opening

    def opening(self, scheme: str) -> str:
        who = f"{self.who(self.pid)}" + (f", {self.title}," if self.title else "")
        link = getattr(self.case, "accomplice_of", None)
        if link and link.get("kind") == "instructing_superior":  # task 50: they gave the order, they confirmed nothing
            return f"{who} instructed {self.who(link['person_id'])} in writing to make the booking the documents contradict."
        if link and link.get("kind") == "instructed_preparer":  # task 54: they booked it on a superior's order
            verb, acted, noun, doc_of = self.booked(self.pid, self.entries)
            docs = self.instruction_cite(link["person_id"], acted, doc_of, link.get("document_ids") or ())
            return (f"{who} {verb} the {_many(noun, len(acted))} {_join(acted)}, which the documents do not support, on "
                    f"the written instruction of {self.who(link['person_id'])}"
                    + (f" [{', '.join(docs)}]" if docs else "") + ".")
        if link:  # task 37: the second person of a pair; their own act and the record against it follow
            return f"{who} confirmed what the documents contradict, together with {self.who(link['person_id'])}."
        ledger_checks = list(dict.fromkeys(check for _, check, _ in self.ledger_findings()))
        if ledger_checks:  # task 50: each cited entry's own check says what was done, in the order of the entries
            return f"{who} " + ", and ".join(self.check_words(c, 0) for c in ledger_checks) + "."
        legs, listed = [], []
        for account in self.accounts():
            payees = _join(self.payee(f) for f in self.payments() if _acct_of(f.value) == account) or \
                _join(p for a, p in self.reason_pays() if a == account)
            if _acct_of(payees) == account:  # task 63: the account is no payee's name
                payees = "an unlisted payee"
            pay = "pay" if any(f.doc_kind == "payslip" for f in self.payments() if _acct_of(f.value) == account) \
                else "payments"
            tie = self.tie_of.get(account)
            whose = _poss(self.short)  # task 63: never "their" after another name in the same sentence
            if tie == "household":
                holder, rel = self.holder_of[account]
                dest = f"an account held by {whose} {rel}, {holder}"
            elif tie == "own":
                dest = f"{whose} own former payroll account" if getattr(self, "former", False) else \
                    f"{whose} own payroll account"
            elif tie == "home":
                dest = f"an account held at {whose} own home address"
            else:
                continue
            names = [p for p in dict.fromkeys(
                [self.payee(f) for f in self.payments() if _acct_of(f.value) == account]
                + [p for a, p in self.reason_pays() if a == account]) if p]
            if names and not any(self.registered(n) for n in names):  # a payee on no list: nothing was owed to it
                was = "was " + dest.removeprefix("an account ")  # "was held by ...", "was <surname>'s own ... account"
                listed.append(False)
                legs.append(f"company money paid to a payee named {_join(names)} whose bank account {was}")
                continue
            listed.append(True)
            legs.append(f"{pay} owed to {payees or 'others'} paid into {dest}")
        if legs:
            paid = any(self.mine(k) for k in ("prepared_by", "approved_by", "released_by"))
            if len(legs) == 1 and not listed[0] and paid:
                return f"{who} paid " + legs[0].replace("company money paid to", "company money to", 1) + "."
            return f"{who} had " + ", and ".join(legs) + "."
        if self.mine("claimed_by") and any(f.doc_kind == "expense_receipt" for f in self.facts if f.kind == "amount") \
                and self.gains():  # task 26: the same receipt on two claims is not a claim above its receipt
            kept = ", and kept the claim when asked" if getattr(self, "asked", 0) and getattr(self, "spoke", False) \
                else ""
            return f"{who} claimed more on their own expense claim than the receipt shows{kept}."
        if not self.gains():  # task 26: say what the documents contradict, by the finding's own kind
            found = [comp.route for c in self.cases for comp in c.components
                     if comp.name == "contradiction" and comp.route in SCHEME_TEXT]
            scheme = found[0] if found else scheme
        return f"{who} {SCHEME_TEXT.get(scheme, 'made the bookings set out below')}."


DOC_REF = re.compile(r"doc-[A-Za-z0-9]+")
# task 50: the checks whose contradiction the ledger itself shows (the check's description carries it, per entry):
# check -> (opening phrase, what it says of each of its entries)
LEDGER_CHECKS = {
    "invoice_billed_twice": ("had the same goods billed and paid a second time", "billed a second time"),
    "undisclosed_related_party": ("had the company pay {party}, {owned}, without declaring the interest",
                                  "paid to a company {short}"),
    "capitalised_by_journal": ("had running costs moved into fixed assets by manual journal entries that no document "
                               "supports", "moved from expense to asset"),
    "reserve_released_without_exposure": ("had a reserve released into profit at a period end although the ledger shows "
                                          "no cost was ever charged against it", "a reserve released into profit"),
    "topside_without_support": ("had round manual journal entries booked at the period end that no document supports",
                                "booked at the period end without support"),
    "scrapped_stock_issued_out": ("had stock written off as scrapped that the stock records show leaving on a delivery "
                                  "note", "written off as scrapped"),
    "invoice_price_above_standard": ("had a supplier's invoices charged above that supplier's own earlier price",
                                     "charged above the supplier's earlier price"),
    "count_not_supported": ("raised the counted quantity of a stock count after it was signed, above what the stock "
                            "movements support", "a count raised after it was signed"),
}
LINE_KINDS = {"@act": ("purchase_order", "journal_voucher", "ap_voucher", "wire_instruction", "payment_instruction",
                       "supplier_master", "vendor_master", "contract_file", "supplier_contract_file"),
              "@registry": ("registry_extract", "personnel_file"), "@declared": ()}  # a register row is no document
RELATED_OWNER = re.compile(r"names (?P<owner>[^;]+?) as (?P<role>[\w ]+?) of (?P<entity>[^;]+?), who is (?P<who>[^;]+?);")
INSTRUCTION = re.compile(r"\b(please|kindly|bitte)\b", re.IGNORECASE)
ACT_START = re.compile(r"^(?:approved|keyed|logged|updated|changed|prepared|recorded|entered|released|signed)\b")
# task 63: a message that opens with an order ("Release 300,000.00 ...", "Book the ...") is an instruction too
IMPERATIVE = re.compile(r"^(?:Release|Book|Post|Pay|Process|Override|Move|Raise|Approve|Change|Use|Record|Reverse|"
                        r"Transfer|Adjust|Capitali[sz]e|Write|Issue|Ship|Invoice|Bill|Accrue|Defer|Recognise|Recognize)"
                        r"\b")


ISO_DAY = re.compile(r"(?<![\w-])(\d{4}-\d{2}-\d{2})(?:T[\d:.]+Z?)?(?![\w-])")
RAW_AMOUNT = re.compile(r"(?<![\w.,-])(\d{4,})\.(\d{2})(?![\w.])")
STREET = r"(?:Lane|Street|Avenue|Road|Way|Drive|Close|Court|Place|Row|Terrace|Crescent|Boulevard|Park|Hill|Square|" \
         r"Gardens|Walk|Grove|Mews|Parade|Quay|Wharf|Yard|St|Rd|Ave)"
ADDRESS_SEMI = re.compile(rf"(\b\d+[A-Za-z]? (?:[A-Z][\w'-]* )*{STREET}); (?=[A-Z])")
SOURCE_ACCOUNT = re.compile(r"\bSource account (?P<code>[A-Z][A-Z&/-]*(?: [A-Z][A-Z&/-]*)* \d+) "
                            r"(?P<name>[A-Z][a-z][\w-]*(?: (?!(?:into|was|is|and|by|from|to|for|of|on)\b)[a-z][\w-]*)*)")
CITATION = re.compile(r"\[[^\]\n]*\]")


def _qty(value: str) -> str:
    """'1930' -> '1,930' (an integer of four or more digits); anything else as written."""
    return f"{int(value):,}" if re.fullmatch(r"\d{4,}", value) else value


def _shared_name_ids(people: PeopleGraph | None) -> set[str]:
    """Review 4 (carbon): the staff whose name another staff member shares: only their "(id)" tells them apart (the
    board reads the Not to blame line by it), so it is kept in prose."""
    if people is None:
        return set()
    from collections import Counter

    counts = Counter(p.name for p in people.persons() if p.name)
    return {p.person_id for p in people.persons() if p.name and counts[p.name] > 1}


def _hygiene(text: str, pid: str, keep: set[str] = frozenset()) -> str:
    """Task 63: the reader's forms everywhere outside quotations and citations: dates as '28 Feb 2025', amounts with
    thousands separators, addresses with commas, no supplier/customer ids, a person id only at the accused's first
    mention, no bare document id in prose, 'from 130 to 1,930', plural forms, account codes with their names."""
    first = {"seen": False}

    def ids(m: re.Match) -> str:
        if m.group(1) == pid and not first["seen"]:
            first["seen"] = True
            return m.group(0)
        return m.group(0) if m.group(1) in keep and m.group(1) != pid else ""

    def prose(seg: str) -> str:
        seg = ISO_DAY.sub(lambda m: _day_text(m.group(1)) or m.group(0), seg)
        seg = RAW_AMOUNT.sub(lambda m: f"{int(m.group(1)):,}.{m.group(2)}", seg)
        seg = ADDRESS_SEMI.sub(r"\1, ", seg)
        seg = re.sub(r" \((?:supplier|customer|vendor|landlord|lender)-\d+\)", "", seg)
        seg = re.sub(r" \((p-\d+)\)", ids, seg)
        seg = re.sub(r"\b(\d+)((?: (?:of \d+|[a-z]+)){0,3}) ([a-z]+)\(s\)",
                     lambda m: f"{m.group(1)}{m.group(2)} {_many(m.group(3), int(m.group(1)))}", seg)
        seg = re.sub(r"\((\d[\d,.]*) -> (\d[\d,.]*)\)", lambda m: f"from {_qty(m.group(1))} to {_qty(m.group(2))}",
                     seg)
        seg = re.sub(r"\bfrom (\d{4,}) to (\d{4,}|\d+)\b(?![\w.,-])", lambda m: f"from {_qty(m.group(1))} to "
                     f"{_qty(m.group(2))}", seg)
        seg = re.sub(r"\bfrom (\d+) to (\d{4,})\b(?![\w.,-])", lambda m: f"from {m.group(1)} to {_qty(m.group(2))}",
                     seg)
        seg = re.sub(r"\brecords (\d{4,}) of\b", lambda m: f"records {_qty(m.group(1))} of", seg)
        seg = re.sub(r": (\d{4,}) more\b", lambda m: f": {_qty(m.group(1))} more", seg)
        seg = re.sub(r"\bchanged the counted quantity (\S+) of (\S+)", r"changed the counted quantity of item \1 on "
                     r"count \2", seg)
        seg = SOURCE_ACCOUNT.sub(lambda m: f"{m.group('code')} ({m.group('name')})", seg)
        seg = re.sub(r"\bgives shipped on\b", "shows the goods shipped on", seg)
        seg = re.sub(r"\bgive shipped on\b", "show the goods shipped on", seg)
        seg = re.sub(r"\bcertifies, is measured by or is paid on\b", "is measured against", seg)
        seg = re.sub(r"\s+doc-[0-9a-z]+\b", "", seg)  # cited in its brackets; never a bare id in prose
        return seg

    def outside_citations(seg: str) -> str:
        out, start = [], 0
        for m in CITATION.finditer(seg):
            out.append(prose(seg[start:m.start()]))
            out.append(m.group(0))
            start = m.end()
        out.append(prose(seg[start:]))
        return "".join(out)

    return _outside_quotes(text, outside_citations)


def _strip_unlisted(text: str, keep: set[str]) -> str:
    """Remove every document id not in `keep` from the bracketed citations (and brackets left empty)."""
    def fix(m: re.Match) -> str:
        refs = [r.strip() for r in m.group(1).split(",")]
        refs = [r for r in refs if not DOC_REF.fullmatch(r) or r in keep]
        return f" [{', '.join(refs)}]" if refs else ""
    return re.sub(r" \[([^\]\n]*)\]", fix, text)


def _template(case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], entries: list[CitedEntry],
              docs: list[str], around: list[CaseFile], also: list[CaseFile], ledger: LedgerLike | None,
              compact: int = 0, extent: str = "", received: set[str] | None = None,
              further: list[str] | None = None) -> str:
    """The reasoning, in the organiser's shape: an opening sentence; "What the records show:" one numbered fact per
    sentence, each ending with its document; "Why this is not an error:"; "Entries:"; "Amount:"; "Extent:"; "Not to
    blame:". `compact` 1 shortens who is not to blame, 2 also drops detail lines (a tie already shown another way), 3
    the extent, 4 supporting facts too; the person's own words and the tie between the person and the money stay.
    Only documents the payload can list are cited, at most MAX_DOCUMENTS: past that, bank-statement copies of a fact
    another document shows go first, then second copies, then supporting facts (never the tie or the words)."""
    ids = [e.entry_id for e in entries]
    story = _Story(case, people, by_id, docs, also, ids, ledger, received)
    acts = story.acts()
    money = story.money()
    ties = story.ties()
    words = story.words()
    lines = story.pair() + acts + story.instructed() + money + story.ledger_lines() + story.motive_lines() + ties + words + \
        story.evidence() + story.others()
    lines = [ln for ln in lines if not FORBIDDEN.search(ln.text)]
    lines = [ln for ln in lines if ln.words or ln.weight < {2: 2, 3: 2, 4: 1}.get(compact, 3)]
    kept = []
    for ln in lines:  # never a document the payload cannot list
        listed = [d for d in ln.docs if d in story.allowed]
        if ln.docs and not listed and not ln.words and not ln.records:
            continue
        ln.docs = listed
        kept.append(ln)
    lines = kept
    reasons: dict[str, str] = {}
    for c in [case, *also]:
        reasons.update(getattr(c, "scheme_entry_reasons", None) or {})
    items = []
    for e in ids:
        clause = story.entry_clause(e, reasons.get(e, ""), set(docs))
        tails = story.entry_tails(e)  # task 50: what this entry's own check says of it
        items.append([e, clause + (f", {_join(tails)}" if tails else ""), story.entry_doc])
    out = [story.opening(case.hypothesis.scheme)]
    scale = story.scale_line(list(further or []))  # task 63: how large it is, right under the opening
    if scale:
        out.append(scale)
    why = [s for s in story.why() if not FORBIDDEN.search(s)]
    amount = story.amount_line()
    head = "\n".join([out[0], *(ln.text for ln in lines)])
    blame = story.not_to_blame(around, head, short=compact >= 1)
    blame = " ".join(x for x in _sentences(blame) if not FORBIDDEN.search(x)) if blame else ""

    def kind(doc: str) -> str:
        return next((f.doc_kind for f in story.held.get(doc, [])), "")

    def cited() -> list[str]:
        found = [d for ln in lines for d in ln.docs] + [i[2] for i in items if i[2]] + DOC_REF.findall(blame)
        return list(dict.fromkeys(found))

    if len(cited()) > MAX_DOCUMENTS:  # 1: bank-statement copies of a fact another document shows
        for ln in lines:
            if not (ln.tie or ln.words) and len(ln.docs) > 1:
                ln.docs = [d for d in ln.docs if kind(d) != "bank_statement"] or ln.docs[:1]
        for i in items:
            if i[2] and kind(i[2]) == "bank_statement":
                i[2] = ""
    if len(cited()) > MAX_DOCUMENTS:  # 2: second copies
        for ln in lines:
            if not (ln.tie or ln.words):
                ln.docs = ln.docs[:1]
    keep: list[str] = []
    if len(cited()) > MAX_DOCUMENTS:  # 3: supporting facts, by weight; the tie and the words keep theirs
        # task 50: the tie first, then the case's own facts (weight 0), then the person's words, then the rest; the
        # words never push the act or the contradiction out (their lines stay, cited as far as the limit allows)
        keep = list(dict.fromkeys(d for ln in lines if ln.tie for d in ln.docs))[:MAX_DOCUMENTS]
        groups = ([ln for ln in lines if not (ln.tie or ln.words) and ln.weight == 0], [ln for ln in lines if ln.words],
                  sorted((ln for ln in lines if not (ln.tie or ln.words) and ln.weight), key=lambda ln: ln.weight))
        for ln in (ln for group in groups for ln in group):
            if len(set(keep) | set(ln.docs)) <= MAX_DOCUMENTS:
                keep = list(dict.fromkeys(keep + ln.docs))
        lines = [ln for ln in lines if ln.tie or ln.words or not ln.docs or set(ln.docs) <= set(keep)]
        for i in items:
            if i[2] and i[2] not in keep:
                if len(keep) < MAX_DOCUMENTS:
                    keep.append(i[2])
                else:
                    i[2] = ""
        for d in DOC_REF.findall(blame):
            if d not in keep and len(keep) < MAX_DOCUMENTS:
                keep.append(d)
        # task 50: a clearing sentence whose every citation had to go is left out, never kept uncited
        blame = " ".join(_strip_unlisted(x, set(keep)) for x in _sentences(blame)
                         if not DOC_REF.findall(x) or set(DOC_REF.findall(x)) & set(keep))
    out.append("What the records show:\n" + "\n".join(f"{n}. {ln.render()}" for n, ln in enumerate(lines, start=1)))
    if why:
        out.append("Why this is not an error: " + " ".join(why))
    if items:
        out.append("Entries:\n" + "\n".join(f"- {e}: {clause}" + (f" [{doc}]." if doc else ".")
                                             for e, clause, doc in items))
    if amount:
        out.append(amount)
    if blame:
        out.append("Not to blame: " + blame)
    text = "\n".join(line for part in out for line in part.split("\n") if not FORBIDDEN.search(line))
    facts_now = list(by_id.values())  # task 45: names once per accusation, not once per quotation segment
    names_now, originals_now = _id_names(people, [case, *also], facts_now), _id_originals(facts_now)
    text = _outside_quotes(text, lambda s: _with_names(_restore_ids(s, facts_now, originals_now), names_now))
    listed = [d for d in dict.fromkeys(DOC_REF.findall(text)) if d in story.allowed][:MAX_DOCUMENTS]
    return _hygiene(_ids_once(_strip_unlisted(text, set(listed))), case.person_id, _shared_name_ids(people))


def unrendered_facts(case: CaseFile, people: PeopleGraph, *, facts: Iterable[Fact] | dict[str, Fact],
                     also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None,
                     received: set[str] | None = None) -> list[Fact]:
    """Established component facts that no sentence of the reasoning covers (task 26): a fact kind the story has no
    sentence for is otherwise dropped silently. For tests and review; the reasoning itself is unchanged by it."""
    also = list(also)
    by_id = _with_case_facts(_facts_by_id(facts), [case, *also])
    if received is None:
        received = set(case.received) | {d for c in also for d in c.received}
    entries = [e.entry_id for e in select_entries(case, by_id, people, also=also, ledger=ledger)]
    docs = select_documents(case, by_id, received, also=also)
    story = _Story(case, people, by_id, docs, also, entries, ledger, received)
    story.acts(), story.money(), story.ledger_lines(), story.motive_lines(), story.ties(), story.words(), \
        story.evidence(), story.others()
    covered = set(story.used)
    for f in story.facts:  # copies of a rendered fact count as rendered
        if f.fact_id in covered:
            covered |= {g.fact_id for g in story.facts if g.document_id in story.copies.get(f.fact_id, [])
                        and g.kind == f.kind and g.quote == f.quote}
    return [f for f in story.facts if f.fact_id not in covered and f.kind not in ("person_mention",)]


def _extent(case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], cited: list[str],
            also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> dict[str, tuple[str, str, set[str]]]:
    """How far the ledger shows the same thing beyond the cited entries, by scheme logic (not cited): for each
    record the person created or changed (a staff record by employee number, a supplier by name), the later
    entries of the same ledger source as the cited ones, from the date of the person's act. Per record:
    (label, date of the act, further entries)."""
    if ledger is None or not cited:
        return {}
    cases = [case, *also]
    sources = {r.get("source") for r in ledger.rows(cited).values() if r.get("source")}
    names = _id_names(people, cases, list(by_id.values()))
    further: dict[str, tuple[str, str, set[str]]] = {}
    for c in cases:
        for _, f in _component_facts(c, by_id):
            if f.person_id != case.person_id or f.kind not in ("changed_by", "entered_by", "onboarded_by"):
                continue
            record = (f.counterparty or "").strip()
            staff = people.by_id(record)
            since = (f.date or "")[:10]
            if staff is not None and staff.employee_no and record != case.person_id:
                # a staff record the person created or changed: its later pay of the same source
                rows = ledger.naming(staff.employee_no)
                extra = {r["entry_number"] for r in rows if r.get("source") in sources
                         and (not since or str(r.get("posting_date", ""))[:10] >= since)} - set(cited)
                label = staff.name
            elif record.startswith(("supplier", "customer", "vendor")):
                # a counterparty whose bank details the person changed: the ledger cannot show the account paid,
                # so only the later copies of the hypothesis' own duplicate pattern count (never the first booking)
                lead_entries = [e for ref in c.hypothesis.leads if DUPLICATE.search(ref.pattern) for e in ref.entry_ids]
                rows = ledger.rows(lead_entries)
                originals = _originals(lead_entries, ledger)
                extra = {e for e, r in rows.items() if e not in originals
                         and (not since or str(r.get("posting_date", ""))[:10] >= since)} - set(cited)
                label = names.get(record, record)
            else:
                continue
            old = further.get(record)
            further[record] = (label, min(since, old[1]) if old else since, extra | (old[2] if old else set()))
    return further


def extent_entries(case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], cited: list[str],
                   also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> list[str]:
    """The further entries `extent_sentence` counts, sorted (task 34: one rule for the sentence and the adapter)."""
    further = _extent(case, people, by_id, cited, also, ledger)
    return sorted(set().union(*(v[2] for v in further.values()))) if further else []


def extent_sentence(case: CaseFile, people: PeopleGraph, by_id: dict[str, Fact], cited: list[str],
                    also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None) -> str:
    """One sentence on how far the ledger shows the same thing beyond the cited entries (`extent_entries`)."""
    further = _extent(case, people, by_id, cited, also, ledger)
    total = set().union(*(v[2] for v in further.values())) if further else set()
    if not total:
        return ""
    who = " and ".join(v[0] for v in further.values() if v[2])
    return (f"Beyond these, the ledger shows {len(total)} further entr{'y' if len(total) == 1 else 'ies'} of the same "
            f"kind for {who} after {people.by_id(case.person_id).name if people.by_id(case.person_id) else case.person_id}'s "
            f"change; the {len(cited)} cited are the ones for which documents were examined, so the others are not cited")


def _sentences(text: str) -> list[str]:
    """Split into sentences, never inside a quotation."""
    out, start = [], 0
    for m in re.finditer(r"(?<=[.!?])(?<!\b[A-Z]\.)\s+(?=[A-Z\"])", text):
        if text[start:m.start()].count('"') % 2 == 0 and text[:m.start()].count('"') % 2 == 0:
            out.append(text[start:m.start()])
            start = m.end()
    out.append(text[start:])
    return [s for s in out if s]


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


QUOTED = re.compile(r'"([^"\n]+)"')


def _tidy(lines: list[str]) -> list[str]:
    """Task 46: after lines were dropped, renumber "What the records show:" and drop a heading left with no line."""
    out, n = [], 0
    for line in lines:
        if line.endswith(":") and out and out[-1].endswith(":"):
            out.pop()
        m = re.match(r"^\d+\. ", line)
        if m:
            n += 1
            line = f"{n}. {line[m.end():]}"
        out.append(line)
    if out and out[-1].endswith(":"):
        out.pop()
    return out


def _cut(text: str, cap: int) -> str:
    """`text` at most `cap` characters (cap >= 8), cut at a word when one is near, marked with " …"."""
    if len(text) <= cap:
        return text
    head = text[:cap - 2]
    space = head.rfind(" ")
    if space >= cap // 2:
        head = head[:space]
    return head.rstrip() + " …"


QUOTE_CAPS = (600, 400, 300, 200, 160, 120, 80, 60, 40)


def _fit(lines: list[str], limit: int, name: str = "") -> str:
    """Task 46/50: the reasoning never exceeds `limit` (the API refuses more than MAX_REASONING with a 422), and every
    stage is bounded, so this always ends. In order, while too long: (1) every quotation is shortened to the next cap
    of QUOTE_CAPS (marked " …"; the person's own words are shortened, never dropped here); (2) the Amount and Extent
    lines go; (3) other people's quoted messages go, latest first; (4) entry lines lose their clause ("- <entry>
    [doc]."); (5) the person's quoted lines go, latest first, the first one stays; (6) last resort: a cut at a line.
    The opening, the facts of the case, "Entries:" and "Not to blame:" are never dropped before stage 6. `lines`
    are the template's output (the compact passes already dropped detail and supporting lines)."""
    def size(xs: list[str]) -> int:
        return len("\n".join(xs))

    numbered = re.compile(r"^\d+\. ")
    own = re.compile(rf"^\d+\. (?:On [^\"]*? )?{re.escape(name)} (?:wrote|replied)") if name else None
    for cap in QUOTE_CAPS:  # (1)
        if size(lines) <= limit:
            break
        lines = [QUOTED.sub(lambda m: f'"{_cut(m.group(1), cap)}"', ln) for ln in lines]
    if size(lines) > limit:  # (2) task 63: the scale line stays (it goes only with the last-resort cut)
        lines = _tidy([ln for ln in lines if not ln.startswith(("Amount:", "Of the amount:", "Extent:"))])
    for mine in (False, True):  # (3), then (5) after (4)
        if mine and size(lines) > limit:  # (4)
            lines = [re.sub(r"^(- [^:\s]+): .*?((?: \[[^\]]*\])?\.)$", r"\1\2", ln) if ln.startswith("- ") else ln
                     for ln in lines]
        while size(lines) > limit:
            quoted = [i for i, ln in enumerate(lines) if numbered.match(ln) and '"' in ln
                      and bool(own is not None and own.match(ln)) == mine]
            if len(quoted) < (2 if mine else 1):
                break
            del lines[quoted[-1]]
            lines = _tidy(lines)
    text = "\n".join(lines)
    if len(text) > limit:  # (6)
        text = text[:limit].rsplit("\n", 1)[0]
    return text


def write_reasoning(case: CaseFile, people: PeopleGraph, llm=None, *, facts: Iterable[Fact] | dict[str, Fact],
                    around: Iterable[CaseFile] = (), also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None,
                    received: set[str] | None = None, promotion: "Promotion | None" = None) -> str:
    """The reasoning judges read: a deterministic template from the case's established facts, optionally
    reworded by `llm` (kept only if it carries exactly the same IDs and names and stays in range). For a promoted
    strong candidate (`promotion`) one last sentence says which element rests on the auditor's judgement and quotes
    their reason verbatim; that text is never reworded."""
    also, around = list(also), list(around)
    by_id = _with_case_facts(_facts_by_id(facts), [case, *also])
    received = set(case.received) if received is None else set(received)
    for c in also:
        received |= set(c.received)
    judgement = ""
    if promotion is not None:
        judgement = judgement_sentence(case, promotion, _name(case, people))
        llm = None
    limit = MAX_REASONING - (len(judgement) + 1 if judgement else 0)
    entries = select_entries(case, by_id, people, also=also, ledger=ledger)
    docs = select_documents(case, by_id, received, also=also)
    further = extent_entries(case, people, by_id, [e.entry_id for e in entries], also=also, ledger=ledger)
    for compact in (0, 1, 2, 3, 4):  # past the target: shorter "not to blame", then detail; past the limit: more
        text = _template(case, people, by_id, entries, docs, around, also, ledger, compact=compact,
                         received=received, further=further)
        if len(text) <= (min(limit, TARGET_REASONING) if compact < 2 else limit):
            break
    if len(text) > limit:  # still too long: task 50, `_fit` shortens in its order and never drops the case's facts
        text = _fit(text.split("\n"), limit, _name(case, people))
    if judgement:
        return f"{text}\n{judgement}".strip()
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
                  received: set[str], also: Iterable[CaseFile] = (), ledger: LedgerLike | None = None,
                  promotion: "Promotion | None" = None) -> dict:
    """The API body for one person (their ready case, plus `also`: their other ready cases). A strong candidate
    gets one only with a `promotion` that still holds for it (`promotion_for`), on its own, and only when the
    reasoning quotes the auditor's reason."""
    also = list(also)
    if promotion is not None:
        if also:
            raise ValueError("a promoted case is accused on its own, never merged with other cases")
        if promotion_for(case, {(promotion.hypothesis_id, promotion.person_id): promotion}, people) is not promotion:
            raise ValueError(f"the promotion of {case.person_id}/{case.hypothesis_id} does not hold (other case, "
                             "changed evidence, unacknowledged checks, or a case that can never be promoted)")
        if not (reasoning or "").strip().endswith(own_words(promotion.reason)):
            raise ValueError("the reasoning of a promoted case must end with the auditor's reason, verbatim")
    for c in [case, *also]:
        if c.status != "ready" and not (promotion is not None and c is case):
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
    ranked = select_documents(case, by_id, set(received), also=also)
    cited = [d for d in dict.fromkeys(DOC_REF.findall(reasoning)) if d in set(received)]
    # every document the reasoning cites, most decisive first (the reasoning cites at most MAX_DOCUMENTS)
    docs = [d for d in ranked if d in cited] + [d for d in cited if d not in ranked] or ranked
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


def _append(dataset: str, record: dict, *, sync: bool = False) -> None:
    path = _log_path(dataset)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        if sync:  # task 56: the pending row must be on disk before the POST leaves
            handle.flush()
            os.fsync(handle.fileno())


def _withdrawn_ids(dataset: str) -> set[str]:
    """Accusations the organisers withdrew: a DELETE answered 200, or (task 34) a withdrawal settled by GET /accuse
    no longer listing the accusation."""
    return {r.get("accusation_id") for r in read_records(_log_path(dataset))
            if r.get("withdrawn_at") and (r.get("http") == 200 or r.get("withdrawn") is True)}


def accusations(dataset: str, *, include_withdrawn: bool = False) -> list[dict]:
    """Every standing recorded accusation (ours, the manual log, and unknown outcomes the API later listed),
    oldest first, each with its source file. Withdrawn ones are left out unless `include_withdrawn`."""
    root = case_dir(dataset) / "state"
    withdrawn = set() if include_withdrawn else _withdrawn_ids(dataset)
    out = []
    for name in (MANUAL_LOG_NAME, LOG_NAME):
        for record in read_records(root / name):
            response = record.get("response") if isinstance(record.get("response"), dict) else \
                (record if "accusation_id" in record else None)
            if not response or record.get("refused") or record.get("withdrawn_at"):
                continue
            if record.get("reconciled") and not record.get("standing"):
                continue
            if response.get("accusation_id") in withdrawn:
                continue
            out.append({**record, "response": response, "source": name})
    out.sort(key=lambda r: r.get("at") or "")
    return out


def unresolved_unknowns(dataset: str) -> list[dict]:
    """Attempts whose outcome is unknown (timeout, 5xx) and that no reconciliation has settled yet. Task 56: an attempt
    logged as `pending` before its POST with no outcome row of the same attempt_id (the sender was killed during the
    POST, whichever process sent it) is unknown too, so every sender refuses that person until GET /accuse settles it."""
    records = read_records(_log_path(dataset))
    settled = {r.get("reconciled") for r in records if r.get("reconciled")}
    done = {r.get("attempt_id") for r in records if r.get("outcome") in ("recorded", "rejected", "unknown")}
    return [r for r in records if r.get("attempt_id") not in settled and
            (r.get("outcome") == "unknown" or (r.get("outcome") == "pending" and r.get("attempt_id") not in done))]


def _same_person(record: dict, case: CaseFile, payload: dict) -> bool:
    old = record.get("payload") or {}
    if record.get("person_id") and record["person_id"] == case.person_id:
        return True
    if old.get("employee_id") and old.get("employee_id") == payload.get("employee_id"):
        return True
    return bool(old.get("name")) and old.get("name") == payload.get("name")


# ---------------------------------------------------------------- approvals


def approval_fingerprint(hypothesis_id: str, person_id: str, payload: dict) -> str:
    """SHA-256 of what the auditor approves. Same definition as `auditclue.api.fingerprint`: the hypothesis,
    the person and the accusation (name, employee_id, transaction_ids, document_ids, reasoning), so the
    whole payload is covered, not only the text."""
    accusation = {"name": payload.get("name", ""), "employee_id": payload.get("employee_id", ""),
                  "transaction_ids": list(payload.get("transaction_ids") or []),
                  "document_ids": list(payload.get("document_ids") or []), "reasoning": payload.get("reasoning", "")}
    data = {"hypothesis_id": hypothesis_id, "person_id": person_id, "accusation": accusation}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class Approval:
    fingerprint: str
    source: str  # "server" (approvals.jsonl) or "cli" (a preview file passed back with --approved)
    offline: bool  # a server approval without a real second factor
    payload: dict | None = None  # the approved payload (CLI files carry it)
    person_id: str = ""
    finding_id: str = ""
    profile: str = ""  # the server's profile ("practice"/"final") for server approvals
    row: int = -1  # position of the authorising row in the server's approvals file (-1: not from that file)
    at: str = ""  # the authorising row's time (server approvals); a preview file has none
    acknowledged_notes: tuple[str, ...] = ()  # task 46: the review notes the approval before that row acknowledged


class ApprovalsDamaged(RuntimeError):
    """The server's approvals file is damaged: nothing in it may be used (API_CONTRACT.md "Fails closed")."""


COMMON_KEYS = {"v", "type", "run_id", "at"}
ROW_KEYS = {  # type -> (required keys, optional keys), per API_CONTRACT.md "Approvals file: record format"
    "review": ({"finding_id", "hypothesis_id", "person_id", "decision", "reason", "fingerprint"},
               {"acknowledged_review_notes"}),  # task 46
    "otp_issued": ({"challenge_id", "mode", "issued_epoch", "expires_epoch", "fingerprints"},
                   {"salt", "code_hash", "vonage_request_id"}),
    "otp_attempt": ({"challenge_id"}, set()),
    "otp_consumed": ({"challenge_id", "reason"}, set()),
    "accusation_authorized": ({"batch_id", "profile", "twofa_mode", "twofa_verified", "challenge_id", "finding_ids",
                               "fingerprints"}, set()),
    "authorization_revoked": ({"finding_id", "fingerprint", "batch_id", "reason"}, set()),
    "withdrawal_requested": ({"accusation_id", "finding_id"}, set()),
    "candidate_promoted": ({"hypothesis_id", "person_id", "case_fingerprint", "promoted_by", "reason",
                            "acknowledged_checks"}, set()),
    "candidate_promotion_revoked": ({"hypothesis_id", "person_id", "revoked_by", "reason"}, set()),
}
PROMOTION_STRINGS = {"candidate_promoted": ("hypothesis_id", "person_id", "case_fingerprint", "promoted_by", "reason"),
                     "candidate_promotion_revoked": ("hypothesis_id", "person_id", "revoked_by", "reason")}


def read_server_approvals(path: Path) -> list[dict]:
    """Every row of the server's approvals file, or ApprovalsDamaged if any line is not one complete record of a
    known shape, a line is blank, or the last line has no newline."""
    text = Path(path).read_text(encoding="utf-8")
    if not text:
        return []
    if not text.endswith("\n"):
        raise ApprovalsDamaged(f"{path}: the last line has no newline")
    rows = []
    for number, line in enumerate(text[:-1].split("\n"), start=1):
        if not line.strip():
            raise ApprovalsDamaged(f"{path} line {number}: blank line")
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            raise ApprovalsDamaged(f"{path} line {number}: not one complete JSON record") from None
        if not isinstance(row, dict) or row.get("v") != 1 or row.get("type") not in ROW_KEYS:
            raise ApprovalsDamaged(f"{path} line {number}: not a record of a known type")
        required, optional = ROW_KEYS[row["type"]]
        keys = set(row)
        if not (COMMON_KEYS | required) <= keys or keys - COMMON_KEYS - required - optional:
            raise ApprovalsDamaged(f"{path} line {number}: keys do not match the {row['type']} record")
        if row["type"] == "accusation_authorized":
            ids, fps = row["finding_ids"], row["fingerprints"]
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids) \
                    or len(set(ids)) != len(ids) or not isinstance(fps, dict) or set(fps) != set(ids) \
                    or not all(isinstance(v, str) for v in fps.values()) \
                    or not isinstance(row["twofa_verified"], bool) or row["profile"] not in ("practice", "final") \
                    or row["challenge_id"] is not None and not isinstance(row["challenge_id"], str):
                raise ApprovalsDamaged(f"{path} line {number}: malformed accusation_authorized record")
        notes = row.get("acknowledged_review_notes", []) if row["type"] == "review" else []
        if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
            raise ApprovalsDamaged(f"{path} line {number}: malformed review record")
        if row["type"] in PROMOTION_STRINGS:
            checks = row.get("acknowledged_checks", [])
            if not all(isinstance(row[k], str) and row[k].strip() for k in PROMOTION_STRINGS[row["type"]]) \
                    or not isinstance(checks, list) or not all(isinstance(c, str) for c in checks):
                raise ApprovalsDamaged(f"{path} line {number}: malformed {row['type']} record")
        rows.append(row)
    return rows


def load_approvals(*, approvals_path: Path | None = None, approved_file: Path | None = None,
                   run_id: str | None = None) -> list[Approval]:
    """Approvals from the API server's approvals.jsonl and/or a preview file the auditor passed back.

    Server file (API_CONTRACT.md "What the sender must check"): any damage refuses everything; only rows of
    `run_id` count; a finding counts only if its last `accusation_authorized` row is later in the file than any
    `authorization_revoked` row for it; the approval is that row's `fingerprints[finding_id]`, which the sender
    compares with the fingerprint of the payload rebuilt at send time. `review` and `otp_*` rows never approve."""
    out: list[Approval] = []
    if approvals_path is not None:
        if not run_id:
            raise ValueError("reading the server's approvals needs the snapshot's run_id")
        rows = read_server_approvals(Path(approvals_path)) if Path(approvals_path).exists() else []
        last_auth: dict[str, tuple[int, dict]] = {}
        last_revoked: dict[str, int] = {}
        acked: dict[str, tuple[str, ...]] = {}  # task 46: per authorisation row and finding, the notes acknowledged
        last_review: dict[str, dict] = {}
        verified_codes = {r["challenge_id"] for r in rows if r["type"] == "otp_consumed" and r["reason"] == "verified"
                          and r["run_id"] == run_id}
        for index, row in enumerate(rows):
            if row["run_id"] != run_id:
                continue
            if row["type"] == "review":
                last_review[row["finding_id"]] = row
                if row["decision"] == "rejected":  # task 50: a rejection after an authorisation revokes it
                    last_revoked[row["finding_id"]] = index
            if row["type"] == "accusation_authorized":
                for fid in row["finding_ids"]:
                    last_auth[fid] = (index, row)
                    review = last_review.get(fid) or {}
                    acked[f"{index}|{fid}"] = tuple(review.get("acknowledged_review_notes") or []) \
                        if review.get("decision") == "approved" else ()
            elif row["type"] == "authorization_revoked":
                last_revoked[row["finding_id"]] = index
        for fid, (index, row) in last_auth.items():
            if index <= last_revoked.get(fid, -1):
                continue
            verified = (row["twofa_mode"] == "vonage" and row["twofa_verified"] is True
                        and isinstance(row["challenge_id"], str) and row["challenge_id"] in verified_codes)
            out.append(Approval(fingerprint=str(row["fingerprints"][fid]), source="server", offline=not verified,
                                finding_id=fid, profile=row["profile"], row=index, at=str(row["at"]),
                                acknowledged_notes=acked.get(f"{index}|{fid}", ())))
    if approved_file is not None:
        items = json.loads(Path(approved_file).read_text(encoding="utf-8"))
        if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("fingerprint"), str)
                                                  for i in items):
            raise ApprovalsDamaged(f"{approved_file} is not a preview file written by `accuse --preview --out` "
                                   "(out/<dataset>/payloads.json is a view, never an approval)")
        for item in items:
            # a preview file the tool wrote is not a second factor: on final it counts as an offline approval
            out.append(Approval(fingerprint=item["fingerprint"], source="cli", offline=True,
                                payload=item.get("payload"), person_id=item.get("person_id", "")))
    return out


def preview_record(case: CaseFile, payload: dict, also: Iterable[CaseFile] = ()) -> dict:
    """One entry of a preview file: what the auditor reads and approves (fingerprint over the primary case)."""
    return {"person_id": case.person_id, "hypothesis_id": case.hypothesis_id,
            "hypothesis_ids": _hypothesis_ids(case, also), "payload": payload,
            "fingerprint": approval_fingerprint(case.hypothesis_id, case.person_id, payload)}


def approved_for(payload: dict, case: CaseFile, also: Iterable[CaseFile], approvals: list[Approval]) -> Approval | None:
    """The approval whose fingerprint equals this exact payload for this person (any of their hypotheses)."""
    wanted = {approval_fingerprint(h, case.person_id, payload) for h in _hypothesis_ids(case, also)}
    matching = [a for a in approvals if a.fingerprint in wanted]
    return min(matching, key=lambda a: a.offline) if matching else None


class ApprovalSource:
    """Where approvals come from, re-read from disk immediately before each send (under a shared lock on the
    server's approvals file, held until the POST is done), so a revocation appended at any moment before the POST
    stops it. A damaged file at that moment refuses the send."""

    def __init__(self, *, approvals_path: Path | None = None, approved_file: Path | None = None,
                 run_id: str | None = None):
        self.approvals_path, self.approved_file, self.run_id = approvals_path, approved_file, run_id

    def load(self) -> list[Approval]:
        return load_approvals(approvals_path=self.approvals_path, approved_file=self.approved_file, run_id=self.run_id)

    def promotions(self) -> dict[tuple[str, str], "Promotion"]:
        """Standing auditor promotions in the server's approvals file (none without one; a preview file has none)."""
        if self.approvals_path is None:
            return {}
        return load_promotions(Path(self.approvals_path), self.run_id)

    def locked(self):
        import contextlib
        import fcntl

        @contextlib.contextmanager
        def hold():
            if self.approvals_path is None or not Path(self.approvals_path).exists():
                yield
                return
            with open(self.approvals_path, "rb") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return hold()


# ---------------------------------------------------------------- auditor promotion (task 19a)
#
# A strong candidate (route B capped by the gate, or route A one element short) is never accused automatically. An
# auditor may promote it by an explicit, recorded decision: a `candidate_promoted` row in the server's approvals file,
# bound to the case's evidence (`case_fingerprint`) and to the checks they read (`acknowledged_checks`). The gate does
# not change; while the promotion stands and still matches the case, `build_payload` builds the accusation and its
# reasoning says, in one sentence, which element rests on the auditor's judgement, quoting their reason verbatim.
# Review, second factor, authorisation and the sender's checks then apply exactly as for any finding.

PROMOTABLE = "strong_candidate"
REASON_MIN, REASON_MAX = 30, 400
PROMOTED_BY_MAX = 80
# What no document shows, in the auditor's plain words (fix round 1, I2). `element_wording` is the only mapping from
# the gate's elements to text; an element it does not know gets a neutral wording, never its internal name.
ELEMENT_WORDING = {
    "contradiction": "that the booking is wrong",
    "own_benefit": "a personal gain for {name}",
    "motive": "a documented target that depended on these entries",
    "decision": "that {name} made or instructed the booking",
    "knowledge": "that {name} knew the entries were wrong",
    "second_document": "only one document supports these points",
    "reviewed_method": "this type of misstatement is not accused automatically",
    "acted_together": "that {name} acted together with {other}",  # task 46: an accomplice with no core gap
}
NEUTRAL_WORDING = "a point of the accusation that no document shows"
ELEMENTS = ("contradiction", "own_benefit", "motive", "decision", "knowledge")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029\u200b-\u200f\u2060\ufeff]")
# fix round 1, I3: the reason is shown as the auditor's own words and must not be able to look like a document
REASON_CHARS = re.compile(r"[A-Za-z0-9 .,;:()\-'/%]+")
HEDGES = re.compile(r"\b(probabl|suspect|guess|assum|think|maybe|possibl|perhaps|seem|believe|might|presumabl|"
                    r"apparent|likel|unsure|not sure|i feel|in my view|in my opinion|could have|may have)",
                    re.IGNORECASE)
LONG_NUMBER = re.compile(r"\d{5,}")
OWN_WORDS = "The auditor's stated reason, in the auditor's own words: "


class Promotion(BaseModel):
    """A standing `candidate_promoted` row (the latest for its case, not revoked)."""

    hypothesis_id: str
    person_id: str
    case_fingerprint: str
    promoted_by: str
    reason: str
    acknowledged_checks: list[str] = Field(default_factory=list)
    at: str = ""
    row: int = -1  # position in the server's approvals file; an authorisation counts only when it is later


def case_fingerprint(case: CaseFile) -> str:
    """SHA-256 of what the promotion rests on: status, scheme and lead patterns, components, counter-facts and answers,
    scheme entries and their reasons, open checks, document requests, the held documents and the component facts.
    Any change lapses the promotion."""
    facts = {f.fact_id: {"fact_id": f.fact_id, "document_id": f.document_id, "kind": f.kind, "quote": f.quote,
                         "value": f.value, "person_id": f.person_id, "resolution": f.resolution,
                         "established": established(f)}
             for f in [*case.component_facts, *case.supporting]}
    docs = {d for c in case.components for d in c.document_ids}
    data = {"hypothesis_id": case.hypothesis_id, "person_id": case.person_id, "status": case.status,
            "scheme": case.hypothesis.scheme, "patterns": sorted({lr.pattern for lr in case.hypothesis.leads}),
            "components": sorted((c.model_dump(mode="json") for c in case.components),
                                 key=lambda d: json.dumps(d, sort_keys=True)),
            "counter": sorted((c.model_dump(mode="json") for c in case.counter), key=lambda d: d["counter_id"]),
            "answers": dict(sorted(case.answers.items())), "scheme_entry_ids": sorted(case.scheme_entry_ids),
            "scheme_entry_reasons": dict(sorted(case.scheme_entry_reasons.items())),
            "open_checks": list(case.open_checks), "document_requests": list(case.document_requests),
            "received": sorted(set(case.received) & docs), "facts": [facts[k] for k in sorted(facts)]}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _missing_keys(case: CaseFile) -> list[str]:
    """The elements the gate did not find (keys of ELEMENT_WORDING), read with the gate's own rules. Task 46: an
    accomplice candidate (never accused automatically) with no gap still rests on one judgement: that the two acted
    together."""
    keys = _gate_missing_keys(case)
    return keys or (["acted_together"] if getattr(case, "accomplice_of", None) else [])


def _other(case: CaseFile) -> str:
    link = getattr(case, "accomplice_of", None) or {}
    return link.get("name") or link.get("person_id") or "the other person"


def _gate_missing_keys(case: CaseFile) -> list[str]:
    from auditclue.gate import CORE, ROUTE_B, ROUTE_B_MAX_STATUS, present, route_a_complete

    have = present(case)
    received = set(case.received)
    if case.hypothesis.no_cash and not route_a_complete(have):
        keys = [n for n in ROUTE_B if n not in have]
        if not keys:
            docs = {d for c in case.components if c.name in ROUTE_B and c.name != "motive" for d in c.document_ids
                    if d in received}
            if len(docs) < 2:
                keys.append("second_document")
            if ROUTE_B_MAX_STATUS != "ready":
                keys.append("reviewed_method")
        return keys
    keys = [n for n in CORE if n not in have]
    if not keys and len({d for c in case.components if c.name in CORE for d in c.document_ids if d in received}) < 2:
        keys.append("second_document")
    return keys


def _name(case: CaseFile, people: PeopleGraph | None = None) -> str:
    person = people.by_id(case.person_id) if people is not None else None
    return (person.name if person else "") or case.person_name or case.person_id


def element_wording(key: str, name: str, other: str = "the other person") -> str:
    """Plain wording for one element the gate did not find; a neutral wording for one it does not know."""
    return ELEMENT_WORDING.get(key, NEUTRAL_WORDING).format(name=name, other=other)


def missing_elements(case: CaseFile, people: PeopleGraph | None = None) -> list[str]:
    """What the gate did not find, in plain auditor language (e.g. "a personal gain for <name>")."""
    name = _name(case, people)
    return list(dict.fromkeys(element_wording(k, name, _other(case)) for k in _missing_keys(case)))


def household_hold(case: CaseFile, counter) -> dict | None:
    """Task 54: the same-name hold on household ownership (gate_counters, task 49): the registry names an owner whose
    name only matches the person's household contact. The two facts and their documents, or None for another counter."""
    if getattr(counter, "kind", "") != "same_name" or len(counter.fact_ids) != 2:
        return None
    by_id = {f.fact_id: f for f in case.component_facts}
    link, contact = (by_id.get(i) for i in counter.fact_ids)
    if link is None or contact is None or link.kind != "owner_of" or contact.kind != "household_contact":
        return None
    return {"owner": link.subject_name or "", "party": link.counterparty or "", "registry": _kind(link.doc_kind),
            "registry_doc": link.document_id, "contact": contact.subject_name or link.subject_name or "",
            "relationship": (contact.value or contact.details.get("Relationship") or "household contact").strip(),
            "file": _kind(contact.doc_kind), "file_doc": contact.document_id,
            "person": case.person_name or case.person_id}


def check_text(case: CaseFile, counter) -> str:
    """The counter-fact as the reviewer reads it. Task 54: the household same-name hold as a plain question that the
    two documents it cites answer; every other counter-fact as the gate wrote it."""
    hold = household_hold(case, counter)
    if hold is None:
        return counter.question
    return (f"Is {hold['owner']}, whom the {hold['registry']} {hold['registry_doc']} names as an owner of "
            f"{hold['party']}, the same person as {hold['contact']}, {_poss(hold['person'])} {hold['relationship']} in "
            f"the {hold['file']} {hold['file_doc']}? The two documents match on the name only; an ID or the owner's "
            f"address must confirm it.")


def promotion_checks(case: CaseFile) -> list[str]:
    """What the auditor must confirm having read: every open check and every counter-fact text, in case order."""
    return list(dict.fromkeys([*case.open_checks, *(check_text(case, c) for c in case.counter)]))


def _name_tokens(name: str) -> set[str]:
    return {w for w in re.findall(r"[A-Za-z][A-Za-z'-]+", name or "") if len(w) >= 3}


def reason_problem(text, *, staff: dict[str, str] | None = None, person_id: str | None = None) -> str | None:
    """Why `text` cannot be a promotion reason (None when it can). The reason ends the reasoning as the auditor's own
    words, so it is refused (never cleaned) when it could read like a documented fact: only ASCII letters, digits,
    spaces and . , ; : ( ) - ' / %; no quotation marks, separators, zero-width or control characters; no document,
    entry, account or person ids; no staff member other than the accused (`staff`: person id -> name); no hedge and no
    word the reasoning forbids, also once punctuation between letters is removed (after NFKC)."""
    import unicodedata

    if not isinstance(text, str):
        return "the reason must be text"
    t = text.strip()
    if len(t) < REASON_MIN:
        return f"the reason must be at least {REASON_MIN} characters, in the auditor's own words"
    if len(t) > REASON_MAX:
        return f"the reason must be at most {REASON_MAX} characters"
    if not REASON_CHARS.fullmatch(t):
        return ("the reason may use only letters, digits, spaces and . , ; : ( ) - ' / % (no quotation marks, line "
                "breaks or special characters)")
    folded = unicodedata.normalize("NFKC", t)
    joined = re.sub(r"(?<=[A-Za-z])[^A-Za-z\s]+(?=[A-Za-z])", "", folded)
    for candidate in (folded, joined):
        m = FORBIDDEN.search(candidate) or HEDGES.search(candidate)
        if m:
            return f"the reason uses a word that does not belong in an accusation ({m.group(0)!r}); state what you found"
    if ID_TOKEN.search(t) or LONG_NUMBER.search(t):
        return "the reason must not cite document, entry, account or person numbers; the reasoning cites the documents"
    if staff:
        own = _name_tokens(staff.get(person_id or "", ""))
        for pid, name in staff.items():
            if pid == person_id or not name:
                continue
            words = _name_tokens(name) - own
            if name.lower() in t.lower() or any(re.search(rf"\b{re.escape(w)}\b", t) for w in words):
                return "the reason must not name a staff member other than the person accused"
    return None


def _staff(people: PeopleGraph | None) -> dict[str, str] | None:
    return {p.person_id: p.name for p in people.persons()} if people is not None else None


def promotion_refusals(case: CaseFile, people: PeopleGraph | None = None) -> list[str]:
    """Why this case can never be promoted as it stands (empty when it can). Any unanswered counter-fact blocks."""
    from auditclue.gate import unanswered
    from auditclue.roles import resolved

    out = []
    if case.status != PROMOTABLE:
        out.append(f"the case is {case.status}; only a strong candidate can be promoted")
    for c in unanswered(case):
        out.append(f"blocking counter-fact ({c.kind}): {check_text(case, c)}")
    by_id = {f.fact_id: f for f in case.component_facts}
    cited = {i for c in case.components for i in c.fact_ids}
    if not any(i in by_id and established(by_id[i]) for i in cited):
        out.append("no evidence component rests on an established fact")
    if not any(resolved(by_id[i]) and by_id[i].person_id == case.person_id for i in cited if i in by_id):
        out.append("no established fact of the evidence links this person by ID or exact staff name")
    if not case.scheme_entry_ids:
        out.append("no ledger entry is tied to the scheme by a document")
    if not {d for c in case.components for d in c.document_ids} & set(case.received):
        out.append("no document holding the case's facts has been received")
    if not _missing_keys(case):
        out.append("no missing element can be named, so nothing would rest on the auditor's judgement")
    if people is not None:
        person = people.by_id(case.person_id)
        if person is None or not person.name:
            out.append("the person is not in the staff directory")
        elif not person.employee_no:
            out.append("the person has no employee number to confirm")
    return out


def promotion_for(case: CaseFile, promotions: dict | None, people: PeopleGraph | None = None) -> Promotion | None:
    """The standing promotion of this case if it still holds: same evidence, every check acknowledged, a valid reason,
    and nothing that makes the case unpromotable. Otherwise None (never promoted, revoked or lapsed)."""
    p = (promotions or {}).get((case.hypothesis_id, case.person_id))
    if p is None or p.hypothesis_id != case.hypothesis_id or p.person_id != case.person_id:
        return None
    if p.case_fingerprint != case_fingerprint(case) or sorted(p.acknowledged_checks) != sorted(promotion_checks(case)):
        return None
    if reason_problem(p.reason, staff=_staff(people), person_id=case.person_id) or p.reason != p.reason.strip() \
            or not p.promoted_by.strip():
        return None
    if promotion_refusals(case, people):
        return None
    return p


def own_words(reason: str) -> str:
    """How the reasoning ends: the auditor's reason, introduced as their own words, as the very last element."""
    reason = reason.strip()
    return OWN_WORDS + reason + ("" if reason.endswith(".") else ".")


def _instructed_booking(case: CaseFile) -> tuple[str, str]:
    """Task 54: (verb, noun) of an instructed preparer's own booking act, from their case's facts."""
    acts = sorted((f for f in case.component_facts if f.person_id == case.person_id and f.kind in BOOKING_VERB),
                  key=lambda f: list(BOOKING_VERB).index(f.kind))
    verb = BOOKING_VERB[acts[0].kind] if acts else "booked"
    noun = "journal entry" if acts and all(f.doc_kind == "journal_voucher" for f in acts) else "entry"
    return verb, _many(noun, max(1, len(case.scheme_entry_ids)))


def _own_written(case: CaseFile) -> str:
    """Task 63: 'instruction' when the case's facts hold the person's own written instruction, 'words' for another
    own written statement, '' for none."""
    said = [f for f in case.component_facts if f.person_id == case.person_id and f.kind in WORD_KINDS
            and established(f)]
    if any(INSTRUCTION.search(f.quote or "") or IMPERATIVE.match((f.quote or "").strip()) for f in said):
        return "instruction"
    return "words" if said else ""


def _goods_home(case: CaseFile, name: str) -> bool:
    """Task 63: a finding on the case shows goods leaving for the person's own home address."""
    return any(case.person_id in m.persons and re.search(rf"home address of {re.escape(name)}", m.description or "")
               for m in case.hypothesis.mismatches)


def judgement_sentence(case: CaseFile, promotion: Promotion, name: str) -> str:
    """The closing part: what rests on the auditor's judgement, in plain words, then their reason as the last element."""
    keys = _missing_keys(case)
    parts = []
    for c in case.counter:  # task 54: the identity the auditor confirmed (their answer to the same-name hold)
        hold = household_hold(case, c)
        if hold and case.answers.get(c.counter_id, "").strip():
            parts.append(f"The auditor confirmed that {hold['owner']}, named in the {hold['registry']} as an owner of "
                         f"{hold['party']}, is {_poss(name)} {hold['relationship']} named in the {hold['file']}.")
    link = getattr(case, "accomplice_of", None) or {}
    if link.get("kind") == "instructed_preparer":  # task 54: they booked it on a superior's written instruction
        keys = [k for k in keys if k not in ("knowledge", "motive", "acted_together")]
    if "second_document" in keys:
        parts.append(element_wording("second_document", name)[0].upper() + element_wording("second_document", name)[1:]
                     + ".")
    if link.get("kind") == "instructed_preparer":
        phrases = list(dict.fromkeys(element_wording(k, name) for k in keys if k != "second_document"))
        if phrases:
            joined = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " or " + phrases[-1]
            parts.append(f"The documents do not by themselves establish {joined}.")
        verb, noun = _instructed_booking(case)
        it = "them" if noun.endswith("ies") else "it"
        parts.append(f"The documents show that {name} {verb} the {noun} on {_poss(_other(case))} written instruction and "
                     f"the record that contradicts {it}; that {name} knew the booking was unsupported rests on the "
                     f"auditor's judgement.")
    elif keys == ["acted_together"] and link.get("kind") == "instructing_superior":
        parts.append(f"The documents show {name}'s written instruction and the record that contradicts the booking; that "
                     f"{name} gave it knowing the booking was wrong rests on the auditor's judgement.")  # task 50
    elif keys == ["acted_together"]:  # task 46: an accomplice with every element documented
        parts.append(f"The documents show what {name} did and the record that contradicts it; that {name} acted "
                     f"together with {_other(case)} rests on the auditor's judgement.")
    elif "reviewed_method" in keys:  # every element documented; this type is never accused automatically
        parts.append(f"The documents show the misstatement, the target, the decision and that {name} knew; no document "
                     f"shows a payment to {name}.")
        parts.append("This type of misstatement is not accused automatically; an auditor reviewed the documents above "
                     f"and concluded that {name} is responsible.")
    else:  # task 63: what the documents show, then what they do not establish by themselves, never denying either
        own, home = _own_written(case), _goods_home(case, name)
        shown = ["the entries set out above" if "contradiction" in keys else "the entries and the records that "
                 "contradict them"]
        if own:
            shown.append(f"{_poss(name)} own written {'instruction' if own == 'instruction' else 'words'}, quoted above")
        if home:
            shown.append(f"the goods leaving for {_poss(name)} own home address")
        drop = ({"decision"} if own == "instruction" else set()) | ({"own_benefit"} if home else set())
        phrases = list(dict.fromkeys(element_wording(k, name) for k in keys if k != "second_document"
                                     and k not in drop))
        parts.append(f"The documents show {_join(shown)}.")
        if phrases:
            joined = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " or " + phrases[-1]
            parts.append(f"They do not by themselves establish {joined}; that conclusion, and that {name} is "
                         f"responsible, is the auditor's, for the reason given below.")
        else:
            parts.append(f"That {name} is responsible is the auditor's conclusion, for the reason given below.")
    parts.append(own_words(promotion.reason))
    return " ".join(parts)


def load_promotions(path: Path, run_id: str | None) -> dict[tuple[str, str], Promotion]:
    """(hypothesis, person) -> the standing promotion of `run_id`: the latest `candidate_promoted` row later in the
    file than any `candidate_promotion_revoked` row for it. A damaged file raises ApprovalsDamaged."""
    if not run_id:
        raise ValueError("reading promotions needs the snapshot's run_id")
    if not Path(path).exists():
        return {}
    out: dict[tuple[str, str], Promotion] = {}
    for index, row in enumerate(read_server_approvals(Path(path))):
        if row["run_id"] != run_id or row["type"] not in PROMOTION_STRINGS:
            continue
        key = (row["hypothesis_id"], row["person_id"])
        if row["type"] == "candidate_promoted":
            out[key] = Promotion(hypothesis_id=row["hypothesis_id"], person_id=row["person_id"],
                                 case_fingerprint=row["case_fingerprint"], promoted_by=row["promoted_by"],
                                 reason=row["reason"], acknowledged_checks=list(row["acknowledged_checks"]),
                                 at=row["at"], row=index)
        else:
            out.pop(key, None)
    return out


# ---------------------------------------------------------------- sending


ACCUSE_TIMEOUT = 30.0  # task 56: a POST /accuse with no answer after this is an unknown outcome


def _client(settings: Settings, transport) -> httpx.Client:
    return httpx.Client(base_url=settings.base_url, transport=transport, timeout=60.0,
                        headers={"Authorization": f"Bearer {settings.token}"})


def _hypothesis_ids(case: CaseFile, also: Iterable[CaseFile]) -> list[str]:
    return list(dict.fromkeys([case.hypothesis_id, *(c.hypothesis_id for c in also)]))


def validate_payload(payload: dict, case: CaseFile) -> None:
    """Second line of defence: the payload's shape, limits and person (`build_payload` already ensures them)."""
    if set(payload) - {"name", "employee_id", "transaction_ids", "document_ids", "reasoning"}:
        raise AccuseRefused("the payload carries fields the API does not accept")
    entries, docs = payload.get("transaction_ids") or [], payload.get("document_ids") or []
    text = payload.get("reasoning") or ""
    if not 1 <= len(entries) <= MAX_ENTRIES or not 1 <= len(docs) <= MAX_DOCUMENTS:
        raise AccuseRefused(f"the payload cites {len(entries)} entries and {len(docs)} documents (limits 1-100, 1-20)")
    if not MIN_REASONING <= len(text) <= MAX_REASONING or FORBIDDEN.search(text):
        raise AccuseRefused("the reasoning is out of range or carries words that do not belong in it")
    if case.person_name and payload.get("name") != case.person_name:
        raise AccuseRefused(f"the payload names {payload.get('name')!r}, the case is about {case.person_name!r}")


def check_send(dataset: str, payload: dict, case: CaseFile, *, also: Iterable[CaseFile] = (),
               approvals: list[Approval] = (), allow_final: bool = False, confirm: bool = False,
               accept_offline_approval: bool = False, ignore_standing: bool = False,
               promotions: dict | None = None, replaced: Iterable[str] = ()) -> Approval:
    """The approval this send rests on, or AccuseRefused when the rules forbid sending this payload now.
    `ignore_standing` skips only the one-standing-accusation rule (for `replace`, which withdraws it).
    A person whose accusation was withdrawn is sent again only on a server authorisation recorded after the
    withdrawal (task 34); `replaced` names the accusations `replace` itself just withdrew for this send.
    A strong candidate is sent only on its own, with a standing promotion (`promotions`, from the server's approvals
    file) that still holds for its current evidence, and a reasoning that quotes the auditor's reason."""
    also = list(also)
    for c in [case, *also]:
        if c.status == "ready":
            continue
        if c.status == PROMOTABLE and c is case and not also:
            promoted = promotion_for(c, promotions)
            if promoted is None:
                raise AccuseRefused(f"case {c.person_id}/{c.hypothesis_id} is a strong candidate with no standing "
                                    "promotion for its current evidence (never promoted, revoked or lapsed)")
            if not (payload.get("reasoning") or "").strip().endswith(own_words(promoted.reason)):
                raise AccuseRefused(f"case {c.person_id}/{c.hypothesis_id}: the reasoning does not end with the "
                                    "auditor's promotion reason")
            # fix round 1, I1 + I4: only a server authorisation recorded after this very promotion, verified on final
            approvals = [a for a in approvals if a.source == "server" and a.row > promoted.row]
            if approved_for(payload, case, also, approvals) is None:
                raise AccuseRefused(f"{payload.get('name')}: a promoted case is sent only on a server authorisation "
                                    "recorded after its promotion (a preview file or an older authorisation never "
                                    "counts)")
            if dataset == "final" and approved_for(payload, case, also, approvals).offline:
                raise AccuseRefused(f"{payload.get('name')}: on final a promoted case needs an authorisation with a "
                                    "real second factor (offline is never accepted for it)")
            continue
        raise AccuseRefused(f"case {c.person_id}/{c.hypothesis_id} is {c.status}; only a ready case is accused")
    if dataset == "final" and not (allow_final and confirm):
        raise AccuseRefused("dataset final needs both allow_final and confirm")
    validate_payload(payload, case)
    approvals = list(approvals)
    since = last_withdrawal(dataset, case, payload, ignore=replaced)
    if since is not None:  # task 34: an approval from before the withdrawal never re-sends the person
        approvals = approvals_after(approvals, since)
    approval = approved_for(payload, case, also, approvals)
    if approval is None and since is not None:
        raise AccuseRefused(f"{payload.get('name')}: their accusation was withdrawn at {since}; they are accused again "
                            "only on a server authorisation recorded after that withdrawal")
    if approval is None:
        raise AccuseRefused(f"{payload.get('name')}: no approval matches this exact payload (never approved, or the "
                            "rebuilt payload differs from the approved one)")
    notes = review_notes([case, *also])
    if notes and not set(notes) <= set(approval.acknowledged_notes):  # task 46
        raise AccuseRefused(f"{payload.get('name')}: the approval does not acknowledge the review note(s) "
                            f"{'; '.join(notes)} (approved before they were shown, or not on the server); approve "
                            "again in the UI, acknowledging each note")
    if approval.source == "server" and approval.profile and approval.profile != dataset:
        raise AccuseRefused(f"{payload.get('name')}: the approval was recorded for {approval.profile}, not {dataset}")
    if dataset == "final" and approval.offline and not accept_offline_approval:
        raise AccuseRefused(f"{payload.get('name')}: the approval was recorded without a real second factor (offline); "
                            "pass accept_offline_approval to use it on final")
    for record in unresolved_unknowns(dataset):
        if _same_person(record, case, payload):
            raise AccuseRefused(f"{payload.get('name')}: an earlier attempt has an unknown outcome "
                                f"({record.get('attempt_id')}); it must be reconciled with GET /accuse first")
    for record in [] if ignore_standing else accusations(dataset):
        if _same_person(record, case, payload):
            raise AccuseRefused(f"{payload.get('name')} already has a standing accusation "
                                f"({record['response'].get('accusation_id')}); replacing it is an explicit, separate "
                                "action (accuse --replace on final)")
    return approval


REVIEW_NOTE_PREFIX = "instruction from "  # the open checks the export shows as `findings[].review_notes` (task 37)


def review_notes(cases: Iterable[CaseFile]) -> list[str]:
    """Task 46: the review notes of a finding (`adapter`: open checks starting with REVIEW_NOTE_PREFIX)."""
    return list(dict.fromkeys(q for c in cases for q in c.open_checks if q.startswith(REVIEW_NOTE_PREFIX)))


def reconcile(dataset: str, settings: Settings, *, transport: httpx.BaseTransport | None = None,
              allow_final: bool = False) -> list[dict]:
    """Settle attempts with an unknown outcome against GET /api/<dataset>/accuse (free). When the API lists an
    accusation for that person (same employee number or name, whatever its entries) the attempt is settled as
    standing. A listing without the person is NOT proof it did not happen (the server may still be writing): the
    attempt stays blocked until it is listed or the operator calls `mark_not_sent` after checking."""
    open_ = unresolved_unknowns(dataset)
    if not open_ or (dataset == "final" and not allow_final):
        return []
    try:
        with _client(settings, transport) as client:
            response = client.get(f"/api/{dataset}/accuse")
        listed = response.json().get("accusations") if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        listed = None
    if not isinstance(listed, list):
        return []
    withdrawn = _withdrawn_ids(dataset)
    settled = []
    for record in open_:
        payload = record.get("payload") or {}
        mine = [a for a in listed if isinstance(a, dict)
                and not _gone(a, withdrawn)  # task 46: a withdrawn accusation listed is not standing
                and ((payload.get("employee_id") and a.get("employee_id") == payload.get("employee_id"))
                     or a.get("name") == payload.get("name"))]
        if not mine:
            continue
        wanted = set(payload.get("transaction_ids") or [])
        # task 56 review: this attempt stands only if the listing shows its text (the same entries; a listing that
        # names no entries cannot tell texts apart and counts); another accusation of the person is not this one
        match = next((a for a in mine if not isinstance(a.get("transaction_ids"), list)
                      or set(a["transaction_ids"]) == wanted), None)
        if match is None:
            other = mine[0]
            known = {r["response"].get("accusation_id") for r in accusations(dataset)}
            message = (f"GET /accuse lists another accusation of this person ({other.get('accusation_id')}, "
                       f"{len(other.get('transaction_ids') or [])} entries), not the attempted text: the attempt was "
                       "not recorded; the listed accusation stands (one per person): keep it, or on final withdraw it "
                       "and approve the new text again")
            if other.get("accusation_id") in known:
                row = {"at": _now(), "reconciled": record.get("attempt_id"), "standing": False,
                       "person_id": record.get("person_id"), "by": "GET /accuse", "message": message}
            else:  # an accusation of this person we have no record of: record it, it blocks further sends
                row = {"at": _now(), "reconciled": record.get("attempt_id"), "standing": True, "other_text": True,
                       "person_id": record.get("person_id"), "hypothesis_ids": record.get("hypothesis_ids"),
                       "payload": {**payload, "transaction_ids": list(other.get("transaction_ids") or [])},
                       "response": {"accusation_id": other.get("accusation_id"), "recorded": True,
                                    "correct": other.get("correct"), "message": message}}
            _append(dataset, row)
            settled.append(row)
            continue
        row = {"at": _now(), "reconciled": record.get("attempt_id"), "standing": True,
               "person_id": record.get("person_id"), "hypothesis_ids": record.get("hypothesis_ids"),
               "payload": {**payload, "transaction_ids": list(match.get("transaction_ids") or [])},
               "response": {"accusation_id": match.get("accusation_id"), "recorded": True,
                            "correct": match.get("correct"), "message": "listed by GET /accuse after an unknown outcome"}}
        _append(dataset, row)
        settled.append(row)
    return settled


def _gone(item: dict, withdrawn: set[str]) -> bool:
    """An item of GET /accuse that does not stand: marked withdrawn (as `_listed` reads it), or one we withdrew."""
    return item.get("withdrawn") is True or item.get("status") == "withdrawn" or bool(item.get("withdrawn_at")) \
        or item.get("accusation_id") in withdrawn


def mark_not_sent(dataset: str, person: str) -> int:
    """The operator checked (GET /accuse, by hand) that an unknown attempt for `person` (person ID, employee number
    or name) was not recorded: settle it as not standing. Returns how many attempts were settled."""
    count = 0
    for record in unresolved_unknowns(dataset):
        payload = record.get("payload") or {}
        if person in (record.get("person_id"), payload.get("employee_id"), payload.get("name")):
            _append(dataset, {"at": _now(), "reconciled": record.get("attempt_id"), "standing": False,
                              "person_id": record.get("person_id"), "by": "operator (mark_not_sent)"})
            count += 1
    return count


def send(dataset: str, payload: dict, settings: Settings, *, case: CaseFile, also: Iterable[CaseFile] = (),
         approvals: "list[Approval] | ApprovalSource" = (), allow_final: bool = False, confirm: bool = False,
         accept_offline_approval: bool = False, transport: httpx.BaseTransport | None = None,
         promotions: dict | None = None, replaced: Iterable[str] = ()) -> dict:
    """POST one approved accusation after `reconcile` and `check_send`; every attempt goes to accusations.jsonl.
    With an `ApprovalSource` the approvals and the promotions are re-read from disk under the file lock immediately
    before the POST (`promotions` is used only with a plain list of approvals). A timeout or a 5xx/429 is recorded as
    an unknown outcome, which blocks this person until reconciled."""
    also = list(also)
    meta = {"person_id": case.person_id, "hypothesis_ids": _hypothesis_ids(case, also),
            "statuses": [c.status for c in [case, *also]], "dataset": dataset}
    if dataset != "final" or (allow_final and confirm):
        reconcile(dataset, settings, transport=transport, allow_final=allow_final)
    source = approvals if isinstance(approvals, ApprovalSource) else None
    lock = source.locked() if source is not None else _nolock()
    with lock:
        try:
            try:
                current = source.load() if source is not None else list(approvals)
                promoted = source.promotions() if source is not None else dict(promotions or {})
            except ApprovalsDamaged as exc:
                raise AccuseRefused(f"the approvals file is damaged at send time: {exc}") from None
            approval = check_send(dataset, payload, case, also=also, approvals=current, allow_final=allow_final,
                                  confirm=confirm, accept_offline_approval=accept_offline_approval,
                                  promotions=promoted, replaced=replaced)
        except AccuseRefused as exc:
            _append(dataset, {"at": _now(), **meta, "refused": str(exc), "payload": payload})
            raise
        return _post(dataset, payload, settings, record={
            "at": _now(), "attempt_id": str(uuid.uuid4()), **meta, "payload": payload,
            "approval": {"fingerprint": approval.fingerprint, "source": approval.source, "offline": approval.offline,
                         "finding_id": approval.finding_id}}, transport=transport)


def _nolock():
    import contextlib

    return contextlib.nullcontext()


def _post(dataset: str, payload: dict, settings: Settings, *, record: dict, transport) -> dict:
    _append(dataset, {**record, "outcome": "pending"}, sync=True)  # task 56: a kill during the POST leaves this row
    try:
        with _client(settings, transport) as client:
            response = client.post(f"/api/{dataset}/accuse", json=payload, timeout=ACCUSE_TIMEOUT)
    except httpx.HTTPError as exc:
        _append(dataset, {**record, "outcome": "unknown", "error": f"{type(exc).__name__}"})
        raise AccuseError(f"accuse call failed ({type(exc).__name__}); outcome unknown, the person is blocked "
                          "until GET /accuse settles it") from None
    try:
        body = response.json()
    except ValueError:
        body = {"text": response.text[:500]}
    record |= {"http": response.status_code}
    if response.status_code == 429 or response.status_code >= 500:
        _append(dataset, {**record, "outcome": "unknown", "error": body})
        raise AccuseError(f"accuse answered HTTP {response.status_code}; outcome unknown, the person is blocked until "
                          "GET /accuse settles it")
    if response.status_code != 200:
        _append(dataset, {**record, "outcome": "rejected", "error": body})
        raise AccuseError(f"accuse refused by the API: HTTP {response.status_code} {str(body)[:300]}")
    _append(dataset, {**record, "outcome": "recorded", "response": body})
    return body


class WithdrawRejected(AccuseError):
    """The organisers answered the DELETE with a definite refusal (4xx other than 429)."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class WithdrawUnknown(AccuseError):
    """The DELETE timed out or was answered 5xx/429: whether it was withdrawn is unknown until GET /accuse says."""


def withdraw(dataset: str, accusation_id: str, settings: Settings, *, allow_final: bool = False,
             confirm: bool = False, transport: httpx.BaseTransport | None = None, meta: dict | None = None) -> dict:
    """Withdraw a standing Final accusation (DELETE). Practice accusations cannot be withdrawn. Every attempt is
    logged in accusations.jsonl with `meta` (who the accusation is about, what authorised the withdrawal). A timeout
    or a 5xx/429 is logged as `withdraw_unknown` (WithdrawUnknown); another non-200 answer as rejected
    (WithdrawRejected). Low level: `withdraw_accusation` is what the CLI and the pipeline call."""
    if dataset != "final":
        raise AccuseRefused("only final accusations can be withdrawn")
    if not (allow_final and confirm):
        raise AccuseRefused("withdrawing on final needs both allow_final and confirm")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", accusation_id or ""):
        raise AccuseRefused(f"not an accusation id: {accusation_id!r}")
    record = {"at": _now(), "withdrawn_at": _now(), "accusation_id": accusation_id,
              "withdraw_attempt_id": str(uuid.uuid4()), **(meta or {})}
    try:
        with _client(settings, transport) as client:
            response = client.delete(f"/api/{dataset}/accuse/{accusation_id}")
    except httpx.HTTPError as exc:
        _append(dataset, {**record, "http": None, "outcome": "withdraw_unknown", "error": type(exc).__name__})
        raise WithdrawUnknown(f"withdraw of {accusation_id} failed ({type(exc).__name__}); outcome unknown, "
                              "GET /accuse settles it before any retry") from None
    try:
        body = response.json()
    except ValueError:
        body = {"text": response.text[:500]}
    status = response.status_code
    if status == 429 or status >= 500:
        _append(dataset, {**record, "http": status, "outcome": "withdraw_unknown", "response_body": body})
        raise WithdrawUnknown(f"withdraw of {accusation_id} answered HTTP {status}; outcome unknown, GET /accuse "
                              "settles it before any retry")
    _append(dataset, {**record, "http": status, "response_body": body,
                      "outcome": "withdrawn" if status == 200 else "withdraw_rejected"})
    if status != 200:
        raise WithdrawRejected(f"withdraw of {accusation_id} refused: HTTP {status} {str(body)[:300]}", status)
    return body


# ---------------------------------------------------------------- withdrawal (task 34)


def _later(a: str, b: str) -> bool:
    """`a` is a later moment than `b` (ISO 8601 times, any offset); False when either does not parse."""
    try:
        x, y = datetime.fromisoformat(a), datetime.fromisoformat(b)
        x, y = (t if t.tzinfo else t.replace(tzinfo=UTC) for t in (x, y))
        return x > y
    except (TypeError, ValueError):
        return False


def approvals_after(approvals: Iterable[Approval], since: str) -> list[Approval]:
    """Task 46: the server authorisations recorded after a withdrawal at `since` (a preview file never counts). The
    one rule for the sender (`check_send`), the export (`adapter`) and the server (`api._after_withdrawal`)."""
    return [a for a in approvals if a.source == "server" and _later(a.at, since)]


def _withdraw_meta(record: dict, extra: dict) -> dict:
    payload = record.get("payload") or {}
    return {"person_id": record.get("person_id"), "name": payload.get("name"),
            "employee_id": payload.get("employee_id"), **extra}


def withdrawn_accusations(dataset: str) -> list[dict]:
    """Every accusation we recorded as sent that has since been withdrawn, each with `withdrawn_at` (the time of
    the withdrawal that settled it) and `withdrawal` (that log row)."""
    rows = {}
    for r in read_records(_log_path(dataset)):
        if r.get("withdrawn_at") and (r.get("http") == 200 or r.get("withdrawn") is True):
            rows.setdefault(r.get("accusation_id"), r)
    out = []
    for record in accusations(dataset, include_withdrawn=True):
        row = rows.get(record["response"].get("accusation_id"))
        if row is not None:
            out.append({**record, "withdrawn_at": row.get("withdrawn_at"), "withdrawal": row})
    return out


def last_withdrawal(dataset: str, case: CaseFile, payload: dict, *, ignore: Iterable[str] = ()) -> str | None:
    """When this person's latest withdrawn accusation was withdrawn (accusations in `ignore` do not count)."""
    ignore = set(ignore)
    times = [r["withdrawn_at"] for r in withdrawn_accusations(dataset)
             if r["response"].get("accusation_id") not in ignore and _same_person(r, case, payload)]
    return max(times, key=lambda t: datetime.fromisoformat(t)) if times else None


def _pending_withdrawals(dataset: str, accusation_id: str) -> list[dict]:
    records = read_records(_log_path(dataset))
    settled = {r.get("withdraw_reconciled") for r in records if r.get("withdraw_reconciled")}
    return [r for r in records if r.get("accusation_id") == accusation_id and r.get("outcome") == "withdraw_unknown"
            and r.get("withdraw_attempt_id") not in settled]


def _listed(dataset: str, accusation_id: str, settings: Settings, transport) -> bool | None:
    """Whether GET /api/<dataset>/accuse still lists this accusation as standing; None when the listing is not a
    usable answer (error, not a list, or full to its limit so absence proves nothing)."""
    try:
        with _client(settings, transport) as client:
            response = client.get(f"/api/{dataset}/accuse")
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    listed = body.get("accusations") if isinstance(body, dict) else None
    if not isinstance(listed, list):
        return None
    for a in listed:
        if isinstance(a, dict) and a.get("accusation_id") == accusation_id:
            return not (a.get("withdrawn") is True or a.get("status") == "withdrawn" or a.get("withdrawn_at"))
    limit = body.get("limit")
    if isinstance(limit, int) and len(listed) >= limit:
        return None
    return False


def _settle_withdrawn(dataset: str, accusation_id: str, meta: dict, why: str, attempts=()) -> dict:
    row = {"at": _now(), "withdrawn_at": _now(), "accusation_id": accusation_id, "http": None, "withdrawn": True,
           "settled_by": why, **meta}
    for attempt in attempts:
        _append(dataset, {"at": _now(), "withdraw_reconciled": attempt.get("withdraw_attempt_id"),
                          "withdraw_of": accusation_id, "withdrawn": True})
    _append(dataset, row)
    return row


def _sent_matching(dataset: str, target: str, *, by_id_only: bool) -> list[dict]:
    sent = accusations(dataset, include_withdrawn=True)
    hits = [r for r in sent if r["response"].get("accusation_id") == target]
    if hits or by_id_only:
        return hits
    return [r for r in sent if target in (r.get("person_id"), (r.get("payload") or {}).get("employee_id"))]


def withdraw_accusation(dataset: str, target: str, settings: Settings, *, allow_final: bool = False,
                        confirm: bool = False, transport: httpx.BaseTransport | None = None,
                        authorised_by: dict | None = None, by_id_only: bool = False) -> list[dict]:
    """Withdraw the standing accusation(s) we sent that `target` names (an accusation ID, or a person ID or
    employee number unless `by_id_only`). Idempotent: an accusation already withdrawn is reported, not sent again.
    An earlier attempt with an unknown outcome is settled with GET /accuse before any new DELETE: still listed, it
    is retried; no longer listed, it is recorded as withdrawn; no usable listing, nothing is sent (AccuseError).
    A DELETE refused (404/409...) is checked the same way: no longer listed means withdrawn, still listed raises.
    Returns one result per accusation: {"accusation_id", "status": "withdrawn" | "already_withdrawn", ...}."""
    if dataset != "final":
        raise AccuseRefused("only final accusations can be withdrawn")
    if not (allow_final and confirm):
        raise AccuseRefused("withdrawing on final needs both allow_final and confirm")
    matches = _sent_matching(dataset, target, by_id_only=by_id_only)
    if not matches:
        raise AccuseRefused(f"{target!r} names no accusation we sent on {dataset} (accusations.jsonl and "
                            "accusations_manual.jsonl); nothing is withdrawn")
    withdrawn = _withdrawn_ids(dataset)
    results = []
    for record in {r["response"].get("accusation_id"): r for r in matches}.values():
        acc_id = record["response"].get("accusation_id")
        meta = _withdraw_meta(record, {"authorised_by": authorised_by} if authorised_by else {})
        if acc_id in withdrawn:
            results.append({"accusation_id": acc_id, "status": "already_withdrawn"})
            continue
        pending = _pending_withdrawals(dataset, acc_id)
        if pending:
            listed = _listed(dataset, acc_id, settings, transport)
            if listed is None:
                raise AccuseError(f"an earlier withdrawal of {acc_id} has an unknown outcome and GET /accuse gave no "
                                  "usable answer; nothing sent, try again in a minute")
            if listed is False:
                _settle_withdrawn(dataset, acc_id, meta, "GET /accuse no longer lists it after an unknown outcome",
                                  pending)
                results.append({"accusation_id": acc_id, "status": "withdrawn", "settled_by": "GET /accuse"})
                continue
            for attempt in pending:  # still standing: the earlier DELETE did not take effect; retry
                _append(dataset, {"at": _now(), "withdraw_reconciled": attempt.get("withdraw_attempt_id"),
                                  "withdraw_of": acc_id, "withdrawn": False})
        try:
            body = withdraw(dataset, acc_id, settings, allow_final=allow_final, confirm=confirm, transport=transport,
                            meta=meta)
        except WithdrawRejected as exc:
            listed = _listed(dataset, acc_id, settings, transport)
            if listed is False:
                _settle_withdrawn(dataset, acc_id, meta, f"DELETE answered HTTP {exc.status} and GET /accuse no "
                                                         "longer lists it")
                results.append({"accusation_id": acc_id, "status": "withdrawn", "settled_by": "GET /accuse",
                                "http": exc.status})
                continue
            state = "still lists it as standing" if listed else "gave no usable answer"
            raise AccuseError(f"{exc}; GET /accuse {state}: the accusation may still stand, check by hand") from None
        results.append({"accusation_id": acc_id, "status": "withdrawn", "http": 200, "response": body})
    return results


def withdrawal_requests(approvals_path: Path) -> list[dict]:
    """The auditor's `withdrawal_requested` rows in the server's approvals file (ApprovalsDamaged on any damage)."""
    if not Path(approvals_path).exists():
        return []
    return [r for r in read_server_approvals(Path(approvals_path)) if r["type"] == "withdrawal_requested"]


def execute_withdrawal_requests(dataset: str, settings: Settings, approvals_path: Path, *, allow_final: bool = False,
                                confirm: bool = False, transport: httpx.BaseTransport | None = None) -> list[dict]:
    """Withdraw at the organisers every accusation the auditor asked to withdraw in the UI (DELETE /accusations/{id}
    on our server records a `withdrawal_requested` row and nothing else). The row is the authorisation: a withdrawal
    lowers risk and needs no second factor, but it must come from the server's file and name an accusation we sent
    (by accusation ID, for the finding the row names). Returns one result per request; never raises for one request
    (ApprovalsDamaged and the final flags refuse everything)."""
    if dataset != "final":
        raise AccuseRefused("only final accusations can be withdrawn")
    if not (allow_final and confirm):
        raise AccuseRefused("withdrawing on final needs both allow_final and confirm")
    results = []
    for row in withdrawal_requests(approvals_path):
        acc_id, fid = row["accusation_id"], row["finding_id"]
        base = {"accusation_id": acc_id, "finding_id": fid, "requested_at": row["at"]}
        sent = _sent_matching(dataset, str(acc_id), by_id_only=True)
        if not sent:
            results.append({**base, "status": "refused", "message": "names no accusation we sent"})
            continue
        if any(r.get("person_id") and fid != f"F-{r['person_id']}" for r in sent):
            results.append({**base, "status": "refused", "message": "the finding does not match the accusation"})
            continue
        try:
            done = withdraw_accusation(dataset, acc_id, settings, allow_final=allow_final, confirm=confirm,
                                       transport=transport, by_id_only=True,
                                       authorised_by={"source": "approvals.jsonl", "type": "withdrawal_requested",
                                                      "at": row["at"], "finding_id": fid, "run_id": row["run_id"]})
        except (AccuseRefused, AccuseError) as exc:
            results.append({**base, "status": "failed", "message": str(exc)})
            continue
        results += [{**base, **d} for d in done]
    return results


def replace(dataset: str, person_id: str, payload: dict, settings: Settings, *, case: CaseFile,
            also: Iterable[CaseFile] = (), approvals: "list[Approval] | ApprovalSource" = (),
            allow_final: bool = False, confirm: bool = False, accept_offline_approval: bool = False,
            transport: httpx.BaseTransport | None = None) -> dict:
    """Explicitly replace a person's standing final accusation: every send check runs first (all but the
    standing-accusation rule); only if the new accusation would be sent is the old one withdrawn. Never called by
    any automatic path."""
    if dataset != "final" or not (allow_final and confirm):
        raise AccuseRefused("replacing an accusation is final only and needs allow_final and confirm")
    if case.person_id != person_id:
        raise AccuseRefused("the case is about another person")
    also = list(also)
    standing = [r for r in accusations(dataset) if _same_person(r, case, payload)]
    if not standing:
        raise AccuseRefused(f"{person_id} has no standing accusation to replace")
    keys = ("name", "employee_id", "transaction_ids", "document_ids", "reasoning")
    if any({k: (r.get("payload") or {}).get(k) for k in keys} == {k: payload.get(k) for k in keys} for r in standing):
        raise AccuseRefused(f"{person_id}: the payload is the one already standing; nothing to replace")  # task 50
    current = approvals.load() if isinstance(approvals, ApprovalSource) else list(approvals)
    promoted = approvals.promotions() if isinstance(approvals, ApprovalSource) else {}
    approval = check_send(dataset, payload, case, also=also, approvals=current, allow_final=allow_final,
                          confirm=confirm, accept_offline_approval=accept_offline_approval, ignore_standing=True,
                          promotions=promoted)
    sent_at = max((r.get("at") or "" for r in standing), default="")
    if approval.source == "server" and approval.at and sent_at and not _later(approval.at, sent_at):
        raise AccuseRefused(f"{person_id}: the server authorisation predates the standing accusation; a replacement "
                            "needs one recorded after it")  # task 50: never on an approval already spent
    ids = [record["response"]["accusation_id"] for record in standing]
    for record in standing:
        withdraw(dataset, record["response"]["accusation_id"], settings, allow_final=allow_final, confirm=confirm,
                 transport=transport, meta=_withdraw_meta(record, {"by": "accuse --replace"}))
    return send(dataset, payload, settings, case=case, also=also, approvals=approvals, allow_final=allow_final,
                confirm=confirm, accept_offline_approval=accept_offline_approval, transport=transport, replaced=ids)


# ---------------------------------------------------------------- score


def score(dataset: str, settings: Settings | None = None) -> dict:
    """found / wrong / culprits from the API responses in both logs, units from the PBC log, and each result."""
    from auditclue.pbc import PbcGateway

    records = accusations(dataset)
    withdrawn = _withdrawn_ids(dataset)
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
