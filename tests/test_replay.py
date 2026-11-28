"""Unit tests for the offline virtual-zero replay simulator (`auditclue.replay`)."""

import gzip
import shutil
from pathlib import Path

from auditclue.case_config import load_case_config
from auditclue.replay import replay

S2 = Path(__file__).parent / "fixtures" / "s2"


def _make_source_case(tmp_path: Path) -> Path:
    root = tmp_path / "source_data"
    case = root / "practice"
    (case / "raw").mkdir(parents=True)
    with open(S2 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S2 / "records", case / "records")
    shutil.copytree(S2 / "state", case / "state")
    shutil.copytree(S2 / "documents", case / "documents")
    return root


def test_replay_from_virtual_zero_discovers_culprits_without_mutating_source(tmp_path, monkeypatch):
    # Even with a dummy GEMINI_API_KEY in env, replay MUST stay strictly offline and never call the network.
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key-must-never-be-called")
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    src_root = _make_source_case(tmp_path)
    pbc_before = (src_root / "practice" / "state" / "pbc.jsonl").read_text(encoding="utf-8")
    cfg = load_case_config("practice", S2 / "case.toml")

    report = replay(
        "practice",
        rounds=5,
        batch_size=2,
        unit_cap=10,
        max_dry_rounds=2,
        mode="cached_only",
        source_data_dir=src_root,
        cfg=cfg,
        known_culprits={"p-002"},
    )
    assert report["oracle_entries"] == 4
    assert 1 <= report["total_units_spent"] <= 4
    assert report["max_buys_per_subject"] <= 2
    # p-005 in the S2 fixture has passive interest links with no own action -> STRONG_CANDIDATE (not READY)
    assert set(report["ready_persons"]) == {"p-002"}
    assert report["evaluation"]["precision"] == 1.0
    assert report["evaluation"]["recall"] == 1.0
    assert report["first_discovery_units"]["p-002"] <= report["total_units_spent"]
    # Source dataset must remain completely untouched
    assert (src_root / "practice" / "state" / "pbc.jsonl").read_text(encoding="utf-8") == pbc_before


def test_replay_precision_is_none_when_no_ready_findings(tmp_path, monkeypatch):
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    src_root = _make_source_case(tmp_path)
    # Empty oracle -> zero documents bought -> zero ready_persons -> precision must be None (not 1.0)
    (src_root / "practice" / "state" / "pbc.jsonl").write_text("", encoding="utf-8")
    cfg = load_case_config("practice", S2 / "case.toml")
    report = replay(
        "practice",
        rounds=2,
        batch_size=2,
        unit_cap=5,
        mode="cached_only",
        source_data_dir=src_root,
        cfg=cfg,
        known_culprits={"p-002"},
    )
    assert report["ready_persons"] == []
    assert report["evaluation"]["precision"] is None
    assert report["evaluation"]["recall"] == 0.0


def test_replay_full_mode_reports_cache_misses_and_respects_cap(tmp_path, monkeypatch):
    monkeypatch.delenv("AUDIT_CLUE_ENV_FILE", raising=False)
    src_root = _make_source_case(tmp_path)
    cfg = load_case_config("practice", S2 / "case.toml")

    report = replay(
        "practice",
        rounds=3,
        batch_size=2,
        unit_cap=2,
        mode="full",
        source_data_dir=src_root,
        cfg=cfg,
    )
    assert report["total_units_spent"] <= 2
    assert report["stop_reason"] in ("budget_cap", "cache_exhausted", "no_open_units", "dry_rounds_limit", "max_rounds")
    assert any(r.get("cache_misses") for r in report["rounds"]) or report["total_units_spent"] > 0
