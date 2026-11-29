"""Task 64: every alert is raised when its condition appears and resolved (resolved_at) when it ends; the file only
grows; a condition that comes back is a new alert; acknowledging marks an alert seen without resolving it."""

import json

import pytest

from auditclue import alerts, serve


def base():
    return {"dataset": "practice", "ingest": {"stop": None}, "holds": [], "units": {"server": None, "local": 10,
                                                                                   "cap": 40, "left": 30},
            "reader": {"unreadable": [], "llm_failures": 0}, "buying": {"paused": {}, "stop_reason": ""},
            "loop": {"alive": True, "phase": "idle"},
            "review": {k: [] for k in ("to_review", "approved_not_authorised", "stale", "send_blocked", "sent",
                                       "withdrawn")},
            "cases": {"strong": [], "accomplices": []}}


ITEM = {"person": "Ann Example", "person_id": "p-1", "employee_no": "1001", "finding_id": "F-p-1",
        "hypothesis_id": "H-1", "amount": 1200.0, "entries": 3, "scale": "3 entries, 1,200.00"}

CONDITIONS = {
    "ingest_stop": lambda s: s["ingest"].update(stop={"setting": "AUDIT_CLUE_DATE_ORDER", "evidence": "no day > 12",
                                                      "candidates": [{"value": "dmy"}, {"value": "mdy"}],
                                                      "recommended": None}),
    "register_hold": lambda s: s["holds"].append({**ITEM, "why": "counter (open): register unreadable, set "
                                                                "AUDIT_CLUE_REGISTER_COLUMNS", "resolve": "accept-setting"}),
    "units_mismatch": lambda s: s["units"].update(server={"transaction_units": 12, "local_at_that_time": 10,
                                                          "at": "2026-11-29T10:00:00+00:00", "matches": False}),
    "gemini_failures": lambda s: s["reader"].update(llm_failures=alerts.GEMINI_FAILURES),
    "paused": lambda s: s["buying"]["paused"].update({"T2:duplicate_payment": "paused: T2:duplicate_payment after 5"}),
    "stopped": lambda s: s["buying"].update(stop_reason="unit cap: 40 reached"),
    "heartbeat_lost": lambda s: s["loop"].update(alive=False, phase="lost", pid=4242, tick_age_seconds=300),
    "ready": lambda s: s["review"]["to_review"].append(ITEM),
    "authorise": lambda s: s["review"]["approved_not_authorised"].append(ITEM),
    "stale": lambda s: s["review"]["stale"].append({**ITEM, "why": "approved an earlier text"}),
    "unknown_send": lambda s: s["review"]["send_blocked"].append({**ITEM, "why": "timeout"}),
    "sent": lambda s: s["review"]["sent"].append({**ITEM, "accusation_id": "acc-1"}),
    "withdrawn": lambda s: s["review"]["withdrawn"].append(ITEM),
    "candidate": lambda s: s["cases"]["strong"].append({**ITEM, "promotable": True, "promoted": False,
                                                        "missing": ["own gain"], "accomplice_of": None}),
}
WHO = {"ingest_stop": "human", "register_hold": "human", "units_mismatch": "agent", "gemini_failures": "agent",
       "paused": "agent", "stopped": "human", "heartbeat_lost": "agent", "ready": "human", "authorise": "human",
       "stale": "human", "unknown_send": "human", "sent": "human", "withdrawn": "human", "candidate": "human"}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("name", sorted(CONDITIONS))
def test_each_alert_is_raised_and_resolved_automatically(data, name):
    assert alerts.sync("practice", alerts.evaluate(base())) == []
    status = base()
    CONDITIONS[name](status)
    (alert,) = alerts.sync("practice", alerts.evaluate(status))
    assert alert["key"].split(":")[0] == name and alert["who"] == WHO[name]
    assert alert["message"] and alert["resolve"] and alert["resolved_at"] is None and alert["id"].startswith("A-")
    assert alerts.sync("practice", alerts.evaluate(status)) == [alert]  # the same condition: no second alert
    assert alerts.sync("practice", alerts.evaluate(base())) == []  # the condition ended
    (done,) = alerts.all_alerts("practice")
    assert done["id"] == alert["id"] and done["resolved_at"] is not None
    (again,) = alerts.sync("practice", alerts.evaluate(status))  # it comes back: a new alert
    assert again["id"] != alert["id"]
    rows = [json.loads(line) for line in alerts.path_for("practice").read_text().splitlines()]
    assert [r["type"] for r in rows] == ["raise", "resolve", "raise"]


def test_an_ingest_stop_with_a_recommendation_is_for_the_agent(data):
    status = base()
    status["ingest"]["stop"] = {"setting": "AUDIT_CLUE_AMOUNT_SIGNS", "evidence": "9 of 10", "recommended": "as_written",
                                "candidates": [{"value": "as_written"}, {"value": "credits_negative"}]}
    (alert,) = alerts.sync("practice", alerts.evaluate(status))
    assert alert["who"] == "agent" and "AUDIT_CLUE_AMOUNT_SIGNS=as_written" in alert["resolve"]


def test_acknowledging_marks_seen_without_resolving_and_humans_come_first(data):
    status = base()
    for name in ("units_mismatch", "ready", "candidate", "sent"):
        CONDITIONS[name](status)
    open_ = alerts.sync("practice", alerts.evaluate(status))
    assert [a["who"] for a in open_] == ["human", "human", "human", "agent"]
    assert [a["level"] for a in open_[:3]] == ["action", "action", "info"]
    serve.tell("practice", "ack", alert_id=open_[0]["id"])
    after = alerts.sync("practice", alerts.evaluate(status))
    assert after[0]["acked_at"] and after[0]["resolved_at"] is None and len(after) == 4


def test_the_order_is_deterministic_by_level_then_amount(data):
    status = base()
    status["review"]["to_review"] += [{**ITEM, "person_id": "p-2", "finding_id": "F-p-2", "amount": 50.0},
                                      {**ITEM, "person_id": "p-3", "finding_id": "F-p-3", "amount": 9000.0}]
    CONDITIONS["unknown_send"](status)
    open_ = alerts.sync("practice", alerts.evaluate(status))
    assert [a["case"]["person_id"] for a in open_] == ["p-1", "p-3", "p-2"]  # urgent first, then by amount


def test_a_stopped_alert_resolves_once_buying_has_resumed(data):
    status = base()
    status["buying"].update(stop_reason="unit cap: 40 reached", on=False)
    (alert,) = alerts.sync("practice", alerts.evaluate(status))
    assert alert["key"].startswith("stopped:")
    status["buying"].update(on=True)  # tell resume-buying: the loop buys again (the old stop line stays in the log)
    assert alerts.sync("practice", alerts.evaluate(status)) == []


def test_a_damaged_approvals_file_is_one_urgent_alert_and_no_review_alerts(data):
    status = base()
    status["review"]["to_review"].append(ITEM)  # what a status without the approvals file would say
    status["review"]["approved_not_authorised"].append({**ITEM, "finding_id": "F-p-2"})
    status["review"]["approvals_error"] = "approvals file damaged at line 7"
    (alert,) = alerts.sync("practice", alerts.evaluate(status))
    assert alert["key"] == "approvals_damaged" and alert["level"] == "urgent" and alert["who"] == "human"
    assert "line 7" in alert["message"] and alert["resolve"]
