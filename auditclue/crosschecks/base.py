"""Shared machinery for the document cross-checks: the Mismatch model, the check registry, value helpers,
the derived records the Context builds, and a read-only view of the ledger and access-rights tables.

Nothing here is keyed to a document kind name or a practice value. A document's role is read from the
fact kinds it carries; table rows are recognised by the `details` dict the reader attaches to row facts.
A few label words are used where the document system has no fact kind for the idea (which amount is a
document's total, which date is the payment date, which change-log column is old/new, which HR action
means leaving); they are listed in the constants below.
"""

import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Callable

from pydantic import BaseModel, Field

from auditclue.facts import ACTOR_KINDS, Fact

# --- innocent explanations a reviewer must rule out (playbook §5), worded per situation ----------
REVERSED = "reversed later: check whether a later entry or adjustment corrected it"
TYPO = "typo in the account: check whether only one payment really went there and was recovered"
DELEGATION = "valid delegation: check the delegations register for that person and date"
DECLARED = "declared interest: check the disclosures register"
DECLARED_LATE = "declared late: the disclosure exists but was filed after the dealings began"
MISSING = "missing paperwork: an outdated or incomplete record is an evidence gap, not evidence"
HOUSEHOLD = "household or joint account: payee and holder may share the account openly (same address)"
NOT_ARRANGED = ("the holder may not have arranged this: establish who put the account on the payee's record "
                "(bank-detail change history, payee setup 'entered by', HR actions)")
SAME_NAME = "same name, different person: confirm identity (address, employee number) before relying on it"
SETTLEMENT = "final settlement: one severance or final pay shortly after leaving, backed by an approved HR action"
REHIRE = "documented re-hire or extension: check the HR actions and the personnel file"
CHANGE_REQUEST = "authorised request: check the change request (form, ticket, call-back) behind the change"
SPLIT = "split or partial payment: check for further bank rows, fees or currency conversion"

# People who DID something on a document (the lead candidates); every other role is context.
ACTING_KINDS = frozenset({
    "requested_by", "received_by", "approved_by", "approval_recorded_by", "prepared_by", "released_by",
    "counted_by", "logged_by", "overridden_by", "entered_by", "changed_by", "onboarded_by", "claimed_by",
})
# Roles worth listing as context (who appears in the documents, and how).
ROLE_KINDS = ACTOR_KINDS - {"statement", "person_mention", "issuer", "sent_message", "received_message",
                            "household_contact"}
ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)(?=\S*[A-Za-z])\S{6,}$")  # one token with letters and digits
PLAIN_DECIMAL = re.compile(r"^-?\d+(\.\d+)?$")  # the reader's normalised amount form

# Label words, where the document system has no fact kind for the idea.
TOTAL_WORDS = (("net",), ("total",), ("amount", "due", "debited", "credited"))  # by priority
NOT_TOTAL_WORDS = ("deduction", "sub", "tax")
PAYMENT_DATE_WORDS = ("value", "payment", "pay date", "paid", "reimburs", "settle")
LEAVING_WORDS = ("leave", "leaver", "left", "terminat", "exit")
ACTIVE_WORDS = ("active", "reinstat")
REHIRE_WORDS = ("hire", "reinstat", "extension")


class Mismatch(BaseModel):
    """Two or more documents (or a document and the ledger) that disagree. Never an accusation."""

    check: str
    entry_ids: list[str]
    document_ids: list[str]
    document_kinds: list[str] = Field(default_factory=list)  # distinct kinds of those documents
    fact_ids: list[str]  # the disagreeing facts and the facts the description cites
    persons: list[str] = Field(default_factory=list)  # people the documents show DID something here
    person_roles: dict[str, list[str]] = Field(default_factory=dict)  # candidate -> roles
    context_persons: list[str] = Field(default_factory=list)  # people who merely appear (payee, holder, manager)
    context_roles: dict[str, list[str]] = Field(default_factory=dict)
    names: list[str] = Field(default_factory=list)  # names with no established person ID
    counterparties: list[str] = Field(default_factory=list)  # accounts, entities, references involved
    description: str
    innocent_checks: list[str] = Field(default_factory=list)
    severity_hint: float = Field(ge=0.0, le=1.0)


@dataclass
class CheckSpec:
    name: str
    func: Callable[["Context"], list[Mismatch]]  # noqa: F821
    needs: tuple[tuple[str, ...], ...]  # each tuple: at least one of these fact kinds ("ledger" = a db)
    summary: str


REGISTRY: dict[str, CheckSpec] = {}


def crosscheck(name: str, *, needs: tuple[tuple[str, ...], ...], summary: str = ""):
    """Register a check. `needs`: for each tuple, at least one fact kind in it must be present."""

    def wrap(func):
        REGISTRY[name] = CheckSpec(name, func, needs, summary or (func.__doc__ or "").strip().splitlines()[0])
        return func

    return wrap


# --- small value helpers ---------------------------------------------------------------------


def to_amount(text: str | None) -> Decimal | None:
    """A plain decimal as the reader normalises amounts ('3412.37'); anything else is None."""
    if text is None or not PLAIN_DECIMAL.match(str(text).strip()):
        return None
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def to_date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def period_start(text: str | None) -> date | None:
    """A date, or the first day of a `YYYY-MM` period."""
    day = to_date(text)
    if day is None and text and re.fullmatch(r"\d{4}-\d{2}", str(text).strip()):
        day = to_date(str(text).strip() + "-01")
    return day


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def fact_date(fact: Fact) -> date | None:
    return to_date(fact.date) or (to_date(fact.value) if fact.kind == "date" else None)


def row_key(fact: Fact) -> str:
    """The table row a fact belongs to: its locator without the column part."""
    return fact.locator.split(" col ")[0]


def has_word(text: str | None, words) -> bool:
    low = (text or "").casefold()
    return any(w in low for w in words)


def median_or_none(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


# --- derived records --------------------------------------------------------------------------


@dataclass
class Payment:
    """Money moved into (or out of) `account`, as one document or one bank-statement row states it."""

    account: str
    day: date | None
    entry: str | None
    payee_key: str | None  # person ID, party ID, or "name:<normalised name>"
    payee_name: str | None
    payee_pid: str | None
    amount: Decimal | None  # the document's labelled total, or the bank row's amount
    account_fact: Fact | None
    amount_fact: Fact | None
    date_fact: Fact | None
    party_fact: Fact | None
    document_id: str
    source: str  # "document", "bank" or "account_record" (a first-paid date on a record about the account)

    @property
    def facts(self) -> list[Fact]:
        return [f for f in (self.account_fact, self.amount_fact, self.date_fact, self.party_fact) if f]


@dataclass
class MasterAccount:
    """An account on file for a party in its master or personnel record."""

    key: str
    account: str
    fact: Fact


@dataclass
class Holder:
    """Who a record about an account says holds it."""

    account: str
    name: str
    pid: str | None
    fact: Fact
    address_fact: Fact | None = None


@dataclass
class Change:
    """A change of bank details on a record."""

    record: str | None  # person ID or party ID whose record changed
    new: str | None
    old: str | None
    day: date | None
    changer_pid: str | None
    changer_name: str | None
    field_name: str | None
    facts: list[Fact] = field(default_factory=list)


class Ledger:
    """Read-only view of the case tables (ledger, access rights); every lookup may come back empty."""

    def __init__(self, db):
        self.db = db
        self._entries: dict[str, dict | None] = {}
        self._rights: dict[str, list[str]] | None = None

    def _query(self, sql: str) -> list[dict]:
        import json

        try:
            data = self.db.query(sql, "JSONEachRow").data()
        except Exception:  # missing table or column: nothing to say
            return []
        return [json.loads(line) for line in data.splitlines() if line.strip()]

    @staticmethod
    def _q(text: str) -> str:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    def entry(self, entry_id: str) -> dict | None:
        if entry_id not in self._entries:
            rows = self._query(f"SELECT entry_number, toString(posting_date) AS posting_date, document_number, memo, "
                               f"toString(amount) AS amount FROM entries WHERE entry_number = {self._q(entry_id)}")
            lines = self._query(f"SELECT account, toString(debit) AS debit, toString(credit) AS credit FROM "
                                f"ledger_lines WHERE entry_number = {self._q(entry_id)} ORDER BY line")
            if rows:
                row = rows[0]
                row["amount"] = to_amount(row["amount"])
                row["lines"] = [(ln["account"], to_amount(ln["debit"]) or Decimal(0),
                                 to_amount(ln["credit"]) or Decimal(0)) for ln in lines]
                self._entries[entry_id] = row
            else:
                self._entries[entry_id] = None
        return self._entries[entry_id]

    def later_references(self, entry_id: str) -> list[str]:
        """Later entries that name this entry in their memo, or repeat its document number and amount."""
        row = self.entry(entry_id)
        if row is None:
            return []
        pattern = self._q(r"(^|[^0-9A-Za-z])" + re.escape(entry_id) + r"($|[^0-9A-Za-z])")
        same_doc = ""
        if row.get("document_number") and row.get("amount") is not None:
            same_doc = (f" OR (document_number = {self._q(row['document_number'])} "
                        f"AND amount = toDecimal64({self._q(str(row['amount']))}, 2))")
        found = self._query(
            f"SELECT entry_number FROM entries WHERE entry_number != {self._q(entry_id)} "
            f"AND posting_date >= toDate({self._q(row['posting_date'])}) AND (match(memo, {pattern}){same_doc}) "
            f"ORDER BY posting_date, entry_number LIMIT 5")
        return [r["entry_number"] for r in found]

    def rights(self) -> dict[str, list[str]]:
        """Access rights by normalised title (empty when the records have none)."""
        if self._rights is None:
            self._rights = {}
            for row in self._query("SELECT title, `right` FROM access_rights"):
                title = " ".join(str(row.get("title", "")).split()).casefold()
                if title:
                    self._rights.setdefault(title, []).append(str(row.get("right", "")))
        return self._rights
