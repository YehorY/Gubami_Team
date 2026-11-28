"""Read-only HTTP API over run folders: manifests, stage summaries and previews of exported tables.

It never runs stages and never calls the metered PBC API; start runs with `python -m auditclue.run pipeline`.
Serve with `python -m auditclue.run serve` (binds to 127.0.0.1 by default).
"""

import json

import chdb
from fastapi import FastAPI, HTTPException, Query

from auditclue.config import DATASETS
from auditclue.runs import list_runs, load_run, load_summary, run_dir
from auditclue.sql import quote

app = FastAPI(title="Audit Clue", description="Read-only view of pipeline runs.")


def _dataset(dataset: str) -> str:
    if dataset not in DATASETS:
        raise HTTPException(404, f"unknown dataset {dataset!r}")
    return dataset


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/datasets/{dataset}/runs")
def runs(dataset: str) -> list[dict]:
    return list_runs(_dataset(dataset))


@app.get("/datasets/{dataset}/runs/{run_id}")
def run(dataset: str, run_id: str) -> dict:
    try:
        return load_run(_dataset(dataset), run_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None


@app.get("/datasets/{dataset}/runs/{run_id}/stages/{stage}")
def stage(dataset: str, run_id: str, stage: str) -> dict:
    try:
        return load_summary(_dataset(dataset), run_id, stage)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None


@app.get("/datasets/{dataset}/runs/{run_id}/stages/{stage}/tables/{table}")
def table(dataset: str, run_id: str, stage: str, table: str, limit: int = Query(50, ge=1, le=1000)) -> dict:
    """The first `limit` rows of a table the stage exported (only names listed in its summary)."""
    try:
        exported = load_summary(_dataset(dataset), run_id, stage).get("exported", [])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    name = f"{stage}.{table}.parquet"
    if name not in exported:
        raise HTTPException(404, f"stage {stage} exported no table {table!r}; exported: {exported}")
    path = run_dir(dataset, run_id) / name
    data = chdb.query(
        f"SELECT * FROM file({quote(str(path))}, Parquet) LIMIT {int(limit)} "
        "SETTINGS output_format_json_quote_64bit_integers = 0, output_format_json_quote_decimals = 0",
        "JSONEachRow",
    ).data()
    rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    return {"table": table, "stage": stage, "run_id": run_id, "rows": rows, "limit": limit}
