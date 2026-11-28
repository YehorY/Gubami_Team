from datetime import date
from decimal import Decimal

import pytest

import minicase
from auditclue.ingest import open_db
from auditclue.people import PeopleGraph


@pytest.fixture
def people(tmp_path, monkeypatch):
    minicase.build(tmp_path, monkeypatch)
    db = open_db("practice")
    try:
        yield PeopleGraph.load(db)
    finally:
        db.close()


def test_by_id_loads_staff(people):
    person = people.by_id("p-003")

    assert person.name == "Cara S. Super"
    assert person.employee_no == "1003"
    assert person.title == "Accounts payable supervisor"
    assert person.department == "Finance"
    assert person.manager_id == "p-004"
    assert people.by_id("p-999") is None


def test_parse_ref(people):
    assert people.parse_ref("Yuki Y. Blackford (p-005)").person_id == "p-005"
    assert people.parse_ref("  Cara S. Super  (p-003) ").person_id == "p-003"
    assert people.parse_ref("Somebody Else (p-999)") is None
    assert people.parse_ref("Yuki Y. Blackford") is None
    assert people.parse_ref("-") is None


def test_by_name_does_not_guess(people):
    assert people.by_name("Yuki Blackford") is None
    assert people.by_name("Blackford") is None
    assert people.by_name("  yuki y.   BLACKFORD ").person_id == "p-005"


def test_disclosures_of(people):
    rows = people.disclosures_of("p-005")

    assert len(rows) == 1
    assert rows[0]["supplier_id"] == "supplier-003"
    assert rows[0]["nature"] == "small shareholding in a supplier"
    assert people.disclosures_of("p-002") == []


def test_delegations_to_respects_validity(people):
    assert [row["from"] for row in people.delegations_to("p-003", date(2025, 1, 15))] == ["Eve U. Boss (p-006)"]
    assert people.delegations_to("p-003", date(2025, 1, 20)) != []
    assert people.delegations_to("p-003", date(2025, 2, 1)) == []
    assert people.delegations_to("p-006", date(2025, 1, 15)) == []


def test_approval_limit(people):
    assert people.approval_limit("Accounts payable supervisor") == Decimal("10000.00")
    assert people.approval_limit("  accounts payable SUPERVISOR ") == Decimal("10000.00")
    assert people.approval_limit("Chief financial officer") == Decimal("Infinity")
    assert people.approval_limit("Accounts payable specialist") == Decimal("0.00")
    assert people.approval_limit("Astronaut") is None


def test_load_survives_missing_tables(tmp_path, monkeypatch):
    minicase.build(tmp_path, monkeypatch)
    db = open_db("practice")
    try:
        db.query("DROP TABLE disclosures")
        db.query("DROP TABLE delegations")
        db.query("DROP TABLE authority_matrix")
        people = PeopleGraph.load(db)
    finally:
        db.close()

    assert people.by_id("p-005").name == "Yuki Y. Blackford"
    assert people.disclosures_of("p-005") == []
    assert people.delegations_to("p-003", date(2025, 1, 15)) == []
    assert people.approval_limit("Accounts payable supervisor") is None
