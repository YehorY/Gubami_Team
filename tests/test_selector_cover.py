"""Task 39: the selector is not blind where no finder points - coverage tier, reversal netting, circuit breakers,
the solved-culprit stop, the probe batch and the per-person rollup."""

from datetime import date, timedelta

import pytest
from chdb import session as chs

from auditclue import cover
from auditclue.cases import CaseFile, group_leads
from auditclue.gate import Component
from auditclue.facts import Fact
from auditclue.models import Lead
from auditclue.selector import (
    Signals, batch, breaker_state, budget, choices, plan, skipped, unit_productive, why_stopped,
)

SUP_A, SUP_B = "Alder Freight Co (supplier-001)", "Birch Seals LLC (supplier-002)"


class Held:
    def __init__(self, held=()):
        self._held = set(held)

    def held(self, entry_id: str) -> bool:
        return entry_id in self._held


def lead(lead_id, pattern, entries, strength, counterparty=None, candidates=("p-001",), request=None,
         kinds=("supplier_invoice",)):
    return Lead(lead_id=lead_id, pattern=pattern, entry_ids=list(entries),
                counterparties=[counterparty] if counterparty else [], candidate_person_ids=list(candidates),
                proving_document_kinds=list(kinds), strength=strength, innocent_checks=[], summary="test",
                request_entry_id=request or entries[0])


def hyp_of(leads, lead_id):
    return next(h for h in group_leads(leads) if lead_id in h.lead_ids)


def case(leads, lead_id, person="p-001", status="open", requests=(), standing=True):
    h = hyp_of(leads, lead_id)
    c = CaseFile(person_id=person, hypothesis_id=h.hypothesis_id, lead_id=lead_id, hypothesis=h, status=status)
    c.document_requests = [dict(r) for r in requests]
    if standing:
        c.components = [Component(name="knowledge", route="told_or_asserted", summary="told of it")]
    return c


def stratum(key, label, entries, size=None, reversed_=0):
    rows = [{"entry_id": e, "amount": a, "source": src, "date": "2025-12-30", "preparer_id": p, "approver_id": "",
             "preferred": pref, "reversed": False} for e, a, src, p, pref in entries]
    return {"key": key, "label": label, "size": size or len(rows), "reversed": reversed_, "entries": rows,
            "all_ids": [r["entry_id"] for r in rows]}


STOCK = stratum("stock_adjustments", "inventory adjustments, write-offs and count entries", [
    ("IN-1", 90000.0, "Inventory", "p-010", ""),
    ("IN-2", 80000.0, "Inventory", "p-010", ""),
    ("IN-3", 5000.0, "Inventory", "p-099", "keyed by p-099, who keyed 1 of the 40 person-keyed entries of Inventory"),
    ("IN-4", 1000.0, "Inventory", "p-010", ""),
], size=37)
ASSETS = stratum("fixed_asset_additions", "fixed-asset additions", [
    ("FA-1", 300000.0, "Property", "p-020", "approved by a senior title (Chief financial officer)"),
    ("FA-2", 200000.0, "Accounts Payable", "p-020", ""),
])


# ------------------------------------------------------------------ 1. coverage tier


def test_cover_is_bought_only_within_its_budget_and_every_stratum_first_before_any_second():
    assert plan([], [], Held(), 10, signals=Signals(cover=[STOCK, ASSETS])) == []
    picked = plan([], [], Held(), 10, signals=Signals(cover=[STOCK, ASSETS], cover_budget=3))
    assert [(c.entry_id, c.tier) for c in picked] == [("IN-1", "T_COVER"), ("FA-1", "T_COVER"), ("IN-3", "T_COVER")]
    every = plan([], [], Held(), 10, signals=Signals(cover=[STOCK, ASSETS], cover_budget=10))
    assert [c.entry_id for c in every] == ["IN-1", "FA-1", "IN-3", "FA-2"]  # 1-2 per stratum, never more


def test_cover_skips_flagged_held_and_reversed_entries_and_says_why_in_the_justification():
    flagged = [lead("wo-1", "writeoffs", ["IN-1"], 0.2, candidates=())]  # a finder points at IN-1
    signals = Signals(cover=[STOCK], cover_budget=5, reversed={"IN-2": "IN-9", "IN-9": "IN-2"})
    picked = plan(flagged, [], Held({"IN-4"}), 10, signals=signals)
    assert [c.entry_id for c in picked if c.tier == "T_COVER"] == ["IN-3"]
    only = next(c for c in picked if c.tier == "T_COVER")
    note = only.justification["note"]
    assert "finders flag 1 of the 37 entries of inventory adjustments" in note
    assert only.justification["settles"] and only.justification["expected_document_kinds"]
    clean = plan([], [], Held(), 1, signals=Signals(cover=[STOCK], cover_budget=1))[0]
    assert clean.justification["note"].startswith(
        "no finder covers inventory adjustments, write-offs and count entries; largest non-reversed unflagged entry of")
    assert "largest" in clean.reason and clean.reason.endswith(".")


def test_cover_follows_the_tiers_and_the_sweep():
    leads = [lead("dup-A", "duplicate_payment", ["AP-1"], 0.9, SUP_A)]
    sweep = [{"name": "Corlan Partners", "payments": 3, "total": 9000.0, "preparers": [], "first_entry_id": "WR-1",
              "entry_ids": ["WR-1"], "lookalike": None, "person_prepared": False}]
    picked = plan(leads, [], Held(), 10, signals=Signals(cover=[ASSETS], cover_budget=1, sweep=sweep, sweep_budget=1))
    assert [c.tier for c in picked] == ["T2", "T4", "T_COVER"]  # task 51: the blind cover last
    assert [r["units"] for r in budget(picked)] == [0, 1, 0, 1, 1]
    assert [r["tier"] for r in budget(picked)] == ["T1", "T2", "T3", "T4", "T_COVER"]


def test_cover_waits_without_budget_and_why_stopped_says_so():
    text = why_stopped([], [], Held(), signals=Signals(cover=[ASSETS]))
    assert "coverage pick(s) wait for a cover budget" in text


# ------------------------------------------------------------------ the strata, from a synthetic ledger


def _ledger(tmp_path, entries, chart=(), staff=()):
    """A minimal ledger in a scratch chDB: entries = (entry, date, source, memo, [(account, debit, credit)],
    preparer, approver)."""
    db = chs.Session(str(tmp_path / "db"))
    db.query("CREATE TABLE ledger_lines (entry_number String, line UInt32, posting_date Date, source String, "
             "document_number String, memo String, account String, debit Decimal(18,2), credit Decimal(18,2), "
             "preparer_id String, approver_id String) ENGINE = MergeTree ORDER BY (entry_number, line)")
    db.query("CREATE TABLE entries (entry_number String, posting_date Date, source String, document_number String, "
             "memo String, amount Decimal(18,2), preparer_id String, approver_id String, accounts Array(String)) "
             "ENGINE = MergeTree ORDER BY entry_number")
    db.query("CREATE TABLE chart_of_accounts (account String, name String) ENGINE = MergeTree ORDER BY tuple()")
    db.query("CREATE TABLE staff (person_id String, employee_no String, name String, title String, department String,"
             " site String, manager String) ENGINE = MergeTree ORDER BY tuple()")
    rows, heads = [], []
    for e, d, src, memo, legs, prep, appr in entries:
        for i, (acct, dr, cr) in enumerate(legs, start=1):
            rows.append(f"('{e}', {i}, '{d}', '{src}', 'D-{e}', '{memo}', '{acct}', {dr}, {cr}, '{prep}', '{appr}')")
        amount = sum(dr for _, dr, _ in legs)
        heads.append(f"('{e}', '{d}', '{src}', 'D-{e}', '{memo}', {amount}, '{prep}', '{appr}', [])")
    db.query("INSERT INTO ledger_lines VALUES " + ", ".join(rows))
    db.query("INSERT INTO entries VALUES " + ", ".join(heads))
    if chart:
        db.query("INSERT INTO chart_of_accounts VALUES " + ", ".join(f"('{a}', '{n}')" for a, n in chart))
    if staff:
        db.query("INSERT INTO staff VALUES " + ", ".join(
            f"('{p}', '{n}', '{name}', '{t}', '{dep}', '', '')" for p, n, name, t, dep in staff))
    return db


CHART = [("1000", "Operating bank"), ("1200", "Trade debtors"), ("1300", "Finished goods stock"),
         ("1600", "Plant and machinery"), ("2000", "Trade creditors"), ("2500", "Bank loan"),
         ("4000", "Product revenue"), ("5000", "Cost of sales"), ("5300", "Stock write-down"),
         ("6000", "Office costs"), ("3000", "Share capital")]
STAFF = [("p-001", "101", "Ann Q. Clerk", "Accounts clerk", "Finance"),
         ("p-002", "102", "Bo R. Keeper", "Storekeeper", "Warehouse"),
         ("p-003", "103", "Cy D. Boss", "Chief financial officer", "Finance"),
         ("p-004", "104", "Di E. Maker", "Machine operator", "Production")]


def _company(tmp_path):
    start = date(2025, 1, 1)
    entries = [("OP-1", "2025-01-01", "General", "opening balances",
                [("1000", 50000, 0), ("1300", 20000, 0), ("1600", 30000, 0), ("2000", 0, 40000),
                 ("3000", 0, 60000)], "p-003", "")]
    for i in range(60):  # routine sales and purchases, system-posted
        d = (start + timedelta(days=3 + i * 5)).isoformat()
        entries.append((f"SA-{i}", d, "Sales", f"Kestrel Retail inv {i}", [("1200", 100 + i, 0), ("4000", 0, 100 + i)],
                        "", ""))
        entries.append((f"PU-{i}", d, "Purchases", f"Norbeck Metals inv {i}", [("6000", 50 + i, 0), ("2000", 0, 50 + i)],
                        "p-001", "p-003"))
        if i < 30:  # stock moves, keyed by the storekeeper
            entries.append((f"MV-{i}", d, "Inventory", f"issue to production {i}",
                            [("5000", 20 + i, 0), ("1300", 0, 20 + i)], "p-002", ""))
    entries += [
        ("ADJ-1", "2025-06-10", "Inventory", "count variance", [("5300", 7000, 0), ("1300", 0, 7000)], "p-002", "p-003"),
        ("ADJ-2", "2025-07-10", "Inventory", "count variance", [("5300", 900, 0), ("1300", 0, 900)], "p-004", ""),
        ("FA-1", "2025-03-03", "Purchases", "Norbeck Metals press", [("1600", 45000, 0), ("2000", 0, 45000)],
         "p-001", "p-003"),
        ("CN-1", "2026-01-12", "Sales", "credit note Kestrel Retail", [("4000", 3000, 0), ("1200", 0, 3000)],
         "p-003", ""),
        ("LN-1", "2025-05-05", "Treasury", "loan drawdown", [("1000", 80000, 0), ("2500", 0, 80000)], "p-003", ""),
        # an honest correction and its reversal 5 days later; a December sale credited in January (kept)
        ("GJ-1", "2025-09-29", "General", "Norbeck Metals accrual", [("6000", 2500, 0), ("2000", 0, 2500)], "p-001", ""),
        ("GJ-2", "2025-10-04", "General", "reversal Norbeck Metals accrual", [("2000", 2500, 0), ("6000", 0, 2500)],
         "p-001", ""),
        ("SA-DEC", "2025-12-29", "Sales", "Kestrel Retail year end order", [("1200", 9000, 0), ("4000", 0, 9000)], "p-003", ""),
        ("SA-JAN", "2026-01-06", "Sales", "credit Kestrel Retail year end order", [("4000", 9000, 0), ("1200", 0, 9000)],
         "p-003", ""),
        # same accounts and amount, other counterparty: no reversal
        ("GJ-3", "2025-08-01", "General", "Quillon Paper accrual", [("6000", 777, 0), ("2000", 0, 777)], "p-001", ""),
        ("GJ-4", "2025-08-03", "General", "Norbeck Metals release", [("2000", 777, 0), ("6000", 0, 777)], "p-001", ""),
        # a mirror 40 days later: too late to be a clean reversal
        ("GJ-5", "2025-04-01", "General", "Norbeck Metals deposit", [("6000", 333, 0), ("2000", 0, 333)], "p-001", ""),
        ("GJ-6", "2025-05-11", "General", "Norbeck Metals deposit back", [("2000", 333, 0), ("6000", 0, 333)], "p-001", ""),
    ]
    return _ledger(tmp_path, entries, CHART, STAFF)


@pytest.fixture
def company(tmp_path):
    from auditclue.people import PeopleGraph

    db = _company(tmp_path)
    yield db, PeopleGraph.load(db)
    db.close()


def test_strata_are_read_from_the_data_by_meaning_and_a_missing_stratum_is_a_note(company):
    db, people = company
    found = cover.coverage_inputs(db, people)
    by_key = {s["key"]: s for s in found["strata"]}
    assert [e["entry_id"] for e in by_key["stock_adjustments"]["entries"]] == ["ADJ-1", "ADJ-2"]
    assert by_key["fixed_asset_additions"]["entries"][0]["entry_id"] == "FA-1"
    assert [e["entry_id"] for e in by_key["credit_notes_after_year_end"]["entries"]] == ["SA-JAN", "CN-1"]
    assert by_key["financing"]["entries"][0]["entry_id"] == "LN-1"
    assert any(k.startswith("rare_source:Treasury") for k in by_key)
    assert "payroll_off_cycle" not in by_key
    assert any("payroll_off_cycle" in n and "skipped" in n for n in found["notes"])
    adj = by_key["stock_adjustments"]["entries"]
    assert "senior title (Chief financial officer)" in adj[0]["preferred"]


def test_clean_reversals_are_paired_but_a_december_sale_credited_in_january_is_kept(company):
    db, people = company
    found = cover.reversal_pairs(db, people)
    assert found["pairs"]["GJ-1"] == "GJ-2" and found["pairs"]["GJ-2"] == "GJ-1"
    assert "SA-DEC" not in found["pairs"] and "SA-JAN" not in found["pairs"]
    assert [k["entry"] for k in found["kept"]] == ["SA-DEC"]
    assert "GJ-3" not in found["pairs"]  # another counterparty
    assert "GJ-5" not in found["pairs"]  # 40 days apart


def test_t2_does_not_request_a_cleanly_reversed_entry():
    leads = [lead("dup-A", "duplicate_payment", ["CD-1", "CD-2"], 0.9, SUP_A),
             lead("fast-B", "fast_payment", ["CD-5"], 0.85, SUP_B)]
    rev = {"CD-1": "CD-9", "CD-9": "CD-1", "CD-5": "CD-6", "CD-6": "CD-5"}
    picked = plan(leads, [], Held(), 10, signals=Signals(reversed=rev))
    assert [c.entry_id for c in picked] == ["CD-2"]  # dup-A takes its other entry; fast-B has none left
    rows = skipped(leads, [], Held(), signals=Signals(reversed=rev), planned=picked)
    assert any(r["finder"] == "T2 reversed" and "cleanly reversed" in r["reason"] for r in rows)


# ------------------------------------------------------------------ 3a. circuit breaker


def test_the_breaker_pauses_after_five_dry_units_and_a_productive_unit_or_unpause_resets_it():
    dry, wet = False, True
    seq = [("unregistered_payee", dry)] * 4 + [("unregistered_payee", wet)] + [("unregistered_payee", dry)] * 4
    events = [{"key": k, "productive": p} for k, p in seq] + [{"key": "T3", "productive": dry}]
    assert breaker_state(events) == {}  # 4 dry since the productive one
    events.append({"key": "unregistered_payee", "productive": dry})
    paused = breaker_state(events)
    assert paused == {"unregistered_payee": "paused: unregistered_payee after 5 dry units "
                                            "(resume with --unpause unregistered_payee)"}
    assert breaker_state(events + [{"unpause": "unregistered_payee"}]) == {}
    assert breaker_state(events + [{"unpause": "unregistered_payee"}] + [{"key": "unregistered_payee"}] * 5)
    assert breaker_state(events, units=0) == {}


def test_a_paused_finder_is_not_bought_and_the_stop_names_it():
    leads = [lead("unreg-1", "unregistered_payee", ["WR-1"], 0.9, "Corlan Partners"),
             lead("dup-A", "duplicate_payment", ["AP-1"], 0.8, SUP_A)]
    paused = {"unregistered_payee": "paused: unregistered_payee after 5 dry units (resume with --unpause "
                                    "unregistered_payee)"}
    assert [c.entry_id for c in plan(leads, [], Held(), 10)] == ["WR-1", "AP-1"]
    assert [c.entry_id for c in plan(leads, [], Held(), 10, signals=Signals(paused=paused))] == ["AP-1"]
    assert "paused: unregistered_payee" in why_stopped(leads, [], Held({"AP-1"}), signals=Signals(paused=paused))


def test_budgeted_and_gap_tiers_are_not_paused_by_the_breaker():
    from auditclue.selector import breaker_key

    assert breaker_key("T2", "fast_payment") == "fast_payment" and breaker_key("T1") == "T1"
    assert breaker_key("T3") == breaker_key("T4") == breaker_key("T_COVER") == ""
    sweep = [{"name": "Corlan Partners", "payments": 3, "total": 9000.0, "preparers": [], "first_entry_id": "WR-1",
              "entry_ids": ["WR-1"], "lookalike": None, "person_prepared": False}]
    picked = plan([], [], Held(), 5, signals=Signals(sweep=sweep, sweep_budget=1, cover=[ASSETS], cover_budget=1,
                                                      paused={"T4": "x", "T_COVER": "x"}))
    assert [c.tier for c in picked] == ["T4", "T_COVER"]


def _fact(fid, doc, person=None):
    return Fact(fact_id=fid, document_id=doc, doc_kind="claim_form", kind="field", label="Claimant", person_id=person,
                resolution="id" if person else None, quote="q", locator="l")


def test_a_unit_is_productive_only_for_a_new_contradiction_or_own_act_cited_from_its_documents():
    leads = [lead("claim-X", "expense_claims", ["EX-1"], 0.9, candidates=("p-009",))]
    base = case(leads, "claim-X", person="p-009", standing=False)
    told = base.model_copy(update={"components": [Component(name="knowledge", route="told", summary="s",
                                                            fact_ids=["f-own"])]})
    other = base.model_copy(update={"components": [Component(name="knowledge", route="told", summary="s",
                                                             fact_ids=["f-other"])]})
    contra = base.model_copy(update={"components": [Component(name="contradiction", route="r", summary="s",
                                                              document_ids=["doc-1"])]})
    facts = {"f-own": _fact("f-own", "doc-1", "p-009"), "f-other": _fact("f-other", "doc-1", "p-001")}
    assert unit_productive({"doc-1"}, [base], [told], facts)       # own act, from this unit's document
    assert not unit_productive({"doc-2"}, [base], [told], facts)   # cited, but from another unit's document
    assert not unit_productive({"doc-1"}, [base], [other], facts)  # names someone else
    assert not unit_productive({"doc-1"}, [told], [told], facts)   # not new
    assert unit_productive({"doc-1"}, [base], [contra], facts)     # an established contradiction


def test_a_scripted_run_of_units_pauses_one_finder_and_keeps_the_other(tmp_path, monkeypatch):
    """The loop's log: five dry fast_payment units in two batches, the duplicate unit in between productive."""
    import json

    from auditclue.config import Settings
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    state.mkdir(parents=True)
    rows = [{"type": "step", "step": 1, "unit_outcomes": [
                {"entry_id": f"AP-{i}", "key": "fast_payment", "productive": False} for i in range(3)]
             + [{"entry_id": "DP-1", "key": "duplicate_payment", "productive": True}]},
            {"type": "step", "step": 2, "unit_outcomes": [
                {"entry_id": f"AP-{i}", "key": "fast_payment", "productive": False} for i in range(3, 5)]
             + [{"entry_id": "DP-2", "key": "duplicate_payment", "productive": False}]}]
    (state / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    assert set(inv.paused()) == {"fast_payment"}
    inv.unpause("fast_payment")
    assert inv.paused() == {}


# ------------------------------------------------------------------ 3b. stop buying on a solved culprit


def _solved_world():
    leads = [lead("dup-A", "duplicate_payment", ["AP-1", "CD-1"], 0.8, SUP_A, candidates=("p-001", "p-002")),
             lead("fast-A", "fast_payment", ["AP-9", "CD-9"], 0.3, SUP_A, candidates=("p-001",))]
    entries = {"p-001": ["PR-1"], "p-002": ["PR-2"]}
    return leads, (lambda pid: list(entries.get(pid, []))), {"supplier-001": {"supplier_invoice"}}


def pf(pid):
    return {"kind": "personnel_file", "subject_person": pid, "reason": "r"}


def test_no_gap_is_bought_that_only_examines_a_person_already_ready_on_the_subject():
    leads, entries, kinds = _solved_world()
    same_person_other_case = [case(leads, "dup-A", "p-001", "ready"), case(leads, "fast-A", "p-001", "open", [pf("p-001")])]
    assert plan(leads, same_person_other_case, Held({"AP-1"}), 10, held_kinds=kinds, person_entries=entries) == []
    # task 51 (gemreview2 carbon 5): another person's open case asking the ready person's file is still served (it
    # may rule out a household link); tests/test_selector_review2.py
    other_asks_ready = [case(leads, "dup-A", "p-001", "ready"), case(leads, "dup-A", "p-002", "open", [pf("p-001")])]
    assert [c.entry_id for c in plan(leads, other_asks_ready, Held({"AP-1"}), 10, held_kinds=kinds,
                                     person_entries=entries)] == ["PR-1"]
    rows = skipped(leads, other_asks_ready, Held({"AP-1"}), held_kinds=kinds)
    assert rows is not None  # listing works with solved cases


def test_a_gap_examining_another_person_on_a_solved_subject_is_still_bought():
    leads, entries, kinds = _solved_world()
    cases = [case(leads, "dup-A", "p-001", "ready"), case(leads, "dup-A", "p-002", "open", [pf("p-002")])]
    picked = plan(leads, cases, Held({"AP-1"}), 10, held_kinds=kinds, person_entries=entries)
    assert [(c.entry_id, c.tier) for c in picked] == [("PR-2", "T3")]


def test_a_strong_signal_naming_only_a_ready_person_on_its_subject_is_not_bought():
    leads = [lead("dup-A", "duplicate_payment", ["AP-1"], 0.8, SUP_A, candidates=("p-001",)),
             lead("fast-A", "fast_payment", ["AP-9"], 0.9, SUP_A, candidates=("p-001",)),
             lead("dup-B", "duplicate_payment", ["AP-7"], 0.85, SUP_B, candidates=("p-001",))]
    cases = [case(leads, "dup-A", "p-001", "ready")]
    assert [c.entry_id for c in plan(leads, cases, Held(), 10)] == ["AP-7"]  # another subject still counts


# ------------------------------------------------------------------ 4. probe


def test_the_probe_batch_takes_one_entry_per_scheme_family_preferring_unseen_sources():
    leads = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], round(0.99 - i * 0.005, 3), f"S{i} (supplier-1{i:02d})")
             for i in range(50)]  # five strong
    leads += [lead("split-1", "split_under_limit", ["SP-1"], 0.97, "T1 (supplier-201)"),  # purchasing, too
              lead("dup-1", "duplicate_payment", ["DP-1"], 0.6, "D1 (supplier-301)"),
              lead("claim-1", "expense_claims", ["EX-1"], 0.7, candidates=("p-009",))]
    signals = Signals(cover=[ASSETS], cover_budget=2,
                      entry_family={"AP-0": "Accounts Payable", "SP-1": "Purchases", "DP-1": "Cash Disbursements",
                                    "EX-1": "Expense Claims", "FA-1": "Property"},
                      learned_families=["Accounts Payable"])
    normal = batch(leads, [], Held(), 10, signals=signals)
    assert sum(1 for c in normal if c.lead_ids and c.lead_ids[0].startswith("fast")) >= 4  # volume from one finder
    probe = batch(leads, [], Held(), 10, signals=signals, probe=True)
    assert [c.entry_id for c in probe] == ["SP-1", "EX-1", "DP-1", "FA-1"]  # purchasing via an unseen source
    assert all("probe: first look at the family" in c.justification.get("note", "") for c in probe)
    assert len(batch(leads, [], Held(), 2, signals=signals, probe=True)) == 2
    planned = plan(leads, [], Held(), 12, signals=signals, batch_size=10, probe=True)
    assert [c.entry_id for c in planned[:4]] == ["SP-1", "EX-1", "DP-1", "FA-1"]
    assert {c.entry_id for c in planned[4:]} & {"AP-0", "AP-1"}  # volume buying after the probe


# ------------------------------------------------------------------ 5. people


def test_people_rollup_counts_distinct_weak_flags_outside_acts_and_senior_journals(company):
    db, people = company
    leads = [lead("wo-1", "writeoffs", ["ADJ-2"], 0.2, candidates=("p-004",)),
             lead("fast-1", "fast_payment", ["PU-1"], 0.2, candidates=()),
             lead("dup-1", "duplicate_payment", ["PU-2"], 0.2, candidates=())]
    rows = cover.people_rollup(db, people, leads)
    by = {r["person_id"]: r for r in rows}
    assert by["p-001"]["weak_flags"] == 2 and by["p-001"]["best_entry"] in {"PU-1", "PU-2"}
    assert by["p-003"]["senior_journals"] >= 1  # the CFO keyed the opening and journals
    assert by["p-004"]["outside_department"] >= 1  # a machine operator keyed an inventory entry
    assert rows == sorted(rows, key=lambda r: (-r["score"], -r["weak_flags"], -r["outside_department"],
                                               -r["senior_journals"], r["person_id"]))
    assert len(cover.people_rollup(db, people, leads, top=2)) == 2


def test_everything_is_deterministic(company):
    db, people = company
    a, b = cover.coverage_inputs(db, people), cover.coverage_inputs(db, people)
    assert a == b
    sig = Signals(cover=a["strata"], cover_budget=5, reversed=a["reversed"])
    first = [c.model_dump() for c in plan([], [], Held(), 10, signals=sig)]
    assert first == [c.model_dump() for c in plan([], [], Held(), 10, signals=sig)] and first
    assert [c.entry_id for c in choices([], [], Held(), signals=sig)][:5] == [c["entry_id"] for c in first]
