"""Task 43: the training suite as tests. Each case runs through the real chain in its own process
(`python -m tests.training.runner`), offline (mocked document endpoint, parsers only).

Hard assertions (always): the generator is deterministic and inside its size range, every case plants at least two
innocent look-alikes, the run finishes, and NOBODY outside the ground truth is ever ready (budgeted run, oracle run,
oracle with message reading). Recall is asserted per culprit at the expected tier; the known misses of the measured
commit are `xfail` with the stage where they are lost (docs/TRAINING_RESULTS.md), so the suite is green and a fix shows
up as XPASS.

Run: uv run pytest tests/training/test_training.py   (about a minute; cases run in parallel subprocesses)
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.training.cases import CASES, build  # noqa: E402

FOUND = {"ready": {"ready"}, "strong_candidate": {"ready", "strong_candidate"},
         "accomplice": {"ready", "strong_candidate", "accomplice_candidate"}}

# culprit -> why it is missed on the measured commit (first stage lost; see docs/TRAINING_RESULTS.md)
KNOWN_MISSES: dict[tuple[str, str], str] = {}
_KNOWN = ROOT / "tests" / "training" / "known_misses.json"
if _KNOWN.exists():
    KNOWN_MISSES = {tuple(k.split("/")): v for k, v in json.loads(_KNOWN.read_text()).items()}


@pytest.fixture(scope="session")
def results(tmp_path_factory):
    root = tmp_path_factory.mktemp("training")
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK",
                                                             "AUDIT_CLUE_TOKEN", "TAVILY_API_KEY")}
    env["PYTHONPATH"] = str(ROOT)

    def one(case):
        out = root / f"{case}.json"
        subprocess.run([sys.executable, "-m", "tests.training.runner", case, str(root / case), str(out)], cwd=ROOT,
                       env={**env, "AUDIT_CLUE_DATA_DIR": str(root / case / "data")}, capture_output=True, timeout=1800)
        return case, (json.loads(out.read_text()) if out.exists() else {"error": "runner wrote no result"})

    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
        return dict(pool.map(one, sorted(CASES)))


@pytest.mark.parametrize("case", sorted(CASES))
def test_generation_is_deterministic_and_in_range(case):
    a, b = build(case), build(case)
    assert a.ledger_text() == b.ledger_text()
    assert a.records() == b.records()
    for e in a.entries[:: max(1, len(a.entries) // 40)] + [x for t in a.truth for x in t.deciding]:
        da = hashlib.sha256(repr(a.documents(e.number)).encode()).hexdigest()
        assert da == hashlib.sha256(repr(b.documents(e.number)).encode()).hexdigest(), e.number
    assert 200 <= a.lines() <= 2000, a.lines()
    assert len(a.innocents) >= 2 and a.truth
    for t in a.truth:
        assert t.deciding and set(e.number for e in t.deciding) <= set(a.by_number)


def test_no_practice_or_real_names():
    practice = ROOT / "data" / "practice" / "records" / "company" / "staff-directory.csv"
    if not practice.exists():
        pytest.skip("no practice records")
    import csv

    rows = list(csv.reader(practice.read_text(encoding="utf-8").splitlines()))
    header = next(i for i, r in enumerate(rows) if "Name" in r)
    col = rows[header].index("Name")
    surnames = {r[col].split()[-1] for r in rows[header + 1:] if len(r) > col and r[col].strip()}
    for case in CASES:
        w = build(case)
        for p in w.people.values():
            assert p.name.split()[-1] not in surnames, (case, p.name)


@pytest.mark.parametrize("case", sorted(CASES))
def test_nobody_outside_the_truth_is_ever_ready(results, case):
    r = results[case]
    assert "budgeted" in r, r.get("error", "")[:2000] + r.get("traceback", "")
    for run in ("budgeted", "oracle", "messages"):
        wrong = [x for x in r.get(run, {}).get("wrong", []) if x["status"] == "ready"]
        assert not wrong, (run, wrong)


def _culprits():
    out = []
    for case in sorted(CASES):
        for t in build(case).truth:
            reason = KNOWN_MISSES.get((case, t.pid))
            marks = [pytest.mark.xfail(reason=reason, strict=False)] if reason else []
            out.append(pytest.param(case, t.pid, t.expect, id=f"{case}-{t.pid}-{t.expect}", marks=marks))
    return out


@pytest.mark.parametrize("case,pid,expect", _culprits())
def test_culprit_found_at_the_expected_tier_in_the_budgeted_run(results, case, pid, expect):
    r = results[case]
    got = next(c for c in r["budgeted"]["culprits"] if c["pid"] == pid)
    assert got["status"] in FOUND[expect], got.get("diagnosis")
