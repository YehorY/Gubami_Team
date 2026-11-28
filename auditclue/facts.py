"""Facts extracted from PBC documents: who did what, with the source of each statement.

A Fact never judges anyone; it records what one document states, with a verbatim `quote` and a
`locator` inside that document so a reviewer can check it.

Field conventions:
- `label` is the label exactly as written in the document (`Requested by`, `Holding`, ...).
- `subject_name` / `person_id` name the actor of the fact (the requester, the owner, the sender).
  For non-person kinds (`amount`, `bank_account`, `field`, ...) in a document that is about one
  employee (it carries a `Person ID` row), the subject is that employee; otherwise it is empty.
- `resolution` says how `person_id` was found: `id` (written next to the name, or the document's
  own `Person ID` row, and confirmed by the staff list when one is given), `id_unknown` (the written
  ID is not on the staff list; kept as written), `id_name_mismatch` (the staff list gives that ID to
  a different name; kept as written), `name` (exact match on the staff list after case/whitespace
  normalisation), or None (unresolved: the name stays in `subject_name`).
- A `field` (or any other kind) whose value is written `Name (p-xxxxx)` carries that person, even
  when its label is not one the reader knows; the label is kept as written.
- `counterparty` is what the fact is about: the registered entity for `owner_of`/`director`, the
  other party of a message, the record changed for `changed_by`, the first cell of a table row for
  row facts, otherwise the document's own reference (`PO-60186`, `ACCT-...`).
- `value` is normalised: dates ISO `YYYY-MM-DD` (timestamps `YYYY-MM-DDTHH:MM`), amounts as a
  decimal string without separators or currency. The original text is kept in `quote`.
- `kind == "field"` is the catch-all for a labelled value with no specific kind: `label` holds the
  label, `value` the (normalised) value. No labelled value is dropped; only empty values
  (`None recorded`, `-`) produce no fact.
- `needs_review=True` means the fact is NOT established: the parser was unsure about it (a wrapped
  value it joined, an irregular or page-broken table row) and no LLM has confirmed it yet, or the
  parser and Gemini disagree about it (both versions are kept, each with `needs_review=True`; the
  reason is in the cache's `parse_warnings`). A consumer treats a fact as established only when
  `not fact.needs_review and not fact.unverified_quote`, and a person link as established only when,
  in addition, `fact.resolution in ("id", "name")`. In a PDF about one employee (a payslip), the facts
  the parser attributes to that employee (amounts, fields carrying the document's `Person ID`) also
  carry `needs_review` until reconciliation has confirmed the employee.
- Parser and Gemini facts are reconciled from Gemini's stored reading of the document (the cache's
  `llm_reading`), so a new reader version re-reconciles without a new Gemini call.
- `details` holds the whole table row (header -> normalised cell) for facts taken from a table,
  or extra context (message subject, address lines). It never holds a reading mark: how a Gemini quote was
  found in the text ("line", "pair") is `quote_match` (task 26: consumers read a non-empty `details` as a
  table row, so a mark there made a header total look like a row). A stored fact with the mark in `details`
  is moved to `quote_match` when it is loaded.
"""

import hashlib
from typing import Literal

from pydantic import BaseModel, Field, model_validator

FactKind = Literal[
    # people acting on a transaction
    "requested_by",
    "received_by",  # "Accepted by" on goods receipts
    "approved_by",
    "approval_recorded_by",
    "prepared_by",
    "released_by",
    "counted_by",
    "logged_by",
    "overridden_by",
    "entered_by",  # who keyed a bank account by hand
    "changed_by",  # value = changed field, details = old/new values, date = timestamp
    "onboarded_by",
    "claimed_by",
    "sales_rep",
    "manager",
    "employee",
    "household_contact",
    # ownership and control
    "owner_of",
    "director",
    "declared_interest",
    # parties and accounts
    "party",  # a company or person in a role (Supplier, Bill to, Seller, Grantee, ...)
    "issuer",
    "payer",
    "beneficiary",
    "payee_name",
    "account_holder",
    "bank_counterparty",
    "bank_account",
    "payee_account",
    "address",
    # terms and values
    "payment_terms",
    "amount",
    "date",
    # correspondence
    "sent_message",
    "received_message",
    "statement",  # a statement in free text, extracted by the LLM
    # catch-alls
    "line",  # a table row with no more specific fact
    "person_mention",  # a `Name (p-xxxxx)` seen outside any recognised field
    "field",
]

FACT_KINDS: tuple[str, ...] = FactKind.__args__  # type: ignore[attr-defined]

# Kinds whose subject is a person or organisation named in the value.
ACTOR_KINDS = frozenset(
    {
        "requested_by", "received_by", "approved_by", "approval_recorded_by", "prepared_by",
        "released_by", "counted_by", "logged_by", "overridden_by", "entered_by", "changed_by",
        "onboarded_by", "claimed_by", "sales_rep", "manager", "employee", "household_contact",
        "owner_of", "director", "declared_interest", "party", "issuer", "payer", "beneficiary",
        "payee_name", "account_holder", "bank_counterparty", "sent_message", "received_message",
        "statement", "person_mention",
    }
)


class Fact(BaseModel):
    fact_id: str = ""
    document_id: str
    doc_kind: str
    entry_ids: list[str] = Field(default_factory=list)
    kind: FactKind
    label: str | None = None
    subject_name: str | None = None
    person_id: str | None = None
    resolution: Literal["id", "name", "id_unknown", "id_name_mismatch"] | None = None
    counterparty: str | None = None
    value: str | None = None
    date: str | None = None
    quote: str
    locator: str
    details: dict[str, str] = Field(default_factory=dict)
    source: Literal["parser", "llm"] = "parser"
    unverified_quote: bool = False  # an LLM fact from a document with no text to check the quote against
    needs_review: bool = False  # the parser was unsure here, or the parser and Gemini disagree: NOT established
    quote_match: Literal["line", "pair"] | None = None  # how a Gemini quote was found in the text (reader_llm)

    @model_validator(mode="before")
    @classmethod
    def _mark_out_of_details(cls, data):
        """A reading mark stored in `details` by an earlier reader version moves to `quote_match`."""
        if isinstance(data, dict) and isinstance(data.get("details"), dict) and "quote_match" in data["details"]:
            details = dict(data["details"])
            mark = details.pop("quote_match")
            data = {**data, "details": details}
            if mark in ("line", "pair") and not data.get("quote_match"):
                data["quote_match"] = mark
        return data

    def model_post_init(self, __context) -> None:
        if not self.fact_id:
            key = "|".join(
                str(part or "") for part in (self.document_id, self.kind, self.locator, self.subject_name, self.value)
            )
            # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
            self.fact_id = "fact-" + hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
