"""S8 accuse: send one reviewed accusation and keep its answer. Never part of a pipeline run.

Flow: S7 drafts one payload per person whose findings passed every check. A human previews it
(`accuse <dataset> --person p-…`), then sends it explicitly (`--send`). Each accusation and the server's
answer are appended to `data/<dataset>/state/accusations.jsonl`; on practice the answer says whether it
was correct, which is the only ground truth the pipeline gets.

Safety:
- payload re-validated before sending: name and ID in the staff directory, 1-100 transaction IDs,
  1-20 document IDs that all come from our own PBC log, reasoning 50-4000 characters;
- the same person is never sent twice from here (practice accusations cannot be withdrawn);
- dataset `final` needs `allow_final=True` (and on Sunday, the 2FA step in front of it).
"""

import json
import time
from datetime import UTC, datetime

import httpx

from auditclue.config import Settings, case_dir
from auditclue.pbc import PbcGateway
from auditclue.runs import list_runs, load_summary

RETRY_STATUSES = {429, 500, 502, 503, 504}
FIELDS = ("name", "employee_id", "transaction_ids", "document_ids", "reasoning")


class AccusationError(RuntimeError):
    """The accusation was refused locally or by the API."""


def held_documents(dataset: str) -> set[str]:
    gateway = PbcGateway(dataset, Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    return {d["document_id"] for line in gateway.log() for d in line.get("documents", [])}


def latest_payloads(dataset: str, run_id: str | None = None) -> tuple[str, list[dict]]:
    """The S7 payloads of `run_id`, or of the newest run that has an S7 summary."""
    candidates = [run_id] if run_id else [m["run_id"] for m in list_runs(dataset) if "S7" in m.get("stages_done", [])]
    if not candidates:
        raise AccusationError("no run with an S7 summary; run the pipeline first")
    rid = candidates[0]
    return rid, load_summary(dataset, rid, "S7")["metrics"]["payloads"]


def payload_for(dataset: str, person_id: str, run_id: str | None = None) -> tuple[str, dict]:
    rid, payloads = latest_payloads(dataset, run_id)
    for p in payloads:
        if p["employee_id"] == person_id:
            return rid, p
    ready = ", ".join(p["employee_id"] for p in payloads) or "none"
    raise AccusationError(f"{person_id} has no accusation ready in run {rid} (ready: {ready})")


def validate(payload: dict, documents_held: set[str], staff: dict[str, str] | None = None) -> list[str]:
    problems = []
    name, pid = payload.get("name", ""), payload.get("employee_id", "")
    if not 2 <= len(name) <= 120:
        problems.append("name must be 2-120 characters")
    if staff is not None and staff.get(pid) != name:
        problems.append(f"{pid} / {name!r} do not match the staff directory")
    tx, docs = payload.get("transaction_ids", []), payload.get("document_ids", [])
    if not 1 <= len(tx) <= 100:
        problems.append(f"{len(tx)} transaction IDs (1-100 allowed)")
    if not 1 <= len(docs) <= 20:
        problems.append(f"{len(docs)} document IDs (1-20 allowed)")
    foreign = [d for d in docs if d not in documents_held]
    if foreign:
        problems.append(f"documents not in our PBC log: {foreign[:5]}")
    if not 50 <= len(payload.get("reasoning", "")) <= 4000:
        problems.append(f"reasoning is {len(payload.get('reasoning', ''))} characters (50-4000 allowed)")
    return problems


class Accuser:
    def __init__(self, dataset: str, settings: Settings, *, allow_final: bool = False,
                 transport: httpx.BaseTransport | None = None):
        self.dataset = dataset
        self.allow_final = allow_final
        self._settings = settings
        self._transport = transport
        self.log_path = case_dir(dataset) / "state" / "accusations.jsonl"

    def log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def already_sent(self, person_id: str) -> dict | None:
        return next((e for e in self.log() if e["payload"]["employee_id"] == person_id and e.get("http_status") == 200), None)

    def send(self, payload: dict, *, run_id: str = "", staff: dict[str, str] | None = None) -> dict:
        if self.dataset == "final" and not self.allow_final:
            raise AccusationError("accusations on 'final' need allow_final=True")
        if not self._settings.token:
            raise AccusationError("sending needs AUDIT_CLUE_TOKEN (AUDIT_CLUE_ENV_FILE or .env)")
        previous = self.already_sent(payload["employee_id"])
        if previous:
            raise AccusationError(f"{payload['employee_id']} was already accused at {previous['at']} (answer logged)")
        problems = validate(payload, held_documents(self.dataset), staff)
        if problems:
            raise AccusationError("payload refused locally: " + "; ".join(problems))
        body = {k: payload[k] for k in FIELDS}
        response = self._post(body)
        try:
            answer = response.json()
        except ValueError:
            answer = {"raw": response.text[:500]}
        entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "dataset": self.dataset, "run_id": run_id,
                 "http_status": response.status_code, "payload": body, "answer": answer}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        if response.status_code != 200:
            raise AccusationError(f"API refused the accusation: HTTP {response.status_code} {answer}")
        return entry

    def _post(self, body: dict) -> httpx.Response:
        with httpx.Client(base_url=self._settings.base_url, transport=self._transport, timeout=60.0,
                          headers={"Authorization": f"Bearer {self._settings.token}"}) as client:
            for attempt in range(1, 6):
                try:
                    response = client.post(f"/api/{self.dataset}/accuse", json=body)
                except httpx.TransportError as exc:
                    if attempt == 5:
                        raise AccusationError(f"accuse failed after {attempt} attempts: {type(exc).__name__}") from None
                    time.sleep(min(2**attempt, 30))
                    continue
                if response.status_code not in RETRY_STATUSES or attempt == 5:
                    return response
                try:
                    time.sleep(max(0.0, float(response.headers.get("Retry-After", 2**attempt))))
                except ValueError:
                    time.sleep(min(2**attempt, 30))
        raise AssertionError("unreachable")
