"""Frontend contract v0.3: typed snapshot and run-log models, writers and a reference checker.

Source of truth: `docs/frontend_contract_v0.md` (enums §1, snapshot §2, run log §3). Field names
are frozen and copied from it exactly. This module stands alone: it imports nothing else from
`auditclue`, so the frontend-facing shape cannot drift because an internal model changed.

Strictness: every model forbids unknown keys, so a renamed or extra field fails validation, and
validates in strict mode (no "39" -> 39, no 1 -> True; an int is still accepted for a float).
Dates are `YYYY-MM-DD` strings, timestamps ISO 8601 strings with a zone (`...Z`). `state_change`
accepts only the key `from` (never `from_`).

Optional keys: keys the contract shows only on some objects (`ref.note`, document `sha256` /
`view_url` / `reason`, `practice_result.message`, `step` / `evidence_points_*` on
`state_change`) default to None and are always left out of the JSON when None, however the
object was built. Absent and null mean the same for them. Required keys that may be null
(`document_id`, `practice_result`, ...) are always written, as `null` when empty.

Shapes proposed by backend, not in contract examples:
- `RateLimitedEvent` (`rate_limited`): step, entry_ids, http_status, retry_after_s, units.
- `ExtractionFailedEvent` (`extraction_failed`): step, request_id, document_id, entry_id,
  parsed_by (the extractor that failed), reason.
- `WithdrawalEvent` (`withdrawal`): finding_id, accusation_id, http_status, reason.
- `Accusation.status` values (`not_sent | sent | failed | withdrawn`): the contract shows only
  `not_sent` and has no enum for it.
- `disclosure_refs` / `delegation_refs` hold `evidence_id`s of the same hypothesis that cite a
  disclosure or delegation record (the contract shows only empty lists).
- `evidence_id`s are unique across the whole snapshot (`check_references` enforces it).
- `topsis_score` / `rank` are nullable in the model; the golden data never uses null.

Contract 0.3 additions (all optional keys; a 0.2 snapshot still validates, and the models do not
gate keys by `contract_version`, so a "0.2" snapshot carrying 0.3 keys also validates):
- `entries[].memo`: the Memo column of the entry's first ledger line, verbatim (context, not evidence).
- `row` / `passage` refs: `file` is a safe records path (`check_record_path`); `row` >= 1 is the
  data row after the header (preamble lines, the blank line and the header are not counted);
  `view_url` = `records_view_url(file)`; `row_key` = first cell of the cited row. Records CSVs
  may be CRLF or LF (`read_records_csv`). A passage is located by `passage_found`
  (whitespace-insensitive substring of `record_text`).
- `hidden_links[].declared` is tri-state: true = on the disclosures register (needs `declared_on`,
  equal to the cited register row's `row_key`; `declared_late` present exactly when the link's
  hypothesis has dated entries); false = register
  checked, not on it; absent = not checked.
- `hypotheses[].persons[].not_responsible_reason` (non-blank) / `not_responsible_evidence_ids`
  (needs a reason): never on the person of a finding on that hypothesis, never on a hypothesis
  where nothing has been read.

API server overlay (optional keys `auditclue.api` adds to `GET /snapshot`; never in a written
snapshot, so the golden files do not carry them):
- `findings[].fingerprint`: the approval hash of the finding (definition in `auditclue.api.fingerprint`
  and API_CONTRACT.md); the UI echoes it when it reviews.
- `findings[].authorization`: present while the auditor's authorisation of the finding is pending
  (recorded, not yet sent): `{status: "authorized", batch_id, at, twofa_mode, twofa_verified}`.
- `accusations[].withdrawal_requested_at`: when the auditor asked to withdraw it (not yet sent).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import threading
import warnings
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Union
from urllib.parse import quote

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    model_serializer,
    model_validator,
)

CONTRACT_VERSION = "0.3"
SUPPORTED_VERSIONS = ("0.2", "0.3")
DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "out"

# --- §1 enums ---------------------------------------------------------------------------------

State = Literal[
    "UNFLAGGED", "SUSPICION", "EVIDENCE_REQUESTED", "CLEARED_FOR_HYPOTHESIS",
    "READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION", "ACCUSED", "WITHDRAWN",
]
ExternalStatus = Literal["not_accused", "accused", "withdrawn"]
VerificationStatus = Literal["not_run", "passed", "failed"]
Role = Literal["preparer", "approver", "beneficiary", "interested_party"]
SubjectKind = Literal["supplier", "customer", "employee", "landlord", "lender", "internal", "unknown"]
KNOWN_SCHEMES = (
    "phantom_supplier", "fast_payment", "split_purchases", "duplicate_payments", "ghost_payroll",
    "expense_claims", "self_or_over_limit", "period_end_sales", "costs_as_assets", "price_drift",
)
Scheme = str  # may gain values (§1); the UI shows unknown values as plain text
EvidenceKind = Literal["supporting", "counter"]
EvidenceSource = Literal["registry", "history", "document"]
EvidenceLevel = Literal[1, 2, 3, 4]
DocumentStatus = Literal["served", "partial", "unavailable", "poor_quality"]
ParsedBy = Literal["csv", "html", "pdf_text", "gemini", "none"]
PolicySource = Literal["registry", "config", "unknown"]
ReviewDecision = Literal["approved", "rejected"]
Profile = Literal["practice", "final"]
TwofaMode = Literal["vonage", "offline"]
AccusationStatus = Literal["not_sent", "sent", "failed", "withdrawn"]  # proposed, see docstring

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})")


def _check_date(value: str) -> str:
    if not _DATE_RE.fullmatch(value):
        raise ValueError(f"date must be YYYY-MM-DD, got {value!r}")
    date.fromisoformat(value)
    return value


def _check_timestamp(value: str) -> str:
    if not _TS_RE.fullmatch(value):
        raise ValueError(f"timestamp must be ISO 8601 with a zone, got {value!r}")
    datetime.fromisoformat(value)
    return value


IsoDate = Annotated[str, AfterValidator(_check_date)]
Timestamp = Annotated[str, AfterValidator(_check_timestamp)]


def check_record_path(value: str) -> str:
    """A records path as listed in the records index: relative, `/`-separated, no `.`/`..`/empty
    segment, no backslash, drive letter or control character. Raises ValueError otherwise."""
    if not value:
        raise ValueError("record path is empty")
    if value.startswith("/") or re.match(r"[A-Za-z]:", value):
        raise ValueError(f"record path must be relative: {value!r}")
    if "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"record path has a backslash or control character: {value!r}")
    if any(seg in ("", ".", "..") for seg in value.split("/")):
        raise ValueError(f"record path has an empty, '.' or '..' segment: {value!r}")
    return value


RecordPath = Annotated[str, AfterValidator(check_record_path)]
RecordRow = Annotated[int, Field(ge=1)]


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


NonBlank = Annotated[str, AfterValidator(_non_blank)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    _optional_keys: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        cls._optional_keys = tuple(
            f.alias or name for name, f in cls.model_fields.items()
            if not f.is_required() and f.default is None
        )

    @model_serializer(mode="wrap")
    def _omit_optional_nulls(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        if isinstance(data, dict):
            for key in self._optional_keys:
                if key in data and data[key] is None:
                    del data[key]
        return data


# --- refs -------------------------------------------------------------------------------------


class RowRef(_Model):
    type: Literal["row"]
    file: RecordPath  # path relative to the records root, exactly as in the records index.csv
    row: RecordRow | None  # 1-based data row after the header (preamble, blank line, header not counted)
    note: str | None = None
    view_url: str | None = None  # 0.3: /records/<path>
    row_key: str | None = None  # 0.3: first cell of the cited row
    header_line: int | None = Field(default=None, ge=0)  # 2026-11-28: 0-based physical line of the header row


class EntriesRef(_Model):
    type: Literal["entries"]
    entry_ids: list[str]
    note: str | None = None


class FieldRef(_Model):
    type: Literal["field"]
    document_id: str
    page: int | None
    field: str
    document_value: str | None
    registry_value: str | None
    note: str | None = None
    quote: str | None = None  # 2026-11-28: text found verbatim in the document's text (whitespace collapsed)
    # task 40: a CSV document's cell, as on row refs: data row after the header, its first cell, the header's line
    row: RecordRow | None = None
    row_key: str | None = None
    header_line: int | None = Field(default=None, ge=0)


class PassageRef(_Model):
    type: Literal["passage"]
    file: RecordPath
    page: int | None
    passage: str
    note: str | None = None
    view_url: str | None = None  # 0.3: /records/<path>
    quote: str | None = None  # 2026-11-28: the passage text as located in the file


Ref = Annotated[Union[RowRef, EntriesRef, FieldRef, PassageRef], Field(discriminator="type")]


# --- §2 snapshot ------------------------------------------------------------------------------


class Labels(_Model):
    company: str
    person_label: str
    subject_label: str
    currency: str
    person_level: bool


class Budget(_Model):
    unit: Literal["entries"]
    cap: int
    spent: int
    floor: int | None = None  # 2026-11-28: optional; absent when no number of people to find is known (never 0)
    control_reserved: int | None = None  # 2026-11-28: optional; absent when no control sample is reserved
    control_spent: int
    metered_units: int | None = None  # 2026-11-28: the organiser's metered total from the PBC log, when it has one


class DisabledRule(_Model):
    rule_id: str
    missing: list[str]


class Stage0(_Model):
    ledger_lines: int
    entries: int
    parse_rate_by_source: dict[str, float]
    active_rules: list[str]
    disabled_rules: list[DisabledRule]
    engine: str | None = None  # 2026-11-28: the literal engine name, "chDB, embedded ClickHouse"
    timings_seconds: dict[str, float] | None = None  # 2026-11-28: stage times of the last prepare (clock values)


class Policy(_Model):
    policy_id: str
    value: int | float | str | bool | None
    source: PolicySource
    ref: Ref | None


class PersonNode(_Model):
    node_id: str
    kind: Literal["person"]
    label: str
    person_id: str
    employee_no: str
    title: str
    risk_points: int
    state: State


class SubjectNode(_Model):
    node_id: str
    kind: Literal["subject"]
    subject_kind: SubjectKind
    label: str
    subject_id: str
    in_registry: bool
    risk_points: int
    state: State


Node = Annotated[Union[PersonNode, SubjectNode], Field(discriminator="kind")]


class EdgeRoles(_Model):
    preparer: int
    approver: int
    beneficiary: int
    interested_party: bool


class HiddenLink(_Model):
    type: str
    evidence_id: str
    # 0.3, tri-state: true = on the disclosures register; false = register checked, not on it;
    # absent = not checked (never render absent as hidden).
    declared: bool | None = None
    declared_on: IsoDate | None = None  # required with declared: true (the register row's date)
    declared_late: bool | None = None  # only with declared: true; filed after the first cited entry

    @model_validator(mode="after")
    def _declared_rules(self) -> HiddenLink:
        if self.declared is True and self.declared_on is None:
            raise ValueError("declared: true needs declared_on")
        if self.declared is not True and (self.declared_on is not None or self.declared_late is not None):
            raise ValueError("declared_on / declared_late are only allowed with declared: true")
        return self


class Edge(_Model):
    edge_id: str
    person_id: str
    subject_id: str
    roles: EdgeRoles
    entry_count: int
    total_amount: float
    state: State
    hidden_links: list[HiddenLink]


class Line(_Model):
    line_id: str
    account: str
    debit: float | None
    credit: float | None


class Entry(_Model):
    entry_id: str
    date: IsoDate
    source: str
    subject_id: str | None
    invoice_no: str | None
    amount: float
    preparer_id: str | None
    approver_id: str | None
    rule_ids: list[str]
    requested: bool
    request_id: str | None
    lines: list[Line]
    memo: str | None = None  # 0.3: the ledger's Memo column, verbatim


class Severity(_Model):
    suspected_exposure: float
    verified_loss: float | None
    duration_days: int
    flagged_entry_count: int


SeverityBand = Literal["low", "medium", "high", "very_high"]


class CaseSeverity(_Model):
    """2026-11-28: how serious one finding or strong candidate is, from the ledger and the documents (rule in
    API_CONTRACT.md "Additions 2026-11-28")."""

    documented_amount: float
    documented_entries: list[str]
    extent_amount: float
    extent_entries: list[str]
    gain_to_person: float | None = None
    gain_basis: str | None = None
    exposure: float
    exposure_entry_count: int
    period_first: IsoDate | None
    period_last: IsoDate | None
    entry_count: int
    band: SeverityBand
    band_basis: NonBlank
    scale_source: str | None = None
    median_entry: float | None = None
    approval_limit: float | None = None
    sentence: NonBlank


class DocumentField(_Model):
    """2026-11-28: one value the reader established from a document."""

    field: str
    value: str
    page: int | None


class HypothesisPerson(_Model):
    person_id: str
    roles: list[Role]
    not_responsible_reason: NonBlank | None = None  # 0.3: one plain sentence
    not_responsible_evidence_ids: Annotated[list[str], Field(min_length=1)] | None = None  # 0.3

    @model_validator(mode="after")
    def _evidence_needs_reason(self) -> HypothesisPerson:
        if self.not_responsible_evidence_ids is not None and self.not_responsible_reason is None:
            raise ValueError("not_responsible_evidence_ids needs not_responsible_reason")
        return self


class Evidence(_Model):
    evidence_id: str
    kind: EvidenceKind
    source: EvidenceSource
    level: EvidenceLevel
    summary: str
    ref: Ref


class Hypothesis(_Model):
    hypothesis_id: str
    subject_id: str
    scheme: Scheme
    entry_ids: list[str]
    state: State
    topsis_score: float | None
    rank: int | None
    evidence_points: int
    severity: Severity
    persons: list[HypothesisPerson]
    supporting_evidence: list[Evidence]
    counter_evidence: list[Evidence]
    gaps: list[str]
    policy_refs: list[str]
    disclosure_refs: list[str]
    delegation_refs: list[str]
    scheme_description: str | None = None  # 2026-11-28: one plain sentence about the scheme
    display_order: int | None = Field(default=None, ge=1)  # 2026-11-28: conclusions first (rule in API_CONTRACT.md)
    # task 40: the findings whose accusation covers a ready case of this hypothesis (a person's ready cases are merged
    # into one finding, whose hypothesis_id is the primary case)
    finding_ids: Annotated[list[str], Field(min_length=1)] | None = None


class Document(_Model):
    document_id: str | None
    request_id: str
    entry_id: str
    filename: str | None
    content_type: str | None
    status: DocumentStatus
    parsed_by: ParsedBy
    sha256: str | None = None
    view_url: str | None = None
    reason: str | None = None
    fields: list[DocumentField] | None = None  # 2026-11-28: what the reader established from this document

    @model_validator(mode="after")
    def _id_matches_status(self) -> Document:
        if self.status == "unavailable":
            if self.document_id is not None:
                raise ValueError("an unavailable document has document_id null")
            return self
        if self.document_id is None or self.filename is None or self.view_url is None:
            raise ValueError(f"a {self.status} document needs document_id, filename and view_url")
        if self.status == "served" and (self.sha256 is None or self.content_type is None):
            raise ValueError("a served document needs sha256 and content_type")
        return self


class AccusationPreview(_Model):
    name: str
    employee_id: str
    transaction_ids: list[str]
    document_ids: list[str]
    reasoning: str


class Review(_Model):
    decision: ReviewDecision | None
    reason: str | None
    at: Timestamp | None


class FindingAuthorization(_Model):
    """API overlay: the auditor authorised this finding for accusation; the pipeline has not sent it."""

    status: Literal["authorized"]
    batch_id: str
    at: Timestamp
    twofa_mode: TwofaMode
    twofa_verified: bool


class FindingPromotion(_Model):
    """The auditor's recorded decision a promoted finding rests on (`candidate_promoted` in approvals.jsonl)."""

    promoted_by: NonBlank
    reason: NonBlank  # quoted verbatim in accusation.reasoning
    at: Timestamp
    case_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class NotToBlame(_Model):
    """Task 40: one sentence of the accusation's "Not to blame:" line, the staff it names and its cited sources."""

    text: NonBlank
    person_ids: Annotated[list[str], Field(min_length=1)]
    refs: list[Ref]


class FindingSendNote(_Model):
    """Task 56: why the sender does not send this finding now (`send_blocked`, `authorization_stale`)."""

    reason: NonBlank
    since: Timestamp | None = None


class Finding(_Model):
    finding_id: str
    hypothesis_id: str
    person_id: str
    responsibility_basis: list[Role]
    verification_status: VerificationStatus
    failed_checks: list[str]
    suspected_exposure: float
    verified_loss: float | None
    policy_refs: list[str]
    accusation: AccusationPreview
    review: Review
    external_status: ExternalStatus
    accusation_id: str | None
    # task 46: on a withdrawn finding, when the person's latest accusation was withdrawn: only review and authorisation
    # rows recorded after it count (the finding can be approved again, explicitly, and sent once more)
    withdrawn_at: Timestamp | None = None
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None  # API overlay
    authorization: FindingAuthorization | None = None  # API overlay
    # task 19a: a strong candidate an auditor promoted (absent on every finding the gate made ready)
    promoted: Literal[True] | None = None
    missing_elements: list[str] | None = None  # what the gate did not find, e.g. "no documented target"
    promotion: FindingPromotion | None = None
    severity: CaseSeverity | None = None  # 2026-11-28
    # task 37: the person acted on a superior's written instruction for this act: review who is responsible
    review_notes: list[NonBlank] | None = None
    not_to_blame: Annotated[list[NotToBlame], Field(min_length=1)] | None = None  # task 40
    # task 56: an earlier send's outcome is unknown (timeout, 5xx, a sender killed mid-POST): no sender sends this
    # person until GET /accuse settles it (or the operator marks it not sent)
    send_blocked: FindingSendNote | None = None
    # task 56: an authorisation of this finding exists, but for an earlier text: it no longer counts
    authorization_stale: FindingSendNote | None = None

    @model_validator(mode="after")
    def _promotion_keys(self) -> Finding:
        keys = (self.promoted, self.missing_elements, self.promotion)
        if any(k is not None for k in keys) and not all(k is not None for k in keys):
            raise ValueError("promoted, missing_elements and promotion come together")
        return self


class CandidatePromotion(_Model):
    """API overlay: the standing promotion recorded for this candidate; `current` is false once the evidence
    changed (the promotion has lapsed and builds no finding)."""

    promoted_by: NonBlank
    reason: NonBlank
    at: Timestamp
    case_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    current: bool


class CandidateLink(_Model):
    """Task 37: the primary an accomplice candidate acted with (their finding or strong candidate)."""

    person_id: str
    hypothesis_id: str
    relation: Literal["peer", "instructing_superior"]


class Candidate(_Model):
    """Task 19a: a strong candidate and what an auditor promoting it must see and send."""

    hypothesis_id: str
    person_id: str
    employee_no: str  # the auditor types it to confirm
    status: Literal["strong_candidate"]
    case_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]  # echo it in the promote request
    missing_elements: list[str]
    checks: list[str]  # every open check and counter-fact text; the promote request acknowledges exactly these
    refusals: list[str]  # why it can never be promoted as it stands (empty: promotable)
    promotable: bool
    promoted: bool  # the snapshot carries its promoted finding
    promotion: CandidatePromotion | None = None  # API overlay
    severity: CaseSeverity | None = None  # 2026-11-28
    kind: Literal["accomplice"] | None = None  # task 37: absent on an ordinary strong candidate
    accomplice_of: CandidateLink | None = None  # task 37: with kind "accomplice"

    @model_validator(mode="after")
    def _promotable(self) -> Candidate:
        if (self.kind is None) != (self.accomplice_of is None):
            raise ValueError("kind and accomplice_of come together")
        if self.promotable == bool(self.refusals):
            raise ValueError("promotable is true exactly when there is no refusal")
        if self.promoted and not self.promotable:
            raise ValueError("an unpromotable candidate carries no promoted finding")
        return self


class Request(_Model):
    request_id: str
    api_request_id: str | None
    step: int
    entry_ids: list[str] = Field(min_length=1, max_length=3)
    hypothesis_ids: list[str]
    selection_reason: str
    units: int
    charged: bool
    cache_hit: bool
    is_control: bool


class PracticeResult(_Model):
    correct: bool
    found: int
    culprits: int
    wrong: int
    entries_matched: int
    entries_cited: int
    message: str | None = None


class Accusation(_Model):
    accusation_id: str | None
    finding_id: str
    status: AccusationStatus
    sent_at: Timestamp | None
    twofa_mode: TwofaMode
    practice_result: PracticeResult | None
    withdrawal_requested_at: Timestamp | None = None  # API overlay
    # task 40: on a sent or withdrawn accusation: the payload sent equals the finding's current accusation
    sent_payload_current: bool | None = None


class AlertCase(_Model):
    """Task 64: the case an alert is about (every key optional), so the board can open it in one click."""

    finding_id: str | None = None
    hypothesis_id: str | None = None
    person_id: str | None = None
    person: str | None = None
    employee_no: str | None = None
    amount: float | None = None
    entries: int | None = None
    scale: str | None = None
    title: str | None = None
    scheme: str | None = None


class Alert(_Model):
    """Task 64: an open alert of state/alerts.jsonl: who must act (the operating agent or a human), what, and how."""

    alert_id: Annotated[str, Field(pattern=r"^A-[0-9a-f]{10}$")]
    level: Literal["urgent", "action", "info"]
    who: Literal["agent", "human"]
    message: NonBlank
    resolve: NonBlank
    raised_at: Timestamp
    case: AlertCase | None = None
    acked_at: Timestamp | None = None


class OperatorNote(_Model):
    """Task 64: a `tell <dataset> note` line: what the operator (the agent) is doing and why. Never an approval."""

    note_id: str
    at: Timestamp
    by: Literal["agent", "operator"]
    text: NonBlank


class PlanItem(_Model):
    """Task 64: one entry of the next planned batch (out/<dataset>/plan.txt of the previous export)."""

    entry_id: str
    tier: str
    score: float
    why: str


class OpeningSignal(_Model):
    signal_id: str
    fired: bool | None  # None: not available
    text: str
    why: str


class OpeningWorld(_Model):
    world: str
    name: str
    fired: int
    available: int
    of: int
    signals: list[OpeningSignal]


class OpeningSummary(_Model):
    """Task 64: the opening report's verdict (state/opening.json): the three worlds and the recommended split."""

    interpretation: str
    worlds: list[OpeningWorld]
    split: dict[str, int]


class Snapshot(_Model):
    contract_version: Literal["0.2", "0.3"]
    run_id: str
    generated_at: Timestamp
    profile: Profile
    dataset: str
    step: int
    labels: Labels
    budget: Budget
    stage0: Stage0
    policies: list[Policy]
    nodes: list[Node]
    edges: list[Edge]
    entries: list[Entry]
    hypotheses: list[Hypothesis]
    documents: list[Document]
    findings: list[Finding]
    requests: list[Request]
    accusations: list[Accusation]
    candidates: list[Candidate] | None = None  # task 19a: strong candidates (absent in golden data)
    # task 64 (all optional): open alerts (humans first, then urgent > action > info, larger amounts first), the
    # operator's notes (oldest first, last 50), the next planned batch and the opening verdict
    alerts: list[Alert] | None = None
    notes: list[OperatorNote] | None = None
    plan: list[PlanItem] | None = None
    opening: OpeningSummary | None = None


def dump_snapshot(snapshot: Snapshot) -> dict[str, Any]:
    """The snapshot as contract JSON (optional keys are left out when None)."""
    return snapshot.model_dump(mode="json", by_alias=True)


# --- §3 run log -------------------------------------------------------------------------------


class _Event(_Model):
    seq: int
    ts: Timestamp
    run_id: str


class RunStartEvent(_Event):
    type: Literal["run_start"] = "run_start"
    profile: Profile
    dataset: str
    config_hash: str
    unit_cap: int
    dry_run: bool


class Stage0Event(_Event):
    type: Literal["stage0"] = "stage0"
    entries: int
    parse_rate_by_source: dict[str, float]
    active_rules: list[str]
    disabled_rules: list[DisabledRule]
    person_level: bool
    ledger_lines: int | None = None  # 2026-11-28
    engine: str | None = None  # 2026-11-28


class RuleResultEvent(_Event):
    type: Literal["rule_result"] = "rule_result"
    rule_id: str
    flags: int
    hypotheses: int


class RankingItem(_Model):
    hypothesis_id: str
    topsis_score: float
    rank: int


class RankingEvent(_Event):
    type: Literal["ranking"] = "ranking"
    step: int
    top: list[RankingItem]
    dropped_criteria: list[str]


class RequestEvent(_Event):
    type: Literal["request"] = "request"
    step: int
    request_id: str
    entry_ids: list[str] = Field(min_length=1, max_length=3)
    hypothesis_ids: list[str]
    selection_reason: str
    units: int
    charged: bool
    cache_hit: bool
    is_control: bool
    budget_spent: int


class ServedDocument(_Model):
    document_id: str
    entry_id: str
    content_type: str
    parsed_by: ParsedBy


class UnavailableDocument(_Model):
    entry_id: str
    status: Literal["partial", "unavailable", "poor_quality"]  # never "served"
    reason: str | None


class DocumentsEvent(_Event):
    type: Literal["documents"] = "documents"
    step: int
    request_id: str
    served: list[ServedDocument]
    unavailable: list[UnavailableDocument]


class PbcRejectedEvent(_Event):
    type: Literal["pbc_rejected"] = "pbc_rejected"
    step: int
    entry_ids: list[str]
    http_status: int
    code: str
    reason: str
    units: int


class RateLimitedEvent(_Event):
    """Shape proposed by backend, not in contract examples."""

    type: Literal["rate_limited"] = "rate_limited"
    step: int | None
    entry_ids: list[str]
    http_status: int
    retry_after_s: float | None
    units: int


class ExtractionFailedEvent(_Event):
    """Shape proposed by backend, not in contract examples."""

    type: Literal["extraction_failed"] = "extraction_failed"
    step: int | None
    request_id: str | None
    document_id: str
    entry_id: str
    parsed_by: ParsedBy
    reason: str


class ComparedField(_Model):
    field: str
    document_value: str | None
    registry_value: str | None
    match: bool
    meaning: str


class RoleAdded(_Model):
    person_id: str
    role: Role


class ComparisonEvent(_Event):
    type: Literal["comparison"] = "comparison"
    step: int
    entry_id: str
    document_id: str
    fields: list[ComparedField]
    evidence_ids: list[str]
    roles_added: list[RoleAdded]


class StateChangeEvent(_Event):
    type: Literal["state_change"] = "state_change"
    step: int | None = None
    hypothesis_id: str
    from_: State = Field(alias="from")
    to: State
    evidence_points_before: int | None = None
    evidence_points_after: int | None = None


class VerifyEvent(_Event):
    type: Literal["verify"] = "verify"
    hypothesis_id: str
    finding_ids: list[str]
    verification_status: VerificationStatus
    failed_checks: list[str]


class ReviewDecisionEvent(_Event):
    type: Literal["review_decision"] = "review_decision"
    finding_id: str
    decision: ReviewDecision
    reason: str | None


class AccusationEvent(_Event):
    type: Literal["accusation"] = "accusation"
    finding_id: str
    accusation_id: str | None
    twofa_mode: TwofaMode
    twofa_verified: bool
    http_status: int
    practice_result: PracticeResult | None


class WithdrawalEvent(_Event):
    """Shape proposed by backend, not in contract examples."""

    type: Literal["withdrawal"] = "withdrawal"
    finding_id: str
    accusation_id: str
    http_status: int
    reason: str | None


class OperatorNoteEvent(_Event):
    """Task 64: a `tell note` of the operator (the agent): what it is doing and why. Never an approval."""

    type: Literal["operator_note"] = "operator_note"
    note_id: str
    by: Literal["agent", "operator"]
    text: NonBlank


class AlertEvent(_Event):
    """Task 64: an alert raised or resolved (state/alerts.jsonl)."""

    type: Literal["alert"] = "alert"
    alert_id: Annotated[str, Field(pattern=r"^A-[0-9a-f]{10}$")]
    state: Literal["raised", "resolved"]
    level: Literal["urgent", "action", "info"]
    who: Literal["agent", "human"]
    message: NonBlank
    resolve: NonBlank


class RunEndEvent(_Event):
    type: Literal["run_end"] = "run_end"
    budget_spent: int
    stop_reason: str


Event = Annotated[
    Union[
        RunStartEvent, Stage0Event, RuleResultEvent, RankingEvent, RequestEvent, DocumentsEvent,
        PbcRejectedEvent, RateLimitedEvent, ExtractionFailedEvent, ComparisonEvent,
        StateChangeEvent, VerifyEvent, ReviewDecisionEvent, AccusationEvent, WithdrawalEvent,
        RunEndEvent, OperatorNoteEvent, AlertEvent,
    ],
    Field(discriminator="type"),
]
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
EVENT_TYPES = (
    "run_start", "stage0", "rule_result", "ranking", "request", "documents", "pbc_rejected",
    "rate_limited", "extraction_failed", "comparison", "state_change", "verify",
    "review_decision", "accusation", "withdrawal", "run_end", "operator_note", "alert",
)


def dump_event(event: BaseModel) -> dict[str, Any]:
    """One run-log event as contract JSON (optional keys are left out when None)."""
    return event.model_dump(mode="json", by_alias=True)


# --- writers ----------------------------------------------------------------------------------


_FCNTL_WARNED = False


def _flock(f: Any, lock: bool) -> None:
    """Exclusive inter-process lock where `fcntl` exists (POSIX); elsewhere warn once and go on."""
    global _FCNTL_WARNED
    try:
        import fcntl
    except ImportError:
        if lock and not _FCNTL_WARNED:
            _FCNTL_WARNED = True
            warnings.warn("fcntl unavailable: RunLog has no inter-process lock on this platform",
                          RuntimeWarning, stacklevel=3)
        return
    fcntl.flock(f.fileno(), fcntl.LOCK_EX if lock else fcntl.LOCK_UN)


def records_view_url(path: str) -> str:
    """`view_url` of a records file: `/records/` + the path with each segment URL-encoded.
    Raises ValueError for an unsafe path (see `check_record_path`)."""
    return "/records/" + quote(check_record_path(path), safe="/")


def read_records_csv(text: str) -> tuple[list[list[str]], list[str], list[list[str]]]:
    """(preamble, header, data rows) of a records CSV, CRLF or LF.

    The preamble is every record before the first empty record (blank line); the next record is
    the header. A file with no blank line (the records `index.csv`) has an empty preamble.
    """
    records = list(csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline="")))
    if [] in records:
        cut = records.index([])
        preamble, rest = records[:cut], records[cut + 1:]
    else:
        preamble, rest = [], records
    rest = [r for r in rest if r]
    return preamble, (rest[0] if rest else []), rest[1:]


def record_text(path: Path) -> str:
    """The text a `passage` is located in: HTML with every tag replaced by a space (<style>/<script>
    content dropped) and entities decoded, PDF text layer (needs pypdf), other files as is;
    whitespace runs collapsed to one space. Match with `passage_found`."""
    from html.parser import HTMLParser

    path = Path(path)
    if path.suffix.lower() in (".html", ".htm"):
        parts: list[str] = []

        class _Strip(HTMLParser):
            skip = 0

            def handle_starttag(self, tag, attrs):  # noqa: ANN001
                self.skip += tag in ("style", "script")

            def handle_endtag(self, tag):  # noqa: ANN001
                self.skip -= tag in ("style", "script") and self.skip > 0

            def handle_data(self, data):  # noqa: ANN001
                if not self.skip:
                    parts.append(data)

        parser = _Strip(convert_charrefs=True)
        parser.feed(path.read_text(encoding="utf-8"))
        text = " ".join(parts)
    elif path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        text = " ".join(page.extract_text() or "" for page in PdfReader(path).pages)
    else:
        text = path.read_bytes().decode("utf-8", errors="replace")
    return " ".join(text.split())


def passage_found(passage: str, text: str) -> bool:
    """The one locator rule (also in API_CONTRACT.md): `text` is `record_text` (every tag counts as a
    space, entities decoded); drop a trailing "…" from the passage (it marks a cut), then remove
    all whitespace from both; the passage must be a substring of the text. Matching is
    whitespace-insensitive, so it does not matter whether a tag boundary had a space or not."""
    needle = "".join(passage.strip().removesuffix("…").split())
    return bool(needle) and needle in "".join(text.split())


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_snapshot(snapshot: Snapshot, out_dir: Path = DEFAULT_OUT_DIR, *,
                   dumped: dict[str, Any] | None = None) -> Path:
    """Write `snapshot.json` atomically (temp file in the same directory, then rename). `dumped`: the caller's
    `dump_snapshot(snapshot)` of this same snapshot, when it has one (task 45: not dumped again)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "snapshot.json"
    fd, tmp = tempfile.mkstemp(prefix=".snapshot.", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_json_text(dump_snapshot(snapshot) if dumped is None else dumped))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


class RunLog:
    """Append-only `run.jsonl`.

    `append` assigns the next `seq` and a `ts`, validates the event against the contract and
    writes one flushed, fsynced JSON line; `read(after_seq)` returns lines with `seq > after_seq`.

    One writer process is the supported setup. As a guard, `append` holds an exclusive
    `fcntl.flock` on the file (POSIX only; elsewhere it warns once and runs without it) and re-reads the last `seq` under it, so a second writer (another
    process or another `RunLog` on the same file) can never assign a `seq` twice. A torn last line
    (a crash mid-write) is skipped by `read` and terminated with a newline before the next append.
    """

    def __init__(self, out_dir: Path = DEFAULT_OUT_DIR, run_id: str | None = None) -> None:
        self.out_dir = Path(out_dir)
        self.path = self.out_dir / "run.jsonl"
        self.run_id = run_id
        self._lock = threading.Lock()

    @staticmethod
    def _parse(text: str) -> list[dict[str, Any]]:
        out = []
        for raw in text.split("\n"):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
            except json.JSONDecodeError:
                continue  # torn line from an interrupted write
            if isinstance(line, dict) and isinstance(line.get("seq"), int):
                out.append(line)
        return out

    def append(self, event: BaseModel | dict[str, Any], ts: str | None = None) -> int:
        data = dump_event(event) if isinstance(event, BaseModel) else dict(event)
        data["ts"] = ts or _utc_now()
        if self.run_id is not None:
            data.setdefault("run_id", self.run_id)
        data["seq"] = 0
        EVENT_ADAPTER.validate_python(data)  # fail before taking the lock or touching the file
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path, "a+b") as f:
            _flock(f, True)
            try:
                # Task 45: the file is re-read under the lock only when it is not exactly as this instance's last
                # append left it. Invalidation: the cache holds (device, inode, size, mtime_ns) taken by fstat after
                # our own fsynced write; any write by anyone else (another process or another RunLog) changes the size
                # or the mtime, and a replaced file changes the inode, so the next append re-reads and re-parses.
                st = os.fstat(f.fileno())
                stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
                cached = getattr(self, "_tail", None)
                if cached is not None and cached[0] == stamp:
                    last, torn = cached[1], False
                else:
                    f.seek(0)
                    content = f.read().decode("utf-8", errors="replace")
                    lines = self._parse(content)
                    last = max(line["seq"] for line in lines) if lines else 0
                    torn = bool(content) and not content.endswith("\n")
                seq = last + 1
                data["seq"] = seq
                out = dump_event(EVENT_ADAPTER.validate_python(data))
                ordered = {k: out[k] for k in ("seq", "ts", "run_id", "type")}
                ordered.update(out)
                text = json.dumps(ordered, ensure_ascii=False, separators=(",", ":")) + "\n"
                if torn:
                    text = "\n" + text  # terminate a torn last line
                self._tail = None  # nothing is trusted while the write is in flight
                f.write(text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
                st = os.fstat(f.fileno())
                self._tail = ((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns), seq)
            finally:
                _flock(f, False)
        return seq

    def read(self, after_seq: int = 0) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        text = self.path.read_text(encoding="utf-8", errors="replace")
        return [line for line in self._parse(text) if line["seq"] > after_seq]


# --- reference checker ------------------------------------------------------------------------


def check_references(snapshot: Snapshot, records_root: Path | None = None) -> list[str]:
    """Every ID the snapshot cites must resolve to an object in the same snapshot.

    Returns human-readable problems (empty list = consistent). Covers person, subject, entry,
    request, hypothesis, finding, document, evidence, policy and accusation IDs, duplicates, and
    the structural rules of the contract: evidence kind matches its list, an accusation preview
    names the finding's person, a finding's person is a candidate on its hypothesis and carries
    no `not_responsible_*`, no `not_responsible_*` on a hypothesis where nothing has been read,
    a declared link cites a disclosures-register row whose `row_key` is `declared_on`, and
    `declared_late` agrees with the first cited entry's date.

    With `records_root` (the directory holding the records `index.csv`), every `row` / `passage`
    ref is also checked against the files: listed in the index, present, `row` within the data
    rows, `row_key` equal to that row's first cell, passage found by the locator rule.
    """
    problems: list[str] = []
    listed: set[str] | None = None
    if records_root is not None:
        index_path = Path(records_root) / "index.csv"
        if index_path.is_file():
            try:
                listed = {r[0] for r in read_records_csv(index_path.read_bytes().decode("utf-8"))[2] if r}
            except (UnicodeDecodeError, csv.Error) as exc:
                problems.append(f"records index.csv cannot be read ({exc})")
                listed = set()
        else:
            problems.append(f"records root {str(records_root)!r} has no index.csv")
            listed = set()
    tables: dict[str, list[list[str]]] = {}
    texts: dict[str, str | None] = {}

    def check_record_file(where: str, ref: RowRef | PassageRef) -> None:
        assert listed is not None and records_root is not None
        if ref.file not in listed:
            problems.append(f"{where}: record file {ref.file!r} not listed in the records index")
            return
        path = Path(records_root) / ref.file
        if not path.is_file():
            problems.append(f"{where}: record file {ref.file!r} not found")
            return
        if isinstance(ref, RowRef):
            if ref.row is None:
                return
            if ref.file not in tables:
                try:
                    tables[ref.file] = read_records_csv(path.read_bytes().decode("utf-8"))[2]
                except (UnicodeDecodeError, csv.Error) as exc:
                    tables[ref.file] = []
                    problems.append(f"{where}: cannot read {ref.file!r} as a UTF-8 CSV ({exc})")
                    return
            rows = tables[ref.file]
            if ref.row_key is None:
                problems.append(f"{where}: row {ref.row} of {ref.file!r} has no row_key, so it cannot be verified")
            if ref.row > len(rows):
                problems.append(f"{where}: row {ref.row} beyond the {len(rows)} data rows of {ref.file!r}")
            elif ref.row_key is not None and rows[ref.row - 1][0] != ref.row_key:
                problems.append(f"{where}: row_key {ref.row_key!r} but row {ref.row} of {ref.file!r} "
                                f"starts with {rows[ref.row - 1][0]!r}")
        else:
            if ref.file not in texts:
                try:
                    texts[ref.file] = record_text(path)
                except Exception as exc:  # broken PDF, not UTF-8, pypdf missing: report, never raise
                    texts[ref.file] = None
                    problems.append(f"{where}: cannot read {ref.file!r} ({type(exc).__name__}: {exc})")
            text = texts[ref.file]
            if text is None:
                return
            if not text.strip():
                problems.append(f"{where}: {ref.file!r} has no text to locate the passage in")
            elif not passage_found(ref.passage, text):
                problems.append(f"{where}: passage {ref.passage[:40]!r} not found in {ref.file!r}")

    def index(kind: str, ids: list[str]) -> set[str]:
        seen: set[str] = set()
        for i in ids:
            if i in seen:
                problems.append(f"duplicate {kind} {i!r}")
            seen.add(i)
        return seen

    persons = index("person_id", [n.person_id for n in snapshot.nodes if isinstance(n, PersonNode)])
    subjects = index("subject_id", [n.subject_id for n in snapshot.nodes if isinstance(n, SubjectNode)])
    index("node_id", [n.node_id for n in snapshot.nodes])
    index("edge_id", [e.edge_id for e in snapshot.edges])
    entries = index("entry_id", [e.entry_id for e in snapshot.entries])
    requests = index("request_id", [r.request_id for r in snapshot.requests])
    hypotheses = index("hypothesis_id", [h.hypothesis_id for h in snapshot.hypotheses])
    findings = index("finding_id", [f.finding_id for f in snapshot.findings])
    documents = index("document_id", [d.document_id for d in snapshot.documents if d.document_id])
    policies = index("policy_id", [p.policy_id for p in snapshot.policies])
    evidence_by_hyp = {
        h.hypothesis_id: {e.evidence_id for e in h.supporting_evidence + h.counter_evidence}
        for h in snapshot.hypotheses
    }
    evidence = index("evidence_id", [
        e.evidence_id for h in snapshot.hypotheses for e in h.supporting_evidence + h.counter_evidence
    ])
    persons_by_hyp = {h.hypothesis_id: {p.person_id for p in h.persons} for h in snapshot.hypotheses}
    evidence_home = {e.evidence_id: (h, e) for h in snapshot.hypotheses
                     for e in h.supporting_evidence + h.counter_evidence}
    entry_dates = {e.entry_id: e.date for e in snapshot.entries}
    served_entries = {d.entry_id for d in snapshot.documents if d.document_id is not None}

    def something_read(h: Hypothesis) -> bool:
        """True when something was read for `h`: a served document on its entries, or a document
        (`field`) or record (`row` / `passage`) ref among its evidence."""
        if any(x in served_entries for x in h.entry_ids):
            return True
        return any(isinstance(ev.ref, (FieldRef, RowRef, PassageRef))
                   for ev in h.supporting_evidence + h.counter_evidence)

    def need(where: str, kind: str, value: str | None, known: set[str]) -> None:
        if value is not None and value not in known:
            problems.append(f"{where}: {kind} {value!r} not found")

    def need_ref(where: str, ref: Any) -> None:
        if isinstance(ref, EntriesRef):
            for x in ref.entry_ids:
                need(where, "entry_id", x, entries)
        elif isinstance(ref, FieldRef):
            need(where, "document_id", ref.document_id, documents)
        elif isinstance(ref, (RowRef, PassageRef)):
            if ref.view_url is not None and ref.view_url != records_view_url(ref.file):
                problems.append(f"{where}: view_url {ref.view_url!r} is not {records_view_url(ref.file)!r}")
            if isinstance(ref, RowRef) and ref.row is None and ref.row_key is not None:
                problems.append(f"{where}: row_key {ref.row_key!r} set on a ref with row null")
            if listed is not None:
                check_record_file(where, ref)

    for n in snapshot.nodes:
        own = n.person_id if isinstance(n, PersonNode) else n.subject_id
        if n.node_id != own:
            problems.append(f"node {n.node_id!r}: node_id differs from its id {own!r}")
    for p in snapshot.policies:
        need_ref(f"policy {p.policy_id}", p.ref)
    for e in snapshot.edges:
        w = f"edge {e.edge_id}"
        need(w, "person_id", e.person_id, persons)
        need(w, "subject_id", e.subject_id, subjects)
        for link in e.hidden_links:
            need(w, "evidence_id", link.evidence_id, evidence)
            if link.declared is not True or link.evidence_id not in evidence_home:
                continue
            home, ev = evidence_home[link.evidence_id]
            ref = ev.ref
            if not (isinstance(ref, RowRef) and ref.file.startswith("disclosures/") and ref.row is not None):
                problems.append(f"{w}: declared link {link.evidence_id} does not cite a disclosures-register row")
                continue
            if link.declared_on != ref.row_key:
                problems.append(f"{w}: declared_on {link.declared_on!r} differs from the cited row_key "
                                f"{ref.row_key!r} ({link.evidence_id})")
            dates = [entry_dates[x] for x in home.entry_ids if x in entry_dates]
            if not dates:
                if link.declared_late is not None:
                    problems.append(f"{w}: declared_late set on {link.evidence_id} but its hypothesis "
                                    f"{home.hypothesis_id} has no dated entries (leave it out)")
            elif link.declared_late is None:
                problems.append(f"{w}: declared_late missing on {link.evidence_id}; its hypothesis "
                                f"{home.hypothesis_id} has dated entries, so the timing must be stated")
            elif link.declared_on is not None and link.declared_late != (link.declared_on > min(dates)):
                problems.append(f"{w}: declared_late={link.declared_late} on {link.evidence_id} but declared_on "
                                f"{link.declared_on} vs first cited entry {min(dates)}")
    for en in snapshot.entries:
        w = f"entry {en.entry_id}"
        need(w, "subject_id", en.subject_id, subjects)
        need(w, "person_id", en.preparer_id, persons)
        need(w, "person_id", en.approver_id, persons)
        need(w, "request_id", en.request_id, requests)
        if en.requested != (en.request_id is not None):
            problems.append(f"{w}: requested={en.requested} but request_id={en.request_id!r}")
    for h in snapshot.hypotheses:
        w = f"hypothesis {h.hypothesis_id}"
        need(w, "subject_id", h.subject_id, subjects)
        for x in h.entry_ids:
            need(w, "entry_id", x, entries)
        accused_here = {f.person_id for f in snapshot.findings if f.hypothesis_id == h.hypothesis_id}
        for p in h.persons:
            need(w, "person_id", p.person_id, persons)
            for x in p.not_responsible_evidence_ids or []:
                need(f"{w} person {p.person_id} not_responsible_evidence_ids", "evidence_id (own)", x,
                     evidence_by_hyp[h.hypothesis_id])
            carries = p.not_responsible_reason is not None or p.not_responsible_evidence_ids is not None
            if carries and p.person_id in accused_here:
                problems.append(f"{w}: person {p.person_id!r} has a finding here but carries not_responsible_*")
            if carries and not something_read(h):
                problems.append(f"{w}: person {p.person_id!r} carries not_responsible_* but nothing has been "
                                "read for this hypothesis (no document or record)")
        for kind, items in (("supporting", h.supporting_evidence), ("counter", h.counter_evidence)):
            for ev in items:
                if ev.kind != kind:
                    problems.append(f"{w}: evidence {ev.evidence_id} has kind {ev.kind!r} in {kind}_evidence")
                need_ref(f"{w} evidence {ev.evidence_id}", ev.ref)
        for x in h.policy_refs:
            need(w, "policy_id", x, policies)
        for x in h.disclosure_refs + h.delegation_refs:
            need(w, "evidence_id (own)", x, evidence_by_hyp[h.hypothesis_id])
        for x in h.finding_ids or []:  # task 40
            need(w, "finding_id", x, {f.finding_id for f in snapshot.findings})
    for d in snapshot.documents:
        w = f"document {d.document_id or '(unavailable) ' + d.entry_id}"
        need(w, "request_id", d.request_id, requests)
        need(w, "entry_id", d.entry_id, entries)
    accusation_ids = {a.accusation_id for a in snapshot.accusations if a.accusation_id}
    for f in snapshot.findings:
        w = f"finding {f.finding_id}"
        need(w, "hypothesis_id", f.hypothesis_id, hypotheses)
        need(w, "person_id", f.person_id, persons)
        if f.hypothesis_id in persons_by_hyp and f.person_id not in persons_by_hyp[f.hypothesis_id]:
            problems.append(f"{w}: person {f.person_id!r} is not a candidate on {f.hypothesis_id}")
        if f.accusation.employee_id != f.person_id:
            problems.append(f"{w}: accusation.employee_id {f.accusation.employee_id!r} != person_id")
        for x in f.accusation.transaction_ids:
            need(w, "entry_id", x, entries)
        for x in f.accusation.document_ids:
            need(w, "document_id", x, documents)
        for x in f.policy_refs:
            need(w, "policy_id", x, policies)
        for row in f.not_to_blame or []:  # task 40
            for x in row.person_ids:
                need(f"{w} not_to_blame", "person_id", x, persons)
            for ref in row.refs:
                need_ref(f"{w} not_to_blame", ref)
        need(w, "accusation_id", f.accusation_id, accusation_ids)
    for r in snapshot.requests:
        w = f"request {r.request_id}"
        for x in r.entry_ids:
            need(w, "entry_id", x, entries)
        for x in r.hypothesis_ids:
            need(w, "hypothesis_id", x, hypotheses)
    by_finding = {f.finding_id: f for f in snapshot.findings}
    for a in snapshot.accusations:
        w = f"accusation {a.accusation_id or '(not sent) ' + a.finding_id}"
        need(w, "finding_id", a.finding_id, findings)
        f = by_finding.get(a.finding_id)
        if f is not None and f.accusation_id != a.accusation_id:
            problems.append(f"{w}: finding {a.finding_id} has accusation_id {f.accusation_id!r}")
    return problems
