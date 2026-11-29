"""Task 78: auditor-authored findings, for culprits the gate has no scheme for.

`data/<dataset>/state/authored_findings.jsonl` holds one row per authored finding and one per revocation. A row
standing (not revoked) becomes, in `run.ready_payloads`, a synthetic ready case with the payload exactly as the
auditor wrote it, so the export shows it as a normal finding (with a review note saying who wrote it, which must be
acknowledged to approve) and the existing review -> second factor -> authorise -> `--send-approved` path applies
unchanged, with the same fingerprint binding. The gate is untouched. Rows are validated from files only (staff
directory, PBC log, held documents, accusation logs, the last snapshot): the running loop's database is never opened.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from auditclue.config import case_dir

FILE_NAME = "authored_findings.jsonl"
REVIEW_NOTE = ("instruction from the auditor {by}: Authored by the auditor {by}: not produced by the evidence gate. "
               "Read every cited document.")
SCHEME = "auditor_authored"
DOC_ID = re.compile(r"\bdoc-[0-9a-f]{20}\b")
PERSON_ID = re.compile(r"\bp-\d{5}\b")


class AuthoringRefused(ValueError):
    pass


def path_for(dataset: str) -> Path:
    return case_dir(dataset) / "state" / FILE_NAME


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))  # a damaged row is an error, never silently dropped
    return out


def standing(path: Path) -> list[dict]:
    """The authored rows not revoked, oldest first."""
    rows = _rows(Path(path))
    revoked = {r.get("revokes") for r in rows if r.get("type") == "revoke"}
    return [r for r in rows if r.get("type", "finding") == "finding" and r.get("id") not in revoked]


def staff(dataset: str) -> dict[str, dict]:
    """person_id -> {employee_no, name} from records/company/staff-directory.csv (its preamble skipped)."""
    path = case_dir(dataset) / "records" / "company" / "staff-directory.csv"
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Person ID,"))
    out = {}
    for row in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
        pid = (row.get("Person ID") or "").strip()
        if pid:
            out[pid] = {"employee_no": (row.get("Employee no") or "").strip(), "name": (row.get("Name") or "").strip()}
    return out


def bought(dataset: str) -> dict[str, set[str]]:
    """entry id -> document ids received for it, from the PBC log."""
    out: dict[str, set[str]] = {}
    path = case_dir(dataset) / "state" / "pbc.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        docs = {d["document_id"] for d in record.get("documents") or [] if isinstance(d, dict) and d.get("document_id")}
        for entry in record.get("entry_ids") or []:
            out.setdefault(entry, set()).update(docs)
    return out


def held(dataset: str) -> set[str]:
    folder = case_dir(dataset) / "documents"
    return {p.name.split("__")[0] for p in folder.iterdir()} if folder.exists() else set()


def payload_of(row: dict) -> dict:
    return {"name": row["name"], "employee_id": row["employee_no"], "transaction_ids": list(row["entry_ids"]),
            "document_ids": list(row["document_ids"]), "reasoning": row["reasoning"]}


def validate(dataset: str, row: dict, *, snapshot: Path | None = None) -> None:
    from auditclue import accuse

    people = staff(dataset)
    pid = row["person_id"]
    person = people.get(pid)
    if person is None:
        raise AuthoringRefused(f"{pid} is not on the staff directory")
    if person["employee_no"] != str(row["employee_no"]).strip():
        raise AuthoringRefused(f"employee number {row['employee_no']} is not {pid}'s")
    entries, docs, text = row["entry_ids"], row["document_ids"], row["reasoning"]
    if not 1 <= len(entries) <= accuse.MAX_ENTRIES or len(set(entries)) != len(entries):
        raise AuthoringRefused("cite 1-100 distinct entries")
    if not 1 <= len(docs) <= accuse.MAX_DOCUMENTS or len(set(docs)) != len(docs):
        raise AuthoringRefused("cite 1-20 distinct documents")
    log, on_disk = bought(dataset), held(dataset)
    missing = [e for e in entries if e not in log]
    if missing:
        raise AuthoringRefused(f"not in the PBC log (never bought): {', '.join(missing)}")
    ours = set().union(*(log[e] for e in entries))
    bad = [d for d in docs if d not in ours or d not in on_disk]
    if bad:
        raise AuthoringRefused(f"not a held document of the cited entries: {', '.join(bad)}")
    if not accuse.MIN_REASONING <= len(text) <= accuse.MAX_REASONING:
        raise AuthoringRefused(f"the reasoning is {len(text)} characters (50-4000)")
    if accuse.FORBIDDEN.search(text):
        raise AuthoringRefused(f"the reasoning carries a word the accusation must not use: "
                               f"{accuse.FORBIDDEN.search(text).group(0)!r}")
    if person["name"] not in text:
        raise AuthoringRefused(f"the reasoning must name {person['name']}")
    foreign = sorted({d for d in DOC_ID.findall(text) if d not in on_disk}
                     | {p for p in PERSON_ID.findall(text) if p not in people})
    if foreign:
        raise AuthoringRefused(f"the reasoning names ids that are not this dataset's: {', '.join(foreign)}")
    by = (row.get("by") or "").strip()
    if not by or len(by) > accuse.PROMOTED_BY_MAX or accuse.CONTROL_CHARS.search(by):
        raise AuthoringRefused("--by must name the auditor (one line)")
    # one accusation per person: a standing/sent accusation, a gate finding, or another authored row
    payload = payload_of(row)
    for record in accuse.accusations(dataset):
        old = record.get("payload") or {}
        if record.get("person_id") == pid or old.get("employee_id") == payload["employee_id"] \
                or old.get("name") == payload["name"]:
            raise AuthoringRefused(f"{person['name']} already has a standing accusation")
    for record in accuse.unresolved_unknowns(dataset):
        if (record.get("payload") or {}).get("name") == payload["name"] or record.get("person_id") == pid:
            raise AuthoringRefused(f"{person['name']} has a send with an unknown outcome")
    if snapshot is not None and snapshot.exists():
        findings = json.loads(snapshot.read_text(encoding="utf-8")).get("findings") or []
        if any(f.get("person_id") == pid and not str(f.get("hypothesis_id", "")).startswith("H-AUTH-")
               for f in findings):
            raise AuthoringRefused(f"{person['name']} already has a finding (one accusation per person)")
    if any(r["person_id"] == pid for r in standing(path_for(dataset))):
        raise AuthoringRefused(f"{person['name']} already has a standing authored finding (revoke it first)")


def make_row(dataset: str, *, person_id: str, employee_no: str, entry_ids: list[str], document_ids: list[str],
             reasoning: str, by: str, at: str | None = None) -> dict:
    people = staff(dataset)
    row = {"type": "finding", "person_id": person_id, "employee_no": str(employee_no).strip(),
           "name": (people.get(person_id) or {}).get("name", ""), "entry_ids": list(entry_ids),
           "document_ids": list(document_ids), "reasoning": reasoning, "by": by.strip(),
           "at": at or datetime.now(UTC).isoformat(timespec="seconds")}
    row["id"] = "A" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:11]
    return row


def author(dataset: str, row: dict, *, snapshot: Path | None = None) -> dict:
    validate(dataset, row, snapshot=snapshot)
    path = path_for(dataset)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return row


def revoke(dataset: str, row_id: str, *, by: str) -> dict:
    path = path_for(dataset)
    if row_id not in {r["id"] for r in standing(path)}:
        raise AuthoringRefused(f"no standing authored finding {row_id}")
    rev = {"type": "revoke", "revokes": row_id, "by": by.strip(), "at": datetime.now(UTC).isoformat(timespec="seconds")}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rev, ensure_ascii=False, sort_keys=True) + "\n")
    return rev


def case_for(row: dict):
    """The synthetic ready case the send path and the export carry the authored payload on."""
    from auditclue.cases import CaseFile, Hypothesis

    hid = f"H-AUTH-{row['id']}"
    hyp = Hypothesis(hypothesis_id=hid, subject_id=row["person_id"], subject_kind="employee", scheme=SCHEME,
                     lead_ids=[], entry_ids=list(row["entry_ids"]), subject_name=row["name"])
    return CaseFile(person_id=row["person_id"], hypothesis_id=hid, lead_id=hid, status="ready", hypothesis=hyp,
                    person_name=row["name"], received=list(row["document_ids"]),
                    open_checks=[REVIEW_NOTE.format(by=row["by"])],
                    reasons=[f"authored by the auditor {row['by']} at {row['at']}"])


def built(state_dir: Path, taken: set[str]) -> list[tuple[list, dict]]:
    """([synthetic case], payload) per standing authored row whose person has no other payload (`taken`)."""
    out = []
    try:
        rows = standing(Path(state_dir) / FILE_NAME)
        cases = [(row, case_for(row)) for row in rows]
    except (OSError, ValueError, KeyError, TypeError) as exc:  # never stops the loop or the export
        print(f"# authored findings file unreadable, none used: {exc}")
        return []
    for row, case in cases:
        if row["person_id"] in taken:
            print(f"# {row['name']} ({row['person_id']}): authored finding {row['id']} not used: the person already "
                  "has a finding (one accusation per person)")
            continue
        taken.add(row["person_id"])
        out.append(([case], payload_of(row)))
    return out


def signature(state_dir: Path) -> tuple | None:
    path = Path(state_dir) / FILE_NAME
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)
