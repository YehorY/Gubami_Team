from datetime import date
from decimal import Decimal

import pytest

import minicase
from auditclue.people import PeopleGraph


@pytest.fixture(scope="module")
def people(tmp_path_factory):
    with minicase.session(tmp_path_factory) as db:
        return PeopleGraph.load(db)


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


def test_load_survives_missing_tables(tmp_path_factory):
    drops = ("DROP TABLE disclosures", "DROP TABLE delegations", "DROP TABLE authority_matrix")
    with minicase.session(tmp_path_factory, *drops) as db:
        people = PeopleGraph.load(db)

    assert people.by_id("p-005").name == "Yuki Y. Blackford"
    assert people.disclosures_of("p-005") == []
    assert people.delegations_to("p-003", date(2025, 1, 15)) == []
    assert people.approval_limit("Accounts payable supervisor") is None


# ---------------------------------------------------------------- task 23: clearing registers read by header meaning,
# dates in any common format; a register that is present but unreadable is reported, never read as empty.
# All names are invented.

from auditclue.models import Person  # noqa: E402

T23_STAFF = [Person(person_id="p-701", name="Orla V. Quint", title="Finance manager"),
             Person(person_id="p-702", name="Tam R. Bexley", title="AP supervisor")]
T23_DATES = {"iso": ("2025-03-25", "2025-04-10"), "us": ("03/25/2025", "04/10/2025"),
             "eu_dotted": ("25.03.2025", "10.04.2025"), "long_month": ("25 Mar 2025", "10 Apr 2025"),
             "long_month_full": ("March 25, 2025", "April 10, 2025")}


def t23_graph(disclosures=(), delegations=(), authority=()):
    return PeopleGraph(list(T23_STAFF), list(disclosures), list(delegations), list(authority))


@pytest.mark.parametrize("headers", [("from", "to", "valid_from", "valid_to"),
                                     ("delegated_by", "delegated_to", "start_date", "end_date"),
                                     ("Delegator", "Delegate", "Effective", "Expires")])
@pytest.mark.parametrize("fmt", list(T23_DATES))
def test_t23_delegations_to_reads_any_date_format_and_header_wording(fmt, headers):
    start, end = T23_DATES[fmt]
    row = dict(zip(headers, ("Orla V. Quint (p-701)", "Tam R. Bexley (p-702)", start, end)))
    people = t23_graph(delegations=[row])

    assert people.register_problems == {}
    assert len(people.delegations_to("p-702", date(2025, 3, 25))) == 1
    assert len(people.delegations_to("p-702", date(2025, 4, 10))) == 1
    assert people.delegations_to("p-702", date(2025, 4, 11)) == []
    assert people.delegations_to("p-702", date(2025, 3, 24)) == []
    assert people.delegations_to("p-701", date(2025, 4, 1)) == []


def test_t23_ambiguous_slashed_dates_follow_the_ledgers_month_first_order():
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "03/04/2025",
           "valid_to": "03/06/2025"}
    people = t23_graph(delegations=[row])

    assert people.delegations_to("p-702", date(2025, 3, 5))  # 4 to 6 March
    assert not people.delegations_to("p-702", date(2025, 5, 3))


def test_t23_a_file_that_writes_both_day_first_and_month_first_dates_is_a_problem():
    rows = [{"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "13/01/2025",
             "valid_to": "20/01/2025"},
            {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "03/25/2025",
             "valid_to": "04/10/2025"}]
    people = t23_graph(delegations=rows)

    assert "delegations" in people.register_problems
    assert people.delegations_to("p-702", date(2025, 3, 30)) == []  # nothing is read from it; the gate holds


@pytest.mark.parametrize("row", [
    {"a": "Orla V. Quint (p-701)", "b": "Tam R. Bexley (p-702)", "c": "2025-03-25", "d": "2025-04-10"},
    {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "spring", "valid_to": "2025-04-10"},
    {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "scope": "payments"},
], ids=["unknown_columns", "unparseable_date", "no_dates"])
def test_t23_an_unreadable_delegations_register_is_a_named_problem(row):
    assert "delegations" in t23_graph(delegations=[row]).register_problems


def test_t23_an_open_ended_delegation_is_not_a_problem():
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "2025-03-25",
           "valid_to": "until revoked"}
    people = t23_graph(delegations=[row])

    assert people.register_problems == {}
    assert people.delegations_to("p-702", date(2026, 1, 1))


@pytest.mark.parametrize("headers", [("filed_on", "employee", "supplier", "supplier_id", "nature"),
                                     ("Date filed", "Declared by", "Vendor", "Vendor ID", "Interest")])
@pytest.mark.parametrize("fmt", list(T23_DATES))
def test_t23_disclosures_are_read_with_iso_filing_dates_by_header_meaning(fmt, headers):
    row = dict(zip(headers, (T23_DATES[fmt][0], "Tam R. Bexley (p-702)", "Quarle Pumps Ltd", "supplier-7001", "shares")))
    people = t23_graph(disclosures=[row])

    assert people.register_problems == {}
    (got,) = people.disclosures_of("p-702")
    assert got["filed_on"] == "2025-03-25"
    assert got["supplier_id"] == "supplier-7001" and got["supplier"] == "Quarle Pumps Ltd"
    assert people.disclosures_on_supplier("supplier-7001") == [got]


def test_t23_an_undated_disclosure_row_stays_undated_and_is_not_a_problem():
    row = {"filed_on": "", "employee": "Tam R. Bexley (p-702)", "supplier": "Quarle Pumps Ltd", "supplier_id": "-",
           "nature": "shares"}
    people = t23_graph(disclosures=[row])

    assert people.register_problems == {}
    assert people.disclosures_of("p-702")[0]["filed_on"] == ""


@pytest.mark.parametrize("row", [
    {"x": "2025-03-25", "y": "Tam R. Bexley (p-702)", "z": "Quarle Pumps Ltd"},
    {"filed_on": "the week after Easter", "employee": "Tam R. Bexley (p-702)", "supplier": "Quarle Pumps Ltd",
     "supplier_id": "supplier-7001", "nature": "shares"},
], ids=["unknown_columns", "unparseable_date"])
def test_t23_an_unreadable_disclosures_register_is_a_named_problem(row):
    assert "disclosures" in t23_graph(disclosures=[row]).register_problems


def test_t23_authority_matrix_by_header_meaning_and_unreadable_matrix_is_a_problem():
    people = t23_graph(authority=[{"Position": "Finance manager", "Signing limit": "50,000.00"}])
    assert people.approval_limit("Finance manager") == Decimal("50000.00")
    assert people.register_problems == {}
    assert "authority_matrix" in t23_graph(authority=[{"p": "Finance manager", "q": "lots"}]).register_problems


def test_t23_the_finders_and_the_gate_share_one_date_parser():
    from auditclue import registers
    from auditclue.leads import unregistered_payee

    assert unregistered_payee.parse_date is registers.parse_date
    assert registers.to_day("02/13/2025") == date(2025, 2, 13)
    assert registers.to_day("13.02.2025") == date(2025, 2, 13)
    assert registers.to_day("13 Feb 2025") == date(2025, 2, 13)
    assert registers.to_day("2025-02-13T09:30") == date(2025, 2, 13)
    assert registers.to_day("soon") is None and registers.to_day(None) is None


def test_t23_a_renamed_delegations_table_loads_and_an_unreadable_one_is_reported(tmp_path_factory):
    renamed = ("ALTER TABLE delegations RENAME COLUMN `from` TO delegator, RENAME COLUMN `to` TO delegate, "
               "RENAME COLUMN valid_from TO effective, RENAME COLUMN valid_to TO expires")
    with minicase.session(tmp_path_factory, renamed) as db:
        people = PeopleGraph.load(db)
    assert people.register_problems == {}
    assert people.delegations_to("p-003", date(2025, 1, 15)) and not people.delegations_to("p-003", date(2025, 2, 1))
    unreadable = minicase.update("delegations", "valid_from = 'soonish'")
    with minicase.session(tmp_path_factory, unreadable) as db:
        people = PeopleGraph.load(db)
    assert "delegations" in people.register_problems
