"""self_approval, approval_over_limit and unregistered_payee on invented scenarios over the mini case.

Every name and number here is invented. The culprit shape: a clerk with no approval authority prepares and
approves, outside any delegation, recurring wires to a payee that is in none of the supplier, customer or staff
lists and whose name resembles a registered supplier. The look-alikes: self-approval inside a valid delegation
(first and last day included), a senior officer approving own routine entries to a registered supplier, a
statutory payee paid monthly through the normal workflow, a landlord named only in a lease agreement in the free
records, a one-off refund, a self-approved payee named in the tax filings, an intercompany payee.
Unregistered payees without self-approval or an over-limit approval are no leads: they form the sweep list.
"""

import pytest

import minicase
from auditclue.leads import FINDERS, run_all
from auditclue.leads.unregistered_payee import sweep_candidates
from auditclue.people import PeopleGraph

CLERK, SUPER, TREASURY, CFO, PREPARER = "p-002", "p-003", "p-004", "p-006", "p-001"
PAYEE = "Quillon Advisory"                 # unregistered, near-name of the supplier below
NEAR = ("supplier-901", "Quillon Hardware LLC")
DELEGATED_PAYEE = "Brantmoor Realty"       # self-approved by SUPER inside her delegation window (Jan 10-20)
STATUTORY = "Revenue Board of Testland"    # monthly, prepared and approved by two different people
LANDLORD = "Hollin Estates LLC"            # named only in a lease agreement in the free records, paid irregularly
REFUND = "Pellow Marsh"                    # one payment only
LEVY = "National Levy Office"              # named in the tax filings, self-approved by the clerk outside delegation
GROUP = "Mini Co Holdings"                 # intercompany: the ledger's own company name
OVER_PAYEE = "Zander Quay Partners"        # unregistered, approved above the approver's limit
CASH, FEES = "CASH 001 Cash", "PROF 001 Professional fees"
OWN = {"self_approval", "approval_over_limit", "unregistered_payee"}
TAX = ("CREATE TABLE tax_filings (filed_on String, tax String, tax_authority String, amount String) "
       "ENGINE = MergeTree ORDER BY tuple()",
       f"INSERT INTO tax_filings VALUES ('2025-02-01', 'levy', '{LEVY}', '100.00')")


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
    for i, (day, amount) in enumerate([(1, 6000.0), (20, 4100.0), (75, 7300.0), (90, 5200.0), (160, 9000.0),
                                       (170, 4500.0)]):  # landlord named only in the lease: irregular
        wire(led, f"LL-{i + 1:03d}", day, LANDLORD, "rent Depot", amount, PREPARER, TREASURY)
    wire(led, "RF-001", 77, REFUND, "refund of overpayment", 310.00, PREPARER, SUPER)
    # an approval above the approver's limit, no delegation that day, prepared by someone else
    wire(led, "OL-001", 160, "Birch Seals LLC", "settlement of account", 25000.00, PREPARER, SUPER)
    # above the limit, but inside a delegation to the approver (2025-03-01..2025-03-31)
    wire(led, "OL-002", 70, "Cedar Tools Ltd", "settlement of account", 300000.00, PREPARER, TREASURY)
    wire(led, "OL-003", 165, "Cedar Tools Ltd", "settlement of account", 18000.00, PREPARER, SUPER)
    wire(led, "OL-004", 170, OVER_PAYEE, "settlement of account", 15000.00, PREPARER, SUPER)
    wire(led, "OL-EQ", 166, "Dun Optics Inc", "settlement of account", 10000.00, PREPARER, SUPER)  # equal: allowed
    wire(led, "OL-005", 175, "Alder Freight Co", "settlement of account", 500.00, CLERK, PREPARER)  # limit 0
    # window edges of SUPER's delegation (2025-01-10..2025-01-20): first and last day inside, neighbours outside
    wire(led, "BR-000", 9, DELEGATED_PAYEE, "per agreement", 2000.00, SUPER, SUPER)
    wire(led, "BR-009", 19, DELEGATED_PAYEE, "per agreement", 2050.00, SUPER, SUPER)
    wire(led, "EB-001", 8, "Edge Before Partners", "per agreement", 700.00, SUPER, SUPER)
    wire(led, "EA-001", 20, "Edge After Partners", "per agreement", 710.00, SUPER, SUPER)
    for i in range(3):  # a senior officer self-approving wires to an unregistered payee: not capped
        wire(led, f"OV-{i + 1:03d}", 60 + 40 * i, "Orrin Vale Partners", "service fee", 3000.00 + 70 * i, CFO, CFO)
    for i in range(6):  # same shape as the culprit, but to a registered supplier: weaker than the culprit
        wire(led, f"EC-{i + 1:03d}", 41 + 30 * i, "Elm Consulting Co", "monthly retainer", 1250.00 + 3 * i,
             CLERK, CLERK)
    wire(led, "SA-001", 200, "Dun Optics Inc", "settlement of account", 450.00, PREPARER, PREPARER)  # single entry
    wire(led, "SY-001", 205, "Fir Legal LLC", "settlement of account", 800.00, "SYSTEM", "SYSTEM")
    for i in range(4):  # named in the tax filings, self-approved outside delegation
        wire(led, f"NL-{i + 1:03d}", 45 + 30 * i, LEVY, "levy instalment", 2500.00 + 20 * i, CLERK, CLERK)
    for i, (day, amount) in enumerate([(100, 250000.0), (130, 90000.0), (131, 120000.0)]):  # intercompany
        wire(led, f"IC-{i + 1:03d}", day, GROUP, "intercompany funding", amount, TREASURY, TREASURY)
    led.entry("TR-001", 210, "General", "TR-001", "Wire payment - Sweep Pool Partners transfer", "900.00", CASH, CASH,
              preparer=PREPARER, approver=SUPER)  # a transfer between cash lines: no payment
    wire(led, "RG-001", 120, "Cedar Tools Ltdx Group", "settlement of account", 640.00, PREPARER, SUPER)
    wire(led, "RG-002", 121, "Ann Q. Clerk", "expense refund", 64.00, PREPARER, SUPER)  # a staff member
    wire(led, "RG-003", 122, "Birch Seals LLC Services", "settlement of account", 66.00, PREPARER, SUPER)  # extends
    for i in range(30):  # ordinary payments through the normal workflow (most approvals of a source are these)
        wire(led, f"NW-{i + 1:03d}", 5 + 7 * i, "Gale Retainers LLC", "settlement of account", 300.00 + i,
             PREPARER, SUPER)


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


def run(tmp_path_factory, *mutations, build=scenario, lease=True, sweep=False):
    if lease:
        _write_lease(tmp_path_factory)
    sql = [minicase.insert_suppliers(NEAR), *minicase.insert_entries(build), *(INDEX if lease else ()), *TAX,
           *mutations]
    with minicase.session(tmp_path_factory, *sql) as db:
        people = PeopleGraph.load(db)
        leads, notes = run_all(db, people)
        listed = sweep_candidates(db, people)
    out = [lead for lead in leads if lead.pattern in OWN], [n for n in notes if n.split(":")[0] in OWN]
    return (*out, listed) if sweep else out


def of(leads, pattern, subject=None):
    return [lead for lead in leads if lead.pattern == pattern and (subject is None or lead.subject == subject)]


@pytest.fixture(scope="module")
def found_all(tmp_path_factory):
    return run(tmp_path_factory, sweep=True)


@pytest.fixture(scope="module")
def found(found_all):
    return found_all[:2]


def entries_of(leads, pattern):
    return {e for lead in leads if lead.pattern == pattern for e in lead.entry_ids}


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
    top = max(of(leads, "unregistered_payee"), key=lambda x: x.strength)
    assert top.subject == PAYEE and top.counterparties == [PAYEE]
    assert top.strength >= 0.5 and top.candidate_person_ids == [CLERK]
    assert NEAR[1] in top.summary  # resembles a registered supplier


def test_unregistered_payees_are_leads_only_with_self_approval_or_an_over_limit_approval(found):
    leads, _ = found
    assert {lead.subject for lead in of(leads, "unregistered_payee")} == {
        PAYEE, OVER_PAYEE, "Edge Before Partners", "Edge After Partners", "Orrin Vale Partners", LEVY, GROUP}


def test_the_rest_form_the_sweep_list_without_candidates(found_all):
    _, notes, listed = found_all
    names = {row["name"] for row in listed}
    assert {DELEGATED_PAYEE, STATUTORY, LANDLORD, REFUND, "Cedar Tools Ltdx Group", "Ghost Supplies Inc"} <= names
    assert not names & {PAYEE, OVER_PAYEE, "Alder Freight Co", "Ann Q. Clerk", "Sweep Pool Partners", "Fir Legal LLC",
                        "Birch Seals LLC Services"}  # a registered name followed by more words is that party
    row = next(r for r in listed if r["name"] == STATUTORY)
    assert row["payments"] == 7 and row["first_entry_id"] == "TX-001" and row["preparers"] == [PREPARER]
    assert abs(row["total"] - sum(8000.00 + 111 * i for i in range(7))) < 0.01
    assert not any("candidate" in key for r in listed for key in r)
    by_name = {r["name"]: r for r in listed}
    assert "lease" in (by_name[LANDLORD]["lookalike"] or "") or "free records" in (by_name[LANDLORD]["lookalike"] or "")
    assert by_name[REFUND]["lookalike"] and by_name[STATUTORY]["lookalike"]
    assert by_name[DELEGATED_PAYEE]["lookalike"] is None
    order = [r["name"] for r in listed]
    assert order.index(DELEGATED_PAYEE) < order.index(STATUTORY)  # recognised look-alikes come last
    assert any(n.startswith("unregistered_payee: note") and "sweep" in n for n in notes)


def test_self_approval_inside_a_delegation_window_including_its_edges_gives_no_lead(found):
    leads, _ = found
    assert not entries_of(leads, "self_approval") & {"BR-000", "BR-001", "BR-002", "BR-003", "BR-004", "BR-009"}
    assert {"EB-001", "EA-001"} <= entries_of(leads, "self_approval")  # the day before and the day after


def test_senior_officer_own_routine_entries_are_capped_but_not_to_an_unregistered_payee(found):
    leads, _ = found
    (routine,) = [lead for lead in of(leads, "self_approval") if "CF-001" in lead.entry_ids]
    assert routine.strength <= 0.3 and routine.candidate_person_ids == [CFO]
    (unlisted,) = of(leads, "self_approval", "Orrin Vale Partners")
    assert unlisted.strength > 0.3


def test_registered_parties_carry_no_subject(found):
    leads, _ = found
    (routine,) = [lead for lead in of(leads, "self_approval") if "CF-001" in lead.entry_ids]
    assert routine.subject is None and routine.counterparties == ["Alder Freight Co (supplier-001)"]
    (over,) = [lead for lead in of(leads, "approval_over_limit") if "OL-005" in lead.entry_ids]
    assert over.subject is None and over.candidate_person_ids == [PREPARER]


def test_unregistered_payee_raises_self_approval_strength(found):
    leads, _ = found
    (culprit,) = of(leads, "self_approval", PAYEE)
    (registered,) = [lead for lead in of(leads, "self_approval") if "EC-001" in lead.entry_ids]
    assert culprit.strength > registered.strength


def test_single_entries_and_system_ids_stay_low(found):
    leads, _ = found
    assert all(lead.strength <= 0.3 for lead in leads if "SA-001" in lead.entry_ids)
    assert "SY-001" not in entries_of(leads, "self_approval")


@pytest.mark.parametrize("payee", [LEVY, GROUP])
def test_statutory_and_intercompany_payees_stay_capped_even_when_self_approved(found, payee):
    leads, _ = found
    hits = [lead for lead in leads if lead.subject == payee]
    assert hits and all(lead.strength <= 0.3 for lead in hits)
    assert all("records" in lead.summary or "intercompany" in lead.summary or "own company" in lead.summary
               for lead in hits)


def test_approval_over_limit_one_lead_per_approver_outside_delegation(found):
    leads, _ = found
    over = of(leads, "approval_over_limit")
    entries = entries_of(leads, "approval_over_limit")
    assert "OL-002" not in entries and "OL-EQ" not in entries  # inside a delegation; equal to the limit
    (lead,) = [lead for lead in over if lead.candidate_person_ids == [SUPER]]
    assert set(lead.entry_ids) == {"OL-001", "OL-003", "OL-004"} and lead.request_entry_id == "OL-001"
    assert lead.subject is None and lead.strength <= 0.5
    assert not entries & {f"QA-{i:03d}" for i in range(1, 7)}  # self-approvals are the other finder's


def test_missing_delegations_table_caps_and_notes(tmp_path_factory):
    leads, notes, listed = run(tmp_path_factory, "DROP TABLE delegations", sweep=True)
    assert of(leads, "self_approval", PAYEE)
    assert all(lead.strength <= 0.3 for lead in of(leads, "self_approval"))
    assert any(n.startswith("self_approval") and "delegation" in n for n in notes)
    assert not of(leads, "unregistered_payee", PAYEE)  # no register: self-approval proves nothing about the payee
    assert PAYEE in {row["name"] for row in listed}


DELEGATION_LAYOUTS = {
    "grantor first, 'delegated by/to'": (
        ("delegated_by", "delegated_to", "start_date", "end_date"),
        [("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "2025-01-10", "2025-01-20"),
         ("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "2025-03-01", "2025-03-31")]),
    "grantee first, 'deputy/acting for'": (
        ("deputy", "acting_for", "from_date", "until"),
        [("Cara S. Super (p-003)", "Eve U. Boss (p-006)", "2025-01-10", "2025-01-20"),
         ("Dev T. Money (p-004)", "Eve U. Boss (p-006)", "2025-03-01", "2025-03-31")]),
    "day-first dotted dates": (
        ("from", "to", "valid_from", "valid_to"),
        [("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "10.01.2025", "20.01.2025"),
         ("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "01.03.2025", "31.03.2025")]),
    "day-first slashed dates": (
        ("from", "to", "valid_from", "valid_to"),
        [("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "10/01/2025", "20/01/2025"),
         ("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "01/03/2025", "31/03/2025")]),
    "open-ended": (
        ("from", "to", "valid_from", "valid_to"),
        [("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "2025-01-10", ""),
         ("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "2025-03-01", "")]),
}


def delegations_table(columns, rows):
    cols = ", ".join(f"`{c}` String" for c in columns)
    values = ", ".join("(" + ", ".join(f"'{v}'" for v in row) + ")" for row in rows)
    return ("DROP TABLE delegations", f"CREATE TABLE delegations ({cols}) ENGINE = MergeTree ORDER BY tuple()",
            f"INSERT INTO delegations VALUES {values}")


@pytest.mark.parametrize("layout", list(DELEGATION_LAYOUTS))
def test_delegation_table_layouts_are_read(tmp_path_factory, layout):
    leads, notes = run(tmp_path_factory, *delegations_table(*DELEGATION_LAYOUTS[layout]))
    assert not entries_of(leads, "self_approval") & {"BR-000", "BR-001", "BR-009"}
    assert "OL-002" not in entries_of(leads, "approval_over_limit")
    (culprit,) = of(leads, "self_approval", PAYEE)
    assert culprit.strength >= 0.5
    assert not [n for n in notes if n.startswith("self_approval: degraded")]


def test_day_first_dotted_dates_are_read_even_when_no_day_exceeds_twelve(tmp_path_factory):
    columns = ("from", "to", "valid_from", "valid_to")
    rows = [("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "05.03.2025", "12.03.2025")]  # March 5-12
    leads, _ = run(tmp_path_factory, *delegations_table(columns, rows))
    assert "OL-002" not in entries_of(leads, "approval_over_limit")  # March 12, inside the window


def test_a_delegation_table_whose_roles_cannot_be_told_apart_is_unreadable_with_a_note(tmp_path_factory):
    columns = ("person_a", "person_b", "valid_from", "valid_to")
    rows = [("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "2025-01-10", "2025-01-20")]
    leads, notes = run(tmp_path_factory, *delegations_table(columns, rows))
    assert all(lead.strength <= 0.3 for lead in of(leads, "self_approval"))
    assert any(n.startswith("self_approval") and "grantee" in n for n in notes)


def test_intersection_strength_grows_with_the_self_approved_share(tmp_path_factory, found):
    def build(led):
        scenario(led)
        for i in range(6):  # the same payee, also paid through the normal workflow
            wire(led, f"QW-{i + 1:03d}", 45 + 30 * i, PAYEE, "monthly retainer", 1250.00, PREPARER, SUPER)

    leads, _ = run(tmp_path_factory, build=build)
    (mixed,) = of(leads, "unregistered_payee", PAYEE)
    (pure,) = of(found[0], "unregistered_payee", PAYEE)
    assert mixed.strength < pure.strength


ROUTINE = [f"p-1{i:02d}" for i in range(1, 6)]
SUPPLIERS9 = ["Alder Freight Co", "Birch Seals LLC", "Cedar Tools Ltd", "Dun Optics Inc", "Elm Consulting Co",
              "Fir Legal LLC", "Gale Retainers LLC", "Hazel Pumps Inc", "Ivy Valves Co"]


def routine(led):
    """Five staff approve their own invoices by policy: 9 suppliers each, two invoices per supplier."""
    scenario(led)
    n = 0
    for person in ROUTINE:
        for supplier in SUPPLIERS9:
            for k in range(2):
                n += 1
                led.invoice(f"RT-{n:03d}", 30 + n, supplier, f"RT-{n:03d}", f"{300 + n}.00", approver=person)
                led.rows[-1]["Preparer ID"] = led.rows[-2]["Preparer ID"] = person


def test_routine_self_approval_in_a_source_is_capped_with_a_note(tmp_path_factory):
    leads, notes = run(tmp_path_factory, build=routine)
    rt = [lead for lead in of(leads, "self_approval") if any(e.startswith("RT-") for e in lead.entry_ids)]
    assert rt and all(lead.strength <= 0.3 for lead in rt)
    assert any(n.startswith("self_approval") and "routine" in n for n in notes)
    (culprit,) = of(leads, "self_approval", PAYEE)
    assert culprit.strength >= 0.5


def test_capped_ties_keep_the_strongest_unclipped_lead(tmp_path_factory):
    leads, notes = run(tmp_path_factory, "DROP TABLE delegations", build=routine)
    kept = of(leads, "self_approval")
    assert len(kept) == 40 and any("cap 40" in n for n in notes if n.startswith("self_approval"))
    assert of(leads, "self_approval", PAYEE)  # all at 0.3, but the culprit's unclipped score is the highest


TEMPLATES = ["Payment to {p} for services {t}", "Wire/{p}/{t}", "WT|{p}|{t}", "Wire payment - {p} Invoice 9{n}"]


@pytest.mark.parametrize("template", TEMPLATES)
def test_different_memo_wording_still_isolates_the_payee(tmp_path_factory, template):
    def fill(led, number, day, payee, tail, amount, preparer, approver, i):
        led.entry(number, day, "Treasury", number, template.format(p=payee, t=tail, n=i), f"{amount:.2f}", FEES,
                  CASH, preparer=preparer, approver=approver)

    def build(led):
        for i in range(6):
            fill(led, f"QA-{i + 1:03d}", 40 + 30 * i, PAYEE, "monthly retainer", 1250.00 + 3 * i, CLERK, CLERK, i)
        for i, name in enumerate(["Alder Freight Co", "Birch Seals LLC", "Cedar Tools Ltd", "Dun Optics Inc"]):
            fill(led, f"PT-{i + 1:03d}", 30 + 9 * i, name, f"ref {500 + i}", 700.00 + i, PREPARER, TREASURY, 50 + i)

    leads, _, listed = run(tmp_path_factory, build=build, lease=False, sweep=True)
    (lead,) = of(leads, "unregistered_payee")
    assert lead.subject == PAYEE and lead.strength >= 0.5
    assert of(leads, "self_approval", PAYEE)
    assert not {row["name"] for row in listed} & {"Alder Freight Co", "Birch Seals LLC", "Cedar Tools Ltd"}


def test_a_varying_capitalised_tail_does_not_split_one_payee(tmp_path_factory):
    months = ["March", "April", "May", "June", "July", "August"]

    def build(led):
        for i, month in enumerate(months):
            wire(led, f"QA-{i + 1:03d}", 40 + 30 * i, PAYEE, f"Retainer {month}", 1250.00 + 3 * i, CLERK, CLERK)
        for i, name in enumerate(["Lumen Arc Partners", "Tidewell Group", "Corran Fields"]):
            wire(led, f"OT-{i + 1:03d}", 30 + 9 * i, name, "service fee", 700.00 + i, PREPARER, TREASURY)

    leads, _ = run(tmp_path_factory, build=build, lease=False)
    assert len(of(leads, "unregistered_payee")) == 1
    assert len(of(leads, "self_approval")) == 1


def test_a_source_without_a_payee_slot_is_a_note(tmp_path_factory):
    def build(led):
        for i in range(5):
            led.entry(f"BK-{i + 1:03d}", 10 + 20 * i, "Bank", f"BK-{i}", "Monthly bank fee", "12.00", "BANK 001 Fees",
                      CASH, preparer="", approver="")

    leads, notes = run(tmp_path_factory, build=build, lease=False)
    assert not [lead for lead in of(leads, "unregistered_payee") if "BK-001" in lead.entry_ids]
    assert any(n.startswith("unregistered_payee") and "Bank" in n and "no payee name" in n for n in notes)


def test_the_sweep_list_holds_every_unregistered_payee(tmp_path_factory):
    def build(led):
        for i in range(45):
            name = f"Zeph{chr(65 + i % 26)}{chr(65 + i // 26)}x Partners"
            wire(led, f"ZP-{i + 1:03d}", 5 + i, name, "service fee", 400.00 + i, PREPARER, SUPER)
            wire(led, f"ZQ-{i + 1:03d}", 90 + i, name, "service fee", 410.00 + i, PREPARER, SUPER)

    leads, notes, listed = run(tmp_path_factory, build=build, lease=False, sweep=True)
    assert of(leads, "unregistered_payee") == []
    assert len([r for r in listed if r["name"].startswith("Zeph")]) == 45
    assert [r["total"] for r in listed if r["lookalike"] is None] == sorted(
        (r["total"] for r in listed if r["lookalike"] is None), reverse=True)
