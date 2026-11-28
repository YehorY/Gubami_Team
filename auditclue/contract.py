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

Contract 0.3 additions (all optional keys; a 0.2 snapshot still validates):
- `entries[].memo`: the ledger's Memo column, verbatim.
- `row` / `passage` refs: `view_url` = `/records/<path, each segment URL-encoded>`; `row` refs also
  `row_key` = first cell of the cited row. `row` is the 1-based index of the data row after the
  header row (preamble lines, the blank line and the header are not counted).
- `hidden_links[].declared` / `declared_on`: a link with `declared: true` is a declared interest
  (not hidden); without `declared`, or with `declared: false`, it is hidden.
- `hypotheses[].persons[].not_responsible_reason` / `not_responsible_evidence_ids`: why a
  candidate is not accused; never set on the person of a finding on that hypothesis.
"""

from __future__ import annotations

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
    file: str  # path relative to the records root, exactly as in the records index.csv
    row: int | None  # 1-based data row after the header (preamble, blank line, header not counted)
    note: str | None = None
    view_url: str | None = None  # 0.3: /records/<path>
    row_key: str | None = None  # 0.3: first cell of the cited row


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


class PassageRef(_Model):
    type: Literal["passage"]
    file: str
    page: int | None
    passage: str
    note: str | None = None
    view_url: str | None = None  # 0.3: /records/<path>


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
    floor: int
    control_reserved: int
    control_spent: int


class DisabledRule(_Model):
    rule_id: str
    missing: list[str]


class Stage0(_Model):
    ledger_lines: int
    entries: int
    parse_rate_by_source: dict[str, float]
    active_rules: list[str]
    disabled_rules: list[DisabledRule]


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
    declared: bool | None = None  # 0.3: true = declared interest on the disclosures register
    declared_on: IsoDate | None = None  # 0.3: only with declared: true

    @model_validator(mode="after")
    def _declared_on_needs_declared(self) -> HiddenLink:
        if self.declared_on is not None and self.declared is not True:
            raise ValueError("declared_on is only allowed with declared: true")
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


class HypothesisPerson(_Model):
    person_id: str
    roles: list[Role]
    not_responsible_reason: str | None = None  # 0.3: one plain sentence
    not_responsible_evidence_ids: list[str] | None = None  # 0.3: evidence of the same hypothesis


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


class RunEndEvent(_Event):
    type: Literal["run_end"] = "run_end"
    budget_spent: int
    stop_reason: str


Event = Annotated[
    Union[
        RunStartEvent, Stage0Event, RuleResultEvent, RankingEvent, RequestEvent, DocumentsEvent,
        PbcRejectedEvent, RateLimitedEvent, ExtractionFailedEvent, ComparisonEvent,
        StateChangeEvent, VerifyEvent, ReviewDecisionEvent, AccusationEvent, WithdrawalEvent,
        RunEndEvent,
    ],
    Field(discriminator="type"),
]
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
EVENT_TYPES = (
    "run_start", "stage0", "rule_result", "ranking", "request", "documents", "pbc_rejected",
    "rate_limited", "extraction_failed", "comparison", "state_change", "verify",
    "review_decision", "accusation", "withdrawal", "run_end",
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
    """`view_url` of a records file: `/records/` + the path with each segment URL-encoded."""
    return "/records/" + quote(path, safe="/")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_snapshot(snapshot: Snapshot, out_dir: Path = DEFAULT_OUT_DIR) -> Path:
    """Write `snapshot.json` atomically (temp file in the same directory, then rename)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "snapshot.json"
    fd, tmp = tempfile.mkstemp(prefix=".snapshot.", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_json_text(dump_snapshot(snapshot)))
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
                f.seek(0)
                content = f.read().decode("utf-8", errors="replace")
                lines = self._parse(content)
                seq = (max(line["seq"] for line in lines) if lines else 0) + 1
                data["seq"] = seq
                out = dump_event(EVENT_ADAPTER.validate_python(data))
                ordered = {k: out[k] for k in ("seq", "ts", "run_id", "type")}
                ordered.update(out)
                text = json.dumps(ordered, ensure_ascii=False, separators=(",", ":")) + "\n"
                if content and not content.endswith("\n"):
                    text = "\n" + text  # terminate a torn last line
                f.write(text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            finally:
                _flock(f, False)
        return seq

    def read(self, after_seq: int = 0) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        text = self.path.read_text(encoding="utf-8", errors="replace")
        return [line for line in self._parse(text) if line["seq"] > after_seq]


# --- reference checker ------------------------------------------------------------------------


def check_references(snapshot: Snapshot) -> list[str]:
    """Every ID the snapshot cites must resolve to an object in the same snapshot.

    Returns human-readable problems (empty list = consistent). Covers person, subject, entry,
    request, hypothesis, finding, document, evidence, policy and accusation IDs, duplicates, and
    a few structural rules the contract states (evidence kind matches its list, an accusation
    preview names the finding's person, a finding's person is a candidate on its hypothesis).
    """
    problems: list[str] = []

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
            if p.person_id in accused_here and (p.not_responsible_reason or p.not_responsible_evidence_ids):
                problems.append(f"{w}: person {p.person_id!r} has a finding here but carries not_responsible_*")
        for kind, items in (("supporting", h.supporting_evidence), ("counter", h.counter_evidence)):
            for ev in items:
                if ev.kind != kind:
                    problems.append(f"{w}: evidence {ev.evidence_id} has kind {ev.kind!r} in {kind}_evidence")
                need_ref(f"{w} evidence {ev.evidence_id}", ev.ref)
        for x in h.policy_refs:
            need(w, "policy_id", x, policies)
        for x in h.disclosure_refs + h.delegation_refs:
            need(w, "evidence_id (own)", x, evidence_by_hyp[h.hypothesis_id])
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
