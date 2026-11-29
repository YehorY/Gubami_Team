# Google Gemini

Part of the [tools hub](../TOOLS.md).

## What we use it for

Gemini reads the documents our parsers cannot read reliably: PDFs, scans and images, kinds we have no parser
for, and the free text of messages. It returns structured facts, each with a verbatim quote. It also writes the
optional, labelled "Brief me" explanation on the board. It never decides who is accused. The gate in
`auditclue/gate.py` is plain code and does that.

## Where it runs

- `auditclue/gemini.py`: `GeminiClient.extract` sends parts and a pydantic schema, asks for JSON at temperature 0
  and rotates the keys on a 429. `SYSTEM_PROMPT` forbids judging wrongdoing, guilt, intent or suspicion.
- `auditclue/reader.py`: `read_all` and `_read_with_llm` run the reading steps (`document`, the second reading,
  `messages`) on 6 workers by default. `RetryingLlm` retries and falls back to another model. `_LlmBudget` caps the
  calls per run (`--llm-limit`).
- `auditclue/reader_llm.py`: `reconcile` (parser against Gemini), `two_readings_facts` (two models against each
  other), `read_second_step`, `model_chain`.
- `auditclue/briefing.py`: `Briefer`, `post_check`, `gemini_llm`. Routes `GET /cases/{id}/briefing` and
  `POST /cases/{id}/ask`. MCP tool `brief_case`.
- Smaller uses: the Gemini summary behind `POST /research/lookup` (`auditclue/research.py`, `LIVE_MODEL`), and
  `accuse --reword`, which gives a preview only. A reworded text is never sendable.

## Why it is in the core path

In the practice run the decisive facts came from documents: personnel files, payee setups, bank statements,
correspondence. Many of those are PDFs or message text. Without Gemini (`run --no-llm`) a PDF's person facts stay
"needs review". A document that only Gemini can read stays pending, and nobody becomes ready from it. The tool
still runs, but it finds less.

## The rules we built around it

- **Every fact carries a quote.** A quote that is not in the document's text is dropped. A fact read from a
  document with no text layer is marked unverified.
- **Two independent sources for a fact that names a person.**
  - Every PDF is read by the parser and by Gemini. A person-naming fact is established only where both agree on
    kind and person (`reconcile`, strict `_agree`). Otherwise both versions are kept, marked for review.
  - A document with no text layer (image, scan), and a text document no parser reads (`without_parser`), is read
    twice, by two *different* models with the same prompt. A fact is established only where both readings agree
    (`two_readings_facts`). One model reading twice counts as one reading (`_paired` in `reader.py`). One reading
    alone establishes nothing.
- **Model chain, with explicit names.** Primary `gemini-3.1-pro-preview` reads every document. The second reading
  uses `gemini-3.8-flash`. The fallbacks are `gemini-3.5-flash` and `gemini-3.7-flash` (`auditclue/config.py`).
  After two retries with backoff on a 429, a 5xx or a timeout, a reading moves to the next model it has not used.
  We use exact names because the `-latest` aliases returned 404 on some API versions (comment in `config.py`).
- **Failure is visible, not silent.** A document whose reading fails in 3 batches is marked unreadable. It is not
  retried and it is listed. Three or more failures raise the `gemini_failures` alert on the board
  (`auditclue/alerts.py`).
- **Cached by content.** The whole reading is stored with the document's SHA-256 in
  `data/<dataset>/state/facts/<document_id>.json`. Facts are a pure function of the parser output and that reading,
  so a new parser version re-reconciles without a new call.
- **Briefing: every sentence must cite a case document.** Only the case's facts and the text of its cited
  documents are sent (at most 8 documents of 5,000 characters each). `post_check` drops a sentence that cites
  nothing, cites a document outside the case, or names a number or a two-word name that is not in the material.
  The answer is labelled "AI briefing - not evidence, not part of the accusation". It is cached by the case
  fingerprint and never sent to the organiser. A question that asks for the decision ("should I approve") gets
  the documents for and against, with no Gemini call. Limits: 1 question per 5 s, 60 per run, and 120 generated
  briefings per run.

## See it yourself

Offline, no key, after the ingest in [clickhouse.md](clickhouse.md):

```bash
uv run python -m auditclue.reader practice --no-llm | grep -E "by state|needs_review|waiting"
uv run pytest tests/test_gemini.py
uv run pytest tests/test_reader_fallback.py
uv run pytest tests/test_briefing.py
```

Output on 29 Nov (scratch copy of a clean checkout):

```
facts with needs_review: 706 (person-naming: 261)
documents by state: parsed 2438, reconciled 176, llm_pending 70
documents waiting for the LLM: 70
```

`reconciled` means that a parser reading and a stored Gemini reading were combined. The cached readings name
their model: 100 `document` readings and 67 `messages` readings by `gemini-3.1-pro-preview` in the committed cache.

With the API server running and no key, `GET /cases/<H-id>/briefing` returns the facts part and
`"ai_unavailable": "Gemini is not configured"`. Live reading needs `GEMINI_API_KEY` in `.env` (and optionally
`GEMINI_API_KEY_FALLBACK`). Live use spends quota, so it is not part of the offline check.

## Measured

| What | Number | Where measured |
|---|---|---|
| Cold start on practice (empty data dir, live) | 85 Gemini calls for 76 documents, 369 s of LLM time on 6 workers, 0 failures, 0 pending at the end | Task 58 cold start, 29 Nov |
| Batch time in that run | 25 to 80 s per batch, set by reading, not by the rebuild | same run |
| First live PDF run | 35 calls, 0 failures. A hand check of 12 PDFs found no wrong established fact. | Task 6, 28 Nov |
| Re-review of the reconciliation | no wrong established person fact in 27 checked PDFs | Task 6 review, 28 Nov |
| Live briefings | 2 briefings: 27 sentences kept, 2 dropped (a delivery-note number not in the material sent) | Task 65 live check, 4 calls |
| Offline tests | `test_gemini` 15, `test_reader_fallback` 18, `test_briefing` 14 passed | this page's commands, 29 Nov |

## Limits and what we would do next

- The briefing post-check is a heuristic. It drops conservatively, for example a number that was in a document
  not sent.
- The live briefing quality rests on 4 calls. The reading quality rests on the practice company and the
  hand checks above.
- Rate limits: two keys and the model chain soften a 429, but a long outage leaves documents pending. The
  fallback is a restart with `--no-llm` (see [OPERATING.md](../OPERATING.md)).
- Next: more cases for the two-readings path. In practice almost every document had a text layer.
