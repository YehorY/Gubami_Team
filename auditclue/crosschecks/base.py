"""Shared machinery for the document cross-checks: the Mismatch model, the check registry, and a
Context that indexes the facts once (payments, master-record accounts, account holders, bank-detail
changes) so each check stays short.

Nothing here is keyed to a document kind name, a label text or a practice value. A document's role is
read from the fact kinds it carries (a document with a `payee_account` and an `amount` is a payment
document; a document whose `bank_account` facts name a party it is about is a master record; a
document whose `bank_account` is its own reference is a document about that account). Table rows are
recognised by the `details` dict the reader attaches to row facts.
"""

import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Callable

from pydantic import BaseModel, Field

from auditclue.facts import ACTOR_KINDS, Fact

# The decoy explanations a reviewer must rule out (playbook §5), in plain words.
REVERSED = "reversed later: check whether a later entry or adjustment corrected it"
TYPO = "typo with one real payment: check whether only one payment really left the bank"
DELEGATION = "valid delegation: check the delegations register for that person and date"
DECLARED = "declared interest: check the disclosures register"
MISSING = "missing paperwork: an outdated or incomplete record is an evidence gap, not evidence"

# Roles that say a person acts on (or is the subject of) a document; messages, free-text statements,
# mentions and household contacts are context, not a role in the transaction.
ROLE_KINDS = ACTOR_KINDS - {"statement", "person_mention", "issuer", "sent_message", "received_message",
                            "household_contact"}
ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)(?=\S*[A-Za-z])\S{6,}$")  # one token with letters and digits
AMOUNT_TEXT = re.compile(r"^-?\d+\.\d{1,2}$")


class Mismatch(BaseModel):
    """Two or more documents (or a document and the ledger) that disagree. Never an accusation."""

    check: str
    entry_ids: list[str]
    document_ids: list[str]
    document_kinds: list[str] = Field(default_factory=list)  # distinct kinds of those documents
    fact_ids: list[str]  # the exact facts that disagree
    persons: list[str] = Field(default_factory=list)  # person IDs named in those documents
    person_roles: dict[str, list[str]] = Field(default_factory=dict)  # person ID -> roles (fact kinds)
    names: list[str] = Field(default_factory=list)  # names with no person ID (outside parties)
    counterparties: list[str] = Field(default_factory=list)  # accounts, entities, references involved
    description: str
    innocent_checks: list[str] = Field(default_factory=list)
    severity_hint: float = Field(ge=0.0, le=1.0)


@dataclass
class CheckSpec:
    name: str
    func: Callable[["Context"], list[Mismatch]]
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
    try:
        value = Decimal(str(text).replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        return None
    return value if value.is_finite() else None


def to_date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def fact_date(fact: Fact) -> date | None:
    return to_date(fact.date) or (to_date(fact.value) if fact.kind == "date" else None)


def row_key(fact: Fact) -> str:
    """The table row a fact belongs to: its locator without the column part."""
    return fact.locator.split(" col ")[0]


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
    amounts: list[Decimal]
    facts: list[Fact]
    document_id: str
    source: str  # "document", "bank" or "account_record" (a first-paid date on a record about the account)


@dataclass
class MasterAccount:
    """An account on file for a party in its master or personnel record."""

    key: str  # person ID or party ID
    account: str
    fact: Fact


@dataclass
class Holder:
    """Who a record about an account says holds it."""

    account: str
    name: str
    pid: str | None
    fact: Fact
    address: str | None = None


@dataclass
class Change:
    """A change of bank details on a record."""

    record: str | None  # person ID or party ID whose record changed
    new: str | None
    old: str | None
    day: date | None
    changer_pid: str | None
    changer_name: str | None
    facts: list[Fact] = field(default_factory=list)


class Ledger:
    """Read-only view of the ledger tables for a few entries (None-safe: every lookup may miss)."""

    def __init__(self, db):
        self.db = db
        self._entries: dict[str, dict | None] = {}

    def _query(self, sql: str) -> list[dict]:
        import json

        try:
            data = self.db.query(sql, "JSONEachRow").data()
        except Exception:  # missing table or column: the ledger simply has nothing to say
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
        if row.get("document_number"):
            same_doc = (f" OR (document_number = {self._q(row['document_number'])} "
                        f"AND amount = toDecimal64({self._q(str(row['amount']))}, 2))")
        found = self._query(
            f"SELECT entry_number FROM entries WHERE entry_number != {self._q(entry_id)} "
            f"AND posting_date >= toDate({self._q(row['posting_date'])}) AND (match(memo, {pattern}){same_doc}) "
            f"ORDER BY posting_date, entry_number LIMIT 5")
        return [r["entry_number"] for r in found]
