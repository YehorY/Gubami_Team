# Audit Clue: an investigation tool for an auditor

Built at the Big Berlin Hack (Cortea track "Audit Clue").

Trailer (practice data; the phone code in it is staged): [two minutes](trailer/video/audit-clue-noir-practice-720p.mp4), [one minute](trailer/video/audit-clue-noir-practice-60s-720p.mp4).

**What it does.** It reads a company's ledger and free records, decides which few ledger entries are worth paying
to see the paperwork for, and reads the documents that come back. It names a person only when the documents show
what they did, what they gained and that they knew, and it writes the accusation with the entries and documents
that prove it. A human auditor reviews every finding and approves it with a second factor before anything is sent.

## The idea

- **A request is made only when a free signal says which open question its documents would settle.** Every
  planned request carries its target, the free signals behind it, the document kinds expected and the element it
  would settle (contradiction, benefit or knowledge) for which hypothesis. A request with no such reason is not
  planned (`auditclue/selector.py`).
- **A person is accused only when documents show a contradiction, the person's own benefit and their knowledge.**
  Each of the three must rest on established facts tied to the scheme's entries; preparing an entry, approving
  it, or holding an account that was paid is never enough on its own (`auditclue/gate.py`,
  `auditclue/gate_counters.py` for the facts that clear a look-alike).
- **A human approves every accusation with a second factor.** The approval is bound to a SHA-256 fingerprint of
  the exact payload; the sender rebuilds the payload and sends it only if the fingerprint still matches
  (`auditclue/api.py`, `auditclue/accuse.py`).

## Pipeline

```
 ledger.csv.gz + records.zip (free)
        |
   ingest ──> chDB database (data/<dataset>/)                      auditclue/ingest.py
        |
   leads ───> free SQL finders: who, which entries, how strong     auditclue/leads/
        |
   plan ────> selector: one entry per open question, with reason   auditclue/selector.py
        |
   run ─────> loop:  request (metered) ─> read (parser + Gemini)   auditclue/pbc.py, reader*.py
        |            ─> cross-checks ─> case files + gate           auditclue/crosschecks/, cases.py, gate.py
        |            ─> export snapshot.json + run.jsonl            auditclue/adapter.py
        |
   api + web ─> auditor reviews findings and documents             auditclue/api.py, web/
        |
   approve ──> review ─> SMS code (Vonage Verify) ─> authorise     auditclue/api.py
        |
   send ────> rebuild payload, compare fingerprint, POST           auditclue/accuse.py, auditclue/run.py
```

## How to run

Python 3.12 with [uv](https://docs.astral.sh/uv/); the web UI needs Node and pnpm. Secrets go in `.env` at the
repo root (`AUDIT_CLUE_TOKEN`, `GEMINI_API_KEY`, optionally `GEMINI_API_KEY_FALLBACK`, `TAVILY_API_KEY`,
`VONAGE_API_KEY`, `VONAGE_API_SECRET`, `VONAGE_VERIFY_TO`; see `auditclue/config.py`).

```bash
uv sync
# first put the downloads in data/practice/raw/ as ledger.csv.gz and records.zip
uv run python -m auditclue.run ingest practice
uv run python -m auditclue.run leads practice          # free
uv run python -m auditclue.run plan practice --n 30    # what would be requested, and why; requests nothing
uv run python -m auditclue.run run practice --unit-cap 50 --batch 10   # metered; writes out/practice/
AUDITCLUE_UI_TOKEN=<16+ characters> uv run python -m auditclue.api --run-dir out/practice --dataset practice   # http://127.0.0.1:8000; --no-auth for local use without a token
(cd web && pnpm install && pnpm dev)                   # open http://localhost:3000/?api=http://127.0.0.1:8000
# review and approve in the UI, then:
uv run python -m auditclue.run accuse practice --send --approvals out/practice/approvals.jsonl
```

`accuse` without `--send` only prints the payloads. On the `final` dataset every metered command also needs
`--allow-final`, sending needs `--allow-final --confirm`, and the API server should run with `--twofa vonage`
(the default `offline` mode is not a second factor, and the sender refuses such an approval on `final` unless
`--accept-offline-approval` is given). The operator's timetable for the final run is `RUNBOOK.md`.

Tests: `uv run pytest tests/test_<area>.py` (run test files as separate processes; chDB does not like the whole
suite in one process).

## Practice result, stated honestly

- **Six of six culprits found**, each confirmed by the organiser's practice oracle.
- **Three of the six were first found by manual document sweeps** (buying the payee files of payees that are on no
  supplier, customer or staff list), not by a ledger finder. That sweep is now part of the tool as a payee list
  bought only within an explicit budget (`sweep_candidates` in `auditclue/leads/unregistered_payee.py`, tier T4 in
  `auditclue/selector.py`), and the gate now makes exactly those six people ready from the documents held.
- **Earlier test accusations were wrong** (the oracle counts seven), and they shaped the rules: holding the
  account that was paid, structuring under a limit without a contradicting document, self-approval under a valid
  delegation and passing a target narrowly are now treated as innocent look-alikes unless documents show more.
- Practice units do not count; the document cache behind this result was bought over several rounds, so the
  number of units a cold start on a new company would need is not known.

## What it cannot do

- Schemes where nobody takes money (revenue in the wrong period, costs booked as assets, write-offs) produce
  strong candidates for a human, never an automatic accusation (`ROUTE_B_MAX_STATUS` in `auditclue/gate.py`). A
  human can promote one with a recorded reason (`cases promote`).
- A payee paid into an employee-linked account is found only if its payee file was bought; nothing in the free
  ledger isolates that shape. A preparer who records an approval in a manager's name is invisible in the ledger.
- It does not estimate a scheme's total loss beyond the ledger entries it can tie to the scheme.
- The rules were calibrated on one practice company; a different company can degrade a finder (missing payroll
  source, other column names). The `coverage` and `leads` commands print such notes instead of guessing.
- Gemini can be rate limited; a document it could not read stays pending and nobody becomes ready from it.

## Partner technologies

How each tool is used, where it acts, how to see it in 15 seconds and what we measured:
[docs/TOOLS.md](docs/TOOLS.md).

| Technology | What it does for us | Where in the run | Page |
|---|---|---|---|
| ClickHouse (embedded chDB) | Holds each case in an on-machine database; every finder and part of the cross-checks is SQL, every query journaled | ingest, finders | [docs/tools/clickhouse.md](docs/tools/clickhouse.md) |
| Google Gemini | Reads PDFs, scans and messages into quoted facts; a fact naming a person needs two independent readings; writes the labelled "Brief me" text, every sentence citing a case document | reading, review | [docs/tools/gemini.md](docs/tools/gemini.md) |
| Vonage Verify | SMS code that authorises a batch; bound to the batch and to a SHA-256 fingerprint of each accusation text | approval | [docs/tools/vonage.md](docs/tools/vonage.md) |
| Tavily | Public research on fraud schemes and the training cases, behind a firewall that refuses any case name, place or ID | research | [docs/tools/tavily.md](docs/tools/tavily.md) |
| Aikido + security tooling | bandit, semgrep, pip-audit, pnpm audit, detect-secrets and hostile-input tests; one critical SQL injection closed | ingest, API | [docs/tools/security.md](docs/tools/security.md) |
| Gradium | Speaks the briefing and alerts; transcribes a spoken question; key stays on the server | voice | [docs/tools/gradium.md](docs/tools/gradium.md) |
| Model Context Protocol | 30 tools for the operating agent; none can approve, authorise or promote | operation | [docs/tools/mcp.md](docs/tools/mcp.md) |

How the project itself was built (parallel coding agents, tests first, reviews by a second model family):
[docs/HOW_WE_BUILT_IT.md](docs/HOW_WE_BUILT_IT.md).

## Documentation map

1. [README.md](README.md): what it is, how to run it, what it cannot do
2. [RUNBOOK.md](RUNBOOK.md): the Final day, step by step
3. [AGENT_OPERATOR.md](AGENT_OPERATOR.md): the operating agent's rules, commands and alerts
4. [docs/TOOLS.md](docs/TOOLS.md): each partner technology, with one page per tool
5. [docs/OPERATING.md](docs/OPERATING.md): roles, the board's panels, `tell`, what to do when something stops
6. [docs/HOW_WE_BUILT_IT.md](docs/HOW_WE_BUILT_IT.md): how it was built and checked, and what is still weak
7. [API_CONTRACT.md](API_CONTRACT.md): snapshot, run log, approvals and route formats
8. [SECURITY.md](SECURITY.md): security policy ([review](docs/SECURITY_REVIEW.md))
9. [docs/TRAINING_RESULTS.md](docs/TRAINING_RESULTS.md): the training benchmark

## Repository map

- `auditclue/`: the backend (CLI `auditclue/run.py`, HTTP API `auditclue/api.py`)
- `web/`: the auditor's UI (Next.js)
- `API_CONTRACT.md`: the snapshot, run log and approvals formats the UI and the sender share
- `research/`: scheme catalogue and build list
- `tests/`: pytest suite with golden snapshot files
