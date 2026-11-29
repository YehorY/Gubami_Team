# ClickHouse (embedded chDB)

Part of the [tools hub](../TOOLS.md). The long version, with the schema and quoted queries, is
[docs/CLICKHOUSE.md](../CLICKHOUSE.md). This page adds what changed since and how to check it in a few minutes.

## What we use it for

Each case lives in its own embedded ClickHouse database: a directory, `data/<dataset>/db/`, opened in process.
Every free step of the investigation is SQL against it: the lead finders, the people graph, part of the
cross-checks and the opening report. Nothing is sent to a server.

## Where it runs

- `auditclue/ingest.py`: `ingest` loads `ledger.csv.gz` and every records CSV. `_check_ledger` validates the
  file in one pass, `_load_ledger` fills `ledger_lines`, and `_build_entries` builds `entries` inside ClickHouse.
- `auditclue/leads/__init__.py`: `_prepare` builds the shared temporary tables. The finders in
  `auditclue/leads/*.py` (duplicate payment, split under limit, fast payment, payroll outliers, expense claims and
  others) read them.
- `auditclue/people.py`, `auditclue/crosschecks/`, `auditclue/opening.py`: the people graph, ledger cross-checks and
  the opening report.
- `auditclue/chlog.py`: `JournaledSession` writes every query to `data/<dataset>/state/clickhouse_queries.jsonl`.
  `report` prints the summary and `engine_view` builds the API's view of it.
- CLI: `uv run python -m auditclue.run clickhouse <dataset>`. API: `GET /engine` (`auditclue/api.py`).
  MCP: the `engine` tool (`auditclue/mcp_server.py`).

## Why it is in the core path

The selector decides what to buy from the finders' output, so without the database there are no leads and
no reasons for a request. The loop holds the database for the whole run. The views (`status`, `GET /operator`,
`GET /engine`) read files, never the database, because chDB allows one process per database directory.

## The rules we built around it

- **Embedded on purpose.** The ledger, staff list and documents are the audited company's data. They stay on
  the auditor's machine: no server, no port, no cloud service.
- **Hostile headers.** A ledger header reaches SQL only as a quoted identifier (`ingest._ident`), and a cell value
  only as a string literal (`ingest._quote`). See [security.md](security.md) for the SQL injection we closed there.
- **Fail loudly on a malformed file.** One `SELECT` counts the bad values per numeric column and keeps five
  samples. A wrong layout stops the ingest with examples (`IngestStop`), and `state/ingest_stop.json` holds the
  candidate settings.
- **Query journal.** Every query gets its caller, milliseconds, rows and bytes read. The pipeline never reads the
  journal, so results cannot depend on it. `AUDIT_CLUE_QUERY_LOG=0` turns it off.

## See it yourself

These commands work offline on the practice data in a fresh clone. They need no key. Use a scratch copy so the
repository's `data/` stays as it is:

```bash
uv sync
export AUDIT_CLUE_DATA_DIR=/tmp/ac-data && mkdir -p "$AUDIT_CLUE_DATA_DIR" && cp -r data/practice "$AUDIT_CLUE_DATA_DIR/"
uv run python -m auditclue.run ingest practice
uv run python -m auditclue.run leads practice | tail -1
uv run python -m auditclue.run clickhouse practice
```

Output on 29 Nov (HEAD `058bf3c`, trimmed):

```
signs: debit_credit_columns - 45165 of 45165 entries balance
ledger_lines 107930
entries 45165
...
127 leads
engine   ClickHouse (chDB embedded), version 25.8.2.1
table                   engine              rows     on disk
entries                 MergeTree         45,165     1.5 MiB
ledger_lines            MergeTree        107,930     3.2 MiB
journal  .../practice/state/clickhouse_queries.jsonl: 233 queries, 7.25 s, 7,156,273 rows read from storage, 0 failed
slowest 10 queries:
       761.9 ms        2 rows  leads:source_roles  WITH cp_parties AS ( SELECT party_id, ...
```

With the API server running (see [OPERATING.md](../OPERATING.md)), `curl -s http://127.0.0.1:8000/engine` returns
the same as JSON. The board's engine panel shows it.

## Measured

| What | Number | Where measured |
|---|---|---|
| Ingest, practice (107,930 lines) | 3.7 s wall | the commands above, on a scratch copy of a clean HEAD checkout, 29 Nov |
| `leads`, practice | 10.2 s wall, 127 leads | same run |
| Ingest + leads inside ClickHouse | 233 queries, 7.25 s, 7.16 million rows read | same run, query journal |
| Ingest, 1,079,300-line synthetic ledger | 10.5 s wall | [docs/CLICKHOUSE.md](../CLICKHOUSE.md), 28 Nov |
| `leads` at 1M lines | 166 queries, 39.9 s inside ClickHouse, 6 min 12 s wall | [docs/CLICKHOUSE.md](../CLICKHOUSE.md), 28 Nov (before the speed work below) |
| One loop batch at 1M lines | 245.3 s before, 89.8 s after the speed work | Task 45 measurement, 28 Nov |

The 1M ledger is `scripts/make_synthetic_ledger.py` output: the practice company cloned nine times. It is not
the Final data.

## What is new since docs/CLICKHOUSE.md

- `GET /operator` and `run status` read `state/loop.json`, `alerts.jsonl` and the export, never the database, so an
  agent can poll while the loop holds it (`auditclue/status.py`).
- `run ingest` prints the fiscal calendar it found (`fiscal calendar: fiscal year starts in January ...`).
- The MCP `ingest`, `opening` and `plan` tools refuse while a loop is alive, because the loop holds the database.

## Limits and what we would do next

- At 1M lines most of the batch time is Python turning rows into cases, not ClickHouse. The next step would be
  moving more of `cases` into SQL.
- Nothing has run on real 1M-line company data. The only 1M measurements are on the synthetic clone.
- One process per database: the CLI commands that open it (`cases`, `accuse`, `export`) refuse while the loop
  runs. Use the loop's views (`out/<dataset>/cases.txt`, `payloads.json`, `plan.txt`) instead.
