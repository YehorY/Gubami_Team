"""Task 39, training suite (Task 43): the tiers degrade sensibly on a company with few leads - automatic coverage and
rest budgets, strata the training cases showed missing (count entries by memo, post-closing journals, rising
recurring invoices, self-approved entries preferred, a second pick of another series), the companion entry of a
booking for a kind its own source does not return, and motives read again when a statement arrives."""

from datetime import date, timedelta

import pytest

from auditclue.cases import CaseFile, group_leads
from auditclue.models import Lead
from auditclue.selector import Signals, plan

import test_selector_cover as tc  # the synthetic ledger helper


class Held:
    def __init__(self, held=()):
        self._held = set(held)

    def held(self, entry_id: str) -> bool:
        return entry_id in self._held


def lead(lead_id, pattern, entries, strength, counterparty=None, candidates=("p-001",), kinds=("supplier_invoice",)):
    return Lead(lead_id=lead_id, pattern=pattern, entry_ids=list(entries),
                counterparties=[counterparty] if counterparty else [], candidate_person_ids=list(candidates),
                proving_document_kinds=list(kinds), strength=strength, innocent_checks=[], summary="test",
                request_entry_id=entries[0])


# ------------------------------------------------------------------ automatic budgets


def test_cover_and_rest_budgets_are_automatic_unless_set(tmp_path, monkeypatch):
    from auditclue import cover
    from auditclue.config import Settings
    from auditclue.loop import AUTO_COVER_MAX, AUTO_REST, Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    strata = [{"key": f"s{i}", "label": "x", "size": 1, "reversed": 0, "entries": []} for i in range(3)]
    monkeypatch.setattr(cover, "coverage_inputs", lambda db, people: {"strata": strata, "notes": [], "reversed": {},
                                                                       "kept": []})
    monkeypatch.setattr(cover, "companions", lambda db, entries: {})
    settings = Settings(token="", gemini_keys=[])
    auto = Investigation("practice", settings, unit_cap=0, dry_run=True)
    auto._load_coverage()
    assert auto.cover_budget == 6 and auto.rest_budget == AUTO_REST  # two per stratum found
    off = Investigation("practice", settings, unit_cap=0, dry_run=True, cover_budget=0, rest_budget=0)
    off._load_coverage()
    assert off.cover_budget == 0 and off.rest_budget == 0
    many = [dict(strata[0], key=f"m{i}") for i in range(20)]
    monkeypatch.setattr(cover, "coverage_inputs", lambda db, people: {"strata": many, "notes": [], "reversed": {},
                                                                       "kept": []})
    auto._load_coverage()
    assert auto.cover_budget == AUTO_COVER_MAX


# ------------------------------------------------------------------ strata


def _training_ledger(tmp_path):
    start = date(2025, 1, 12)
    entries = [("OP-1", "2025-01-01", "General", "opening balances",
                [("1000", 50000, 0), ("1300", 20000, 0), ("1600", 30000, 0), ("2000", 0, 40000), ("3000", 0, 60000)],
                "p-003", "")]
    for i in range(12):  # a monthly subcontract whose price climbs, beside the same supplier's ad hoc invoices
        d = date(2025, 1 + i, 12).isoformat()
        entries.append((f"SUB-{i}", d, "Purchases", f"Dunmore Haulage inv {i}",
                        [("6000", 1000 + 150 * i + (40 if i % 3 == 0 else 0), 0), ("2000", 0, 1000 + 150 * i
                                                                                   + (40 if i % 3 == 0 else 0))],
                        "p-001", "p-002"))
        entries.append((f"ADH-{i}", (start + timedelta(days=9 + 30 * i)).isoformat(), "Purchases",
                        f"Dunmore Haulage inv x{i}", [("6000", 2000 - 37 * (i % 4), 0), ("2000", 0, 2000 - 37 * (i % 4))],
                        "p-001", "p-002"))
        entries.append((f"FLAT-{i}", date(2025, 1 + i, 3).isoformat(), "Purchases", f"Quillon Paper inv {i}",
                        [("6000", 500, 0), ("2000", 0, 500)], "p-001", "p-002"))
    entries += [
        # a count raised by a journal between stock and cost of sales (no adjustment account): by its memo
        ("SC-1", "2025-12-31", "General", "Stock count adjustment SC-2025-Q4", [("1300", 9000, 0), ("5000", 0, 9000)],
         "p-003", "p-003"),
        # post-closing journals a few days after a quarter end; one self-approved
        ("JV-1", "2025-04-04", "General", "Adjustment to allowances", [("6000", 0, 4000), ("4000", 4000, 0)],
         "p-001", "p-001"),
        ("JV-2", "2025-04-03", "General", "Accrual top-up", [("6000", 5000, 0), ("2000", 0, 5000)], "p-001", "p-003"),
    ]
    db = tc._ledger(tmp_path, entries, tc.CHART, tc.STAFF)
    db.query("CREATE TABLE suppliers (supplier_id String, name String) ENGINE = MergeTree ORDER BY tuple()")
    db.query("INSERT INTO suppliers VALUES ('sup-1', 'Dunmore Haulage'), ('sup-2', 'Quillon Paper')")
    return db


@pytest.fixture
def small(tmp_path):
    from auditclue.people import PeopleGraph

    db = _training_ledger(tmp_path)
    yield db, PeopleGraph.load(db)
    db.close()


def test_strata_a_small_company_shows(small):
    from auditclue import cover

    db, people = small
    by_key = {s["key"]: s for s in cover.coverage_inputs(db, people)["strata"]}
    assert "SC-1" in {e["entry_id"] for e in by_key["stock_adjustments"]["entries"]}  # count journal, by its memo
    period_end = {e["entry_id"]: e for e in by_key["journal_period_end"]["entries"]}
    assert {"JV-1", "JV-2"} <= set(period_end)  # post-closing days after the quarter end
    assert "prepared and approved by the same person" in period_end["JV-1"]["preferred"]
    rising = [e["entry_id"] for e in by_key["rising_payee"]["entries"]]
    assert rising[0] == "SUB-11" and set(rising) == {f"SUB-{i}" for i in range(12)}  # the series only
    assert not any(e.startswith(("ADH", "FLAT")) for e in rising)


def test_a_second_cover_pick_is_of_another_series():
    rows = [("RENT-1", 9000.0, "Property", "", "party:landlord-a"), ("RENT-2", 9000.0, "Property", "", "party:landlord-a"),
            ("RENT-9", 4000.0, "Property", "", "party:landlord-b")]
    s = tc.stratum("property_rent", "property, lease and rent entries", [r[:4] + ("",) for r in rows])
    for row, (*_, series) in zip(s["entries"], rows):
        row["series"] = series
    picked = plan([], [], Held(), 5, signals=Signals(cover=[s], cover_budget=2))
    assert [c.entry_id for c in picked] == ["RENT-1", "RENT-9"]


# ------------------------------------------------------------------ companion entry


def _held_back_sale(scheme_pattern="period_shift"):
    sale = lead("ps-1", scheme_pattern, ["SA-1", "SA-2"], 0.85, "Pinecrest Retail (customer-001)",
                kinds=("sales_order", "customer_invoice", "delivery_note"))
    h = group_leads([sale])[0]
    case = CaseFile(person_id="p-001", hypothesis_id=h.hypothesis_id, lead_id="ps-1", hypothesis=h, status="open")
    sig = Signals(entry_family={"SA-1": "Sales", "SA-2": "Sales", "CG-1": "Inventory", "PM-1": "Cash Receipts"},
                  family_kinds={"Sales": ["sales_order", "customer_invoice"], "Cash Receipts": ["bank_statement"]},
                  learned_families=["Sales", "Cash Receipts"], companions={"SA-1": ["CG-1", "PM-1"]})
    return sale, case, sig


def test_the_companion_entry_of_a_held_sale_is_asked_for_the_kind_its_own_source_did_not_return():
    sale, case, sig = _held_back_sale()
    held = Held({"SA-1"})
    picked = plan([sale], [case], held, 5, held_kinds={"customer-001": {"sales_order", "customer_invoice"}},
                  signals=sig)
    assert [(c.entry_id, c.tier) for c in picked] == [("CG-1", "T3")]  # not the receipt: its source never returns it
    assert "delivery note" in picked[0].reason
    # once asked (parked), or for a scheme in which money is taken, there is no companion request
    assert plan([sale], [case], held, 5, held_kinds={"customer-001": {"sales_order"}}, signals=sig,
                parked={picked[0].gap_key: 1}) == []
    cash, case2, sig2 = _held_back_sale("fast_payment")
    assert plan([cash], [case2], held, 5, held_kinds={"customer-001": {"sales_order"}}, signals=sig2) == []


def test_companions_are_found_by_the_document_number_a_memo_cites(small):
    from auditclue import cover

    db, _ = small
    db.query("INSERT INTO entries VALUES ('CG-9', '2025-12-30', 'Inventory', 'DN-1', 'Cost of goods relief for D-SUB-3',"
             " 10, '', '', [])")
    db.query("INSERT INTO ledger_lines VALUES ('CG-9', 1, '2025-12-30', 'Inventory', 'DN-1', "
             "'Cost of goods relief for D-SUB-3', '5000', 10, 0, '', ''), ('CG-9', 2, '2025-12-30', 'Inventory', "
             "'DN-1', 'Cost of goods relief for D-SUB-3', '1300', 0, 10, '', '')")
    from auditclue.leads import books

    books._CACHE.clear()
    assert cover.companions(db, ["SUB-3", "SUB-4"]) == {"SUB-3": ["CG-9"]}


# ------------------------------------------------------------------ motives reloaded


def test_motives_are_read_again_when_a_statement_arrives(tmp_path, monkeypatch):
    from auditclue import motives as M
    from auditclue.config import Settings
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    old = M.Motive(motive_id="target:booked:2025", kind="target", metric="Booked", direction="min", threshold=1.0,
                   source_path="records/plan.csv", location="row 1")
    new = old.model_copy(update={"motive_id": "incentive:p-1:2025", "kind": "incentive",
                                 "source_path": "incentive_statement-p-1.csv"})
    inv.motives = [old]
    calls = []
    monkeypatch.setattr(M, "case_motives", lambda db, case: ([old, new], []))
    monkeypatch.setattr(M, "link_leads", lambda leads, motives, db: (calls.append([m.motive_id for m in motives])
                                                                     or ([], [])))
    assert not inv._reload_motives([{"filename": "supplier_invoice-1.html", "kind": "supplier_invoice"}])
    assert inv._reload_motives([{"filename": "incentive_statement-p-1.csv", "kind": "incentive_statement"}])
    assert calls == [["incentive:p-1:2025"]]  # only the new motive is linked (no lead annotated twice)
    assert [m.motive_id for m in inv.motives] == ["target:booked:2025", "incentive:p-1:2025"]
    assert not inv._reload_motives([{"filename": "incentive_statement-p-1.csv", "kind": "incentive_statement"}])


# ------------------------------------------------------------------ a case held on a name only


def test_a_case_held_on_a_same_name_question_asks_the_persons_own_file():
    from auditclue.gate_counters import CounterFact

    pay = lead("unreg-L", "unregistered_payee", ["WR-1"], 0.86, "Lumera Card Services", candidates=("p-022",))
    h = group_leads([pay])[0]
    question = CounterFact(counter_id="C-1", kind="same_name", question="same name, different person?")
    c = CaseFile(person_id="p-022", hypothesis_id=h.hypothesis_id, lead_id="unreg-L", hypothesis=h, status="held",
                 counter=[question])
    entries = lambda pid: ["PR-9", "PR-1"] if pid == "p-022" else []  # noqa: E731
    picked = plan([pay], [c], Held({"WR-1"}), 5, held_kinds={"Lumera Card Services": {"account_holder"}},
                  person_entries=entries)
    assert [(x.entry_id, x.tier, x.gap_key) for x in picked] == [  # asked twice at most, as a document request
        ("PR-9", "T3", "document|personnel_file|p-022"), ("PR-1", "T3", "document|personnel_file|p-022")]
    answered = question.model_copy(update={"answered_by": ["f-1"]})
    c2 = c.model_copy(update={"counter": [answered]})
    assert plan([pay], [c2], Held({"WR-1"}), 5, held_kinds={"Lumera Card Services": {"account_holder"}},
                person_entries=entries) == []
