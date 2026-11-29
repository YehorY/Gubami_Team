"""Shared pieces of the document reader: the intermediate representation every format parser
produces, value normalisation, and the one declarative table that maps labels to fact kinds.

Format parsers (reader_html, reader_csv, reader_pdf) only find labelled values, tables and
messages. They never decide what a label means; `label_kind` / `column_kind` below do, for all
formats alike.
"""

import contextvars
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

EMPTY_VALUES = {"", "-", "none recorded", "n/a"}


@dataclass
class Pair:
    """One labelled value. `lines` are the value's lines as written (an address = several)."""

    label: str
    lines: list[str]
    locator: str
    section: str | None = None
    uncertain: bool = False  # the parser guessed here (e.g. joined a wrapped value): facts need review

    @property
    def raw(self) -> str:
        return "; ".join(line for line in self.lines if line)


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    locator: str  # base locator, e.g. 'lines "Shareholders"'
    title: str | None = None
    uncertain_rows: set[int] = field(default_factory=set)  # indexes into `rows` the parser guessed at
    position: tuple[int, int] | None = None  # (page, line) of the header, when the format has lines (PDF)


@dataclass
class Message:
    index: int
    sender: str
    at: str
    to: str
    subject: str
    body: str


@dataclass
class Parsed:
    title: str | None = None
    pairs: list[Pair] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    text: str = ""
    warnings: list[str] = field(default_factory=list)  # what the parser was unsure about
    unsure: bool = False  # True: the facts may be incomplete or wrong; the LLM should check the document


# --- normalisation ---------------------------------------------------------------------------

_DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%m/%d/%Y")
_TIMESTAMP_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S")
_AMOUNT = re.compile(r"^(?P<cur>[A-Z]{3}\s+)?(?P<num>-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)$")
ID_LIKE = re.compile(r"^[A-Za-z]+-[\w.-]*\d[\w.-]*$")


def clean(text: str) -> str:
    return " ".join((text or "").replace("\xa0", " ").split())


def is_empty(text: str | None) -> bool:
    return clean(text or "").casefold() in EMPTY_VALUES


# task 44: the day/month order of the document being read (`reading_order`), for numeric dates whose own value does
# not show it; None: the ledger's detected order (`auditclue.registers`), else month first as before
_READING_ORDER: contextvars.ContextVar[bool | None] = contextvars.ContextVar("reading_order", default=None)
_NUMERIC = re.compile(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DAY_MONTH = re.compile(rf"\b\d{{1,2}}\.? {_MONTH},? \d{{4}}\b", re.IGNORECASE)
_MONTH_DAY = re.compile(rf"\b{_MONTH} \d{{1,2}}, \d{{4}}\b", re.IGNORECASE)


def document_day_order(text: str) -> bool | None:
    """How a document writes its numeric dates: True day first, False month first, None when it does not show it or
    contradicts itself. Evidence: a numeric date with a part above 12, else a date written with its month in words
    ("4 March 2025" day first, "March 4, 2025" month first)."""
    parts = [(int(a), int(b)) for a, b, y in _NUMERIC.findall(text or "") if _date_parts(int(a), int(b), int(y))]
    first, second = any(a > 12 for a, _ in parts), any(b > 12 for _, b in parts)
    if first != second:
        return first
    if first and second:
        return None
    day, month = bool(_DAY_MONTH.search(text or "")), bool(_MONTH_DAY.search(text or ""))
    return day if day != month else None


def fallback_day_first(dotted: bool) -> bool:
    """Task 49 (review 2): the one precedence for a numeric date whose own value and document show no order, shared by
    the readers and the registers: dotted dates are day first (no one writes month.day.year), else the ledger's
    detected order (ingest_summary.json), else month first."""
    if dotted:
        return True
    from auditclue.registers import _LEDGER  # the ledger's detected order

    return bool(_LEDGER["day_first"]) if _LEDGER["day_first"] is not None else False


@contextmanager
def reading_order(day_first: bool | None):
    """Numeric dates read while inside follow `day_first` when their own value does not show the order."""
    token = _READING_ORDER.set(day_first)
    try:
        yield
    finally:
        _READING_ORDER.reset(token)


def _date_parts(a: int, b: int, year: int) -> bool:
    """Task 57: day and month in range (one of them a month) and a plausible year, so a reference number such as
    02-55-1234 is never read as a date."""
    return 1900 <= year <= 2100 and 1 <= a <= 31 and 1 <= b <= 31 and min(a, b) <= 12


def _numeric_date(value: str) -> str | None:
    match = re.fullmatch(r"(\d{1,2})([/.])(\d{1,2})\2(\d{4})", value)
    if not match:
        return None
    a, b, year = int(match.group(1)), int(match.group(3)), int(match.group(4))
    if not _date_parts(a, b, year):
        return None
    if a > 12 or b > 12:
        day_first = a > 12
    else:
        day_first = _READING_ORDER.get()
        if day_first is None:
            day_first = fallback_day_first(match.group(2) == ".")
    day, month = (a, b) if day_first else (b, a)
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def normalise_date(text: str) -> str | None:
    """ISO date (`YYYY-MM-DD`) or timestamp (`YYYY-MM-DDTHH:MM`), or None if `text` is not one. A slashed numeric date
    (task 44): the order its own value shows, else its document's (`reading_order`), else the ledger's, else month
    first."""
    value = clean(text)
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        if fmt == "%m/%d/%Y":
            continue
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return _numeric_date(value)


def normalise_amount(text: str) -> str | None:
    """`USD 3,229.20` -> `3229.20`; None unless `text` is only a number (optionally with currency).
    A bare integer (`30`, `2025`) counts only with a currency written before it."""
    match = _AMOUNT.match(clean(text))
    if not match:
        return _other_amount(clean(text))
    currency, number = match.group("cur"), match.group("num")
    if not currency and "." not in number and "," not in number:
        return None
    try:
        return str(Decimal(number.replace(",", "")))
    except InvalidOperation:
        return None


_SYMBOL_OR_CODE = re.compile(r"[$€£¥₹]|\b[A-Z]{3}\b")


def _other_amount(value: str) -> str | None:
    """Task 44: an amount the plain form does not cover, read with ingest's tested parser (auditclue.parsing): a
    currency symbol or a trailing code ("$63.25", "63.25 EUR"), brackets for a negative, a decimal comma when the value
    shows one ("1.234,50"). A bare whole number still needs a currency."""
    from auditclue.parsing import COMMA_EVIDENCE, parse_amount

    if not value or not re.search(r"\d", value) or ID_LIKE.match(value) or re.search(r"[A-Za-z]-?\d|\d-?[A-Za-z]", value):
        return None  # a reference ("BAY-20", "INV-2025") or a code glued to digits is no amount
    decimal = "," if re.search(COMMA_EVIDENCE, value) else "."
    amount = parse_amount(value, decimal)
    if amount is None:
        return None
    digits = re.sub(r"[^0-9.,]", "", value)
    if not _SYMBOL_OR_CODE.search(value) and not re.search(r"[.,]\d{1,2}$", digits):
        return None  # a bare whole number ("30", "2025") is no amount without a currency
    return str(amount)


def norm_label(label: str) -> str:
    return clean(label).rstrip(":").strip().casefold()


# --- the declarative label table -------------------------------------------------------------
# label (casefolded, as written) -> fact kind. Any label not listed becomes `amount` (amount-like
# label and value), `date` (date value) or `field`. Columns of multi-row tables use the same table.

LABEL_KINDS: dict[str, str] = {
    # people acting
    "requested by": "requested_by", "ordered by": "requested_by", "requisitioned by": "requested_by",
    "accepted by": "received_by", "received by": "received_by", "signed for by": "received_by",
    "approved by": "approved_by", "authorised by": "approved_by", "authorized by": "approved_by",
    "approval recorded by": "approval_recorded_by",
    "prepared by": "prepared_by", "raised by": "prepared_by", "submitted by": "prepared_by",
    "released by": "released_by", "dispatched by": "released_by",
    "counted by": "counted_by", "logged by": "logged_by",
    "duplicate check overridden by": "overridden_by", "billing release overridden by": "overridden_by",
    "overridden by": "overridden_by",
    "beneficiary account keyed manually by": "entered_by", "account entered on that payment by": "entered_by",
    "keyed by": "entered_by", "entered by": "entered_by",
    "changed by": "changed_by", "modified by": "changed_by",
    "supplier onboarded by": "onboarded_by", "customer onboarded by": "onboarded_by", "onboarded by": "onboarded_by",
    "claimant": "claimed_by",
    "sales representative": "sales_rep", "account rep": "sales_rep", "account manager": "sales_rep",
    "manager": "manager", "line manager": "manager",
    "employee": "employee",
    "declared interest": "declared_interest", "interest declared": "declared_interest",
    "shareholder": "owner_of", "member": "owner_of", "partner": "owner_of", "owner": "owner_of",
    "beneficial owner": "owner_of",
    "director": "director", "officer": "director",
    # parties
    "supplier": "party", "customer": "party", "seller": "party", "buyer": "party", "vendor": "party",
    "grantor": "party", "grantee": "party", "landlord": "party", "tenant": "party", "lender": "party",
    "bill to": "party", "ship to": "party", "deliver to": "party", "to": "party", "from": "party",
    "entity": "party", "party": "party",
    "issuer": "issuer", "source": "issuer",
    "payer": "payer",
    "beneficiary name": "beneficiary", "beneficiary": "beneficiary",
    "payee name as keyed": "payee_name", "payee name": "payee_name", "payee": "payee_name",
    "account holder": "account_holder",
    "counterparty": "bank_counterparty",
    # accounts
    "remittance account": "bank_account", "bank account": "bank_account", "payroll account": "bank_account",
    "expense reimbursement account": "bank_account", "debited account": "bank_account",
    "credited account": "bank_account", "debit account": "bank_account", "payer account": "bank_account",
    "old account": "bank_account", "account": "bank_account",
    "beneficiary account": "payee_account", "paid to account": "payee_account",
    "reimbursed to account": "payee_account", "new remittance account": "payee_account",
    "new account": "payee_account",
    # addresses
    "address": "address", "home address": "address", "holder address": "address",
    "registered address": "address", "address as keyed": "address", "invoicing address": "address",
    "billing address": "address",
    # terms
    "payment terms": "payment_terms", "terms (days)": "payment_terms", "terms": "payment_terms",
}

# "Signed for <organisation name>" names a signatory: kept as a `party` (the person who signed) with the
# label as written and `details["signatory_for"]` = the organisation (see `is_signatory`). Only a name
# written as one (capitalised words, no digits) counts: "Signed for goods", "Signed for delivery by" and
# "Signed for on <date>" are not signatories. Exact labels in LABEL_KINDS win ("signed for by").
_SIGNED_FOR = re.compile(r"^signed for\s+(?P<org>.+)$", re.IGNORECASE)
_NAME_CONNECTORS = {"of", "and", "&", "the", "de", "la", "du", "der", "van", "von", "y", "e", "for"}
SIGNATORY_KEY = "signatory_for"


def signatory_for(label: str | None) -> str | None:
    """The organisation a `Signed for <organisation>` label names, or None."""
    match = _SIGNED_FOR.match(clean(label or "").rstrip(":").strip())
    if not match or norm_label(label or "") in LABEL_KINDS:
        return None
    org = match.group("org").strip()
    words = org.split()
    if re.search(r"\d", org) or not words[0][:1].isupper() or words[-1].casefold() == "by":
        return None
    if not all(w[:1].isupper() or w.casefold() in _NAME_CONNECTORS or not w[:1].isalpha() for w in words):
        return None
    return org


def is_signatory(fact) -> bool:
    """A `party` fact naming the person who signed for an organisation (`details["signatory_for"]`)."""
    return fact.kind == "party" and bool(fact.details.get(SIGNATORY_KEY))

# Block labels of a document's sender and of its addressee (an invoice's `FROM` block and its `BILL TO`
# block). The PDF reader takes the issuer's registry ID from a sender block, never from an addressee block.
SENDER_LABELS = frozenset({"from", "supplier", "seller", "vendor", "issuer", "sender", "landlord", "lessor"})
BUYER_LABELS = frozenset({"bill to", "billed to", "ship to", "deliver to", "sold to", "invoice to", "buyer",
                          "customer", "to", "tenant", "lessee"})

# Labels with no specific kind that the PDF path must still recognise in running text.
KNOWN_FIELD_LABELS = {
    "no.", "date", "reference", "value date", "journal entry", "voucher", "purpose", "beneficiary bank",
    "wire reference", "registration number", "legal form", "jurisdiction", "incorporated on", "status",
    "customer id", "supplier id", "sales order", "customer order reference", "delivery terms",
    "employee number", "person id", "title", "department", "pay period", "pay type", "pay date",
    "net pay", "gross pay", "total deductions", "total due", "total", "net", "sales tax", "amount",
    "party id", "lease", "premises", "rent period", "order date", "invoice date", "purchase order",
    "supplier invoice", "customer invoice", "invoice amount", "payment date", "payment reference",
    "category", "site", "bank", "first paid on", "first payment", "set up from", "posting date",
    "journal type", "reason", "approval route", "reverses entry", "facility", "facility type",
    "transaction", "period", "due on", "counted on", "adjustment journal", "accepted on",
    "submitted on", "reimbursed on", "hire date", "leave date", "approval limit", "role",
    "monthly gross pay", "price", "agreement date", "settlement date", "recorded on", "parcel",
    "contract value", "signed on", "term start", "term end", "shipped on", "carrier",
}

# Multi-row table columns whose meaning depends on the section heading above the table.
# (words in the section title, column label, kind, column whose cell becomes the fact's value)
SECTION_COLUMNS: list[tuple[tuple[str, ...], str, str, str | None]] = [
    (("shareholder", "member", "partner", "owner"), "name", "owner_of", "holding"),
    (("director", "officer", "manager"), "name", "director", "role"),
    (("household", "contact"), "contact", "household_contact", "relationship"),
]

# For row facts of these kinds, the value comes from this column.
ROW_VALUE_COLUMN = {"changed_by": "field", "owner_of": "holding", "director": "role"}

# For row facts of these kinds, the date comes from this column (else: first timestamp, then first date).
ROW_DATE_COLUMN = {"changed_by": "changed at"}

# For row facts of these kinds, the counterparty comes from this column (else: the row key or the document).
ROW_COUNTERPARTY_COLUMN = {"changed_by": "record"}

# A multi-row table with one of these columns lists amounts per party (claim lines, invoice lines):
# each amount-like cell becomes an `amount` fact with that party as counterparty.
LINE_PARTY_COLUMNS = {"merchant", "vendor", "payee", "supplier", "customer"}

AMOUNT_HINTS = ("amount", "total", "price", "pay", "value", "paid", "claimed", "cost", "balance", "limit",
                "payout", "target", "booked", "debit", "credit", "tax", "variance", "withheld", "due", "net",
                "gross", "clawback")

# Labels that, in a document about one employee, name that employee.
PRIMARY_NAME_LABELS = {"employee", "claimant", "name"}
PRIMARY_ID_LABEL = "person id"


def label_kind(label: str, value: str) -> str:
    """The fact kind for a labelled value (key/value pairs, single-row tables, PDF text)."""
    key = norm_label(label)
    if key in LABEL_KINDS:
        return LABEL_KINDS[key]
    if signatory_for(label):
        return "party"
    if normalise_amount(value) is not None and (
        any(hint in key for hint in AMOUNT_HINTS) or clean(value)[:1].isalpha() or re.search(r"\.\d{2}$", value)
    ):
        return "amount"
    if normalise_date(value) is not None:
        return "date"
    return "field"


# Ownership and control tables (`owner_of` / `director` rows from a section title) are read only on a
# registry-type document (its kind names a register) or from a table that has the kind's value column
# (`holding`, `role`): "Team members" or "Account managers" elsewhere name no owner or director.
_CONTROL_KINDS = ("owner_of", "director")


def is_registry_kind(doc_kind: str) -> bool:
    """A registry-type document: kind `registry` or `registry_<something>` (`registry_extract`)."""
    kind = (doc_kind or "").casefold()
    return kind == "registry" or kind.startswith("registry_")


def column_kind(section: str | None, column: str, *, headers: list[str] | None = None,
                registry: bool = True) -> tuple[str | None, str | None]:
    """(kind, value column) for a column of a multi-row table, or (None, None) if it is not a fact.
    `registry=False` (not a registry-type document): a title gives `owner_of` / `director` only when
    the table has that kind's value column (`headers`)."""
    title = (section or "").casefold()
    key = norm_label(column)
    heads = {norm_label(h) for h in headers or []}
    for words, label, kind, value_column in SECTION_COLUMNS:
        if key == label and any(word in title for word in words):
            if kind in _CONTROL_KINDS and not registry and value_column not in heads:
                continue
            return kind, value_column
    kind = LABEL_KINDS.get(key)
    if kind is None or kind == "party" and key in ("to", "from", "entity", "party"):
        return None, None
    return kind, ROW_VALUE_COLUMN.get(kind)


def normalise_value(kind: str, value: str) -> str:
    """The stored value: ISO date or plain decimal amount where the text is one, else the text."""
    text = clean(value)
    if kind in ("amount", "field", "date"):
        return normalise_date(text) or normalise_amount(text) or text
    return text
