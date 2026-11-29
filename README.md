# Audit Clue: an investigation tool for an auditor

Built at the Big Berlin Hack (Cortea track "Audit Clue").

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

### ClickHouse (embedded chDB)

Each case lives in a persistent embedded ClickHouse database (chDB, no server), built by `auditclue/ingest.py`:
typed `ledger_lines` and `entries` MergeTree tables plus one table per records CSV. The lead finders, the people
graph and part of the cross-checks are SQL over it: word-suffix `ARRAY JOIN` matching of memos to suppliers,
window functions for split invoices, exact medians for fast payments. Embedded because the case data must not
leave the auditor's machine. Every query is journaled with its caller and timing; see it with
`uv run python -m auditclue.run clickhouse practice` or `GET /engine`. Schema, quoted queries and measured
timings (practice and a 1M-line synthetic ledger): [docs/CLICKHOUSE.md](docs/CLICKHOUSE.md).

### Gradium (voice)

The reviewer keeps their eyes on the documents while hearing the case: "Read aloud" in the briefing drawer, a
one-sentence announcement of each new alert that needs a human, the operating agent's spoken notes (MCP `say`) and a
spoken question, all through `auditclue/voice.py` on the server (Gradium TTS and STT; the key never reaches the
browser; amounts and dates spoken as words, ids never read out; cached, capped). Details:
[docs/VOICE.md](docs/VOICE.md).

### Gemini

Gemini reads the documents the code cannot read (PDFs, scans, correspondence) and returns structured facts
(`auditclue/gemini.py`, `auditclue/reader_llm.py`, called from `auditclue/reader.py`). Three rules hold in the
code:

- every fact must carry a verbatim quote; a quote not found in the document's text is dropped, and a fact read
  from a document without a text layer (an image) is marked unverified;
- every PDF is read by both the parser and Gemini, and a fact naming a person is established only where the two
  readings agree; otherwise both are kept, marked for review (`reconcile` in `auditclue/reader_llm.py`);
- the system prompt forbids assessing wrongdoing, guilt, intent or suspicion. Gemini extracts what documents
  say; the gate, which is plain code, decides.

Gemini's stored readings are cached with the document's hash, so a new parser re-reconciles without a new call.
Optionally (`accuse --reword`, preview only) it may reword an accusation text, which is then never sendable.

### Tavily

Tavily searches built the scheme catalogue in `research/SCHEMES.md` (39 cached searches under `research/cache/`;
the training suite in `tests/training/` added 33 more there):
known fraud schemes, their ledger signals, innocent look-alikes and whether a detector covers them
(`auditclue/research.py`). Query safety: a query must already be generic; `check_query` refuses (never scrubs) a
query containing any distinctive token of a staff, supplier, customer, company, city or site name, an employee
number, or an ID-like number, after Unicode normalisation. Research is background for the auditor and never
changes a case file or who is accused.

### Vonage

The second factor for accusations is Vonage Verify v2 (SMS workflow) in `auditclue/api.py` (`VonageProvider`).
The code is bound to the batch of findings it was requested for, by each finding's fingerprint (SHA-256 of the
hypothesis, person and the full accusation payload). `auditclue/accuse.py` re-reads the approvals before each send,
rebuilds the payload, and sends only if its fingerprint equals the approved one; on `final` it accepts only an
approval whose code Vonage checked, unless the operator explicitly passes `--accept-offline-approval`.

## Repository map

- `auditclue/`: the backend (CLI `auditclue/run.py`, HTTP API `auditclue/api.py`)
- `web/`: the auditor's UI (Next.js)
- `API_CONTRACT.md`: the snapshot, run log and approvals formats the UI and the sender share
- `research/`: scheme catalogue and build list
- `tests/`: pytest suite with golden snapshot files
