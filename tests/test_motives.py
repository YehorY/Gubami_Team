"""Motives (targets a booking could be made to reach) from the free records, and their link to leads.

Every company, person and number here is invented.
"""

from datetime import date, timedelta

import pytest

import minicase
import statement_case as sc
from auditclue import motives
from auditclue.leads import make_lead

CERT = """<html><head><style>.x{{}}</style></head><body>
<div class="subject">Covenant compliance certificate</div>
<table class="kv"><tr><th>Facility</th><td><div>BF-9</div></td></tr>
<tr><th>Quarter</th><td><div>{quarter}</div></td></tr>
<tr><th>Certified by</th><td><div>Sam K. Chief (p-220)</div></td></tr></table>
<table class="lines"><thead><tr><th>Covenant</th><th>Required</th><th>Reported</th></tr></thead>
<tbody><tr><td>Net leverage</td><td>at most 3.0</td><td>{lev}</td></tr>
<tr><td>Interest cover</td><td>at least 4.0</td><td>{cover}</td></tr></tbody></table></body></html>"""

INCENTIVE = """Record,Incentive plan statement
Source,Quillon Works Ltd
Employee number,9104
Employee,Lea E. Quell
Person ID,p-204
Title,Account executive

Plan,Period,Target,Booked,Payout,Paid in
Q4 plan,2025-Q4,{target},{booked},1000.00,2026-01
"""

TARGETS = """Record,Departmental targets
Source,Quillon Works Ltd

Department,Owner,Metric,Period,Target,Actual
Sales,Sam K. Chief (p-220),revenue,2025,5000000.00,5100000.00
"""


def write_records(root, quarter="2025-Q2", lev="2.80", cover="4.20", target="1000000.00", booked="1030000.00"):
    (root / "covenant_certificate").mkdir(parents=True)
    (root / "covenant_certificate" / f"BF-9-{quarter}.html").write_text(CERT.format(quarter=quarter, lev=lev,
                                                                                    cover=cover))
    (root / "covenant_certificate" / "BF-9-old.pdf").write_bytes(b"%PDF-1.4 not read")
    (root / "incentives").mkdir()
    (root / "incentives" / "p-204.csv").write_text(INCENTIVE.format(target=target, booked=booked))
    (root / "targets").mkdir()
    (root / "targets" / "all.csv").write_text(TARGETS)
    (root / "loan_agreement").mkdir()
    (root / "loan_agreement" / "BF-9.html").write_text(
        "<table class='kv'><tr><th>Facility</th><td>BF-9</td></tr><tr><th>Leverage max</th><td>3.00</td></tr>"
        "<tr><th>Interest cover min</th><td>4.00</td></tr></table>")


def test_parse_covenants_incentives_and_target_registers(tmp_path):
    write_records(tmp_path)
    found, notes = motives.load_motives(tmp_path)
    cover = [m for m in found if m.metric.lower() == "interest cover" and m.reported is not None]
    assert len(cover) == 1
    m = cover[0]
    assert (m.direction, m.threshold, m.reported, m.period) == ("min", 4.0, 4.2, "2025-Q2")
    assert m.headroom == pytest.approx(0.2)
    assert m.period_start == date(2025, 4, 1) and m.period_end == date(2025, 6, 30)
    assert ("p-220", "certifies") in [(p.person_id, p.role) for p in m.persons]
    assert m.source_path.endswith("BF-9-2025-Q2.html") and m.location
    lev = [m for m in found if "leverage" in m.metric.lower() and m.reported is not None][0]
    assert (lev.direction, lev.threshold, lev.reported) == ("max", 3.0, 2.8)
    assert lev.headroom == pytest.approx(0.2)  # threshold - reported for an upper limit, so positive = room
    inc = [m for m in found if m.kind == "incentive"][0]
    assert (inc.threshold, inc.reported, inc.period) == (1000000.0, 1030000.0, "2025-Q4")
    assert ("p-204", "paid_on") in [(p.person_id, p.role) for p in inc.persons]
    reg = [m for m in found if m.kind == "target"][0]
    assert reg.threshold == 5000000.0 and reg.reported == 5100000.0 and reg.period == "2025"
    assert any(p.person_id == "p-220" for p in reg.persons)
    agreement = [m for m in found if m.reported is None]
    assert agreement and all(m.kind == "covenant" for m in agreement)
    assert any("BF-9-old.pdf" in n and "unread" in n for n in notes)


def test_motives_for_filters_by_person_account_and_period(tmp_path):
    write_records(tmp_path)
    found, _ = motives.load_motives(tmp_path)
    assert {m.kind for m in motives.motives_for(found, person_id="p-204")} == {"incentive"}
    assert all(m.period_start <= date(2025, 5, 1) <= m.period_end
               for m in motives.motives_for(found, period=date(2025, 5, 1)))
    assert motives.motives_for(found, account="revenue")  # revenue-driven targets
    assert not motives.motives_for(found, person_id="p-999")


def link_book():
    """Q2 2025: revenue 300,000, costs 200,000 (profit 100,000). Q4: rep 9104 sells 1,030,000 in all."""
    book = sc.Book(date(2025, 1, 1))
    book.opening()
    for k in range(3):
        book.sale(date(2025, 4, 10 + k), "Ulvane Drilling Ltd", "9101", 100000.0)
        book.invoice(date(2025, 4, 12 + k), "Brightmop Cleaning Co", 200000.0 / 3, "upkeep")
    planted = book.sale(date(2025, 6, 29), "Tamber Rigs Co", "9104", 10000.0)  # lifts Q2 profit 10%
    book.credit(date(2025, 7, 2), "Tamber Rigs Co", 10000.0)
    q4 = [book.sale(date(2025, 10, 5 + k), "Tamber Rigs Co", "9104", 98000.0) for k in range(10)]
    late = book.sale(date(2025, 12, 30), "Tamber Rigs Co", "9104", 50000.0)
    book.other = book.sale(date(2025, 12, 30), "Ulvane Drilling Ltd", "9101", 50000.0)
    return book, planted, q4, late


def lead_of(entries, persons=()):
    return make_lead("period_shift", list(entries), counterparties=[], candidate_person_ids=list(persons),
                     proving_document_kinds=["credit_note"], strength=0.6, innocent_checks=["x"], summary="s")


def test_link_without_these_entries_the_covenant_would_be_missed(tmp_path_factory, tmp_path):
    write_records(tmp_path, quarter="2025-Q2", cover="4.20", lev="2.80")
    found, _ = motives.load_motives(tmp_path)
    book, planted, _, _ = link_book()
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        links, notes = motives.link_leads([lead_of([planted])], found, db)
    cover = [k for k in links if k.metric.lower() == "interest cover"]
    assert len(cover) == 1
    k = cover[0]
    assert k.effect == pytest.approx(10000.0)
    assert k.base == pytest.approx(110000.0)      # profit of the period from the ledger, these entries included
    assert k.reported_without == pytest.approx(4.2 * 100000 / 110000)
    assert k.missed_without is True
    lev = [k for k in links if "leverage" in k.metric.lower()][0]
    assert lev.reported_without == pytest.approx(2.8 * 110000 / 100000)
    assert lev.missed_without is True               # 3.08 > 3.0


def test_link_with_ample_headroom_is_not_attached(tmp_path_factory, tmp_path):
    write_records(tmp_path, quarter="2025-Q2", cover="9.00", lev="1.10")
    found, _ = motives.load_motives(tmp_path)
    book, planted, _, _ = link_book()
    lead = lead_of([planted])
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        links, _ = motives.link_leads([lead], found, db)
    assert [k for k in links if k.attached] == []
    assert "No computed link to a target" in lead.summary
    assert not [t for t in lead.tags if t.startswith("motive:")]


def test_incentive_link_for_the_paid_person(tmp_path_factory, tmp_path):
    write_records(tmp_path, target="1000000.00", booked="1030000.00")
    found, _ = motives.load_motives(tmp_path)
    book, _, _, late = link_book()
    lead = lead_of([late], persons=["p-204"])
    other = lead_of([book.other], persons=["p-201"])  # another rep's sale: does not move p-204's target
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        links, _ = motives.link_leads([lead, other], found, db)
    inc = [k for k in links if k.kind == "incentive" and k.lead_id == lead.lead_id]
    assert len(inc) == 1 and inc[0].attached
    assert inc[0].reported_without == pytest.approx(980000.0)
    assert inc[0].missed_without is True
    assert any(t.startswith("motive:") for t in lead.tags)
    assert not [k for k in links if k.kind == "incentive" and k.lead_id == other.lead_id and k.attached]
