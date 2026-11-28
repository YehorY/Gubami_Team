"""Task 20: same inputs give byte-identical leads, mismatches, cases, payloads, fingerprints and snapshot for any
PYTHONHASHSEED. Each seed runs the pipeline in its own process (scripts/determinism_check.py) on the mini case."""

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("determinism_check", REPO / "scripts" / "determinism_check.py")
determinism_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(determinism_check)


def test_every_stage_is_identical_for_every_hash_seed(tmp_path):
    seeds = ["0", "1", "2", "12345", "random"]
    same, info = determinism_check.check("mini", seeds, tmp_path / "scratch")
    assert all(same.values()), {stage: diffs for stage, diffs in info["details"].items()}
    assert info["fingerprints"], "the mini case has a sendable accusation to fingerprint"


def test_the_canonical_dump_sorts_sets_and_keeps_list_order():
    dump = determinism_check._canonical({"b": [3, 1], "a": {"y", "x"}})
    assert dump == '{\n "a": [\n  "x",\n  "y"\n ],\n "b": [\n  3,\n  1\n ]\n}'
