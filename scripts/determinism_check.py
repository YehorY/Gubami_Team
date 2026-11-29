"""Determinism harness (task 20): the offline pipeline must give byte-identical output for any PYTHONHASHSEED.

    uv run python scripts/determinism_check.py practice [--seeds 0 1 2 12345 random]
    uv run python scripts/determinism_check.py mini

`practice` copies data/practice to a NEW scratch directory per seed (the repo copy is only read) and runs
leads -> cross-checks -> cases -> accusation payloads -> adapter export there, offline: unit cap 0, dry run,
no LLM, and an HTTP transport that refuses every request. `mini` does the same on the synthetic mini case of
tests/minicase.py (the test_adapter run: a fake PBC and a fake LLM in process, nothing leaves the machine).
Each run is a separate process with its own PYTHONHASHSEED; every stage is dumped as canonical JSON and the
dumps are compared stage by stage. Exit status 1 when any stage differs.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 # runs this same script with sys.executable
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STAGES = ("leads", "facts", "mismatches", "cases", "payloads", "fingerprints", "snapshot")
DEFAULT_SEEDS = ("0", "1", "2", "12345", "random")


def _plain(value):
    """JSON-ready value; sets (unordered in memory) are sorted, every list keeps its order."""
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(mode="python"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _plain(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True, default=str))
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _canonical(value) -> str:
    return json.dumps(_plain(value), sort_keys=True, ensure_ascii=False, indent=1, default=str)


def _refuse_all(request):  # noqa: ANN001
    raise RuntimeError(f"determinism check: network call refused: {request.method} {request.url}")


def _dump(inv, out: Path, payloads_of) -> None:
    from auditclue import accuse, adapter

    built = payloads_of(inv)
    export_dir = out / "export"
    adapter.export(inv, export_dir)
    snapshot = json.loads((export_dir / "snapshot.json").read_text(encoding="utf-8"))
    run_id = snapshot.pop("run_id", None)
    snapshot.pop("generated_at", None)
    snapshot.get("stage0", {}).pop("timings_seconds", None)  # clock values of the last prepare, like generated_at
    for alert in snapshot.get("alerts") or []:  # task 64: clock values, like generated_at
        alert.pop("raised_at", None)
        alert.pop("acked_at", None)
    for note in snapshot.get("notes") or []:
        note.pop("at", None)
    text = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    if run_id:
        text = text.replace(run_id, "<run_id>")  # a clock value chosen once per run directory
    stages = {
        "leads": inv.leads,
        "facts": inv.facts,
        "mismatches": inv.mismatches,
        "cases": inv.cases,
        "payloads": [payload for _, payload in built],
        "fingerprints": [{"person_id": cases[0].person_id, "status": cases[0].status,
                          "fingerprint": accuse.preview_record(cases[0], payload, cases[1:])["fingerprint"]}
                         for cases, payload in built],
        "snapshot": json.loads(text),
    }
    for name, value in stages.items():
        (out / f"{name}.json").write_text(_canonical(value) + "\n", encoding="utf-8")


def worker_practice(data_dir: Path, out: Path) -> None:
    import httpx

    os.environ["AUDIT_CLUE_DATA_DIR"] = str(data_dir)
    from auditclue.config import Settings
    from auditclue.loop import Investigation
    from auditclue.run import ready_payloads

    settings = Settings(token="", gemini_keys=[], base_url="https://offline.invalid")  # nosec B106 # empty: offline run
    inv = Investigation("practice", settings, unit_cap=0, dry_run=True, transport=httpx.MockTransport(_refuse_all))
    try:
        inv.prepare()
        _dump(inv, out, lambda i: ready_payloads(i))
    finally:
        inv.close()


def _mini_imports():
    sys.path.insert(0, str(REPO / "tests"))
    import minicase  # noqa: F401
    import test_loop

    return minicase, test_loop


def build_mini(data_dir: Path) -> None:
    """Write and ingest the mini case (with the claim entry the adapter tests add) under data_dir."""
    os.environ["AUDIT_CLUE_DATA_DIR"] = str(data_dir)
    minicase, test_loop = _mini_imports()
    from auditclue.ingest import ingest, open_db

    minicase.write_case(data_dir)
    ingest("practice")
    db = open_db("practice")
    try:
        for sql in minicase.insert_entries(test_loop._claim_entry):
            db.query(sql)
    finally:
        db.close()


def worker_mini(data_dir: Path, out: Path) -> None:
    import httpx

    os.environ["AUDIT_CLUE_DATA_DIR"] = str(data_dir)
    minicase, test_loop = _mini_imports()
    from auditclue.loop import Investigation
    from auditclue.run import ready_payloads

    pbc = test_loop.FakePbc()
    inv = Investigation("practice", test_loop.SETTINGS, unit_cap=20, transport=httpx.MockTransport(pbc.handler),
                        extra_leads=[test_loop.CLAIM_LEAD], llm=test_loop.FakeLlm())
    try:
        inv.prepare()
        inv.run()
        _dump(inv, out, lambda i: ready_payloads(i))
    finally:
        inv.close()


def _subprocess(args: list[str], seed: str, log: Path) -> None:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    env.pop("AUDIT_CLUE_DATA_DIR", None)
    with log.open("w", encoding="utf-8") as f:
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *args], cwd=REPO, env=env,  # nosec B603
                              stdout=f, stderr=subprocess.STDOUT)
    if done.returncode:
        raise SystemExit(f"worker failed (PYTHONHASHSEED={seed}); see {log}:\n{log.read_text()[-3000:]}")


def _copytree(source: Path, target: Path) -> None:
    shutil.copytree(source, target, symlinks=True)


def compare(runs: dict[str, Path]) -> dict[str, bool]:
    """Stage -> identical across every run (byte for byte)."""
    result = {}
    for stage in STAGES:
        digests = {seed: hashlib.sha256((path / f"{stage}.json").read_bytes()).hexdigest()
                   for seed, path in runs.items()}
        result[stage] = len(set(digests.values())) == 1
    return result


def first_difference(a: Path, b: Path, stage: str, context: int = 2) -> str:
    left = (a / f"{stage}.json").read_text(encoding="utf-8").splitlines()
    right = (b / f"{stage}.json").read_text(encoding="utf-8").splitlines()
    for i, (x, y) in enumerate(zip(left, right)):
        if x != y:
            lo = max(0, i - context)
            return "\n".join([f"line {i + 1}:", *(f"  - {s[:220]}" for s in left[lo:i + 1]),
                              *(f"  + {s[:220]}" for s in right[lo:i + 1])])
    return f"lengths differ: {len(left)} vs {len(right)} lines"


def check(case: str, seeds: list[str], scratch: Path, source: Path | None = None,
          jobs: int = 1) -> tuple[dict[str, bool], dict]:
    from concurrent.futures import ThreadPoolExecutor

    scratch.mkdir(parents=True, exist_ok=True)
    runs: dict[str, Path] = {}
    if case == "mini":
        base = scratch / "mini-base"
        _subprocess(["build-mini", str(base)], "0", scratch / "build-mini.log")
    for seed in seeds:
        data = scratch / f"data-{seed}"
        out = scratch / f"out-{seed}"
        out.mkdir(parents=True, exist_ok=True)
        if case == "mini":
            _copytree(base, data)
        else:
            (data / "practice").parent.mkdir(parents=True, exist_ok=True)
            _copytree(source, data / "practice")
        runs[seed] = out
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:  # one process per seed, each on its own copy
        for done in [pool.submit(_subprocess, [f"worker-{case}", str(scratch / f"data-{seed}"), str(runs[seed])], seed,
                                 scratch / f"run-{seed}.log") for seed in seeds]:
            done.result()
    same = compare(runs)
    first = runs[seeds[0]]
    details = {stage: {seed: first_difference(first, path, stage) for seed, path in runs.items()
                       if (path / f"{stage}.json").read_bytes() != (first / f"{stage}.json").read_bytes()}
               for stage, ok in same.items() if not ok}
    fingerprints = json.loads((first / "fingerprints.json").read_text(encoding="utf-8"))
    return same, {"details": details, "fingerprints": fingerprints, "runs": {k: str(v) for k, v in runs.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["practice", "mini", "worker-practice", "worker-mini", "build-mini"])
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--seeds", nargs="+", default=list(DEFAULT_SEEDS))
    parser.add_argument("--scratch", type=Path, help="a new directory for the copies (default: a fresh temp dir)")
    parser.add_argument("--source", type=Path, default=REPO / "data" / "practice", help="the practice case to copy")
    parser.add_argument("--jobs", type=int, default=1, help="seeds run in parallel (each its own process and copy)")
    args = parser.parse_args(argv)
    if args.mode == "worker-practice":
        worker_practice(*args.paths)
        return 0
    if args.mode == "worker-mini":
        worker_mini(*args.paths)
        return 0
    if args.mode == "build-mini":
        build_mini(*args.paths)
        return 0
    if args.scratch is not None and args.scratch.exists() and any(args.scratch.iterdir()):
        raise SystemExit(f"{args.scratch} is not empty: the check runs on a new copy only")
    scratch = args.scratch or Path(tempfile.mkdtemp(prefix="determinism_"))
    same, info = check(args.mode, args.seeds, scratch, source=args.source, jobs=args.jobs)
    for stage, ok in same.items():
        print(f"{stage:13} identical: {'yes' if ok else 'NO'}")
    for stage, diffs in info["details"].items():
        for seed, text in diffs.items():
            print(f"--- {stage}: seed {args.seeds[0]} vs {seed}\n{text}")
    for row in info["fingerprints"]:
        print(f"fingerprint {row['person_id']} {row['status']} {row['fingerprint']}")
    print(f"scratch: {scratch}")
    return 0 if all(same.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
