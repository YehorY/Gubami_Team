"""Task 78: auditor-authored findings. Invented names only; no network, no database."""

import json
import types
from pathlib import Path

import pytest

from auditclue import accuse, authored
from auditclue import run as cli

NAME = "Mira T. Quellford"
OTHER = "Odo K. Brannick"
D1, D2, D3 = "doc-" + "a" * 20, "doc-" + "b" * 20, "doc-" + "c" * 20
TEXT = (f"{NAME} (p-00007) approved her own transfers of legal fees into fixed assets in entries GJ-1 and GJ-2, "
        f"which lifted the reported profit over the bonus target she was paid on ({D1}, {D2}).")


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
    root = tmp_path / "data" / "practice"
    (root / "state").mkdir(parents=True)
    (root / "records" / "company").mkdir(parents=True)
    (root / "documents").mkdir(parents=True)
    (root / "records" / "company" / "staff-directory.csv").write_text(
        "Record,Staff directory\nSource,Invented Ltd\n\nPerson ID,Employee no,Name,Title,Department,Site,Manager\n"
        f"p-00007,111222,{NAME},Finance manager,Finance,HQ,\np-00008,333444,{OTHER},Clerk,Finance,HQ,p-00007\n")
    pbc = [{"entry_ids": ["GJ-1"], "documents": [{"document_id": D1}]},
           {"entry_ids": ["GJ-2"], "documents": [{"document_id": D2}]},
           {"entry_ids": ["GJ-9"], "documents": [{"document_id": D3}]}]
    (root / "state" / "pbc.jsonl").write_text("".join(json.dumps(r) + "\n" for r in pbc))
    for d in (D1, D2):
        (root / "documents" / f"{d}__approval_record-1.html").write_text("<p>x</p>")
    return root


def row(**kw):
    args = {"person_id": "p-00007", "employee_no": "111222", "entry_ids": ["GJ-1", "GJ-2"],
            "document_ids": [D1, D2], "reasoning": TEXT, "by": "Ada Auditor", "at": "2026-11-29T10:00:00+00:00"}
    args.update(kw)
    return authored.make_row("practice", **args)


def test_a_valid_row_is_recorded_and_stands(data_dir):
    r = authored.author("practice", row())
    assert authored.standing(authored.path_for("practice")) == [r]
    assert r["name"] == NAME and r["id"].startswith("A")


@pytest.mark.parametrize("kw, why", [
    ({"person_id": "p-09999"}, "staff"),
    ({"employee_no": "999"}, "employee number"),
    ({"entry_ids": ["GJ-1", "GJ-5"]}, "never bought"),
    ({"document_ids": [D1, D3]}, "held document"),  # D3 bought for another entry, not on disk
    ({"entry_ids": ["GJ-1", "GJ-9"], "document_ids": [D3]}, "held document"),  # bought but not on disk
    ({"reasoning": f"{NAME} did it."}, "characters"),
    ({"reasoning": TEXT.replace(NAME, "She")}, "must name"),
    ({"reasoning": TEXT + " See doc-" + "f" * 20 + "."}, "not this dataset"),
    ({"reasoning": TEXT + " Also p-12345."}, "not this dataset"),
    ({"reasoning": TEXT + " The score was high."}, "must not use"),
    ({"entry_ids": []}, "1-100"),
])
def test_invalid_rows_are_refused(kw, why):
    with pytest.raises(authored.AuthoringRefused, match=why):
        authored.author("practice", row(**kw))
    assert not authored.path_for("practice").exists()


def test_one_accusation_per_person(data_dir, tmp_path):
    authored.author("practice", row())
    with pytest.raises(authored.AuthoringRefused, match="standing authored"):
        authored.author("practice", row(at="2026-11-29T11:00:00+00:00"))
    snap = tmp_path / "snapshot.json"
    snap.write_text(json.dumps({"findings": [{"person_id": "p-00008", "hypothesis_id": "H-x"}]}))
    other = row(person_id="p-00008", employee_no="333444", reasoning=TEXT.replace(NAME, OTHER))
    with pytest.raises(authored.AuthoringRefused, match="already has a finding"):
        authored.author("practice", other, snapshot=snap)
    (data_dir / "state" / accuse.LOG_NAME).write_text(json.dumps(
        {"person_id": "p-00008", "payload": {"name": OTHER, "employee_id": "333444"},
         "response": {"accusation_id": "acc-1"}}) + "\n")
    with pytest.raises(authored.AuthoringRefused, match="standing accusation"):
        authored.author("practice", other)


def test_revoke_removes_it_and_frees_the_person():
    r = authored.author("practice", row())
    authored.revoke("practice", r["id"], by="Ada Auditor")
    assert authored.standing(authored.path_for("practice")) == []
    with pytest.raises(authored.AuthoringRefused):
        authored.revoke("practice", r["id"], by="Ada Auditor")
    authored.author("practice", row(at="2026-11-29T12:00:00+00:00"))


def fake_inv(data_dir, cases=()):
    return types.SimpleNamespace(state_dir=data_dir / "state", db=None, facts=[], cases=list(cases), people=None,
                                 dataset="practice")


def test_ready_payloads_carry_the_exact_payload_with_a_stable_fingerprint(data_dir):
    assert cli.ready_payloads(fake_inv(data_dir)) == []  # nothing authored: nothing added
    r = authored.author("practice", row())
    built = cli.ready_payloads(fake_inv(data_dir))
    assert len(built) == 1
    (case,), payload = built[0]
    assert payload == {"name": NAME, "employee_id": "111222", "transaction_ids": ["GJ-1", "GJ-2"],
                       "document_ids": [D1, D2], "reasoning": TEXT}
    assert case.status == "ready" and case.hypothesis_id == f"H-AUTH-{r['id']}"
    assert accuse.review_notes([case]) == [authored.REVIEW_NOTE.format(by="Ada Auditor")]
    again = cli.ready_payloads(fake_inv(data_dir))[0]
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    assert fp == accuse.approval_fingerprint(again[0][0].hypothesis_id, "p-00007", again[1])
    assert cli.ready_payloads(fake_inv(data_dir), person="p-00008") == []


def test_a_person_with_a_ready_case_never_gets_the_authored_one(data_dir):
    authored.author("practice", row())
    assert authored.built(data_dir / "state", {"p-00007"}) == []  # ready_payloads passes every ready person


def test_the_send_check_needs_the_fingerprint_and_the_acknowledged_note(data_dir):
    authored.author("practice", row())
    (case,), payload = cli.ready_payloads(fake_inv(data_dir))[0]
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    notes = tuple(accuse.review_notes([case]))
    good = accuse.Approval(fingerprint=fp, source="server", offline=False, person_id="p-00007",
                           finding_id="F-p-00007", profile="practice", row=3, acknowledged_notes=notes)
    assert accuse.check_send("practice", payload, case, approvals=[good]) is good
    with pytest.raises(accuse.AccuseRefused, match="review note"):
        accuse.check_send("practice", payload, case, approvals=[accuse.Approval(
            fingerprint=fp, source="server", offline=False, profile="practice", row=3)])
    changed = dict(payload, reasoning=TEXT + " Extra.")
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.check_send("practice", changed, case, approvals=[good])


def test_a_damaged_file_never_stops_the_export(data_dir, capsys):
    authored.path_for("practice").write_text("{not json\n")
    assert cli.ready_payloads(fake_inv(data_dir)) == []
    assert "unreadable" in capsys.readouterr().out


def test_the_loop_notices_a_new_row_without_restart(data_dir):
    from auditclue import serve

    said = []
    fake = types.SimpleNamespace(inv=fake_inv(data_dir), _authored_sig="unread", _built=["old"],
                                 say=lambda text, **k: said.append(text))
    assert serve.Serve.authored_changed(fake) is False  # the first read is the start state
    authored.author("practice", row())
    assert serve.Serve.authored_changed(fake) is True and fake._built is None
    assert said == ["# authored findings changed: 1 standing; rebuilding payloads and exporting"]
    assert serve.Serve.authored_changed(fake) is False


def test_cli_refuses_final_without_the_flag(tmp_path):
    text = tmp_path / "r.txt"
    text.write_text(TEXT)
    with pytest.raises(SystemExit):
        cli.main(["cases", "author", "final", "--person", "p-00007", "--employee-no", "111222", "--entries", "GJ-1",
                  "--documents", D1, "--reasoning-file", str(text), "--by", "Ada"])


def test_cli_records_a_row(tmp_path, data_dir):
    text = tmp_path / "r.txt"
    text.write_text(TEXT + "\n")
    cli.main(["cases", "author", "practice", "--person", "p-00007", "--employee-no", "111222", "--entries",
              "GJ-1,GJ-2", "--documents", f"{D1},{D2}", "--reasoning-file", str(text), "--by", "Ada Auditor",
              "--run-dir", str(tmp_path / "nowhere")])
    (r,) = authored.standing(authored.path_for("practice"))
    assert r["reasoning"] == TEXT and r["entry_ids"] == ["GJ-1", "GJ-2"]
    cli.main(["cases", "author", "practice", "--revoke", r["id"], "--by", "Ada Auditor"])
    assert authored.standing(authored.path_for("practice")) == []
