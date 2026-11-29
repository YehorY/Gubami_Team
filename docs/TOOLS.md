# How Audit Clue uses each tool

Audit Clue reads a company's ledger and free records and decides which entries are worth paying to see the
paperwork for. It reads what comes back and names a person only when documents show a contradiction, the
person's own benefit and their knowledge. A human approves every accusation with a code sent by SMS. An AI agent
operates the run through MCP while the humans watch a browser board.

Every number below was measured. The source is in the last column, and each page says how to repeat it.

| Technology | What it does for us | Where in the run | File to open | See it in 15 seconds | One measured number |
|---|---|---|---|---|---|
| [ClickHouse (chDB)](tools/clickhouse.md) | Holds each case in an embedded database; every finder is SQL | ingest, finders | [`auditclue/ingest.py`](../auditclue/ingest.py) | `uv run python -m auditclue.run clickhouse practice` | 107,930 lines ingested in 3.7 s; ingest + leads = 233 queries, 7.25 s in ClickHouse (scratch copy, 29 Nov) |
| [Google Gemini](tools/gemini.md) | Reads PDFs, scans and messages into quoted facts; writes the labelled "Brief me" text | reading, review | [`auditclue/reader_llm.py`](../auditclue/reader_llm.py) | `uv run python -m auditclue.reader practice --no-llm \| grep "by state"` | Cold start on practice: 85 calls for 76 documents, 0 failures (Task 58, 29 Nov) |
| [Vonage Verify](tools/vonage.md) | Sends the SMS code that authorises a batch of accusations | approval | [`auditclue/api.py`](../auditclue/api.py) (`VonageProvider`) | `uv run pytest tests/test_api.py -k "vonage or otp"` | 30 tests pass; 1 live SMS sent and checked (28 Nov) |
| [Tavily](tools/tavily.md) | Searches public fraud cases and schemes, behind a case-name firewall | research | [`auditclue/research.py`](../auditclue/research.py) (`check_query`) | `ls research/cache \| wc -l` | 131 cached responses; 1 of 60 report queries refused by the firewall |
| [Aikido + security tooling](tools/security.md) | Scanners and hostile-input tests on the code that reads company files | ingest, API | [`tests/test_ingest_hostile.py`](../tests/test_ingest_hostile.py) | `uv run pytest tests/test_ingest_hostile.py` | bandit High 10 to 0, semgrep 9 to 0; 1 critical SQL injection closed (28 Nov) |
| [Gradium](tools/gradium.md) | Reads the case briefing and alerts aloud; transcribes a spoken question | voice (review) | [`auditclue/voice.py`](../auditclue/voice.py) | `uv run pytest tests/test_voice.py` | 17 tests pass; live latency not measured yet |
| [Model Context Protocol](tools/mcp.md) | Gives the operating agent 30 typed tools; none can approve, authorise or promote | operation | [`auditclue/mcp_server.py`](../auditclue/mcp_server.py) | `uv run pytest tests/test_mcp_server.py` | 30 tools, checked over a real stdio handshake (test) |
| [AI-assisted engineering](HOW_WE_BUILT_IT.md) | Parallel coding agents, tests first, reviews by a second model family | how it was built | [`HOW_WE_BUILT_IT.md`](HOW_WE_BUILT_IT.md) | `git log --oneline \| wc -l` | 3 Gemini review rounds: 55, 57 and 14 findings; all 14 serve-mode findings confirmed and fixed |

The commands assume `uv sync` and, for the first three rows, the offline ingest on a scratch copy described
in [tools/clickhouse.md](tools/clickhouse.md). None of them needs a key or calls an outside service.

## Where each tool sits in the run

```mermaid
flowchart TD
    L["ledger.csv.gz + records.zip"] --> DB[("chDB: embedded ClickHouse")]
    DB --> F["finders: SQL leads"]
    F --> S["selector: one entry per open question, with a reason"]
    S --> R["document request (metered)"]
    R --> RD["reader: parser + Gemini, two-source rule"]
    RD --> X["cross-checks (SQL against chDB)"]
    X --> G["gate: contradiction + own benefit + knowledge"]
    G --> T["accusation text"]
    T --> B["board in the browser"]
    B --> BR["Brief me: Gemini, cited sentences only"]
    BR -.-> V["Gradium: spoken briefing"]
    B --> H["human approves, enters the SMS code (Vonage Verify)"]
    H --> SEND["loop sends if the fingerprint still matches"]
    A["operating agent (Claude Code)"] -- "MCP: 30 tools, no approve" --> LOOP["Audit Clue loop and CLI"]
    LOOP --> S
    TV["Tavily search"] -. "case-name firewall" .- RS["research: schemes, lookup"]
    RS -.-> B
```

Solid arrows are the accusation path. Dotted ones are background that never changes a case.

## What is still open

- Nothing has run on the real Final data. The 1M-line numbers come from a synthetic clone of the practice company.
- Aikido's own result list was not seen. The security counts come from local scanners.
- Voice: there is no live latency or listening test yet ([docs/VOICE.md](VOICE.md)).

More: [OPERATING.md](OPERATING.md) (how the run is operated), [HOW_WE_BUILT_IT.md](HOW_WE_BUILT_IT.md) (how it
was built and checked), [RUNBOOK.md](../RUNBOOK.md), [AGENT_OPERATOR.md](../AGENT_OPERATOR.md).
