"""S2-S6 on a fixture: one positive case and one look-alike per rule, plus held documents for S5/S6."""

import gzip
import json
import shutil
from pathlib import Path

import pytest

from auditclue.case_config import load_case_config
from auditclue.ingest import open_db
from auditclue.pipeline import run_loop, run_pipeline
from auditclue.sql import rows

S2 = Path(__file__).parent / "fixtures" / "s2"


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("data")
    mp = pytest.MonkeyPatch()
    mp.setenv("AUDIT_CLUE_DATA_DIR", str(root))
    mp.delenv("AUDIT_CLUE_ENV_FILE", raising=False)  # never call a real Gemini key from tests
    case = root / "practice"
    (case / "raw").mkdir(parents=True)
    with open(S2 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S2 / "records", case / "records")
    shutil.copytree(S2 / "state", case / "state")
    shutil.copytree(S2 / "documents", case / "documents")
    result = run_pipeline("practice", cfg=load_case_config("practice", S2 / "case.toml"))
    yield result
    mp.undo()


def query(sql):
    db = open_db("practice")
    try:
        return rows(db, sql)
    finally:
        db.close()


def flagged(rule_id):
    return sorted((r["subject_id"], r["entry_number"]) for r in query(f"SELECT subject_id, entry_number FROM flags WHERE rule_id = '{rule_id}'"))


def test_all_stages_ok_and_every_rule_active(run):
    assert run.manifest["status"] == "ok"
    assert run.manifest["stages_done"] == ["S0", "S1", "S2", "S3", "S4", "S5", "S6", "S7"]
    s2 = json.loads((run.path / "S2.summary.json").read_text())
    assert {r["status"] for r in s2["metrics"]["rules"]} == {"active"}


@pytest.fixture(scope="module")
def flags_by_rule(run):
    by_rule: dict[str, list[tuple[str, str]]] = {}
    for r in query("SELECT rule_id, subject_id, entry_number FROM flags ORDER BY rule_id, subject_id, entry_number"):
        by_rule.setdefault(r["rule_id"], []).append((r["subject_id"], r["entry_number"]))
    return by_rule


@pytest.mark.parametrize(
    ("rule_id", "expected"),
    [
        ("self_approval", [("p-003", "E14")]),
        # E15 is above the limit too, but inside p-003's delegation window
        ("approval_over_limit", [("p-003", "E14")]),
        # the statutory wire (E17) and registered suppliers are not flagged
        ("unregistered_payee", [("declared agency", "E16"), ("shadow agency", "E14")]),
        ("fast_payment", [("quick supplier co", "E06")]),
        # E07 pays an invoice settled from the opening items
        ("payment_without_invoice", [("known supplier co", "E08")]),
        # E11/E13 have the same amount, but invoice 1021 was voided as a duplicate
        ("duplicate_amount", [("known supplier co", "E09"), ("known supplier co", "E10"), ("split supplier co", "E31"), ("split supplier co", "E32")]),
        # two invoices in one week, each below the buyer's 10,000 limit, together above it
        ("split_purchases", [("split supplier co", "E31"), ("split supplier co", "E32")]),
        # sales in the last 15 days of 2025 credited to the same customer in January
        ("period_end_reversal", [("big customer inc", "E28"), ("big customer inc", "E33"), ("big customer inc", "E34")],
        ),
        ("payroll_after_final_pay", [("p-004", "E21")]),
        # p-004 has one claim in the band, below min_claims
        ("expense_below_second_approval", [("p-005", "E22"), ("p-005", "E23"), ("p-005", "E24")]),
        ("sales_without_shipment", [("big customer inc", "E28"), ("big customer inc", "E33")]),
        ("staff_paid_outside_payroll", [("p-005", "E18")]),
        ("capitalised_from_repair_supplier", [("repair co", "E30")]),
        ("off_cycle_payment", [("quick supplier co", "E06")]),
    ],
)
def test_rule_flags(flags_by_rule, rule_id, expected):
    assert flags_by_rule.get(rule_id, []) == expected


def test_delegation_coverage_is_counted(run):
    s2 = json.loads((run.path / "S2.summary.json").read_text())
    assert s2["metrics"]["over_limit_covered_by_delegation"] == 1


def test_hypotheses_points_are_capped_per_level(run):
    got = {r["hypothesis_id"]: (r["points"], r["rules"]) for r in query("SELECT hypothesis_id, points, rules FROM hypotheses")}
    assert got == {
        "person:p-003": (6, ["approval_over_limit", "self_approval"]),
        "person:p-004": (9, ["payroll_after_final_pay"]),
        "person:p-005": (6, ["expense_below_second_approval", "staff_paid_outside_payroll"]),
        "person:p-007": (4, ["payroll_fixed_above_norm", "payroll_new_hire"]),  # new hire, fixed pay 2.5x the norm
        "counterparty:shadow agency": (3, ["unregistered_payee"]),
        "counterparty:declared agency": (3, ["unregistered_payee"]),
        "counterparty:quick supplier co": (2, ["fast_payment", "off_cycle_payment"]),  # two level-1 rules, capped at 2
        "counterparty:known supplier co": (6, ["duplicate_amount", "payment_without_invoice"]),
        "counterparty:big customer inc": (4, ["period_end_reversal", "sales_without_shipment"]),
        "counterparty:split supplier co": (6, ["duplicate_amount", "split_purchases"]),
        "counterparty:repair co": (1, ["capitalised_from_repair_supplier"]),
    }


def test_declared_interest_marks_the_look_alike(run):
    declared = query("SELECT hypothesis_id, declared_by FROM hypotheses WHERE length(declared_by) > 0")
    assert declared == [{"hypothesis_id": "counterparty:declared agency", "declared_by": ["p-004"]}]


def test_candidates_mark_keyed_only_people(run):
    cands = {(r["hypothesis_id"], r["person_id"]): (r["roles"], r["keyed_only"])
             for r in query("SELECT hypothesis_id, person_id, roles, keyed_only FROM candidates")}
    assert cands[("counterparty:shadow agency", "p-003")] == (["approver", "preparer"], 0)
    assert cands[("counterparty:known supplier co", "p-001")] == (["preparer"], 1)
    assert cands[("person:p-004", "p-004")] == (["beneficiary", "subject"], 0)


def test_ranking_and_plan(run):
    ranking = query("SELECT hypothesis_id, rank, score FROM ranking ORDER BY rank")
    assert [r["rank"] for r in ranking] == list(range(1, 12))
    assert all(0.0 <= r["score"] <= 1.0 for r in ranking)
    declared_rank = next(r["rank"] for r in ranking if r["hypothesis_id"] == "counterparty:declared agency")
    shadow_rank = next(r["rank"] for r in ranking if r["hypothesis_id"] == "counterparty:shadow agency")
    assert shadow_rank < declared_rank  # same rule and points, but the declared interest lowers priority

    plan = query("SELECT step, entry_number, units, cached, hypotheses_served FROM request_plan ORDER BY step")
    assert [(p["entry_number"], p["cached"]) for p in plan[:4]] == [("E09", 1), ("E21", 1), ("E22", 1), ("E35", 1)]
    paid = [p for p in plan if p["units"] == 1]
    assert len(paid) == 3
    assert len({p["entry_number"] for p in plan}) == len(plan)
    # E14 is shared by person:p-003 and counterparty:shadow agency: one request serves both
    e14 = next((p for p in plan if p["entry_number"] == "E14"), None)
    assert e14 is not None and set(e14["hypotheses_served"]) == {"person:p-003", "counterparty:shadow agency"}


def test_s4_summary_and_exports(run):
    s4 = json.loads((run.path / "S4.summary.json").read_text())
    assert s4["metrics"]["plan_units"] == 3
    assert s4["metrics"]["plan_cached_entries"] == 4
    assert s4["exported"] == ["S4.ranking.parquet", "S4.request_plan.parquet", "S4.actor_groups.parquet"]
    for stage, tables in (("S2", ["flags"]), ("S3", ["hypotheses", "hypothesis_entries", "candidates"])):
        assert json.loads((run.path / f"{stage}.summary.json").read_text())["exported"] == [f"{stage}.{t}.parquet" for t in tables]


def test_s5_cache_only_lists_held_documents_and_gaps(run):
    s5 = json.loads((run.path / "S5.summary.json").read_text())
    assert s5["metrics"]["mode"] == "cache only"
    assert s5["metrics"]["units_spent_this_run"] == 0
    docs = query("SELECT document_id, kind, on_disk FROM documents ORDER BY document_id")
    assert [(d["document_id"], d["kind"], d["on_disk"]) for d in docs] == [
        ("doc-a1", "personnel_file", 1), ("doc-a2", "payee_setup", 1), ("doc-a3", "registry_extract", 1),
        ("doc-a4", "entry_correspondence", 1), ("doc-a5", "vendor_master", 1), ("doc-a6", "payslip", 1),
        ("doc-b1", "purchase_order", 1), ("doc-b2", "supplier_invoice", 1), ("doc-b3", "payment_instruction", 1),
        ("doc-b4", "vendor_master", 1), ("doc-c1", "entry_change_history", 1), ("doc-c2", "entry_change_history", 1),
    ]
    assert query("SELECT entry_number, status FROM unavailable") == [{"entry_number": "E22", "status": "poor_quality"}]
    outcomes = {o["entry_number"]: o["outcome"] for o in s5["metrics"]["plan_outcomes"]}
    assert outcomes["E22"] == "held"
    assert any(o == "not sent (cache only)" for o in outcomes.values())


def test_s6_reads_documents_roles_and_messages(run):
    s6 = json.loads((run.path / "S6.summary.json").read_text())
    assert s6["metrics"]["read_status"] == {"parsed": 11, "needs_reader": 1}
    roles = {(r["person_id"], r["role"]) for r in query("SELECT person_id, role FROM doc_roles")}
    assert ("p-003", "Account entered on that payment by") in roles
    assert ("p-002", "Manager") in roles
    assert ("p-005", "message from") in roles and ("p-001", "message to") in roles
    msgs = query("SELECT row, from_id, to_id, subject, body FROM doc_messages ORDER BY row")
    assert msgs[0] == {"row": 0, "from_id": "p-005", "to_id": "p-001", "subject": "Claim EC-1",
                       "body": "I signed the receipts myself, please pay it today."}
    vm = {r["field"]: r["value"] for r in query("SELECT field, value FROM doc_fields WHERE document_id = 'doc-a5'")}
    assert vm["Terms (days)"] == "30" and vm["Remittance account"] == "ACCT-222"
    assert s6["metrics"]["gemini"]["status"].startswith("skipped")


def test_s6_interest_links(run):
    links = {(r["person_id"], r["subject_key"], r["link_type"], r["household"])
             for r in query("SELECT person_id, subject_key, link_type, household FROM interest_links")}
    assert links == {
        ("p-005", "shadow agency", "account", 0),       # payee account is the employee's payroll account
        ("p-005", "quick supplier co", "registry", 1),  # the employee's spouse owns the supplier
    }


def test_topsis_method_still_available(run):
    cfg = load_case_config("practice", S2 / "case.toml")
    topsis_cfg = cfg.model_copy(update={"prioritize": {**cfg.prioritize, "method": "topsis"}})
    rerun = run_pipeline("practice", ("S4",), cfg=topsis_cfg)
    s4 = json.loads((rerun.path / "S4.summary.json").read_text())
    assert s4["metrics"]["method"] == "topsis"
    assert [r["rank"] for r in query("SELECT rank FROM ranking ORDER BY rank")] == list(range(1, 12))


def findings():
    return {f["finding_id"]: f for f in query(
        "SELECT finding_id, person_id, basis, points, sources, state, failed_checks, transaction_ids, document_ids, reasoning FROM findings")}


def test_s7_ready_findings_need_a_document_link_and_independent_sources(run):
    f = findings()
    ready = sorted(k for k, v in f.items() if v["state"] == "READY_FOR_REVIEW")
    # Strict oracle-free gate:
    # - known supplier co|p-002 has contradiction + benefit + own action/knowledge -> READY_FOR_REVIEW
    # - shadow agency|p-005 and quick supplier co|p-005 have passive interest links with NO own action -> STRONG_CANDIDATE
    assert ready == ["counterparty:known supplier co|p-002"]
    shadow = f["counterparty:shadow agency|p-005"]
    assert shadow["state"] == "STRONG_CANDIDATE"
    assert shadow["basis"] == ["interested_party"]
    assert shadow["sources"] == ["document", "registry"]
    assert shadow["points"] == 12  # unregistered payee (3) + payee account is the employee's (9)
    assert shadow["transaction_ids"] == ["E14"] and shadow["document_ids"] == ["doc-a2"]
    assert "doc-a2" in shadow["reasoning"] and 50 <= len(shadow["reasoning"]) <= 4000
    assert f["counterparty:quick supplier co|p-005"]["state"] == "STRONG_CANDIDATE"
    assert f["counterparty:quick supplier co|p-005"]["points"] == 11  # two level-1 rules capped at 2, + 9


def test_s7_gate_and_checks_explain_failures(run):
    f = findings()
    own = f["person:p-005|p-005"]
    assert own["state"] == "SUSPICION" and own["basis"] == ["beneficiary"]
    assert own["failed_checks"] == ["no document evidence (level 1+) yet"]
    clerk = f["person:p-005|p-001"]
    assert clerk["basis"] == [] and clerk["failed_checks"][0].startswith("responsibility:")
    # p-003 is named in a control field of a held document, but on someone else's lead: no basis
    assert f["person:p-005|p-003"]["basis"] == []
    # no finding without a document of ours to cite (p-003's own lead has none yet)
    assert not any(k.startswith("person:p-003|") for k in f)


def test_s7_payload_is_one_accusation_per_person(run):
    s7 = json.loads((run.path / "S7.summary.json").read_text())
    assert s7["metrics"]["ready_persons"] == ["p-002"]
    payload = next(p for p in s7["metrics"]["payloads"] if p["employee_id"] == "p-002")
    assert payload["name"] == "Bob Controller" and payload["employee_id"] == "p-002"
    # E09 is the first (original) invoice; only the later duplicate copy E10 + unsupported payment E08 are cited
    assert payload["transaction_ids"] == ["E10", "E08"]
    assert 50 <= len(payload["reasoning"]) <= 4000
    evidence = query("SELECT kind, source, level, person_id FROM evidence WHERE hypothesis_id = 'counterparty:declared agency' AND kind = 'counter'")
    assert evidence == [{"kind": "counter", "source": "registry", "level": 0, "person_id": "p-004"}]


def test_s7_blocks_people_already_shown_wrong_and_scores_feedback(run):
    state = run.path.parents[1] / "state"
    # Test with require_action_for_interest=false so p-005 has two READY findings to exercise SHOWN_WRONG + per-entry scoping,
    # AND verify that SHOWN_WRONG on one person does NOT freeze the whole hypothesis as CLEARED in S4!
    cfg = load_case_config("practice", S2 / "case.toml")
    loose_interest = cfg.model_copy(update={"verify": {**cfg.verify, "require_action_for_interest": False}})
    (state / "team_accusations.json").write_text(json.dumps({"accusations": [
        {"name": "Dana Payee", "employee_id": "1005", "correct": False, "transaction_ids": ["E14"]},
        {"name": "Bob Controller", "employee_id": "p-002", "correct": True, "transaction_ids": ["E09"]},
    ]}))
    try:
        rerun = run_pipeline("practice", ("S7",), cfg=loose_interest)
        f = findings()
        assert f["counterparty:shadow agency|p-005"]["state"] == "SHOWN_WRONG"   # same entry as the wrong accusation
        assert f["counterparty:quick supplier co|p-005"]["state"] == "READY_FOR_REVIEW"  # different entries: still allowed
        s7 = json.loads((rerun.path / "S7.summary.json").read_text())["metrics"]
        assert s7["feedback"]["answered_people"] == 2 and s7["feedback"]["correct_people"] == 1
        assert s7["feedback"]["wrong_people_we_would_still_send"] == ["p-005"]
        # p-002 is answered correct in this feedback: ALREADY_FOUND, so no new draft for them (Quick Supplier cites doc-backed E06 only)
        assert [p["transaction_ids"] for p in s7["payloads"]] == [["E06"]]
        # S4 lifecycle must NOT mark the whole hypothesis CLEARED just because one person was SHOWN_WRONG
        run_pipeline("practice", ("S4",), cfg=loose_interest)
        lc = {r["hypothesis_id"]: r["lifecycle"] for r in query("SELECT hypothesis_id, lifecycle FROM ranking")}
        assert lc["counterparty:shadow agency"] != "CLEARED"
    finally:
        (state / "team_accusations.json").unlink()
        run_pipeline("practice", ("S7",), cfg=cfg)



def test_s7_document_facts_and_requester_basis(run):
    facts = {r["field"]: (r["person_id"], r["level"]) for r in query(
        "SELECT field, person_id, level FROM evidence WHERE hypothesis_id = 'counterparty:known supplier co' AND source = 'document'")}
    assert facts == {
        "off_master_account": ("", 3),        # paid into ACCT-999, master record says ACCT-555
        "short_po_terms": ("p-002", 2),       # PO 5 days vs invoice 30 days, attributed to the requester
        "price_above_standard": ("p-002", 2), # 15.00 vs standard 10.00
    }
    f = findings()
    requester = f["counterparty:known supplier co|p-002"]
    assert requester["basis"] == ["requester"] and requester["state"] == "READY_FOR_REVIEW"
    assert requester["sources"] == ["document", "history"]
    # the clerk who keyed the same entries is ruled out, and the reasoning says so
    assert f["counterparty:known supplier co|p-001"]["failed_checks"] == ["responsibility: keyed the entries only"]
    assert "Others considered and not accused: Ann Clerk (p-001, preparer)" in requester["reasoning"]



def test_tiers_keep_obvious_cases_and_look_alikes_out_of_the_ranking(run):
    tiers = {r["hypothesis_id"]: r["tier"] for r in query("SELECT hypothesis_id, tier FROM ranking")}
    assert tiers["person:p-004"] == "obvious"               # level-3 intent pattern: no ranking needed
    assert tiers["counterparty:declared agency"] == "excluded"  # declared interest
    assert tiers["counterparty:repair co"] == "noise"        # level-1 only
    assert tiers["counterparty:split supplier co"] == "grey"   # level-2 rules only
    # S4 was rerun after S7 (topsis test): the level-3 document fact moved this one from grey to obvious
    assert tiers["counterparty:known supplier co"] == "obvious"
    ranks = {r["hypothesis_id"]: r["rank"] for r in query("SELECT hypothesis_id, rank FROM ranking")}
    obvious = [ranks[h] for h, t in tiers.items() if t == "obvious"]
    grey = [ranks[h] for h, t in tiers.items() if t == "grey"]
    assert max(obvious) < min(grey)  # obvious cases come first, whatever their score
    assert ranks["counterparty:declared agency"] == max(ranks.values())
    plan_tiers = {r["entry_number"]: r["tier"] for r in query("SELECT entry_number, tier FROM request_plan")}
    assert "noise" not in plan_tiers.values() and "excluded" not in plan_tiers.values()


def test_self_approval_inside_a_delegation_window_is_not_flagged(run):
    s2 = json.loads((run.path / "S2.summary.json").read_text())
    assert flagged("self_approval") == [("p-003", "E14")]  # 02-10 is outside p-003's 01-29..01-31 window
    assert s2["metrics"]["self_approval_covered_by_delegation"] == 0


def test_common_actor_across_cases_of_one_scheme(run):
    groups = query("SELECT group_id, n_hypotheses, roles FROM actor_groups WHERE person_id = 'p-003'")
    assert {"group_id": "ghost_payroll|p-003", "n_hypotheses": 2, "roles": ["doc:Changed by"]} in groups
    # Under production strict gate (require_benefit_for_common_actor = true), common_actor alone without
    # a money/household benefit link is NEVER READY_FOR_REVIEW:
    # - p-004 has payroll_after_final_pay (contradiction + knowledge -> STRONG_CANDIDATE, triggers profile follow-up)
    # - p-007 has only statistical payroll_fixed_above_norm (knowledge only -> SUSPICION)
    f = findings()
    assert f["person:p-004|p-003"]["basis"] == ["common_actor"] and f["person:p-004|p-003"]["state"] == "STRONG_CANDIDATE"
    assert f["person:p-007|p-003"]["basis"] == ["common_actor"] and f["person:p-007|p-003"]["state"] == "SUSPICION"
    # With require_benefit_for_common_actor = false, payroll_after_final_pay (objective contradiction) passes,
    # while payroll_fixed_above_norm (statistical anomaly only) still requires a documentary contradiction.
    cfg = load_case_config("practice", S2 / "case.toml")
    loose_cfg = cfg.model_copy(update={"verify": {**cfg.verify, "require_benefit_for_common_actor": False}})
    try:
        rerun = run_pipeline("practice", ("S7",), cfg=loose_cfg)
        f_loose = findings()
        assert f_loose["person:p-004|p-003"]["state"] == "READY_FOR_REVIEW"
        assert f_loose["person:p-007|p-003"]["state"] == "SUSPICION"
        assert f_loose["person:p-007|p-007"]["state"] == "SUSPICION"
        payload = next(p for p in json.loads((rerun.path / "S7.summary.json").read_text())["metrics"]["payloads"] if p["employee_id"] == "p-003")
        assert payload["transaction_ids"] == ["E21"] and payload["document_ids"] == ["doc-c1"]
    finally:
        run_pipeline("practice", ("S7",), cfg=cfg)


@pytest.fixture(scope="module")
def mcda_results(run):
    from auditclue import s4_prioritize

    cfg = load_case_config("practice", S2 / "case.toml")
    out = {}
    db = open_db("practice")
    try:
        for method in ("hybrid_topsis_wpm", "fixed_topsis", "wpm", "vikor", "wsm", "simple"):
            m_cfg = cfg.model_copy(update={"prioritize": {**cfg.prioritize, "method": method}})
            s4 = s4_prioritize.prioritize(db, m_cfg, "practice")
            rows_r = rows(db, "SELECT rank, score, reliability FROM ranking ORDER BY rank")
            out[method] = (s4["metrics"]["method"], rows_r)
        # Restore default ranking
        s4_prioritize.prioritize(db, cfg, "practice")
    finally:
        db.close()
    return out


@pytest.mark.parametrize("method", ["hybrid_topsis_wpm", "fixed_topsis", "wpm", "vikor", "wsm", "simple"])
def test_s4_supports_all_mcda_methods_with_reliability(mcda_results, method):
    got_method, rows_r = mcda_results[method]
    assert got_method == method
    assert [r["rank"] for r in rows_r] == list(range(1, 12))
    assert all(0.0 <= r["score"] <= 1.0 for r in rows_r)
    assert all(r["reliability"] > 0.0 for r in rows_r)


def test_step2_loop_runs_and_writes_loop_summary(run):
    cfg = load_case_config("practice", S2 / "case.toml")
    loop_run, history = run_loop("practice", rounds=2, batch_size=2, cfg=cfg, live=False, skip_free=True)
    assert loop_run.manifest["status"] == "ok"
    assert len(history) == 1  # cache-only mode stops cleanly after round 1
    assert (loop_run.path / "loop.summary.json").is_file()
    # Per-round snapshots must be preserved alongside latest S4..S7 summaries
    for st in ("S4", "S5", "S6", "S7"):
        assert (loop_run.path / f"R1.{st}.summary.json").is_file()
    assert (loop_run.path / "R1.S4.ranking.parquet").is_file()


def test_delegated_approval_respects_delegation_scope(tmp_path, monkeypatch):
    """'standing journal' delegation covers self-approvals in window (no control-breach basis);
    'period-end close' delegation covers internal closing entries ONLY, NOT third-party wires."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        # E90: third-party wire inside p-003's period-end close delegation window -> MUST still be flagged!
        "E90,1,L-901,L-901,01/30/2025,General,E90,Wire payment - Shadow Agency per agreement,OFFICE 001,5000.00,,"
        "Gil Ledger,Gil Ledger,posted,Example Co,EX1,p-003,p-003\n"
        "E90,2,L-902,L-902,01/30/2025,General,E90,Wire payment - Shadow Agency per agreement,CASH 001,,5000.00,"
        "Gil Ledger,Gil Ledger,posted,Example Co,EX1,p-003,p-003\n"
        # E91: internal accrual inside p-003's period-end close delegation window -> covered, NOT flagged!
        "E91,1,L-903,L-903,01/30/2025,General,E91,Accrual - utilities 2025-01,OFFICE 001,1000.00,,"
        "Gil Ledger,Gil Ledger,posted,Example Co,EX1,p-003,p-003\n"
        "E91,2,L-904,L-904,01/30/2025,General,E91,Accrual - utilities 2025-01,AP 001,,1000.00,"
        "Gil Ledger,Gil Ledger,posted,Example Co,EX1,p-003,p-003\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E90"], "units": 1, "documents": [
            {"document_id": "doc-del1", "filename": "payee_setup-ACCT-9.html", "content_type": "text/html"}
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-del1__payee_setup-ACCT-9.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Payee name as keyed</div><div class='vl'>Shadow Agency</div></div>"
        "<div class='cell'><div class='lb'>Account</div><div class='vl'>ACCT-9</div></div>"
        "<div class='cell'><div class='lb'>Beneficiary account keyed manually by</div><div class='vl'>Gil Ledger (p-003)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    run_pipeline("practice", cfg=cfg)
    # Period-end close delegation covers internal accrual E91, but NOT third-party wire E90
    assert flagged("self_approval") == [("p-003", "E90")]
    got = {f["finding_id"]: f for f in query("SELECT finding_id, basis, state FROM findings")}
    assert "approver_with_control_breach" in got["counterparty:shadow agency|p-003"]["basis"]

    # Substring traps ('small adjustments' must NOT match 'all'; 'general ledger close' must NOT match 'general')
    deleg_csv = case / "records" / "delegations" / "all.csv"
    for narrow_scope in ("quarterly tax filing", "small adjustments", "general ledger close"):
        deleg_csv.write_text(
            "Record,Register of delegated approval authority\nSource,Example Co\nNumber,1\nFilter,all\nPage,1\nFurther pages,no\n\n"
            f"From,To,Valid from,Valid to,Scope\nBob Controller (p-002),Gil Ledger (p-003),2025-01-29,2025-01-31,{narrow_scope}\n",
            encoding="utf-8",
        )
        run_pipeline("practice", cfg=cfg)
        assert flagged("self_approval") == [("p-003", "E90")], f"narrow scope {narrow_scope!r} falsely bypassed wire self_approval"

    # Whitelisted whole-word broad scope ('standing journal') -> covers E90 too, clearing control-breach basis
    deleg_csv.write_text(deleg_csv.read_text(encoding="utf-8").replace("general ledger close", "standing journal"), encoding="utf-8")
    run_pipeline("practice", cfg=cfg)
    assert flagged("self_approval") == []
    got2 = {f["finding_id"]: f for f in query("SELECT finding_id, basis, state FROM findings")}
    assert got2["counterparty:shadow agency|p-003"]["basis"] == []
    assert got2["counterparty:shadow agency|p-003"]["state"] == "SUSPICION"


def test_anti_cascade_lifecycle_freezes_ready_cleared_and_exhausted_subjects(run):
    cfg = load_case_config("practice", S2 / "case.toml")
    rerun = run_pipeline("practice", ("S4",), cfg=cfg)
    s4 = json.loads((rerun.path / "S4.summary.json").read_text())
    lc = {r["hypothesis_id"]: r["lifecycle"] for r in query("SELECT hypothesis_id, lifecycle FROM ranking")}
    # READY findings (already passed S7) and CLEARED decoys are strictly frozen
    assert lc["counterparty:known supplier co"] == "READY"
    assert lc["counterparty:declared agency"] == "CLEARED"
    # p-005 had 1 held entry (E22) with an unavailable gap (poor_quality) -> GAP_OPEN (1 follow-up allowed)
    assert lc["person:p-005"] == "GAP_OPEN"
    # Frozen subjects must never receive new paid requests in request_plan
    paid = query("SELECT entry_number, unit, tier FROM request_plan WHERE units = 1")
    frozen = {h for h, st in lc.items() if st in ("READY", "CLEARED", "EXHAUSTED")}
    assert not ({p["unit"] for p in paid} & frozen)
    assert "lifecycle" in s4["metrics"]


def test_interested_party_requires_own_action_and_subject_level_action_promotes_to_ready(run):
    """Passive registry/account interest links stay STRONG_CANDIDATE until an own action is documented
    (including an action on another entry of the same supplier, e.g. PO/onboarding on an invoice entry)."""
    cfg = load_case_config("practice", S2 / "case.toml")
    f_before = findings()
    # Quick Supplier Co has E05 (invoice) and E06 (fast payment); p-005 has spouse in registry (doc-a3) but no action yet
    assert f_before["counterparty:quick supplier co|p-005"]["state"] == "STRONG_CANDIDATE"
    db = open_db("practice")
    try:
        # Document p-005 requesting the PO on E05 (the supplier's invoice entry, not the flagged E06 payment entry!)
        db.query("INSERT INTO documents (document_id, entry_number, kind, filename, content_type, path, on_disk) VALUES ('doc-po-q1', 'E05', 'purchase_order', 'po-q1.html', 'text/html', '', 1)")
        db.query("INSERT INTO doc_roles VALUES ('doc-po-q1', 'E05', 'purchase_order', 'p-005', 'Dana Payee', 'Requested by')")
    finally:
        db.close()
    try:
        run_pipeline("practice", ("S7",), cfg=cfg)
        f_after = findings()
        assert f_after["counterparty:quick supplier co|p-005"]["state"] == "READY_FOR_REVIEW"
        assert "doc-po-q1" in f_after["counterparty:quick supplier co|p-005"]["document_ids"]
    finally:
        db = open_db("practice")
        try:
            db.query("ALTER TABLE doc_roles DELETE WHERE document_id = 'doc-po-q1' SETTINGS mutations_sync = 1")
            db.query("ALTER TABLE documents DELETE WHERE document_id = 'doc-po-q1' SETTINGS mutations_sync = 1")
        finally:
            db.close()
        run_pipeline("practice", ("S7",), cfg=cfg)


def test_min_documented_three_blocks_two_case_actor_group(run):
    """Production min_documented = 3 must not grant common_actor on only 2 documented hypotheses."""
    cfg = load_case_config("practice", S2 / "case.toml")
    strict_actors = cfg.model_copy(update={"actors": {**cfg.actors, "min_documented": 3}})
    try:
        run_pipeline("practice", ("S7",), cfg=strict_actors)
        f = findings()
        assert "common_actor" not in f["person:p-004|p-003"]["basis"]
    finally:
        run_pipeline("practice", ("S7",), cfg=cfg)


def test_s3_drops_stale_evidence_so_s2_s7_matches_s0_s7(tmp_path, monkeypatch):
    """Rerunning S2-S7 after a full S0-S7 run must drop stale evidence/findings in S3 so S4 sees a clean state."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    with open(S2 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S2 / "records", case / "records")
    shutil.copytree(S2 / "state", case / "state")
    shutil.copytree(S2 / "documents", case / "documents")
    cfg = load_case_config("practice", S2 / "case.toml")
    r1 = run_pipeline("practice", cfg=cfg)
    s4_first = json.loads((r1.path / "S4.summary.json").read_text())["metrics"]["tiers"]
    r2 = run_pipeline("practice", ("S2", "S3", "S4", "S5", "S6", "S7"), cfg=cfg)
    s4_second = json.loads((r2.path / "S4.summary.json").read_text())["metrics"]["tiers"]
    assert s4_second == s4_first


def test_unattributed_gemini_signal_is_not_broadcast_to_all_candidates(tmp_path, monkeypatch):
    """A Gemini signal with empty persons[] and no matching doc_messages sender must NOT grant knowledge to candidates."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E95,1,L-951,L-951,05/10/2025,General,E95,Wire payment - Shadow Agency per agreement,OFFICE 001,1500.00,,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E95,2,L-952,L-952,05/10/2025,General,E95,Wire payment - Shadow Agency per agreement,CASH 001,,1500.00,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E95"], "units": 1, "documents": [
            {"document_id": "doc-po95", "filename": "purchase_order-95.html", "content_type": "text/html"},
            {"document_id": "doc-inv95", "filename": "supplier_invoice-95.html", "content_type": "text/html"},
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-po95__purchase_order-95.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Requested by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "<div class='cell'><div class='lb'>Payment terms</div><div class='vl'>5 days</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-inv95__supplier_invoice-95.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Payment terms</div><div class='vl'>30 days</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    run_pipeline("practice", cfg=cfg)
    db = open_db("practice")
    try:
        # Inject an UNATTRIBUTED admission signal (persons=[], no doc_messages sender)
        db.query(
            "INSERT INTO message_signals VALUES ('doc-po95', 'E95', 0, 'admission', 'someone set 5 day terms', [], 'test-model')"
        )
    finally:
        db.close()
    run_pipeline("practice", ("S7",), cfg=cfg)
    f = query("SELECT components, state FROM findings WHERE finding_id = 'counterparty:shadow agency|p-002'")[0]
    assert f["components"] == ["contradiction", "benefit_or_motive"]
    assert f["state"] == "STRONG_CANDIDATE"


def test_anti_cascade_loop_stops_on_dry_rounds_and_respects_global_cap(run, monkeypatch):
    from auditclue import s5_acquire

    cfg = load_case_config("practice", S2 / "case.toml")
    # Global cap = 3 across all rounds combined, batch_size = 2, rounds = 5 -> must stop at cap (never spend > 3)
    capped_cfg = cfg.model_copy(update={"acquire": {**cfg.acquire, "unit_cap": 3}})
    calls = []

    def fake_acquire(db, c, ds, live=False, *, unit_cap_override=None):
        planned = rows(db, "SELECT entry_number FROM request_plan WHERE units = 1")
        cap = unit_cap_override if unit_cap_override is not None else int(c.acquire.get("unit_cap", 0))
        bought = min(len(planned), cap)
        calls.append({"cap": cap, "planned": len(planned), "bought": bought})
        return {
            "status": "ok",
            "tables": {"documents": 0, "unavailable": 0},
            "metrics": {"units_spent_this_run": bought, "entries_held": 4 + sum(x["bought"] for x in calls)},
            "checks": [],
        }

    monkeypatch.setattr(s5_acquire, "acquire", fake_acquire)
    loop_run, history = run_loop("practice", rounds=5, batch_size=2, max_dry_rounds=5, cfg=capped_cfg, live=True, skip_free=True)
    summary = json.loads((loop_run.path / "loop.summary.json").read_text())
    assert summary["stop_reason"] == "budget_cap"
    assert summary["total_units_spent"] == 3
    assert [c["cap"] for c in calls] == [3, 1]  # round 1: cap 3 (buys 2); round 2: remaining cap 1 (buys 1)

    # Dry-rounds stop: with high cap (10) and max_dry_rounds=2, stops after 2 dry rounds instead of running all 5
    calls.clear()
    high_cfg = cfg.model_copy(update={"acquire": {**cfg.acquire, "unit_cap": 10}})
    loop_run2, history2 = run_loop("practice", rounds=5, batch_size=1, max_dry_rounds=2, cfg=high_cfg, live=True, skip_free=True)
    summary2 = json.loads((loop_run2.path / "loop.summary.json").read_text())
    assert summary2["stop_reason"] == "dry_rounds_limit"
    assert len(history2) == 3  # round 1 baseline + 2 consecutive dry rounds -> immediate halt


def test_three_component_gate_blocks_override_decoy_without_contradiction(tmp_path, monkeypatch):
    """Without an oracle, an approver who overrode a control (e.g. duplicate check) on a payment with NO
    documentary contradiction (money went to the supplier's master account) must NOT pass into READY_FOR_REVIEW."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E81,1,L-801,L-801,04/01/2025,Accounts Payable,E81,Known Supplier Co inv 5001,OFFICE 001,900.00,,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E81,2,L-802,L-802,04/01/2025,Accounts Payable,E81,Known Supplier Co inv 5001,AP 001,,900.00,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E82,1,L-803,L-803,04/03/2025,Accounts Payable,E82,Known Supplier Co inv 5002,OFFICE 001,900.00,,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E82,2,L-804,L-804,04/03/2025,Accounts Payable,E82,Known Supplier Co inv 5002,AP 001,,900.00,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    # Held document names p-002 in Duplicate check overridden by, but NO off_master_account / interest_links / contradiction
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E81"], "units": 1, "documents": [
            {"document_id": "doc-ov1", "filename": "ap_voucher-81.html", "content_type": "text/html"}
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-ov1__ap_voucher-81.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Supplier</div><div class='vl'>Known Supplier Co</div></div>"
        "<div class='cell'><div class='lb'>Duplicate check overridden by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    run_pipeline("practice", cfg=cfg)
    got = {f["finding_id"]: f for f in query("SELECT finding_id, basis, components, state, failed_checks FROM findings")}
    f = got["counterparty:known supplier co|p-002"]
    assert f["basis"] == ["approver_with_control_breach"]
    assert f["components"] == []
    assert f["state"] == "SUSPICION"
    assert any(fc.startswith("gate missing component(s):") for fc in f["failed_checks"])


def test_three_component_gate_strong_candidate_promoted_by_gemini_knowledge(tmp_path, monkeypatch):
    """Contradiction + benefit without knowledge -> STRONG_CANDIDATE; adding a verified Gemini admission -> READY_FOR_REVIEW."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    # Single flagged wire to unregistered payee, requested by p-002 with short PO terms (contradiction + benefit, 1 entry -> no repeat knowledge yet)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E95,1,L-951,L-951,05/10/2025,General,E95,Wire payment - Shadow Agency per agreement,OFFICE 001,1500.00,,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E95,2,L-952,L-952,05/10/2025,General,E95,Wire payment - Shadow Agency per agreement,CASH 001,,1500.00,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E95"], "units": 1, "documents": [
            {"document_id": "doc-po95", "filename": "purchase_order-95.html", "content_type": "text/html"},
            {"document_id": "doc-inv95", "filename": "supplier_invoice-95.html", "content_type": "text/html"},
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-po95__purchase_order-95.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Requested by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "<div class='cell'><div class='lb'>Payment terms</div><div class='vl'>5 days</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-inv95__supplier_invoice-95.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Payment terms</div><div class='vl'>30 days</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    run_pipeline("practice", cfg=cfg)
    f = query("SELECT components, state FROM findings WHERE finding_id = 'counterparty:shadow agency|p-002'")[0]
    assert f["components"] == ["contradiction", "benefit_or_motive"]
    assert f["state"] == "STRONG_CANDIDATE"

    # Now inject a verified Gemini admission signal naming p-002 and rerun S7 -> promoted to READY_FOR_REVIEW
    db = open_db("practice")
    try:
        db.query(
            "INSERT INTO message_signals VALUES ('doc-po95', 'E95', 0, 'admission', 'I set 5 day terms myself', "
            "['Bob Controller (p-002)'], 'test-model')"
        )
    finally:
        db.close()
    run_pipeline("practice", ("S7",), cfg=cfg)
    f2 = query("SELECT components, state FROM findings WHERE finding_id = 'counterparty:shadow agency|p-002'")[0]
    assert f2["components"] == ["contradiction", "benefit_or_motive", "knowledge"]
    assert f2["state"] == "READY_FOR_REVIEW"


def test_finance_clerk_routine_roles_do_not_pass_with_spoofed_address(tmp_path, monkeypatch):
    """Spoof defense: a finance/AP employee who routinely prepares, approves, keys payment accounts, emails,
    and edits AP vouchers on a supplier must NOT become READY_FOR_REVIEW from a coincidental shared address;
    only non-routine initiation (Requested by / Supplier onboarded by) or unsegregated proxy approval passes."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E96,1,L-961,L-961,05/12/2025,General,E96,Wire payment - Shadow Agency per agreement,OFFICE 001,900.00,,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E96,2,L-962,L-962,05/12/2025,General,E96,Wire payment - Shadow Agency per agreement,CASH 001,,900.00,"
        "Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E96"], "units": 1, "documents": [
            {"document_id": "doc-pf1", "filename": "personnel_file-p-001.html", "content_type": "text/html"},
            {"document_id": "doc-ps96", "filename": "payee_setup-96.html", "content_type": "text/html"},
            {"document_id": "doc-jv96", "filename": "journal_voucher-96.html", "content_type": "text/html"},
            {"document_id": "doc-ch96", "filename": "entry_change_history-96.html", "content_type": "text/html"},
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    # p-001 (Ann Clerk) shares address '10 Routine Ave' with Shadow Agency AND holds routine roles
    (case / "documents" / "doc-pf1__personnel_file-p-001.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Employee</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "<div class='cell'><div class='lb'>Home address</div><div class='vl'>10 Routine Ave; Tolland</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-ps96__payee_setup-96.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Payee name as keyed</div><div class='vl'>Shadow Agency</div></div>"
        "<div class='cell'><div class='lb'>Address as keyed</div><div class='vl'>10 Routine Ave; Tolland</div></div>"
        "<div class='cell'><div class='lb'>Account entered on that payment by</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-jv96__journal_voucher-96.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Prepared by</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "<div class='cell'><div class='lb'>Approved by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "<div class='cell'><div class='lb'>Approval recorded by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-ch96__entry_change_history-96.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Changed by</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    base_cfg = load_case_config("practice", S2 / "case.toml")
    cfg = base_cfg.model_copy(update={"read": {**base_cfg.read, "links": [
        *base_cfg.read["links"],
        {"kind": "payee_setup", "type": "address", "value": "Address as keyed", "name": "Payee name as keyed", "party": "payee"},
    ]}})
    run_pipeline("practice", cfg=cfg)
    f = query("SELECT state, components FROM findings WHERE finding_id = 'counterparty:shadow agency|p-001'")[0]
    assert f["state"] == "STRONG_CANDIDATE"
    assert "knowledge" not in f["components"]

    # Now p-001 enters p-002's approval herself (unsegregated proxy approval) -> promoted to READY_FOR_REVIEW!
    (case / "documents" / "doc-jv96__journal_voucher-96.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Prepared by</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "<div class='cell'><div class='lb'>Approved by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "<div class='cell'><div class='lb'>Approval recorded by</div><div class='vl'>Ann Clerk (p-001)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    run_pipeline("practice", ("S6", "S7"), cfg=cfg)
    f2 = query("SELECT state, components FROM findings WHERE finding_id = 'counterparty:shadow agency|p-001'")[0]
    assert f2["state"] == "READY_FOR_REVIEW"


def test_claim_above_receipt_cites_only_overclaimed_entry_even_outside_hypothesis(tmp_path, monkeypatch):
    """When an employee is flagged on band claims (E22..E24) while the actual overclaimed receipt is on a smaller
    claim E25 outside hypothesis_entries, the accusation payload must cite E25 (and its receipts), not E22..E24."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E22,1,L-1,L-1,01/10/2025,Expense Claims,E22,Expense claim EC-1 employee 1005,TRAVEL 001,460.00,,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E22,2,L-2,L-2,01/10/2025,Expense Claims,E22,Expense claim EC-1 employee 1005,CASH 001,,460.00,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E23,1,L-3,L-3,01/15/2025,Expense Claims,E23,Expense claim EC-2 employee 1005,TRAVEL 001,470.00,,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E23,2,L-4,L-4,01/15/2025,Expense Claims,E23,Expense claim EC-2 employee 1005,CASH 001,,470.00,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E24,1,L-5,L-5,01/20/2025,Expense Claims,E24,Expense claim EC-3 employee 1005,TRAVEL 001,480.00,,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E24,2,L-6,L-6,01/20/2025,Expense Claims,E24,Expense claim EC-3 employee 1005,CASH 001,,480.00,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E25,1,L-7,L-7,02/05/2025,Expense Claims,E25,Expense claim EC-4 employee 1005,TRAVEL 001,240.00,,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
        "E25,2,L-8,L-8,02/05/2025,Expense Claims,E25,Expense claim EC-4 employee 1005,CASH 001,,240.00,Dana Payee,Bob Controller,posted,Example Co,EX1,p-005,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E25"], "units": 1, "documents": [
            {"document_id": "doc-cf25", "filename": "claim_form-25.html", "content_type": "text/html"},
            {"document_id": "doc-rc25", "filename": "expense_receipt-25.html", "content_type": "text/html"},
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-cf25__claim_form-25.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Person ID</div><div class='vl'>p-005</div></div>"
        "<div class='cell'><div class='lb'>Total claimed</div><div class='vl'>240.00</div></div>"
        "</div><table><thead><tr><th>Item</th><th>Claimed</th></tr></thead><tbody><tr><td>Hotel</td><td>240.00</td></tr></tbody></table></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-rc25__expense_receipt-25.html").write_text(
        "<html><body class='g-receipt'><table><tr class='tot grand'><td>Total</td><td class='a'>USD 214.00</td></tr></table></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    r = run_pipeline("practice", cfg=cfg)
    s7 = json.loads((r.path / "S7.summary.json").read_text())["metrics"]
    payload = next(p for p in s7["payloads"] if p["employee_id"] == "p-005")
    assert payload["transaction_ids"] == ["E25"]
    assert set(payload["document_ids"]) == {"doc-cf25", "doc-rc25"}


def test_final_toml_loads_cleanly_with_cumulative_total_unit_cap():
    final_cfg = load_case_config("final")
    assert int(final_cfg.acquire["total_unit_cap"]) >= int(final_cfg.acquire["unit_cap"]) > 0
    assert final_cfg.acquire["allow_final"] is False
    assert float(final_cfg.prioritize["stop_floor"]) > 0.0


def test_all_three_interest_gate_bypasses_are_blocked(tmp_path, monkeypatch):
    """Blocks all 3 adversarial bypasses simultaneously on a non-culprit AP/Finance approver:
    1) supplier-wide `off_master_account` (person_id='') must NOT count as a 2nd personal contradiction;
    2) sharing BOTH `account` + `address` from the same supplier/payee card must NOT count as own action;
    3) routine AP `Duplicate check overridden by` must NOT count as a non-routine breach."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    ledger = (
        "Entry number,Line,Line ID,Parent line ID,Posting date,Source,Document number,Memo,Account,Debit,Credit,"
        "Preparer,Approver,Status,Company,Company code,Preparer ID,Approver ID\n"
        "E71,1,L-71,L-71,04/01/2025,Accounts Payable,E71,Known Supplier Co inv 701,OFFICE 001,900.00,,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E71,2,L-72,L-72,04/01/2025,Accounts Payable,E71,Known Supplier Co inv 701,AP 001,,900.00,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E72,1,L-73,L-73,04/03/2025,Accounts Payable,E72,Known Supplier Co inv 702,OFFICE 001,900.00,,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E72,2,L-74,L-74,04/03/2025,Accounts Payable,E72,Known Supplier Co inv 702,AP 001,,900.00,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E73,1,L-75,L-75,04/10/2025,Cash Disbursements,E73,AP pymt - Known Supplier Co inv 702,AP 001,900.00,,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
        "E73,2,L-76,L-76,04/10/2025,Cash Disbursements,E73,AP pymt - Known Supplier Co inv 702,CASH 001,,900.00,Ann Clerk,Bob Controller,posted,Example Co,EX1,p-001,p-002\n"
    )
    with gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        dst.write(ledger.encode("utf-8"))
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text(
        json.dumps({"entry_ids": ["E71"], "units": 1, "documents": [
            {"document_id": "doc-pf2", "filename": "personnel_file-p-002.html", "content_type": "text/html"},
            {"document_id": "doc-vm71", "filename": "vendor_master-71.csv", "content_type": "text/csv"},
            {"document_id": "doc-pi71", "filename": "payment_instruction-71.html", "content_type": "text/html"},
            {"document_id": "doc-ap71", "filename": "ap_voucher-71.html", "content_type": "text/html"},
        ], "unavailable": []}) + "\n",
        encoding="utf-8",
    )
    # Bob Controller (p-002) has BOTH account ACCT-999 AND address '10 Routine Ave' matching supplier card/payment,
    # PLUS supplier-wide off_master_account (ACCT-555 vs ACCT-999), PLUS routine Duplicate check overridden by!
    (case / "documents" / "doc-pf2__personnel_file-p-002.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Employee</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "<div class='cell'><div class='lb'>Payroll account</div><div class='vl'>ACCT-999</div></div>"
        "<div class='cell'><div class='lb'>Home address</div><div class='vl'>10 Routine Ave; Tolland</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-vm71__vendor_master-71.csv").write_text(
        "Record,Vendor master\n\nSupplier ID,Name,Remittance account,Registered address\n"
        "supplier-001,Known Supplier Co,ACCT-555,10 Routine Ave; Tolland\n",
        encoding="utf-8",
    )
    (case / "documents" / "doc-pi71__payment_instruction-71.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Supplier</div><div class='vl'>Known Supplier Co</div></div>"
        "<div class='cell'><div class='lb'>Beneficiary account</div><div class='vl'>ACCT-999</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    (case / "documents" / "doc-ap71__ap_voucher-71.html").write_text(
        "<html><body><div class='fx'>"
        "<div class='cell'><div class='lb'>Duplicate check overridden by</div><div class='vl'>Bob Controller (p-002)</div></div>"
        "</div></body></html>",
        encoding="utf-8",
    )
    cfg = load_case_config("practice", S2 / "case.toml")
    run_pipeline("practice", cfg=cfg)
    f = query("SELECT state, components, transaction_ids FROM findings WHERE finding_id = 'counterparty:known supplier co|p-002'")[0]
    assert f["state"] == "STRONG_CANDIDATE"
    assert "knowledge" not in f["components"]
    # Only the second (duplicate) copy E72 + its paired payment E73 are cited; original invoice E71 is excluded!
    assert f["transaction_ids"] == ["E72", "E73"]


def test_s2_detects_stale_policy_mismatch_against_real_practice_policy_htmls(tmp_path, monkeypatch):
    """Tests all 6 mutations against the REAL practice policy HTMLs (which contain CSS `--hw:500` and `60pt` in `<style>`):
    1) Second approval 500 -> 750: error
    2) Receipt required 60 -> 25: error
    3) Payment runs + Friday: error
    4) Payment runs Tue/Thu -> Mon/Wed: error
    5) Goods on shipment -> on delivery: error
    6) Renamed/missing policy file: warning only (does NOT fail S2)."""
    from auditclue.checks import InvariantError

    real_policy_dir = Path(__file__).parents[1] / "data" / "practice" / "records" / "policy"
    if not real_policy_dir.is_dir():
        pytest.skip("data/practice/records/policy not present")

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "final"
    (case / "raw").mkdir(parents=True)
    with open(S2 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S2 / "records", case / "records")
    final_cfg = load_case_config("final")

    def reset_policies():
        if (case / "records" / "policy").exists():
            shutil.rmtree(case / "records" / "policy")
        shutil.copytree(real_policy_dir, case / "records" / "policy")

    # Baseline: unmodified real practice HTMLs pass S0-S2 cleanly
    reset_policies()
    ok_run = run_pipeline("final", ("S0", "S1", "S2"), cfg=final_cfg)
    assert ok_run.manifest["status"] == "ok"

    # 1. Second approval 500 -> 750 (must NOT be fooled by CSS --hw:500!)
    reset_policies()
    exp_p = case / "records" / "policy" / "POL-EXP.html"
    exp_p.write_text(exp_p.read_text(encoding="utf-8").replace("USD 500.00", "USD 750.00"), encoding="utf-8")
    with pytest.raises(InvariantError, match="expense_second_approval_from"):
        run_pipeline("final", ("S2",), cfg=final_cfg)

    # 2. Receipt required 60 -> 25 (must NOT be fooled by CSS 60pt!)
    reset_policies()
    exp_p.write_text(exp_p.read_text(encoding="utf-8").replace("USD 60.00", "USD 25.00"), encoding="utf-8")
    with pytest.raises(InvariantError, match="expense_receipt_required_from"):
        run_pipeline("final", ("S2",), cfg=final_cfg)

    # 3. Payment runs: add Friday ("Tuesday, Thursday and Friday") -> exact day-set mismatch!
    reset_policies()
    pay_p = case / "records" / "policy" / "POL-PAY.html"
    pay_p.write_text(pay_p.read_text(encoding="utf-8").replace("Tuesday and Thursday", "Tuesday, Thursday and Friday"), encoding="utf-8")
    with pytest.raises(InvariantError, match="payment_run_weekdays"):
        run_pipeline("final", ("S2",), cfg=final_cfg)

    # 4. Payment runs: Tue/Thu -> Mon/Wed
    reset_policies()
    pay_p.write_text(pay_p.read_text(encoding="utf-8").replace("Tuesday and Thursday", "Monday and Wednesday"), encoding="utf-8")
    with pytest.raises(InvariantError, match="payment_run_weekdays"):
        run_pipeline("final", ("S2",), cfg=final_cfg)

    # 5. Goods revenue: on shipment -> on delivery
    reset_policies()
    rev_p = case / "records" / "policy" / "POL-REV.html"
    rev_p.write_text(rev_p.read_text(encoding="utf-8").replace("on shipment", "on delivery"), encoding="utf-8")
    with pytest.raises(InvariantError, match="goods_revenue_on_shipment"):
        run_pipeline("final", ("S2",), cfg=final_cfg)

    # 6. Renamed policy file -> warning only, S2 does NOT stop!
    reset_policies()
    exp_p.rename(case / "records" / "policy" / "POL-TRAVEL.html")
    warn_run = run_pipeline("final", ("S2",), cfg=final_cfg)
    assert warn_run.manifest["status"] == "ok"
    s2_checks = {c["name"]: c for c in json.loads((warn_run.path / "S2.summary.json").read_text())["checks"]}
    assert s2_checks["policy_files_present"]["severity"] == "warn" and not s2_checks["policy_files_present"]["ok"]

    # 7. Different section heading wording on Final -> warning only (lists found headings), S2 does NOT stop!
    reset_policies()
    exp_p.write_text(exp_p.read_text(encoding="utf-8").replace("<h3>Second approval from</h3>", "<h3>Dual sign-off threshold</h3>"), encoding="utf-8")
    warn_h_run = run_pipeline("final", ("S2",), cfg=final_cfg)
    assert warn_h_run.manifest["status"] == "ok"
    s2_h_checks = {c["name"]: c for c in json.loads((warn_h_run.path / "S2.summary.json").read_text())["checks"]}
    assert s2_h_checks["policy_headings_recognized"]["severity"] == "warn" and not s2_h_checks["policy_headings_recognized"]["ok"]


def test_run_loop_live_end_to_end_via_pbc_gateway(tmp_path, monkeypatch):
    """End-to-end verification of `run_loop(..., live=True)` through the real `PbcGateway` + `s5_acquire`."""
    import functools
    import hashlib
    import httpx
    from auditclue import s5_acquire
    from auditclue.config import Settings
    from auditclue.pbc import PbcGateway

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    with open(S2 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S2 / "records", case / "records")
    (case / "state").mkdir()
    (case / "documents").mkdir()
    (case / "state" / "pbc.jsonl").write_text("", encoding="utf-8")

    doc_html = b"<html><body><div class='fx'><div class='cell'><div class='lb'>Note</div><div class='vl'>ok</div></div></div></body></html>"
    doc_sha = hashlib.sha256(doc_html).hexdigest()
    sent_batches: list[list[str]] = []

    def mock_api(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pbc"):
            ids = json.loads(request.content)["transaction_ids"]
            sent_batches.append(ids)
            docs = [{
                "document_id": f"doc-live-{eid}",
                "filename": f"journal_voucher-{eid}.html",
                "content_type": "text/html",
                "bytes": len(doc_html),
                "sha256": doc_sha,
                "download_path": f"/api/practice/documents/doc-live-{eid}",
            } for eid in ids]
            return httpx.Response(200, json={
                "request_id": "r-live", "dataset": "practice", "dataset_version": "v1", "status": "ready",
                "resolved_scope": {"sources": [], "transaction_ids": ids},
                "documents": docs, "unavailable": [], "usage": {},
                "metered": {"transaction_units": len(ids), "question_documents": 0},
            })
        return httpx.Response(200, content=doc_html, headers={"X-Content-SHA256": doc_sha})

    monkeypatch.setattr(s5_acquire, "load_settings", lambda: Settings(token="tok", gemini_keys=[], base_url="https://pbc.test"))
    monkeypatch.setattr(s5_acquire, "PbcGateway", functools.partial(PbcGateway, transport=httpx.MockTransport(mock_api)))

    base_cfg = load_case_config("practice", S2 / "case.toml")
    live_cfg = base_cfg.model_copy(update={"acquire": {**base_cfg.acquire, "unit_cap": 4, "total_unit_cap": 4}})
    loop_run, history = run_loop("practice", rounds=5, batch_size=2, max_dry_rounds=3, cfg=live_cfg, live=True)
    assert loop_run.manifest["status"] == "ok"
    summary = json.loads((loop_run.path / "loop.summary.json").read_text())
    assert summary["total_units_spent"] == 4
    assert summary["stop_reason"] == "budget_cap"
    assert len(sent_batches) == 4  # 4 unique entries bought 1 per call, downloaded, parsed in S6, verified in S7!
    assert (case / "state" / "pbc.jsonl").is_file()
