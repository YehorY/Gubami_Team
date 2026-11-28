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
SETTLEMENT_RUN = ("status set to active to process an approved final settlement: confirm it was set back and nothing "
                  "was paid after")
NOT_LATE = "declared after onboarding but before any payment: confirm the timing against the disclosures policy"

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
# Whole-word vocabularies (matched on word tokens, never substrings: "inactive" is not "active").
LEAVING_STATUS = {"leaver", "left", "terminated", "termination", "resigned", "dismissed", "retired", "exited"}
ACTIVE_STATUS = {"active", "reinstated", "rehired"}
LEAVING_ACTIONS = {"termination", "terminated", "resignation", "dismissal", "retirement", "leaver", "redundancy"}
REHIRE_ACTIONS = {"rehire", "rehired", "reinstatement", "reinstated", "reengagement", "extension"}
SETTLEMENT_ACTIONS = {"severance", "settlement", "final"}
NEGATED_ACTIONS = {"withdrawn", "withdraw", "cancelled", "canceled", "rescinded", "reversed", "revoked", "void"}
NEGATIONS = NEGATED_ACTIONS | {"no", "not", "non"}
LEAVING_MODIFIERS = {"voluntary", "involuntary", "compulsory", "employment", "contract", "mutual", "agreed", "summary",
                     "immediate"}
STATUS_FIELDS = {"payroll", "employment", "employee"}
PAY_SOURCE_WORDS = {"payroll", "pay", "salary", "salaries", "wages"}  # ledger sources that record an employee's pay
PAYMENT_SOURCE_WORDS = {"payable", "payables", "disbursement", "disbursements", "payment", "payments", "cash"}  # the status field that says whether someone is employed
# Claim knowledge (verbatim quote only): a message to the claimant that states a difference between the receipt and
# the claim: a discrepancy phrase AND the word receipt AND an amount/claim word, not negated; or both figures.
DISCREPANCY = re.compile(r"\b(differs?|difference|discrepanc\w*|mismatch\w*|does not match|do not match|"
                         r"doesn't match|not match|exceeds?|higher than|more than|lower than|less than|lower total|"
                         r"shows less|over the receipt)\b", re.I)
RECEIPT_WORD = re.compile(r"\breceipts?\b", re.I)
CLAIM_OBJECT = re.compile(r"\b(amounts?|totals?|claim|claims|claimed)\b", re.I)
NEGATED_DISCREPANCY = re.compile(r"\b(no|not any|without)\s+(difference|discrepanc\w*|mismatch\w*)\b|\bdo(es)? not differ\b|"
                                 r"\bagrees?\b|(?<!not )(?<!n't )\bmatch(es)?\b|\bnot (less|lower|more|higher) than\b|"
                                 r"\ball (fine|good|in order)\b", re.I)
# A note that accepts the claim (approval, documents on file) is not telling the claimant of a difference.
APPROVAL_NOTE = re.compile(r"\b(approved|approve|on file|accepted|in order)\b", re.I)
# Maintaining a claim: the claimant reasserts the amounts or refuses a correction. Supplying a document, asking a
# question or acknowledging is not maintaining.
MAINTAIN = re.compile(r"\b(as submitted|stand by|amounts? (are|is) (correct|right|as claimed)|amounts? stands?|"
                      r"is correct|are correct|no (change|correction) (is )?needed|will not (change|amend|correct)|"
                      r"won't (change|amend|correct)|refuse|keep the amounts?)\b", re.I)
SUPPLYING = re.compile(r"\b(attach|attached|enclose|enclosed|send|sending|second receipt|another receipt)\b", re.I)
CONCESSION = re.compile(r"\b(repay|refund|pay back|correct(ed|ion)?|mistake|error|you are right|apologi[sz]e|sorry)\b",
                        re.I)
# Holder knowledge: what a message by the arranger must be about besides naming the party.
BANK_TOPIC = re.compile(r"\b(bank|account|remittance|re-?issued|re-?numbered|new number)\b", re.I)


def leaving_action(action: str | None) -> bool:
    """An HR action type that as a whole means leaving: its last word is a leaving word and nothing negates it
    ('termination', 'resignation'; not 'retirement_plan_enrolment', 'end_of_probation_no_termination')."""
    tokens = re.findall(r"[a-z]+", (action or "").casefold())
    if not tokens or tokens[-1] not in LEAVING_ACTIONS or set(tokens) & NEGATIONS:
        return False
    # a leaving word modifying another noun ends something else ('secondment_termination', 'phased_retirement')
    return set(tokens[:-1]) <= LEAVING_MODIFIERS


def quoted(fact) -> str:
    """What a document says, verbatim and in quotation marks; a summary is never put in quotation marks."""
    text = (fact.quote or "").strip()
    if text:
        return f'"{text}"'
    return f"(summary) {fact.value}" if fact.value else "(no text)"
# A label defines leaving only when it is a leave/termination date, not a leave of absence ("Parental leave from").
LEAVING_LABELS = ({"leave", "date"}, {"leaving", "date"}, {"termination", "date"}, {"termination"},
                  {"last", "working", "day"})
# Knowledge: what a message must be about to count as the person having been told of the contradiction.
CLAIM_TOPIC = ({"receipt", "receipts"}, {"differ", "differs", "different", "mismatch", "exceeds", "higher", "more"})
SIGNED_TOPIC = ({"signed", "sign", "accepted", "received"}, {"myself", "himself", "herself", "themselves", "own"})


def words(text: str | None) -> set[str]:
    """Lower-case word tokens (letters only): 'payroll_status' -> {'payroll', 'status'}."""
    return set(re.findall(r"[a-z]+", (text or "").casefold()))


def leaving_label(label: str | None) -> bool:
    return words(label) in [set(w) for w in LEAVING_LABELS]


def about(text: str | None, topic: tuple[set[str], ...]) -> bool:
    """True when the text has at least one word from every group of the topic."""
    tokens = words(text)
    return all(tokens & group for group in topic)


# --- severity ----------------------------------------------------------------------------------
# Every check scores a mismatch from three explicit components (the confirmed pattern so far is all three):
#   contradiction  0..1  a document contradicts the booking or another document about money, quantity,
#                        account or date (strength of the contradiction; 0 = none)
#   benefit        bool  a person the documents identify exactly is paid, reimbursed or owns the counterparty
#   knowledge      bool  a statement or message shows that person was told, or said, something inconsistent
# plus, for patterns without a contradiction, `conduct` (the base of a conduct-only pattern), `adjust`
# (negative signals: shared household, own account, reversal...) and `explained` (an approved action, a
# recorded reason, a valid delegation or a timely disclosure accounts for it). Combination:
#   contradiction + benefit + knowledge  0.80 .. 0.95
#   contradiction + benefit              0.60 .. 0.75
#   contradiction + knowledge            0.50 .. 0.65
#   contradiction only                   0.30 .. 0.50
#   no contradiction: conduct (capped at CONDUCT_CAP), +0.15 with benefit (cap 0.60), +0.10 with knowledge
#   explained                            capped at EXPLAINED_CAP
CONDUCT_CAP = 0.45
EXPLAINED_CAP = 0.35


@dataclass
class Severity:
    contradiction: float = 0.0
    benefit: bool = False
    knowledge: bool = False
    conduct: float = 0.0
    adjust: float = 0.0
    explained: bool = False

    def score(self) -> float:
        c = max(0.0, min(1.0, self.contradiction))
        if c > 0:
            if self.benefit and self.knowledge:
                s = 0.80 + 0.15 * c
            elif self.benefit:
                s = 0.60 + 0.15 * c
            elif self.knowledge:
                s = 0.50 + 0.15 * c
            else:
                s = 0.30 + 0.20 * c
        else:
            s = min(self.conduct, CONDUCT_CAP) + (0.10 if self.knowledge else 0.0)
            s = min(s + 0.15, 0.60) if self.benefit else min(s, CONDUCT_CAP)
        s += self.adjust
        if self.explained:
            s = min(s, EXPLAINED_CAP)
        return round(max(0.01, min(1.0, s)), 3)

    def components(self) -> dict:
        return {"contradiction": round(self.contradiction, 3), "benefit": self.benefit, "knowledge": self.knowledge,
                "explained": self.explained, "conduct_only": self.contradiction <= 0,
                "conduct": round(self.conduct, 3), "adjust": round(self.adjust, 3)}


class Mismatch(BaseModel):
    """Two or more documents (or a document and the ledger) that disagree. Never an accusation."""

    check: str
    entry_ids: list[str]  # the scheme: entries whose money the disagreement is about
    context_entry_ids: list[str] = Field(default_factory=list)  # entries of documents cited only for context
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
    severity_components: dict = Field(default_factory=dict)  # see Severity: contradiction, benefit, knowledge, ...
    # per candidate: which components rest on THIS person (benefit and knowledge are personal)
    person_components: dict[str, dict] = Field(default_factory=dict)
    # what would decide it (task 17): {kind, subject_person, reason, for_person, ...}; the gate copies a request to the
    # case of `for_person`
    document_requests: list[dict] = Field(default_factory=list)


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
    """A plain decimal as the reader normalises amounts ('1234.56'); anything else is None."""
    if text is None or not PLAIN_DECIMAL.match(str(text).strip()):
        return None
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


# task 44: document id -> the day/month order its numeric dates show (`registers.doc_day_order`), set by the Context
# from the document's own values. Document ids are content hashes, so an entry never goes stale.
DOC_DAY_ORDER: dict[str, bool] = {}


def to_date(text: str | None, doc: str | None = None) -> date | None:
    """A date from a document or register cell: ISO first, else any form the shared parser reads (task 23). `doc`:
    the document the cell comes from; a numeric date that does not show its own day/month order follows the order
    the rest of that document shows (task 44), else the ledger's."""
    from auditclue.registers import to_day_in

    return to_day_in(text, DOC_DAY_ORDER.get(doc) if doc else None)


def period_start(text: str | None) -> date | None:
    """A date, or the first day of a `YYYY-MM` period."""
    day = to_date(text)
    if day is None and text and re.fullmatch(r"\d{4}-\d{2}", str(text).strip()):
        day = to_date(str(text).strip() + "-01")
    return day


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def fact_date(fact: Fact) -> date | None:
    return to_date(fact.date, fact.document_id) or (to_date(fact.value, fact.document_id) if fact.kind == "date"
                                                    else None)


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
    placeholder: bool = False  # the document's "name" is placeholder text with no capital letter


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


# Task 45: query text -> JSONEachRow answer, for the database whose content key is _ANSWERS_KEY. The loop re-runs
# the cross-checks every batch on an unchanged database, asking the same few hundred questions again (later
# references, entries, first entries naming a party). Invalidation: the key is every table of the database with its
# engine, metadata time and columns, plus every active part with its path, modification time, rows and checksum. Parts
# are immutable (an insert, mutation or merge makes new ones), DDL changes the columns or tables, and the path names the
# database directory and table UUID, so any change of the data or a different database gives a new key, and a new key
# empties the cache. The key is read once per Ledger (one cross-check run) and per accuse.DbLedger; only MergeTree
# tables are trusted.
_ANSWERS: dict[str, str] = {}
_ANSWERS_KEY: tuple | None = None
_ANSWERS_MAX = 50_000


def _content_key(db) -> tuple | None:
    """The content key of `db` (see `_ANSWERS`), or None when it cannot be read or a table is not a MergeTree."""
    try:
        tables = db.query("SELECT name, engine, toString(metadata_modification_time), toString(uuid) "
                          "FROM system.tables WHERE database = currentDatabase() ORDER BY name", "TSV").data()
        parts = db.query("SELECT table, name, path, toString(modification_time), rows, hash_of_all_files "
                         "FROM system.parts WHERE database = currentDatabase() AND active ORDER BY table, name",
                         "TSV").data()
        columns = db.query("SELECT table, name, type FROM system.columns WHERE database = currentDatabase() "
                           "ORDER BY table, position", "TSV").data()
    except Exception:  # noqa: BLE001 - no key, no cache
        return None
    if any(len(row.split("\t")) < 2 or not row.split("\t")[1].endswith("MergeTree")
           for row in tables.splitlines() if row):
        return None
    return (tables, columns, parts)


def cached_answer(db, key: tuple | None, sql: str) -> str:
    """`db.query(sql, "JSONEachRow").data()`, from `_ANSWERS` when `key` (`_content_key(db)`) is the cache's key.
    Raises as the query does; only answers are cached. Callers parse the text themselves (their rows are their own)."""
    global _ANSWERS_KEY
    if key is not None and key == _ANSWERS_KEY:
        data = _ANSWERS.get(sql)
        if data is not None:
            return data
    data = db.query(sql, "JSONEachRow").data()
    if key is not None:
        if key != _ANSWERS_KEY or len(_ANSWERS) >= _ANSWERS_MAX:
            _ANSWERS.clear()
            _ANSWERS_KEY = key
        _ANSWERS[sql] = data
    return data


class Ledger:
    """Read-only view of the case tables (ledger, access rights); every lookup may come back empty."""

    def __init__(self, db):
        self.db = db
        self._entries: dict[str, dict | None] = {}
        self._rights: dict[str, list[str]] | None = None
        self._key: tuple | None = None
        self._keyed = False

    def _query(self, sql: str) -> list[dict]:
        import json

        if not self._keyed:
            self._key, self._keyed = _content_key(self.db), True
        try:
            data = cached_answer(self.db, self._key, sql)
        except Exception:  # missing table or column: nothing to say
            return []
        return [json.loads(line) for line in data.splitlines() if line.strip()]  # parsed anew: callers may edit rows

    def _file_order(self, sql: str) -> list[dict]:
        """`_query` of a plain SELECT from one record table, in the record file's row order (people.file_order)."""
        import json

        from auditclue.people import file_order

        try:
            data = file_order(self.db, sql)
        except Exception:  # missing table or column: nothing to say
            return []
        return [json.loads(line) for line in data.splitlines() if line.strip()]

    @staticmethod
    def _q(text: str) -> str:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    def entry(self, entry_id: str) -> dict | None:
        if entry_id not in self._entries:
            rows = self._query(f"SELECT entry_number, toString(posting_date) AS posting_date, document_number, memo, "
                               f"toString(amount) AS amount, toString(source) AS source FROM entries "
                               f"WHERE entry_number = {self._q(entry_id)}")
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

    def entries_mentioning(self, token: str, after: date) -> list[dict]:
        """Ledger entries after a date whose memo names the token as a whole word (e.g. an employee number)."""
        pattern = self._q(r"(^|[^0-9A-Za-z])" + re.escape(token) + r"($|[^0-9A-Za-z])")
        rows = self._query(f"SELECT entry_number, toString(posting_date) AS day, memo, toString(source) AS src "
                           f"FROM entries WHERE posting_date > toDate({self._q(after.isoformat())}) "
                           f"AND match(memo, {pattern}) ORDER BY entries.posting_date, entry_number LIMIT 20")
        return [{"entry_number": r["entry_number"], "posting_date": r["day"], "memo": r["memo"], "source": r["src"]}
                for r in rows]

    def sources(self) -> list[str]:
        return [r["src"] for r in self._query("SELECT DISTINCT toString(source) AS src FROM entries ORDER BY src")]

    def sources_naming(self, token: str, until: date) -> list[str]:
        """Ledger sources of entries up to a date whose memo names the token, most frequent first."""
        pattern = self._q(r"(^|[^0-9A-Za-z])" + re.escape(token) + r"($|[^0-9A-Za-z])")
        rows = self._query(f"SELECT toString(source) AS src, count() AS n FROM entries "
                           f"WHERE posting_date <= toDate({self._q(until.isoformat())}) AND match(memo, {pattern}) "
                           f"GROUP BY src ORDER BY n DESC, src")
        return [r["src"] for r in rows]

    def first_entry_naming(self, name: str, sources: set[str] | None = None) -> dict | None:
        """The earliest ledger entry whose memo names this party as a whole name (not as the start of a longer
        name such as '<name> Holdings'), among entries of the given ledger sources (payment-type sources)."""
        rows = self._query(f"SELECT entry_number, toString(posting_date) AS day, memo, toString(source) AS src "
                           f"FROM entries WHERE position(memo, {self._q(name)}) > 0 "
                           f"ORDER BY entries.posting_date, entry_number LIMIT 200")
        whole = re.compile(r"(^|[^0-9A-Za-z])" + re.escape(name) + r"(?!\s+[A-Z])($|[^0-9A-Za-z])")
        for r in rows:
            if whole.search(r["memo"] or "") and (sources is None or r["src"] in sources):
                return {"entry_number": r["entry_number"], "posting_date": r["day"], "memo": r["memo"],
                        "source": r["src"]}
        return None

    def rights(self) -> dict[str, list[str]]:
        """Access rights by normalised title (empty when the records have none)."""
        if self._rights is None:
            self._rights = {}
            for row in self._file_order("SELECT title, `right` FROM access_rights"):
                title = " ".join(str(row.get("title", "")).split()).casefold()
                if title:
                    self._rights.setdefault(title, []).append(str(row.get("right", "")))
        return self._rights
