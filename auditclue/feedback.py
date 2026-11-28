"""Practice feedback: the team's accusations and the API's answers, the only ground truth we get.

`fetch()` reads GET /api/{dataset}/accuse (read-only, not metered) and stores it in
`data/<dataset>/state/team_accusations.json`. S7 reads that file offline:
- a person already accused and answered `correct` is ALREADY_FOUND (no need to accuse again);
- a person accused and answered `wrong` is SHOWN_WRONG and blocked, unless the new accusation cites
  entries none of the wrong ones cited (the API cannot tell a wrong person from wrong entries);
- every drafted finding is scored against the answers, which is how rule changes are evaluated.
Accusations name people by name and an ID that may be the person ID or the employee number; both are matched.
"""

import json
from datetime import UTC, datetime

import httpx

from auditclue.config import Settings, case_dir


def feedback_path(dataset: str):
    return case_dir(dataset) / "state" / "team_accusations.json"


def fetch(dataset: str, settings: Settings, transport: httpx.BaseTransport | None = None) -> list[dict]:
    if not settings.token:
        raise RuntimeError("fetching feedback needs AUDIT_CLUE_TOKEN")
    with httpx.Client(base_url=settings.base_url, transport=transport, timeout=60.0,
                      headers={"Authorization": f"Bearer {settings.token}"}) as client:
        response = client.get(f"/api/{dataset}/accuse")
    response.raise_for_status()
    body = response.json()
    items = body if isinstance(body, list) else body.get("accusations", body.get("items", []))
    path = feedback_path(dataset)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched_at": datetime.now(UTC).isoformat(timespec="seconds"), "accusations": items},
                               indent=1, sort_keys=True), encoding="utf-8")
    return items


def load(dataset: str) -> list[dict]:
    path = feedback_path(dataset)
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("accusations", [])


def by_person(accusations: list[dict], persons: dict[str, dict]) -> dict[str, list[dict]]:
    """Map each accusation to a person_id via ID, employee number or exact name."""
    by_emp = {p.get("employee_no"): pid for pid, p in persons.items() if p.get("employee_no")}
    by_name = {}
    for pid, p in persons.items():
        by_name.setdefault(p["name"], []).append(pid)
    out: dict[str, list[dict]] = {}
    for a in accusations:
        ident = str(a.get("employee_id", ""))
        pid = ident if ident in persons else by_emp.get(ident)
        if pid is None and len(by_name.get(a.get("name", ""), [])) == 1:
            pid = by_name[a["name"]][0]
        if pid:
            out.setdefault(pid, []).append(a)
    return out
