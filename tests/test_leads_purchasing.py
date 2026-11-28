"""price_drift on invented scenarios over the mini case. Every name and number here is invented.

The culprit shape: one supplier's unit price for an item rises 30% while another supplier of the same item keeps
its price, and the higher-priced invoices are approved by one buyer. The look-alikes: both suppliers of an item
raise their price together (a market increase); a rise spread over several approvers; a ledger whose memos carry
no item (no signal: nothing, with a note).
"""

import pytest

import minicase
from auditclue.leads import FINDERS, run_all
from auditclue.people import PeopleGraph

OWN = {"price_drift"}
BUYER, SUPER, TREASURY, CFO = "p-005", "p-003", "p-004", "p-006"
SUPPLIERS = (("supplier-950", "Hollow Bearings Co"), ("supplier-951", "Rook Bearings Ltd"),
             ("supplier-952", "Marl Fixings Co"), ("supplier-953", "Teal Fixings Ltd"),
             ("supplier-954", "Wren Valves Co"))
ITEMS = ("CREATE TABLE item_master (item String, description String, standard_cost String) "
         "ENGINE = MergeTree ORDER BY tuple()",
         "INSERT INTO item_master VALUES ('HB-7', 'Bearing', '10.00'), ('MK-2', 'Fixing kit', '10.00'), "
         "('WV-1', 'Valve', '10.00')")


def bill(led, number, day, supplier, item, qty, unit, approver):
    led.entry(number, day, "Accounts Payable", f"INV-{number}", f"{supplier} inv INV-{number} item {item} qty {qty}",
              f"{qty * unit:.2f}", "EXP 001 Expenses", "AP 001 Accounts payable", approver=approver)


def scenario(led):
    for k in range(10):  # culprit: Hollow's HB-7 rises 30% from entry 6 on, approved by the buyer
        rising = k >= 6
        bill(led, f"HB-{k}", 20 + 15 * k, "Hollow Bearings Co", "HB-7", 20, 13.0 if rising else 10.0,
             BUYER if rising else SUPER)
        bill(led, f"RB-{k}", 22 + 15 * k, "Rook Bearings Ltd", "HB-7", 20, 10.0, SUPER)  # peer keeps its price
    for k in range(10):  # market increase: both suppliers of MK-2 rise together
        unit = 13.0 if k >= 6 else 10.0
        bill(led, f"MF-{k}", 20 + 15 * k, "Marl Fixings Co", "MK-2", 30, unit, BUYER if k >= 6 else SUPER)
        bill(led, f"TF-{k}", 21 + 15 * k, "Teal Fixings Ltd", "MK-2", 30, unit, TREASURY)
    for k in range(10):  # a rise spread over several approvers
        bill(led, f"WV-{k}", 20 + 15 * k, "Wren Valves Co", "WV-1", 10, 13.0 if k >= 6 else 10.0,
             (SUPER, TREASURY, CFO, BUYER)[k % 4])


def run(tmp_path_factory, build=scenario, items=True):
    sql = [minicase.insert_suppliers(*SUPPLIERS), *minicase.insert_entries(build), *(ITEMS if items else ())]
    with minicase.session(tmp_path_factory, *sql) as db:
        leads, notes = run_all(db, PeopleGraph.load(db))
    return [lead for lead in leads if lead.pattern in OWN], [n for n in notes if n.split(":")[0] in OWN]


@pytest.fixture(scope="module")
def found(tmp_path_factory):
    return run(tmp_path_factory)


def test_registered():
    assert OWN <= set(FINDERS)


def test_culprit_drift_found_with_the_approver(found):
    leads, _ = found
    hollow = [lead for lead in leads if "Hollow Bearings Co" in lead.summary]
    assert len(hollow) == 1
    lead = hollow[0]
    assert lead.candidate_person_ids == [BUYER]
    assert sorted(lead.entry_ids) == [f"HB-{k}" for k in range(6, 10)]
    assert "+30.0%" in lead.summary and "reviewer decides" in lead.summary


def test_market_increase_is_quiet(found):
    leads, _ = found
    assert not [lead for lead in leads if "Marl Fixings" in lead.summary or "Teal Fixings" in lead.summary]


def test_rise_spread_over_approvers_is_quiet(found):
    leads, _ = found
    assert not [lead for lead in leads if "Wren Valves" in lead.summary]


def test_no_item_master_skips_the_finder(tmp_path_factory):
    leads, notes = run(tmp_path_factory, items=False)
    assert leads == [] and notes == ["price_drift"]


def test_no_item_signal_in_the_memos_gives_a_note(tmp_path_factory):
    def plain(led):  # invoices whose memos name the supplier only
        for k in range(10):
            led.entry(f"PL-{k}", 20 + 15 * k, "Accounts Payable", f"INV-PL-{k}", f"Hollow Bearings Co inv INV-PL-{k}",
                      "200.00", "EXP 001 Expenses", "AP 001 Accounts payable", approver=BUYER)
    leads, notes = run(tmp_path_factory, build=plain)
    assert leads == []
    assert any("no item-level signal" in n for n in notes)
