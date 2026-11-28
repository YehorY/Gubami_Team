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


# ---------------------------------------------------------------- fix round 1: who is tied, other formats

REGISTER = """Record,Sales targets register
Source,Quillon Works Ltd

Rep,Period,Target,Booked,Approved by,Plan administrator
Lea E. Quell (p-204),2025-Q3,800000.00,810000.00,Sam K. Chief (p-220),Ola H. Ledger (p-211)
"""

CERT_PREPARED = """<table class="kv"><tr><th>Facility</th><td>BF-7</td></tr>
<tr><th>Quarter</th><td>2025-Q1</td></tr>
<tr><th>Prepared by</th><td>Ned G. Ledger (p-210)</td></tr>
<tr><th>Certified by</th><td>Sam K. Chief (p-220)</td></tr></table>
<table class="lines"><tr><th>Covenant</th><th>Required</th><th>Reported</th></tr>
<tr><td>Interest cover</td><td>at least 3.0</td><td>3.4</td></tr></table>"""

INCENTIVE_HTML = """<html><body><table class="kv">
<tr><th>Employee</th><td>Lea E. Quell</td></tr><tr><th>Person ID</th><td>p-204</td></tr></table>
<table class="lines"><thead><tr><th>Plan</th><th>Period</th><th>Target</th><th>Booked</th><th>Payout</th></tr></thead>
<tbody><tr><td>Q2 plan</td><td>2025-Q2</td><td>700,000.00</td><td>712,500.00</td><td>900.00</td></tr></tbody>
</table></body></html>"""


def _pdf(lines: list[str]) -> bytes:
    """A minimal one-page text PDF (Helvetica), enough for a text extractor."""
    body = "BT /F1 10 Tf 40 780 Td 14 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*" for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_only_the_person_whose_target_it_is_is_paid_on_it(tmp_path):
    (tmp_path / "targets").mkdir()
    (tmp_path / "targets" / "all.csv").write_text(REGISTER)
    (tmp_path / "covenant_certificate").mkdir()
    (tmp_path / "covenant_certificate" / "BF-7.html").write_text(CERT_PREPARED)
    found, _ = motives.load_motives(tmp_path)
    reg = [m for m in found if m.threshold == 800000.0][0]
    roles = {p.person_id: p.role for p in reg.persons}
    assert roles["p-204"] in ("paid_on", "measured_by")
    assert roles.get("p-220") == "administers" and roles.get("p-211") == "administers"
    cert = [m for m in found if m.metric == "Interest cover"][0]
    roles = {p.person_id: p.role for p in cert.persons}
    assert roles == {"p-220": "certifies", "p-210": "administers"}
    assert [m.kind for m in motives.motives_for(found, person_id="p-211")] == []


def test_held_incentive_statements_in_html_and_pdf_are_read(tmp_path):
    records, docs = tmp_path / "records", tmp_path / "documents"
    records.mkdir()
    docs.mkdir()
    (docs / "doc-1__incentive_statement-p-204.html").write_text(INCENTIVE_HTML)
    (docs / "doc-2__bonus_plan_statement-p-202.pdf").write_bytes(_pdf([
        "Incentive plan statement", "Employee Jon C. Quell", "Person ID p-202",
        "Plan Period Target Booked Payout Paid in", "Q3 plan 2025-Q3 640,000.00 655,100.00 800.00 2025-10"]))
    (docs / "doc-3__incentive_statement-p-203.pdf").write_bytes(b"%PDF-1.4 broken")
    found, notes = motives.load_motives(records, docs)
    html = [m for m in found if m.threshold == 700000.0]
    assert html and html[0].reported == 712500.0 and html[0].period == "2025-Q2"
    assert ("p-204", "paid_on") in [(p.person_id, p.role) for p in html[0].persons]
    pdf = [m for m in found if m.threshold == 640000.0]
    assert pdf and pdf[0].reported == 655100.0 and pdf[0].period == "2025-Q3"
    assert ("p-202", "paid_on") in [(p.person_id, p.role) for p in pdf[0].persons]
    assert any("doc-3__incentive_statement-p-203.pdf" in n for n in notes)


STATEMENT_CREDITED = """Record,Incentive statement with credited invoices
Source,Quillon Works Ltd
Employee,Lea E. Quell
Person ID,p-204

Period,Prior year booked,Target,Booked,Payout,Paid in,Credited after the period,Clawback due,Clawback period
2025-Q4,900000.00,1000000.00,1012000.00,5000.00,2026-01,{credited},0.00,None recorded

Invoices credited after the period
Period,Invoice,Net amount,Credit note journal,Credited on
2025-Q4,INV-777,{credited},JE-90001,2026-01-06
"""


@pytest.mark.parametrize(("credited", "missed"), [("15000.00", True), ("4000.00", False)])
def test_documented_cutoff_test_from_the_incentive_statement(tmp_path, credited, missed):
    (tmp_path / "incentives").mkdir()
    (tmp_path / "incentives" / "p-204.csv").write_text(STATEMENT_CREDITED.format(credited=credited))
    found, _ = motives.load_motives(tmp_path)
    (m,) = [m for m in found if m.kind == "incentive"]
    assert m.credited_after == float(credited)
    assert m.missed_without is missed     # Booked >= Target > Booked - credited after the period
    assert "JE-90001" in m.entry_ids and "INV-777" in m.entry_ids


def test_statement_cutoff_test_attaches_to_a_lead_on_the_credited_entries(tmp_path_factory, tmp_path):
    (tmp_path / "incentives").mkdir()
    book, planted, _, _ = link_book()
    (tmp_path / "incentives" / "p-204.csv").write_text(
        STATEMENT_CREDITED.format(credited="15000.00").replace("JE-90001", planted))
    found, _ = motives.load_motives(tmp_path)
    lead = lead_of([planted])
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        links, _ = motives.link_leads([lead], found, db)
    attached = [k for k in links if k.attached and k.kind == "incentive"]
    assert attached and attached[0].missed_without and "credited after the period" in attached[0].reasoning


@pytest.mark.parametrize(("label", "start", "end"), [
    ("Q4 2025", date(2025, 10, 1), date(2025, 12, 31)),
    ("2025-Q4", date(2025, 10, 1), date(2025, 12, 31)),
    ("Test date 2025-12-31", date(2025, 10, 1), date(2025, 12, 31)),
    ("as at 2025-11-30", date(2025, 11, 1), date(2025, 11, 30)),
    ("2025-03", date(2025, 3, 1), date(2025, 3, 31)),
])
def test_period_labels(label, start, end):
    _, s, e = motives.parse_period(label)
    assert (s, e) == (start, end)


def test_fiscal_quarter_labels_follow_the_fiscal_year():
    _, s, e = motives.parse_period("Q1 2026", fy_start_month=7)
    assert (s, e) == (date(2025, 7, 1), date(2025, 9, 30))
