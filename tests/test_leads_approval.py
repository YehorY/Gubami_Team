"""self_approval, approval_over_limit and unregistered_payee on invented scenarios over the mini case.

Every name and number here is invented. The culprit shape: a clerk with no approval authority prepares and
approves, outside any delegation, recurring wires to a payee that is in none of the supplier, customer or staff
lists and whose name resembles a registered supplier. The look-alikes: self-approval inside a valid delegation,
a senior officer approving own routine entries to a registered supplier, a statutory payee paid monthly through
the normal workflow, a landlord named in a lease agreement in the free records, a one-off refund.
"""

import pytest

import minicase
from auditclue.leads import FINDERS, run_all
from auditclue.people import PeopleGraph

CLERK, SUPER, TREASURY, CFO, PREPARER = "p-002", "p-003", "p-004", "p-006", "p-001"
PAYEE = "Quillon Advisory"                 # unregistered, near-name of the supplier below
NEAR = ("supplier-901", "Quillon Hardware LLC")
DELEGATED_PAYEE = "Brantmoor Realty"       # self-approved by SUPER inside her delegation window (Jan 10-20)
STATUTORY = "Revenue Board of Testland"    # monthly, prepared and approved by two different people
LANDLORD = "Hollin Estates LLC"            # named in a lease agreement in the free records
REFUND = "Pellow Marsh"                    # one payment only
CASH, FEES = "CASH 001 Cash", "PROF 001 Professional fees"
OWN = {"self_approval", "approval_over_limit", "unregistered_payee"}


def wire(led, number, day, payee, tail, amount, preparer, approver, source="General", template="Wire payment - {p} {t}"):
    led.entry(number, day, source, number, template.format(p=payee, t=tail).strip(), f"{amount:.2f}", FEES, CASH,
              preparer=preparer, approver=approver)


def scenario(led, template="Wire payment - {p} {t}", source="General"):
    for i in range(6):  # culprit shape: Feb..Jul, outside every delegation of the clerk (she has none)
        wire(led, f"QA-{i + 1:03d}", 40 + 30 * i, PAYEE, "monthly retainer", 1250.00 + 3 * i, CLERK, CLERK,
             source=source, template=template)
    for i in range(4):  # inside SUPER's delegation window 2025-01-10..2025-01-20 (days 9..19)
        wire(led, f"BR-{i + 1:03d}", 10 + 3 * i, DELEGATED_PAYEE, "per agreement", 2100.00 + 50 * i, SUPER, SUPER)
    for i in range(5):  # a senior officer approving own routine wires to a registered supplier
        wire(led, f"CF-{i + 1:03d}", 50 + 30 * i, "Alder Freight Co", "settlement of account", 900.00 + 10 * i,
             CFO, CFO)
    for i in range(7):  # statutory: monthly, through the normal workflow
        wire(led, f"TX-{i + 1:03d}", 20 + 30 * i, STATUTORY, "payroll withholdings", 8000.00 + 111 * i,
             PREPARER, CFO)
    for i in range(6):  # landlord named in the free records
        wire(led, f"LL-{i + 1:03d}", 1 + 30 * i, LANDLORD, "rent Depot", 6000.00, PREPARER, TREASURY)
    wire(led, "RF-001", 77, REFUND, "refund of overpayment", 310.00, PREPARER, SUPER)
    # an approval above the approver's limit, no delegation that day, prepared by someone else
    wire(led, "OL-001", 160, "Birch Seals LLC", "settlement of account", 25000.00, PREPARER, SUPER)
    # above the limit, but inside a delegation to the approver (2025-03-01..2025-03-31)
    wire(led, "OL-002", 70, "Cedar Tools Ltd", "settlement of account", 300000.00, PREPARER, TREASURY)


LEASE = ("<!doctype html><html><head><title>Lease agreement LS-90</title><style>p{margin:0}</style></head><body>"
         f"<h1>Lease agreement</h1><p>Landlord: {LANDLORD}, 12 Quay Row</p><p>Tenant: Mini Co</p>"
         "<p>Monthly rent 6,000.00</p></body></html>")
INDEX = ("CREATE TABLE records_index (path String, kind String, subject_ids String, title String) "
         "ENGINE = MergeTree ORDER BY tuple()",
         "INSERT INTO records_index VALUES ('lease_agreement/LS-90.html', 'lease_agreement', 'LS-90', "
         "'Lease agreement')")


def _write_lease(tmp_path_factory):
    with minicase.session(tmp_path_factory):
        pass
    folder = minicase._ROOT / "practice" / "records" / "lease_agreement"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "LS-90.html").write_text(LEASE)


def run(tmp_path_factory, *mutations, build=scenario, lease=True):
    if lease:
        _write_lease(tmp_path_factory)
    sql = [minicase.insert_suppliers(NEAR), *minicase.insert_entries(build), *(INDEX if lease else ()), *mutations]
    with minicase.session(tmp_path_factory, *sql) as db:
        leads, notes = run_all(db, PeopleGraph.load(db))
    return [lead for lead in leads if lead.pattern in OWN], [n for n in notes if n.split(":")[0] in OWN]


def of(leads, pattern, subject=None):
    return [lead for lead in leads if lead.pattern == pattern and (subject is None or lead.subject == subject)]


@pytest.fixture(scope="module")
def found(tmp_path_factory):
    return run(tmp_path_factory)


def test_finders_registered():
    assert OWN <= set(FINDERS)


def test_culprit_self_approval_found(found):
    leads, _ = found
    (lead,) = of(leads, "self_approval", PAYEE)
    assert lead.candidate_person_ids == [CLERK]
    assert lead.strength >= 0.5
    assert sorted(lead.entry_ids) == [f"QA-{i:03d}" for i in range(1, 7)]
    assert lead.request_entry_id == lead.entry_ids[0]
    assert "Preparer" in lead.summary and "Approver" in lead.summary  # two ledger fields, not the preparer alone
    assert lead == max(of(leads, "self_approval"), key=lambda x: x.strength)


def test_culprit_payee_is_the_strongest_unregistered_payee(found):
    leads, _ = found
    payees = of(leads, "unregistered_payee")
    top = max(payees, key=lambda x: x.strength)
    assert top.subject == PAYEE and top.counterparties == [PAYEE]
    assert top.strength >= 0.5 and CLERK in top.candidate_person_ids
    assert NEAR[1] in top.summary  # resembles a registered supplier
    assert all(lead.strength <= 0.3 for lead in payees if lead is not top)


def test_self_approval_inside_a_delegation_stays_low(found):
    leads, _ = found
    assert all(lead.strength <= 0.3 for lead in of(leads, "self_approval", DELEGATED_PAYEE))
    assert all(lead.strength <= 0.3 for lead in of(leads, "unregistered_payee", DELEGATED_PAYEE))


def test_senior_officer_own_routine_entries_are_capped(found):
    leads, _ = found
    senior = [lead for lead in of(leads, "self_approval") if lead.candidate_person_ids == [CFO]]
    assert senior and all(lead.strength <= 0.3 for lead in senior)


@pytest.mark.parametrize("payee", [STATUTORY, LANDLORD, REFUND])
def test_payee_look_alikes_stay_low(found, payee):
    leads, _ = found
    look = of(leads, "unregistered_payee", payee)
    assert all(lead.strength <= 0.3 for lead in look)
    plain = of(leads, "unregistered_payee", DELEGATED_PAYEE)[0]  # unlisted, not a recognised look-alike
    assert all(any(t.startswith("lookalike") for t in lead.tags) and lead.strength < plain.strength for lead in look)


def test_registered_supplier_is_no_unregistered_payee(found):
    leads, _ = found
    assert not of(leads, "unregistered_payee", "Alder Freight Co")
    assert not [lead for lead in of(leads, "unregistered_payee") if "Alder Freight" in (lead.subject or "")]


def test_approval_over_limit_outside_delegation_only(found):
    leads, _ = found
    over = of(leads, "approval_over_limit")
    entries = {e for lead in over for e in lead.entry_ids}
    assert "OL-001" in entries and "OL-002" not in entries
    (lead,) = [lead for lead in over if "OL-001" in lead.entry_ids]
    assert lead.candidate_person_ids == [SUPER] and lead.strength <= 0.35
    assert not entries & {f"QA-{i:03d}" for i in range(1, 7)}  # self-approvals are the other finder's


def test_missing_delegations_table_caps_and_notes(tmp_path_factory):
    leads, notes = run(tmp_path_factory, "DROP TABLE delegations")
    assert of(leads, "self_approval", PAYEE)
    assert all(lead.strength <= 0.3 for lead in of(leads, "self_approval"))
    assert any(n.startswith("self_approval") and "delegation" in n for n in notes)


def test_different_memo_wording_still_isolates_the_payee(tmp_path_factory):
    def build(led):
        scenario(led, template="Payment to {p} for services {t}", source="Treasury")
        for i, name in enumerate(["Alder Freight Co", "Birch Seals LLC", "Cedar Tools Ltd", "Dun Optics Inc"]):
            wire(led, f"PT-{i + 1:03d}", 30 + 9 * i, name, f"ref {500 + i}", 700.00 + i, PREPARER, TREASURY,
                 source="Treasury", template="Payment to {p} for services {t}")

    leads, _ = run(tmp_path_factory, build=build)
    top = max(of(leads, "unregistered_payee"), key=lambda x: x.strength)
    assert top.subject == PAYEE and top.strength >= 0.5
    assert of(leads, "self_approval", PAYEE)


def test_a_source_without_a_payee_slot_is_a_note(tmp_path_factory):
    def build(led):
        for i in range(5):
            led.entry(f"BK-{i + 1:03d}", 10 + 20 * i, "Bank", f"BK-{i}", "Monthly bank fee", "12.00", "BANK 001 Fees",
                      CASH, preparer="", approver="")

    leads, notes = run(tmp_path_factory, build=build, lease=False)
    assert not [lead for lead in of(leads, "unregistered_payee") if "BK-001" in lead.entry_ids]
    assert any(n.startswith("unregistered_payee") and "Bank" in n and "no payee name" in n for n in notes)


def test_unregistered_payee_leads_are_capped_at_forty(tmp_path_factory):
    def build(led):
        for i in range(45):
            name = f"Zeph{chr(65 + i % 26)}{chr(65 + i // 26)}x Partners"
            wire(led, f"ZP-{i + 1:03d}", 5 + i, name, "service fee", 400.00 + i, PREPARER, SUPER)
            wire(led, f"ZQ-{i + 1:03d}", 90 + i, name, "service fee", 410.00 + i, PREPARER, SUPER)

    leads, notes = run(tmp_path_factory, build=build, lease=False)
    assert len(of(leads, "unregistered_payee")) == 40
    assert any(n.startswith("unregistered_payee") and "cap 40" in n for n in notes)
