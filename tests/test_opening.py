"""The opening report (task 36): every part either computes or says "not available: <reason>", never fails."""

from datetime import date

import pytest

import minicase
from minicase import update
from auditclue import opening
from auditclue.config import case_dir


def report(tmp_path_factory, *mutations):
    with minicase.session(tmp_path_factory, *mutations) as db:
        out = opening.build(db, case_dir("practice"))
    out["fingerprint"] = opening.fingerprint(out)
    return out


def part(rep, key):
    (found,) = [p for p in rep["parts"] if p["key"] == key]
    return found


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    return report(tmp_path_factory)


def test_every_part_is_present_once_with_one_interpretation(full):
    keys = [p["key"] for p in full["parts"]]
    assert keys == [fn.__name__.removeprefix("part_") for fn in opening.PARTS] + ["verdict"]
    for p in full["parts"]:
        assert p["interpretation"], p["key"]
        assert p["available"] or p["interpretation"] == f"not available: {p['reason']}"
    assert len(full["caveats"]) == 5


def test_core_parts_compute_on_the_mini_case(full):
    for key in ("columns", "period", "entities", "sources", "reversals", "months", "payees", "self", "pairs"):
        assert part(full, key)["available"], (key, part(full, key)["reason"])
    assert part(full, "period")["facts"]["entries"] > 0


def test_payroll_parts_say_why_they_are_not_available(full):
    bank = part(full, "shared_bank")
    assert not bank["available"]
    assert "no bank-account column" in bank["reason"]
    assert not part(full, "after_leave")["available"]


def test_verdict_lists_signals_per_world_and_splits_sixty_units(full):
    verdict = full["verdict"]
    assert set(verdict["worlds"]) == {"cash", "books", "group"}
    for world in verdict["worlds"].values():
        assert world["of"] == len(world["signals"])
        assert world["fired"] == sum(1 for s in world["signals"] if s["fired"])
    assert sum(verdict["split"].values()) == opening.FIRST_UNITS
    assert set(verdict["split"]) == {"T1", "T2", "T3", "T4"}


def test_report_is_deterministic(tmp_path_factory, full):
    again = report(tmp_path_factory)
    assert again["fingerprint"] == full["fingerprint"]
    assert "generated_at" not in full


def test_render_prints_every_section_and_not_available_lines(full):
    text = opening.render(full)
    for n in range(1, 11):
        assert f"## {n}. " in text
    assert "not available: the staff directory has no bank-account column" in text


def test_missing_staff_and_authority_tables_degrade(tmp_path_factory):
    rep = report(tmp_path_factory, "DROP TABLE staff", "DROP TABLE authority_matrix")
    assert "no staff directory" in part(rep, "senior")["reason"]
    assert "no staff directory" in part(rep, "shared_bank")["reason"]
    assert "authority matrix" in part(rep, "limits")["reason"]
    assert part(rep, "period")["available"]


def test_blank_approver_ids_degrade_people_parts(tmp_path_factory):
    rep = report(tmp_path_factory, update("ledger_lines", "approver_id = ''"), update("entries", "approver_id = ''"))
    for key in ("pairs", "self"):
        p = part(rep, key)
        assert not p["available"] and "blank" in p["reason"], key
    assert "sections 5-6" in part(rep, "columns")["interpretation"]


def test_missing_supplier_and_customer_lists_degrade(tmp_path_factory):
    rep = report(tmp_path_factory, "DROP TABLE suppliers", "DROP TABLE IF EXISTS customers")
    assert not part(rep, "duplicates")["available"]
    assert not part(rep, "cutoff")["available"]
    signals = {s["id"]: s for p in rep["parts"] for s in p["signals"]}
    assert signals["s5.duplicates"]["fired"] is None


def test_shared_bank_account_fires(tmp_path_factory):
    rep = report(tmp_path_factory, "ALTER TABLE staff ADD COLUMN bank_account String DEFAULT ''",
                 update("staff", "bank_account = 'GB00 1234'", "person_id IN ('p-001', 'p-002')"))
    p = part(rep, "shared_bank")
    assert p["available"] and p["facts"]["shared"] == 1
    assert p["facts"]["people"] == ["p-001", "p-002"]
    assert p["signals"][0]["fired"] is True


def test_pay_after_the_leave_date_fires(tmp_path_factory):
    # p-101 (employee 2101) is paid every month of 2025; a leave date in February leaves months of pay after it
    rep = report(tmp_path_factory, "ALTER TABLE staff ADD COLUMN leave_date String DEFAULT ''",
                 update("staff", "leave_date = '2025-02-15'", "person_id = 'p-101'"))
    p = part(rep, "after_leave")
    assert p["available"], p["reason"]
    assert p["facts"]["people"] == ["p-101"] and p["facts"]["late"] >= 3
    assert p["signals"][0]["fired"] is True


def test_a_failing_part_reports_a_query_error_and_the_rest_carries_on(tmp_path_factory, monkeypatch):
    def broken(ctx):
        raise RuntimeError("boom\nsecond line")

    broken.__name__ = "part_reversals"
    monkeypatch.setattr(opening, "PARTS", [opening.part_period, broken])
    rep = report(tmp_path_factory)
    assert part(rep, "period")["available"]
    p = part(rep, "reversals")
    assert p["reason"] == "query error (RuntimeError: boom)"
    assert p["title"] == "Reversal / void pairing rate"


def test_reversal_pairs_need_swapped_accounts_same_amount_within_window():
    def row(n, d, amount, debited, credited):
        return {"entry_number": n, "date": d, "amount": amount, "debited": {debited}, "credited": {credited}}

    rows = [row("A", date(2025, 1, 1), 100.0, "exp", "ap"), row("B", date(2025, 1, 20), 100.0, "ap", "exp"),
            row("C", date(2025, 1, 1), 50.0, "exp", "ap"), row("D", date(2025, 6, 1), 50.0, "ap", "exp"),
            row("E", date(2025, 1, 1), 70.0, "exp", "ap"), row("F", date(2025, 1, 2), 71.0, "ap", "exp")]
    paired, pairs = opening._reversal_pairs(rows)
    assert paired == {"A", "B"} and pairs == 1


def test_recommend_moves_units_by_its_printed_rules():
    split, why = opening.recommend({"cash": 0.0, "books": 0.0, "group": 0.0}, None)
    assert split["T4"] == 0 and sum(split.values()) == 60
    split, why = opening.recommend({"cash": 0.6, "books": 0.0, "group": 0.0}, 50)
    assert split["T4"] == 10 and any("capped" in w for w in why)
    split, _ = opening.recommend({"cash": 0.6, "books": 0.0, "group": 0.0}, 12)
    assert split["T4"] == 12
    split, _ = opening.recommend({"cash": 0.3, "books": 0.0, "group": 0.6}, None)
    assert split["T3"] == 25 and sum(split.values()) == 60


def test_cli_has_the_opening_command():
    from auditclue import run

    with pytest.raises(SystemExit):
        run.main(["opening", "--help"])
