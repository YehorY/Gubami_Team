"""Run folders: one per pipeline run, under `data/<dataset>/runs/<run_id>/`.

    manifest.json        run id, dataset, git commit, case-config hash, stages, status, timings
    S0.summary.json      per stage: status, metrics, checks, exported tables
    S1.summary.json
    S1.subjects.parquet  tables a stage exports, readable with chdb/duckdb/pandas

Summaries are what `diff` compares; Parquet files are what `inspect` and the API read.
"""

import json
import re
import secrets
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from chdb import session as chs

from auditclue.config import REPO_ROOT, case_dir
from auditclue.sql import ident

RUN_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")
STAGE = re.compile(r"^(?:R\d+\.)?S[0-9]$")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=5
        )
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "") if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def runs_dir(dataset: str) -> Path:
    path = case_dir(dataset) / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def run_dir(dataset: str, run_id: str) -> Path:
    if not RUN_ID.match(run_id):
        raise ValueError(f"invalid run id {run_id!r}")
    return runs_dir(dataset) / run_id


def _write_json(path: Path, data: dict) -> None:
    partial = path.with_name(path.name + ".part")
    partial.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    partial.replace(path)


class Run:
    def __init__(self, dataset: str, config_hash: str, stages: list[str]):
        self.dataset = dataset
        self.run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2)
        self.path = run_dir(dataset, self.run_id)
        self.path.mkdir()
        self.manifest = {
            "run_id": self.run_id,
            "dataset": dataset,
            "git_commit": _git_commit(),
            "case_config_hash": config_hash,
            "stages_requested": stages,
            "stages_done": [],
            "status": "running",
            "started_at": _now(),
            "finished_at": None,
            "error": None,
        }
        self._save_manifest()

    def _save_manifest(self) -> None:
        _write_json(self.path / "manifest.json", self.manifest)

    def write_summary(self, stage: str, summary: dict, *, prefix: str = "") -> None:
        label = f"{prefix}{stage}"
        _write_json(self.path / f"{label}.summary.json", {"stage": label, **summary})
        if not prefix and summary.get("status") == "ok" and stage not in self.manifest["stages_done"]:
            self.manifest["stages_done"].append(stage)
            self._save_manifest()

    def export_table(self, db: chs.Session, stage: str, table: str, *, prefix: str = "") -> str:
        """Write `table` to `<prefix><stage>.<table>.parquet` and return the file name."""
        name = f"{prefix}{stage}.{table}.parquet"
        data = db.query(f"SELECT * FROM {ident(table)}", "Parquet").bytes()
        partial = self.path / (name + ".part")
        partial.write_bytes(data)
        partial.replace(self.path / name)
        return name

    def finish(self, status: str, error: str | None = None) -> None:
        self.manifest.update(status=status, error=error, finished_at=_now())
        self._save_manifest()


def list_runs(dataset: str) -> list[dict]:
    """Manifests of all runs of `dataset`, newest first."""
    manifests = []
    for path in sorted(runs_dir(dataset).iterdir(), reverse=True):
        manifest = path / "manifest.json"
        if path.is_dir() and RUN_ID.match(path.name) and manifest.is_file():
            manifests.append(json.loads(manifest.read_text(encoding="utf-8")))
    return manifests


def load_summary(dataset: str, run_id: str, stage: str) -> dict:
    if not STAGE.match(stage):
        raise ValueError(f"invalid stage {stage!r}")
    path = run_dir(dataset, run_id) / f"{stage}.summary.json"
    if not path.is_file():
        raise FileNotFoundError(f"no summary for stage {stage} in run {run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_run(dataset: str, run_id: str) -> dict:
    path = run_dir(dataset, run_id)
    manifest_path = path / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"run {run_id} not found")
    summaries = {
        p.name.split(".")[0]: json.loads(p.read_text(encoding="utf-8")) for p in sorted(path.glob("S*.summary.json"))
    }
    return {"manifest": json.loads(manifest_path.read_text(encoding="utf-8")), "summaries": summaries}
