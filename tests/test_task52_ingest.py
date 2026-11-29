"""Task 52: the sign convention of a single amount column (with or without a side column) is read from the one
evidence that cannot be confused, entries balancing; when it does not tell, ingest stops and names the setting."""

import gzip
import json
import shutil
from pathlib import Path

import pytest

from auditclue import ingest as ingest_mod
from auditclue.ingest import ingest, open_db

FIXTURES = Path(__file__).parent / "fixtures"
HEADER = "Entry number,Posting date,Source,Account,Memo,Amount,Side\n"


@pytest.fixture
def practice_case(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_AMOUNT_SIGNS", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    shutil.copytree(FIXTURES / "records", case / "records")
    return case


def write_ledger(case, text):
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", encoding="utf-8") as f:
        f.write(text)


def query_rows(sql):
    db = open_db("practice")
    try:
        return [line.split("\t") for line in db.query(sql, "TSV").data().splitlines()]
    finally:
        db.close()


SUMS = "SELECT sum(debit), sum(credit) FROM ledger_lines"


def test_positive_amounts_with_a_side_column_are_amounts_on_their_side(practice_case):
    write_ledger(practice_case, HEADER + "JE-1,2025-01-31,General,5000,Rent,500.00,D\n"
                                         "JE-1,2025-01-31,General,2000,Rent,500.00,C\n"
                                         "JE-2,2025-02-01,General,5000,Pens,20.00,Dr\n"
                                         "JE-2,2025-02-01,General,1000,Pens,20.00,Cr\n")
    summary = {}
    ingest("practice", summary=summary)
    assert query_rows(SUMS) == [["520", "520"]]
    assert summary["ledger"]["sign_convention"] == "as_written"
    assert "2 of 2 entries balance" in summary["ledger"]["sign_evidence"]
    state = json.loads((practice_case / "state" / "ingest_summary.json").read_text())
    assert state["ledger"]["sign_convention"] == "as_written"


def test_credits_written_negative_with_one_storno_are_still_read_as_credits(practice_case):
    # review round 2 (both reviewers): one positive credit-side storno used to flip the whole ledger
    write_ledger(practice_case, HEADER + "JE-1,2025-01-31,AP,5000,inv,500.00,S\n"
                                         "JE-1,2025-01-31,AP,2000,inv,-500.00,H\n"
                                         "JE-2,2025-02-01,AP,5000,rev,-100.00,S\n"
                                         "JE-2,2025-02-01,AP,2000,rev,100.00,H\n"
                                         "JE-3,2025-02-02,AP,5000,inv,70.00,S\n"
                                         "JE-3,2025-02-02,AP,2000,inv,-70.00,H\n")
    summary = {}
    ingest("practice", summary=summary)
    assert query_rows(SUMS) == [["470", "470"]]
    assert query_rows("SELECT debit, credit FROM ledger_lines WHERE entry_number = 'JE-1' ORDER BY account") == [
        ["0", "500"], ["500", "0"]]
    assert summary["ledger"]["sign_convention"] == "credits_negative"


def test_a_signed_amount_without_a_side_column_balances_as_debit_plus_credit_minus(practice_case):
    write_ledger(practice_case, "Entry number,Posting date,Source,Account,Memo,Amount\n"
                                "JE-1,2025-01-31,General,5000,Rent,500.00\n"
                                "JE-1,2025-01-31,General,2000,Rent,-500.00\n")
    summary = {}
    ingest("practice", summary=summary)
    assert query_rows(SUMS) == [["500", "500"]]
    assert summary["ledger"]["sign_convention"] == "signed"


def test_reversals_with_negative_amounts_on_the_original_side_keep_their_sign(practice_case):
    write_ledger(practice_case, HEADER + "JE-1,2025-01-31,General,5000,Chairs,500.00,D\n"
                                         "JE-1,2025-01-31,General,2000,Chairs,500.00,C\n"
                                         "JE-2,2025-02-03,General,5000,Chairs reversed,-500.00,D\n"
                                         "JE-2,2025-02-03,General,2000,Chairs reversed,-500.00,C\n"
                                         "JE-3,2025-02-04,General,5000,Desk,80.00,D\n"
                                         "JE-3,2025-02-04,General,2000,Desk,80.00,C\n")
    summary = {}
    ingest("practice", summary=summary)
    assert query_rows(SUMS) == [["80", "80"]]
    assert summary["ledger"]["sign_convention"] == "as_written"


JUNK = (HEADER + "JE-1,2025-01-31,General,5000,a,500.00,D\nJE-1,2025-01-31,General,2000,a,500.00,C\n"
                 "JE-2,2025-02-01,General,5000,b,300.00,D\nJE-2,2025-02-01,General,2000,b,-300.00,C\n"
                 "JE-3,2025-02-02,General,5000,c,10.00,D\nJE-3,2025-02-02,General,2000,c,99.00,C\n")


def test_mixed_signs_that_balance_under_neither_convention_stop_the_ingest_with_the_setting_named(
        practice_case, monkeypatch):
    write_ledger(practice_case, JUNK)
    with pytest.raises(ingest_mod.parsing.FormatUnclear, match="AUDIT_CLUE_AMOUNT_SIGNS") as err:
        ingest("practice")
    assert "1 of 3" in str(err.value) and "JE-3" in str(err.value)
    monkeypatch.setenv("AUDIT_CLUE_AMOUNT_SIGNS", "as_written")
    summary = {}
    ingest("practice", summary=summary)
    assert summary["ledger"]["sign_convention"] == "as_written"
    assert "given by AUDIT_CLUE_AMOUNT_SIGNS" in summary["ledger"]["sign_evidence"]


def test_unsigned_amounts_without_a_side_column_stop_the_ingest(practice_case):
    write_ledger(practice_case, "Entry number,Posting date,Source,Account,Memo,Amount\n"
                                "JE-1,2025-01-31,General,5000,Rent,500.00\n"
                                "JE-1,2025-01-31,General,2000,Rent,500.00\n")
    with pytest.raises(ingest_mod.parsing.FormatUnclear, match="AUDIT_CLUE_AMOUNT_SIGNS"):
        ingest("practice")


def test_an_unknown_override_is_refused(practice_case, monkeypatch):
    write_ledger(practice_case, JUNK)
    monkeypatch.setenv("AUDIT_CLUE_AMOUNT_SIGNS", "backwards")
    with pytest.raises(ValueError, match="AUDIT_CLUE_AMOUNT_SIGNS"):
        ingest("practice")


def test_debit_and_credit_columns_report_their_balance_and_are_loaded_as_before(practice_case):
    write_ledger(practice_case, (FIXTURES / "mini_ledger.csv").read_text())
    summary = {}
    ingest("practice", summary=summary)
    assert summary["ledger"]["sign_convention"] == "debit_credit_columns"
    assert "2 of 2 entries balance" in summary["ledger"]["sign_evidence"]


def _balanced(i, credit):
    day = f"2025-{1 + i // 28 % 12:02d}-{1 + i % 28:02d}"
    return f"JE-{i},{day},General,5000,m,{100 + i}.00,D\nJE-{i},{day},General,2000,m,{credit(100 + i)}.00,C\n"


@pytest.mark.parametrize("as_written,credits_negative", [(85, 15), (4, 1), (9, 1)])
def test_a_sign_convention_is_recommended_only_on_overwhelming_evidence(practice_case, as_written, credits_negative):
    """Task 71 (review gem4): recommended only when the favoured reading balances >= 99% of at least 200 telling
    entries and the other <= 5%; 85/15, 4/1 and 9/1 leave the choice to a human. (At >= 95% the reading is taken
    without a stop, SIGN_BALANCE_SHARE, so below it the recommendation rule is not met: every sign stop is a human's.)"""
    rows = [_balanced(i, lambda v: v) for i in range(as_written)]
    rows += [_balanced(as_written + i, lambda v: -v) for i in range(credits_negative)]
    write_ledger(practice_case, HEADER + "".join(rows))
    with pytest.raises(ingest_mod.IngestStop) as err:
        ingest("practice")
    stop = err.value.stop
    assert stop["setting"] == "AUDIT_CLUE_AMOUNT_SIGNS" and stop["recommended"] is None
    assert "recommended only when" in stop["evidence"] and "200" in stop["evidence"]
