from pathlib import Path

import pytest
from pydantic import ValidationError

from auditclue.case_config import CaseConfig, MemoPattern, load_case_config

FIXTURES = Path(__file__).parent / "fixtures"


def pattern(**overrides) -> dict:
    base = {"id": "p", "source": "Accounts Payable", "kind": "supplier", "regex": r"^(?P<subject>.+?) inv (?P<invoice>\S+)$"}
    return {**base, **overrides}


def test_practice_config_loads_and_every_example_is_won_by_its_own_pattern():
    cfg = load_case_config("practice")

    assert cfg.patterns and cfg.config_hash
    for p in cfg.patterns:
        for example in p.examples:
            assert cfg.first_match(p.source, example).id == p.id


def test_fixture_config_loads():
    cfg = load_case_config("practice", FIXTURES / "s1" / "case.toml")

    assert [p.id for p in cfg.patterns] == ["ap_invoice", "ap_payment", "payroll", "sales_invoice", "general_wire"]
    assert cfg.min_parse_rate == 0.0


def test_group_index_counts_capturing_groups_only():
    p = MemoPattern(**pattern(regex=r"^(?:AP pymt - )?(?P<subject>.+?) inv (?P<invoice>\S+)$"))

    assert p.group_index() == {"subject": 1, "invoice": 2}


def test_sql_regex_drops_group_names_but_keeps_positions():
    p = MemoPattern(**pattern(regex=r"^Payroll (?P<ref>\d{4}-\d{2}) employee (?P<employee_no>\d+) \(?P<x>\)"))

    assert p.sql_regex() == r"^Payroll (\d{4}-\d{2}) employee (\d+) \(?P<x>\)"
    assert p.group_index() == {"ref": 1, "employee_no": 2}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"regex": r"^(?=x)(?P<subject>.+)$"}, "lookarounds"),
        ({"regex": r"^(?P<vendor>.+)$"}, "unknown group"),
        ({"kind": "vendor"}, "unknown kind"),
        ({"examples": ["no match here"]}, "does not match its own example"),
    ],
)
def test_pattern_validation(overrides, message):
    with pytest.raises(ValidationError, match=message):
        MemoPattern(**pattern(**overrides))


def test_example_taken_by_an_earlier_pattern_is_rejected():
    broad = MemoPattern(**pattern(id="broad", regex=r"^(?P<subject>.+)$"))
    narrow = MemoPattern(**pattern(id="narrow", examples=["Known Supplier Co inv 1"]))

    with pytest.raises(ValidationError, match="taken by earlier pattern 'broad'"):
        CaseConfig(dataset="practice", min_parse_rate=0.9, patterns=[broad, narrow], config_hash="x")


def test_duplicate_pattern_ids_are_rejected():
    with pytest.raises(ValidationError, match="duplicate pattern id"):
        CaseConfig(
            dataset="practice", min_parse_rate=0.9, patterns=[MemoPattern(**pattern()), MemoPattern(**pattern())], config_hash="x"
        )


def test_missing_config_file_names_the_path(tmp_path):
    with pytest.raises(FileNotFoundError, match="nope.toml"):
        load_case_config("practice", tmp_path / "nope.toml")
