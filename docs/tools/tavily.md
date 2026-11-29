# Tavily (web research behind a name firewall)

Part of the [tools hub](../TOOLS.md).

## What we use it for

Tavily searches public sources on fraud schemes. It gave us what each scheme looks like in a ledger, which
documents prove it and which innocent look-alikes exist. It built the scheme catalogue (`research/SCHEMES.md`),
the training cases from public fraud cases ([TRAINING_CASES.md](../TRAINING_CASES.md)) and the board's "What else
could this be?" lookup. Research is background for the auditor. It never changes a case file or who is accused.

## Where it runs

- `auditclue/research.py`: `check_query` (the firewall), `load_case_terms` (the names it protects), `TavilySearch`
  (cache and cap), and the catalogue commands `catalog` and `anomaly`.
- `auditclue/api.py`: `GET /research/schemes/{scheme}` (cached brief, no search) and `POST /research/lookup` (one
  search for a generic description, then a Gemini summary, at most 20 live searches per run directory).
- `scripts/training_research.py`: the training-case searches (at most 40 live, counted from
  `research/training_queries.jsonl`).
- `scripts/neon_research.py`: research reports (Gemini plans the queries, Tavily searches, Gemini writes
  `research/reports/<slug>.md`), logged in `research/report_queries.jsonl`.

## Why it is in the core path

Tavily is not in the accusation path, by design. It sits in the knowledge path. The finders and gate rules for
the schemes outside the practice company came from this research, and the training suite (0 of 17 to 8 of 17,
see [HOW_WE_BUILT_IT.md](../HOW_WE_BUILT_IT.md)) was rebuilt from it. Without it the auditor's lookup is gone
and the catalogue cannot be rebuilt live. The cache keeps both readable offline.

## The rules we built around it

- **Case-name firewall, fail closed.** `check_query` refuses, and never rewrites, a query that contains a
  distinctive token of a staff, supplier, customer, company, city or site name, an employee number, or anything
  like an ID. The check runs after Unicode normalisation: NFKC, zero-width and format characters removed, accents
  folded, and any non-Latin letter rejected. Digits are allowed only as a small count, a year, a percentage or an
  ordinal. Names seen only in documents (banks, people, streets) are blocked too (`_document_terms`). The refusal
  never echoes the query.
- **Cache.** Every response is stored under `research/cache/<sha256 of the normalised query>.json`. A cached query
  never hits the network again. LLM replies for the catalogue are cached under `research/extracted/`, so the
  catalogue rebuilds offline.
- **Caps.** 40 uncached searches per catalogue run (`MAX_SEARCHES`), 10 per process for anomalies, 20 per run
  directory for the board's lookup, and 40 for the training searches. The check and the count happen under one
  lock, so concurrent searches cannot pass a cap.
- **Sources.** Only `http(s)` URLs with a host. Social networks, homework sites and content farms are excluded (`EXCLUDED_DOMAINS`).
- **Key.** Sent only in the `Authorization` header. It is never written, printed or put in an error.

## See it yourself

Offline, no key, after the ingest in [clickhouse.md](clickhouse.md):

```bash
uv run python -c "
from auditclue.research import check_query, load_case_terms, UnsafeQuery
terms = load_case_terms('practice')
for q in ['duplicate vendor payments to a changed bank account', 'payments to Vexford Security changed account']:
    try:
        check_query(q, terms); print('allowed:', q)
    except UnsafeQuery as e:
        print('refused:', e.rule)
"
ls research/cache | wc -l
uv run pytest tests/test_research.py
```

Output on 29 Nov:

```
allowed: duplicate vendor payments to a changed bank account
refused: case_name
131
285 passed
```

A live lookup needs `TAVILY_API_KEY` and spends a search, so it is not part of the offline check.

## Measured

| What | Number | Where measured |
|---|---|---|
| Cached Tavily responses in the repository | 131 | `ls research/cache` at HEAD |
| Of those, catalogue searches | 39 | README (Task 14 catalogue) |
| Training-case searches | 34 logged, 33 live and 1 from the cache (one was an accidental `--help`) | `research/training_queries.jsonl` |
| Research-report searches | 60 logged: 59 ok, 1 refused by the firewall (`case_name`) and rephrased | `research/report_queries.jsonl` |
| Unicode spellings probed against the firewall | 23 more (ZWJ, look-alike letters, RTL override and others), all blocked | [SECURITY_REVIEW.md](../SECURITY_REVIEW.md) |
| Research tests | 285 passed | `pytest tests/test_research.py`, 29 Nov |

## Limits and what we would do next

- The firewall protects names it knows: records, staff, parties and names in already-read documents. A name that
  appears only in a document not yet bought cannot be on its list.
- A generic query can still describe the case's shape. That is the purpose, and it is why queries must stay generic.
- The research reports in `research/reports/` were written by Gemini from Tavily results. They are background for
  the demo and the design, not evidence.
