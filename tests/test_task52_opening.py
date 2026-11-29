"""Task 52: outside review round 2 on the opening report (the 09:15 budget decision): missed targets, bank and
leave columns, day-first leave dates, payroll diluting the wire share, thresholds relative to the company's size,
and a reason printed for every signal that did not fire."""

from auditclue import opening
from auditclue.motives import Motive
from minicase import update
from test_opening import part, report


def _motive(reported, threshold=1000.0, direction="min"):
    return Motive(motive_id="m1", kind="target", metric="sales", direction=direction, threshold=threshold,
                  reported=reported, headroom=reported - threshold, source_path="t.csv", location="r1")


def test_a_missed_target_is_the_strongest_motive_not_a_narrow_one(tmp_path_factory, monkeypatch):
    monkeypatch.setattr("auditclue.motives.load_motives", lambda *a, **k: ([_motive(600.0)], []))
    p = part(report(tmp_path_factory), "motives")
    assert p["facts"]["tight"] == [] and p["facts"]["missed"] == [["m1", "sales", None, -0.4]]
    assert p["signals"][0]["fired"] is True
    assert any("missed" in line for line in p["lines"])


def test_a_target_met_comfortably_fires_nothing_and_says_why(tmp_path_factory, monkeypatch):
    monkeypatch.setattr("auditclue.motives.load_motives", lambda *a, **k: ([_motive(2000.0)], []))
    p = part(report(tmp_path_factory), "motives")
    assert p["facts"]["tight"] == [] and p["facts"]["missed"] == []
    assert p["signals"][0]["fired"] is False and "1 target(s) read, none met narrowly or missed" in \
        p["signals"][0]["why"]


def test_shared_bank_reads_the_account_number_not_the_bank_name(tmp_path_factory):
    rep = report(tmp_path_factory, "ALTER TABLE staff ADD COLUMN bank_name String DEFAULT 'Acme Bank'",
                 "ALTER TABLE staff ADD COLUMN bank_branch String DEFAULT 'Leeds'",
                 "ALTER TABLE staff ADD COLUMN sort_code String DEFAULT '10-20-30'",
                 "ALTER TABLE staff ADD COLUMN payroll_bank_account String DEFAULT ''",
                 update("staff", "payroll_bank_account = person_id"))
    p = part(rep, "shared_bank")
    assert p["available"] and "payroll_bank_account" in p["lines"][0]
    assert p["facts"]["shared"] == 0 and p["signals"][0]["fired"] is False


def test_a_staff_directory_with_only_a_bank_name_has_no_bank_account_column(tmp_path_factory):
    rep = report(tmp_path_factory, "ALTER TABLE staff ADD COLUMN bank_name String DEFAULT 'Acme Bank'")
    assert "no bank-account column" in part(rep, "shared_bank")["reason"]


def test_after_leave_takes_the_leave_date_column_and_reads_day_first_dates(tmp_path_factory):
    rep = report(tmp_path_factory, "ALTER TABLE staff ADD COLUMN annual_leave_days String DEFAULT '25'",
                 "ALTER TABLE staff ADD COLUMN is_leaver String DEFAULT 'no'",
                 "ALTER TABLE staff ADD COLUMN leave_date String DEFAULT ''",
                 update("staff", "leave_date = '15/02/2025'", "person_id = 'p-101'"),
                 update("staff", "leave_date = '28/11/2025'", "person_id = 'p-001'"))
    p = part(rep, "after_leave")
    assert p["available"], p["reason"]
    assert "'leave_date'" in p["lines"][0]
    assert p["facts"]["leavers"] == 2 and p["facts"]["people"] == ["p-101"]
    assert p["signals"][0]["fired"] is True


def test_payroll_and_expense_claims_do_not_dilute_the_manual_wire_share(tmp_path_factory):
    import minicase
    from auditclue.config import case_dir

    with minicase.session(tmp_path_factory) as db:
        ctx = opening.Context(db, case_dir("practice"))
        emp = ctx.employee_roles()
        assert emp.payroll_sources == ["Payroll"] and emp.expense_sources == ["Expense Claims"]
        rows = ctx.payments()["rows"]
        expected = sum(float(r["amount"]) for r in rows if r["source"] not in
                       {*ctx.roles().payment_sources, "Payroll", "Expense Claims"})
        p = opening.part_payees(ctx)
    assert any(r["source"] == "Expense Claims" for r in rows)
    assert p.facts["manual_wire_value"] == round(expected, 2)


def test_thresholds_scale_down_with_the_company_and_keep_a_floor():
    assert opening._scaled(5, 2, 45_000) == 5
    assert opening._scaled(5, 2, 1_000_000) == 5  # never above the calibrated count
    assert opening._scaled(5, 2, 20_000) == 3
    assert opening._scaled(5, 2, 800) == 2


def test_every_signal_that_did_not_fire_says_why(tmp_path_factory):
    rep = report(tmp_path_factory)
    verdict = part(rep, "verdict")
    for world in rep["verdict"]["worlds"].values():
        for s in world["signals"]:
            if s["fired"] is False:
                assert s["why"], s["id"]
    text = opening.render(rep)
    assert "why:" in text and verdict["available"]


def test_a_leading_cash_world_below_a_quarter_keeps_the_sweep_the_payee_count_then_caps_it():
    split, why = opening.recommend({"cash": 0.2, "books": 0.0, "group": 0.0}, 3)
    assert split["T4"] == 3 and sum(split.values()) == 60 and not any("T4 sweep 0" in w for w in why)
    split, _ = opening.recommend({"cash": 0.2, "books": 0.2, "group": 0.0}, 3)
    assert split["T4"] == 0  # not ahead: the RUNBOOK rule stands
