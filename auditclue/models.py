"""Shared data models."""

from pathlib import Path

from pydantic import BaseModel, Field


class Document(BaseModel):
    """A PBC document saved locally. `entry_ids` are the IDs of the request that returned it."""

    document_id: str
    filename: str
    content_type: str
    entry_ids: list[str]
    path: Path
    sha256: str | None = None


class Person(BaseModel):
    """A member of staff from the staff directory."""

    person_id: str
    employee_no: str = ""
    name: str
    title: str = ""
    department: str = ""
    manager_id: str = ""


class Lead(BaseModel):
    """Something worth investigating, computed for free from the ledger and records.

    A lead never accuses anyone: `candidate_person_ids` are people an investigator should look
    at (who prepared/approved the entries, who disclosed an interest in the counterparty), and
    `summary` says who they are and why they are listed.
    """

    lead_id: str
    pattern: str
    entry_ids: list[str]
    counterparties: list[str]
    candidate_person_ids: list[str]
    proving_document_kinds: list[str]
    strength: float = Field(ge=0.0, le=1.0)
    innocent_checks: list[str]
    summary: str
    request_entry_id: str | None = None  # the single best entry to request first (also entry_ids[0])
    tags: list[str] = Field(default_factory=list)  # machine-readable qualifiers, e.g. "rekey: transposed"
    subject: str | None = None  # the record the lead is about, as written in the ledger, e.g. "employee 123456"
    # entry -> why this one entry carries the signal (task 21: intersections are computed per entry); empty means
    # every entry in entry_ids carries it
    flagged_entry_ids: dict[str, str] = Field(default_factory=dict)
