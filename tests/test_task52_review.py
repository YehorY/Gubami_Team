"""Task 52: one rule for review notes on the server, in the export and in the sender: an authorisation counts only
when the last review of the finding before the authorising row approved it and acknowledged each of its current
review notes (gemreview2: the server paired an old authorisation with a newer review)."""

import json
import shutil
import time

import pytest

import test_accuse as ta
from auditclue import accuse, adapter
from test_withdrawal import SETTINGS, Organiser, data_dir, no_network  # noqa: F401 - autouse fixtures

NOTE = "instruction from Basil K. Thorne (p-90003) on 2025-02-03: review who is responsible"


@pytest.mark.parametrize("scenario", ["note", "rejected"])
def test_a_note_added_after_approval_voids_it_on_the_server_in_the_export_and_in_the_sender(tmp_path, data_dir,
                                                                                            scenario):
    import test_api as tapi

    org = Organiser()
    case, payload, _ = ta.ready_payload()
    case.hypothesis_id, case.person_id = "H-021", "p-99901"  # the golden snapshot's open finding F-004
    run_dir = tmp_path / "run"
    shutil.copytree(tapi.GOLDEN, run_dir, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    snap = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    snap["profile"] = snap["dataset"] = "final"
    finding = next(f for f in snap["findings"] if f["finding_id"] == "F-004")
    finding["accusation"] = {k: payload[k] for k in ("name", "employee_id", "transaction_ids", "document_ids",
                                                     "reasoning")}
    tapi.write_snapshot_dict(run_dir, snap)
    clock = tapi.Clock(time.time() - 120)
    client = tapi.make_client(run_dir, clock)
    approvals_path = run_dir / "approvals.jsonl"

    def view():
        return next(f for f in client.get("/snapshot").json()["findings"] if f["finding_id"] == "F-004")

    def otp():
        return client.post("/accusations/otp", json={"finding_ids": ["F-004"]})

    def authorise(code):
        r = client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": code})
        assert r.status_code == 202 and r.json()["accusations"][0]["status"] == "authorized", r.text

    def export_counts():  # the export's rule (adapter.build: APPROVED_FOR_SUBMISSION)
        approvals = accuse.load_approvals(approvals_path=approvals_path, run_id=snap["run_id"])
        return adapter._approval_counts(approvals, payload, [case])

    def send():
        source = accuse.ApprovalSource(approvals_path=approvals_path, run_id=snap["run_id"])
        return accuse.send("final", payload, SETTINGS, case=case, approvals=source, allow_final=True, confirm=True,
                           accept_offline_approval=True, transport=org.transport)

    # approved and authorised while the finding had no notes
    assert client.post("/findings/F-004/review", json={"decision": "approved", "reason": None}).status_code == 200
    authorise(otp().json()["offline_code"])
    assert view()["authorization"]["status"] == "authorized" and export_counts()

    if scenario == "rejected":  # task 50's rule: a rejection after the authorisation revokes it, everywhere
        r = client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "not her"})
        assert r.status_code == 200 and view().get("authorization") is None
        assert not export_counts()
        with pytest.raises(accuse.AccuseRefused):
            send()
        assert org.posted == 0
        return

    # the next export raises a review note on the same text: the approval no longer counts anywhere
    finding["review_notes"] = [NOTE]
    case.open_checks = [*case.open_checks, NOTE]
    tapi.write_snapshot_dict(run_dir, snap)
    assert view()["review"]["decision"] is None and view().get("authorization") is None
    assert otp().json()["error"]["code"] == "not_approved"
    assert not export_counts()
    with pytest.raises(accuse.AccuseRefused, match="review note"):
        send()
    assert org.posted == 0

    # approved again acknowledging the note: the old authorisation is not resurrected, a new one is needed
    r = client.post("/findings/F-004/review", json={"decision": "approved", "reason": None,
                                                    "acknowledged_review_notes": [NOTE]})
    assert r.status_code == 200 and r.json().get("authorization") is None
    assert view()["review"]["decision"] == "approved" and view().get("authorization") is None
    assert not export_counts()
    with pytest.raises(accuse.AccuseRefused, match="review note"):
        send()
    clock.t = time.time()  # past the cooldown of the first code
    code = otp()
    assert code.status_code == 200, code.text  # was 409 already_authorized: a deadlock
    authorise(code.json()["offline_code"])
    assert view()["authorization"]["status"] == "authorized" and export_counts()
    assert send()["accusation_id"] == "acc-1"
    assert org.posted == 1
