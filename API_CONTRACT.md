# API contract: pointer for the frontend

The contract itself (Frontend Contract v0.2, field names frozen) is shared in the team; it is not
in this repo. This page says:
- what changed in 0.3;
- where the mocks are;
- what the backend decided on its own;
- what looks inconsistent in the contract.

The pydantic models in `auditclue/contract.py` are the executable version of the contract.

## Changes in 0.3

`contract_version` is now `"0.3"`. The models accept `"0.2"` and `"0.3"` and do not gate keys by version, so a `"0.2"` snapshot carrying 0.3 keys also validates. All additions are **optional keys**: a 0.2 snapshot is still valid, and code that ignores them keeps working. Like every optional key, they are left out rather than sent as `null`.

1. **Entry memo:** `entries[].memo` is the Memo column of the entry's **first ledger line**, verbatim.
   - It is what the preparer typed. Show it for context; it is not evidence, and no golden evidence cites a memo.
   - Full example:
   ```json
   { "entry_id": "GJ-2025-0099505", "date": "2025-03-03", "source": "Accounts Payable",
     "subject_id": "S:Stubbard Properties Ltd", "invoice_no": "SP-0325", "amount": 12000.0,
     "preparer_id": "p-99902", "approver_id": "p-99905", "rule_ids": ["duplicate_payments"],
     "requested": true, "request_id": "R-008",
     "lines": [ { "line_id": "JEL-00990050", "account": "RENT 001 Rent expense", "debit": 12000.0, "credit": null },
                { "line_id": "JEL-00990051", "account": "AP 001 Accounts payable", "debit": null, "credit": 12000.0 } ],
     "memo": "Stubbard Properties Ltd rent March 2025 SP-0325" }
   ```
2. **Company records by path:** `row` and `passage` refs gain `view_url`, and `row` refs also gain `row_key`.
   ```json
   { "type": "row", "file": "disclosures/all.csv", "row": 2, "view_url": "/records/disclosures/all.csv", "row_key": "2024-04-15" }
   { "type": "passage", "file": "policy/POL-PAY.html", "page": null, "passage": "Supplier invoices are paid on 30-day terms unless the supplier list states otherwise.", "view_url": "/records/policy/POL-PAY.html" }
   ```
   - **`file`** is the path relative to the records root, exactly as in the records `index.csv`.
   - **Path rules** (enforced by the model, so an unsafe path never reaches the snapshot):
     - not empty and relative: no leading `/`, no drive letter such as `C:`;
     - `/` is the only separator: no backslash;
     - no empty, `.` or `..` segment;
     - no NUL or other control characters.
   - **`view_url`** is `/records/` plus that path, each segment URL-encoded with `/` kept: `dir with space/Zürich ñ.csv` → `/records/dir%20with%20space/Z%C3%BCrich%20%C3%B1.csv`.
   - **`row`** (>= 1, or null) is the **1-based index of the data row after the header row**. A records CSV is `Key,Value` preamble lines, then one blank line, then the header, then the data rows. The preamble lines, the blank line and the header are not counted, so `row: 1` is the first record after the header.
   - **Line endings:** the real records CSVs use **CRLF**, and so do the golden ones. Parse with a CSV reader that accepts both CRLF and LF, and take the first empty record as the end of the preamble. Do not split the text on `"\n\n"`: that finds nothing in a CRLF file. The records `index.csv` has no preamble; its first line is the header. HTML records use LF.
   - **`row_key`** is the first cell of that row, so the viewer can check it highlighted the right row. It is a check, not an ID, and may repeat in other files (e.g. a date). Use `row` to find the row.
   - A ref with `row: null` (e.g. "no match") has no `row_key`; open the file without highlighting.
   - **Passage locator rule:**
     - Take the file's text: for HTML, replace every tag with a single space (drop `<style>`/`<script>` content) and decode entities; for PDF, use the text layer; for other files, use the text as is.
     - Drop a trailing `…` from `passage`; it marks a cut.
     - Remove **all** whitespace from both the passage and the text. The passage must then be a substring of the text.
     - So matching is whitespace-insensitive. Example: `<p>Limit: <b>500</b>.00 per claim (<em>see</em> POL-EXP).</p>` contains `Limit: 500.00 per claim (see POL-EXP).`, and `<td>A</td><td>B</td>` contains both `A B` and `AB`.
     - The golden passages are whole `<p>` contents.
   - **Route `GET /records/{path}`** (implemented with the other routes in Task 11b):
     - It returns the file from the records zip with its content type: `text/csv` for `.csv`, `text/html` for `.html`, `application/pdf` for `.pdf`.
     - It serves only paths listed in the records `index.csv`, plus `index.csv` itself (`GET /records/index.csv`), matched exactly. Anything else is `404`, so traversal never resolves.
     - With this route the API has 8 routes.
   - The backend's `check_references(snapshot, records_root=...)` checks every record ref against the files before a snapshot is written:
     - the file is listed in the index and present;
     - `row` is within the data rows;
     - `row_key` is present whenever `row` is set (a row without it cannot be verified and is reported), and equals that row's first cell;
     - a record file that cannot be read (not UTF-8, broken PDF) or has no text is reported, never skipped.
     - the passage is found by the locator rule.
3. **Declared links:** `edges[].hidden_links[]` gains `declared`, `declared_on` and `declared_late`. `declared` is **tri-state**:

   | `declared` | Meaning | UI |
   |---|---|---|
   | `true` | On the disclosures register. `declared_on` (`YYYY-MM-DD`) is required and equals the `row_key` (Filed on date) of the register row its evidence cites; that evidence is always a `row` ref into `disclosures/…` with a non-null `row`. | "declared on <date>"; add "late" when `declared_late: true`; when `declared_late` is absent, say "timing not determinable", never "on time" |
   | `false` | Register checked, link not on it | hidden |
   | absent | Not checked (every 0.2 snapshot) | "not checked", never "hidden" |

   ```json
   { "type": "declared_interest", "evidence_id": "EV-041", "declared": true, "declared_on": "2024-04-15", "declared_late": false }
   { "type": "shares_pay_account", "evidence_id": "EV-032", "declared": false }
   ```
   - **`declared_late`** (only with `declared: true`) is true when `declared_on` is after the date of the first entry of the hypothesis that holds the cited evidence, and false otherwise.
     - It is **always present** when that hypothesis has dated entries.
     - It is **absent only** when the hypothesis has no dated entries. Absent means "timing not determinable", never "on time".
   - `declared` means "on the register", not "cleared". A late declaration clears no one, so always show `declared_on`.
   - The field name stays `hidden_links` (names are frozen). Label the list "links". In golden 0.3 data every link carries `declared`.
4. **Why not this person:** `hypotheses[].persons[]` gains `not_responsible_reason` (one plain, non-blank sentence) and `not_responsible_evidence_ids` (a non-empty list of evidence IDs of the same hypothesis).
   ```json
   { "person_id": "p-99904", "roles": ["approver", "interested_party"],
     "not_responsible_reason": "Declared the interest on 2024-04-15, before the first payment.",
     "not_responsible_evidence_ids": ["EV-041"] }
   ```
   - `not_responsible_evidence_ids` is only sent together with a reason. It lists the evidence the sentence refers to, which may include supporting evidence. Example: EV-032, the payroll register line showing that p-99908 holds the account, is cited by p-99908's reason.
   - Neither key is ever present on the person of a finding on that hypothesis.
   - Neither key is present on any candidate of a hypothesis where nothing has been read yet: no served document on its entries, and no document (`field`) or record (`row`/`passage`) ref among its evidence. Golden H-040 has no reasons.
   - Golden data covers every reason style: the clerk who only keyed the entries, a declared interest, a delegation on record, and the account holder who is a household contact of the payee.

## Golden mocks

| File | What |
|---|---|
| `tests/golden/snapshot.json` | Full snapshot (contract 0.3, §2) after step 11: 8 people, 6 counterparties (supplier, employee, customer, landlord), 13 edges, 15 entries with memos, 7 hypotheses covering every state except `UNFLAGGED` and `WITHDRAWN`, 5 findings (passed / failed / approved / rejected / pending), 5 requests (one control, one cache hit), 5 documents (HTML, CSV, two PDFs, one unavailable), 3 accusations (one with `practice_result`) |
| `tests/golden/run.jsonl` | Run log (§3), 64 events: before/after cards for steps 5, 7, 8 (control), 9, 10 (cache hit); `pbc_rejected` (step 6); `rate_limited` (step 11); verify; reviews (approved and rejected); accusation; `run_end` |
| `tests/golden/records/index.csv` | Records index, same layout as the records zip (CRLF, no preamble). Lists the 6 record files below. |
| `tests/golden/records/company/{authority-matrix,staff-directory,supplier-list}.csv`, `delegations/all.csv`, `disclosures/all.csv` | Registers with a preamble block, a blank line, then header and rows, CRLF like the real records. Every `row` ref in the golden snapshot points here. |
| `tests/golden/records/policy/POL-PAY.html` | HTML policy page; both `passage` refs point here. |
| `tests/golden/documents/doc-99990000000000000a01__payee_setup-ACCT-999900004471.html` | HTML (EV-014) |
| `tests/golden/documents/doc-99990000000000000c01__payroll_register-2025-07.csv` | CSV, CRLF. Columns: `Employee no, Name, Department, Pay date, Gross pay, Net pay, Pay account, Home address`. Cited by EV-031 (`field: "Pay account"`) and EV-032 (`field: "Home address"`) |
| `tests/golden/documents/doc-99990000000000000b01__expense_receipt-99601.pdf` | PDF with a text layer (EV-070) |
| `tests/golden/documents/doc-99990000000000000b02__rent_invoice-99505.pdf` | PDF from the control sample (EV-060) |

Each document is served at `view_url` = `/documents/<document_id>`; each record file at `view_url` = `/records/<path>`.

The mock case:

| Hypothesis | Scheme | State | What it shows |
|---|---|---|---|
| H-021 | phantom_supplier | READY_FOR_REVIEW | Finding F-004 passed, review pending. Clerk p-99902 sits next to culprit p-99901 on Mockvale Supply Co and stays grey. |
| H-022 | split_purchases | SUSPICION | Finding F-005 failed verification (`failed_checks`). |
| H-009 | ghost_payroll | ACCUSED | `practice_result` filled. |
| H-070 | expense_claims | APPROVED_FOR_SUBMISSION | Approved, not yet sent. |
| H-060 | duplicate_payments | SUSPICION | Found by control request R-008, then cache-hit request R-010. Finding F-006 passed, the auditor rejected it with a reason, and the hypothesis went back to SUSPICION. |
| H-040 | period_end_sales | EVIDENCE_REQUESTED | Its request was rate-limited and the run stopped. |
| H-031 | fast_payment | CLEARED_FOR_HYPOTHESIS | Cleared by a declared interest (EV-041 from `disclosures/all.csv`) and the payments policy's 7-day terms (EV-042). |

All names and IDs are invented.

Regenerate: `uv run python tests/golden/build_golden.py`. Check: `uv run pytest -q tests/test_contract.py`. The tests check that:
- every file validates against the models;
- every ID the snapshot cites resolves inside it, including `not_responsible_evidence_ids`;
- every `row`/`passage` ref resolves to a record file listed in the index, with the right `row_key` or passage text;
- the run log's state changes chain up to the snapshot states;
- ranks and budget agree between the log and the snapshot;
- the builder reproduces the files byte for byte.

## Shapes and rules the backend proposed (not in the contract examples)

- **`rate_limited` event:** `{"seq","ts","run_id","type":"rate_limited","step":11|null,"entry_ids":[...],"http_status":429,"retry_after_s":30.0|null,"units":0}`
- **`extraction_failed` event:** `{"seq","ts","run_id","type":"extraction_failed","step":7|null,"request_id":"R-007"|null,"document_id":"...","entry_id":"...","parsed_by":"pdf_text","reason":"no text layer"}`. `parsed_by` is the extractor that failed.
- **`withdrawal` event:** `{"seq","ts","run_id","type":"withdrawal","finding_id":"F-004","accusation_id":"acc_...","http_status":200,"reason":"..."|null}`
- **`accusations[].status`:** `not_sent | sent | failed | withdrawn`. The contract shows only `not_sent`.
- **`disclosure_refs` / `delegation_refs`:** lists of `evidence_id`s of the same hypothesis that cite a disclosure or delegation record. The contract shows only `[]`.
- **Counter-evidence may clear one person rather than the scheme.** Example: EV-072, the delegation that clears H-070's approver; it is listed in `delegation_refs` and in that person's `not_responsible_evidence_ids`.
- **`evidence_id` is unique across the whole snapshot,** not just within one hypothesis.
- **`topsis_score` / `rank`:** nullable in the model, never null in golden data. `rank` is 1..N over all hypotheses, ordered by `topsis_score`.
- **Nullable where the examples show a value but real data can lack one:**
  - `entries[]`: `subject_id`, `invoice_no` (payroll entries have none), `preparer_id`, `approver_id`, `request_id`;
  - `severity.verified_loss` and `findings[].verified_loss` (null until verified);
  - `requests[].api_request_id` (null for a cache hit, which makes no API call);
  - `ref.page` (null for CSV);
  - `field` ref `document_value` / `registry_value`.
- **Optional keys:** `ref.note` (allowed on every ref type), document `sha256` / `view_url` / `reason`, `practice_result.message`, and `step` / `evidence_points_before` / `evidence_points_after` on `state_change`. The backend never sends these as `null`, it leaves them out. **Absent and null mean the same for them.** Required keys that may be null (`document_id`, `practice_result`, `review.decision`, ...) are always present.
- **Documents:** `status: "unavailable"` means `document_id: null`. Any other status has `document_id`, `filename` and `view_url`, and `served` also has `sha256` and `content_type`. In the `documents` event, `unavailable[].status` is never `served`.
- **Strict types:** numbers and booleans are never strings, and `1` is not `true`. Dates are `YYYY-MM-DD`; timestamps are ISO 8601 with a zone (`2026-11-28T09:00:00Z`). `state_change` uses the key `from`.
- **Readings of the state machine used in golden data:**
  - A hypothesis enters `EVIDENCE_REQUESTED` when its request is sent (or queued, if rate-limited), and returns to `SUSPICION` when the documents are read.
  - A rejected review sends the hypothesis back to `SUSPICION`.
  - A request that serves only cached documents has `cache_hit: true`, `charged: false`, `units: 0`.
  - `budget.spent` includes control units; `control_spent` counts them separately.
  - An entry requested twice keeps the first `request_id`.
  - An `EVIDENCE_REQUESTED` hypothesis may have **no row in `requests[]`**. Example: H-040, whose request was rate-limited. `requests[]` lists only requests that reached the API or the cache.
  - **Which findings get an `accusations[]` row:** every finding that passed verification and was not rejected in review (F-002 sent, F-004 pending review, F-007 approved and waiting for the batch). A failed finding (F-005) or a rejected one (F-006) has no row.
  - A hypothesis can appear after its rule first reported 0. The control sample found H-060, the rule was re-run, and a second `rule_result` for `duplicate_payments` (1 hypothesis) follows the control pick's comparison.
  - A TOPSIS score changes only when the hypothesis's evidence changes. That is visible as a `state_change` with different `evidence_points_before` / `evidence_points_after` between two rankings.
- **`comparison.fields[].match` is the backend's normalised verdict,** not string equality. Example: `"SP-0325"` vs `"SP-325"` is `match: true`, because both are the same invoice number with and without the leading zero. Show both values as they are.
- **Row highlighting in CSV documents is not in the contract.** A `field` ref into a CSV locates the row only in its free-text `note` (e.g. "row 9 (Morgan E. Phantomly) vs row 3 (Casey L. Placeholder)"). This is unlike records refs, which have `row` / `row_key` since 0.3.

## API server (`auditclue/api.py`): what the contract left open

Start for the frontend: `AUDITCLUE_UI_TOKEN=<at least 16 characters> uv run python -m auditclue.api --run-dir tests/golden` (or add `--no-auth` instead of the token for local work). It serves port 8000 on 127.0.0.1. The approvals file goes to `out/approvals-golden.jsonl`, which git ignores; for a run directory inside `tests/` the server never writes the file into the run directory and refuses an approvals path inside `tests/`.

For a real run: `--run-dir out --dataset practice`. Other options:
- `--records-dir` / `--documents-dir` default to `RUN_DIR/records` / `RUN_DIR/documents`;
- `--approvals-file` defaults to `RUN_DIR/approvals.jsonl`;
- `--twofa vonage` sends real SMS and is off by default;
- `--cors-origin` (repeatable) replaces the allowed origins; `--allow-host` (repeatable) adds an allowed Host name, for example the tunnel's public host name;
- `--no-auth` serves without the bearer token (local work only; the server logs a warning and `GET /health` says `"auth": "disabled"`).

Environment (or `.env`):
- `AUDITCLUE_UI_TOKEN`: the bearer token the UI sends. Required unless `--no-auth`; at least 16 characters (`python -c "import secrets; print(secrets.token_urlsafe(24))"`). It is **not** the organisers' `AUDIT_CLUE_TOKEN`: the server refuses to start if the two are equal, also with `--no-auth`. It is never logged and never returned.
- `AUDITCLUE_CORS_ORIGINS`: comma-separated allowed origins, replacing the defaults `http://localhost:3000`, `http://localhost:3111`, `https://auditclue-two.vercel.app`. `--cors-origin` overrides it.

The server reads the run's files and records the auditor's decisions. It never calls Audit Clue, and it never sends or withdraws an accusation. Its only outside calls are the auditor's research lookups (`POST /research/lookup`: one Tavily search behind the case-name firewall, plus a Gemini summary when a Gemini key is set) and the Vonage second factor.

### Requests and errors

- **Error shape:** every error is `{"error": {"code": "<snake_case>", "message": "<one sentence>"}}`, with no stack trace or file path. Only `text_changed` and the promotion errors add `details`.
- **General codes:**
  - `not_found` 404 (no redirects: a trailing slash is also 404);
  - `method_not_allowed` 405;
  - `invalid_request` 422 (body or query);
  - `snapshot_unavailable` 503 (no valid snapshot yet);
  - `approvals_corrupt` 503;
  - `internal_error` 500.
- **Guards, on every route:** the `Host` header must name `localhost`, `127.0.0.1`, `::1` or an `--allow-host` name; otherwise `403 host_not_allowed`. This blocks DNS rebinding.
- **Bearer token, on every route except `GET /health` and CORS preflight (`OPTIONS`):** `Authorization: Bearer <AUDITCLUE_UI_TOKEN>` (scheme in any case), compared with `hmac.compare_digest`. A missing, malformed or wrong header gives `401 unauthorized` with `WWW-Authenticate: Bearer`; unknown routes also answer 401 before 404. The token is **never** read from the query string. Order of the checks: Host, Origin, token, JSON content type.
- **Guards, on state-changing routes (POST, DELETE) and preflights:**
  - an `Origin` that is sent must be an allowed origin, otherwise `403 origin_not_allowed`;
  - a POST or DELETE needs `Content-Type: application/json`, otherwise `403 json_required`; an empty body counts as no body;
  - error responses to an allowed origin carry the CORS header, so the UI can read them.
- **Limits and headers (task 31):** a request body over 1 MiB (with or without `Content-Length`) gives `413 body_too_large`; a malformed `Host` (e.g. `[::1]evil.com`) counts as not allowed. Every response carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` and `Cache-Control: no-store`; JSON answers also `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (documents keep their own policy). In vonage mode at most 30 codes are sent per run (`429 otp_cap_reached`). The server binds to loopback; a public `--host` needs `--allow-host` and is refused with `--no-auth`.
- **CORS:** the allowed origins (see above; never `*`), no credentials, methods `GET, POST, DELETE, OPTIONS`, request headers `Authorization, Content-Type`, exposed `Content-Type, Content-Disposition`.

### `GET /health` (no token)

`200 {"status": "ok", "contract_version": "0.3", "profile": "practice" | "final" | null, "auth": "required" | "disabled"}`. `profile` is the served snapshot's, `null` while there is no valid snapshot. Nothing else: no run id, no case data. The Host guard still applies.

### Read routes

- **`GET /snapshot`:** re-read whenever the file changes. If the file is torn, too deeply nested, or fails the models, the last good version is served. The approvals file is overlaid with these optional keys (the models in `contract.py` accept them; the run never writes them):
  - `findings[].review`: the auditor's decision, until the snapshot carries its own;
  - `findings[].fingerprint` (always present): the approval hash defined below;
  - `findings[].authorization`: `{"status": "authorized", "batch_id", "at", "twofa_mode", "twofa_verified"}` while an authorisation is pending (recorded and not revoked, the fingerprint still matches, and the finding is not accused);
  - `accusations[].withdrawal_requested_at`: on a `sent` accusation whose withdrawal was requested.

  Overlay rules: only rows with the snapshot's `run_id` count. If the approvals file is damaged, the snapshot is served with no overlay except `fingerprint`.
- **`GET /runlog?after_seq=N`:** `N` defaults to 0 and must be >= 0. The body is JSONL (`application/x-ndjson`), sorted by `seq`. A torn or invalid line is left out, and the server log counts the invalid lines.
- **`GET /documents/{id}`:** only ids in the snapshot's `documents[]` whose `filename` is a file directly in the documents directory. A sha256 that differs from the snapshot gives `409 document_changed`.
- **`GET /records/{path}`:** only paths in `index.csv` (and `index.csv` itself), matched exactly.
- **Content types for documents and records:**
  - The type is normalised and allow-listed: pdf, jpeg, png, gif, csv, plain, html, json. Anything else is sent as `application/octet-stream`.
  - Every type except PDF gets `Content-Security-Policy: sandbox; …`, and all get `nosniff`.
  - `?inline=1` serves a CSV as `text/plain; charset=utf-8`, so an iframe shows it instead of downloading it.

### Approval hash (`fingerprint`)

One definition, used by the server, the UI (echo it) and the sender (`auditclue.accuse.approval_fingerprint`), which verifies it at send time:

```
fingerprint = sha256_hex(utf8(json.dumps(
    {"hypothesis_id": finding.hypothesis_id,
     "person_id": finding.person_id,
     "accusation": {"name": a.name, "employee_id": a.employee_id,
                    "transaction_ids": a.transaction_ids, "document_ids": a.document_ids,
                    "reasoning": a.reasoning}},
    sort_keys=True, ensure_ascii=False)))      # a = finding.accusation
```

The rules behind it:
- **Serialisation:** Python's `json.dumps` defaults apart from the two flags shown. The separators are `", "` and `": "`; keys are sorted at every level; non-ASCII is written as itself; lists keep snapshot order.
- **Hex:** lowercase, 64 characters.
- **Coverage:** it covers the whole payload that would be sent, plus the hypothesis. Any change to any of these fields changes it, and every decision recorded against the old value lapses.

### Review, second factor and authorisation

- **`POST /findings/{id}/review`:**
  - **Body:** `{"decision": "approved" | "rejected", "reason": str | null, "fingerprint": str (optional; "text_sha256" is accepted as another name for it)}`.
  - **Stale text:** if `fingerprint` is sent and differs from the current one, the server answers `409 text_changed` with `details: {"fingerprint", "accusation"}` holding the current values.
  - **Response:** `200` with the finding, including its new `review`, `fingerprint` and `authorization`.
  - **Errors:** `404 not_found`; `409 not_verified`; `409 already_decided` (the snapshot holds a decision, or the finding is accused); `409 already_authorized` (approving an authorised finding again); `400 reason_required`.
  - **Revocation:** `rejected` on a finding with a pending authorisation **revokes** it. The server writes an `authorization_revoked` row, then the `review` row.
- **`POST /accusations/otp`:**
  - **Body:** optional `{"finding_ids": [...]}`. The code is bound to those findings and their fingerprints. With no body, it is bound to the findings that are approved and not yet authorised at that moment (in vonage mode this also covers those authorised without a real second factor).
  - **Response:** `{"twofa_mode", "expires_at", "finding_ids"}`. Offline adds `offline_code` and `notice` (it is not a second factor). Vonage adds `sent_to` (the number masked to its last 2 digits).
  - **Code rules:** a code lives 300 s, allows **3** attempts, works once, and a new code replaces the old one. In vonage mode the pending Vonage request is cancelled first.
  - **Errors:** `409 nothing_to_accuse` / `not_approved` / `not_verified` / `already_accused` / `already_authorized`; `429 otp_cooldown` (30 s, `Retry-After`); `409 otp_pending` (Vonage still holds a code); `502 twofa_provider_error` (no fallback to offline).
- **`POST /accusations` records an authorisation and sends nothing.** This differs from §5, which says the route "sends"; sending is the pipeline's job.
  - **Code requirement:** follows §5. A code is required on the **Final in vonage mode**. On practice, or in offline mode, `otp_code: null` is accepted. A code that is sent is always checked.
  - **Batch check:** the code must have been issued for exactly the findings this batch newly authorises, with the same fingerprints; otherwise `403 otp_batch_mismatch`.
  - **Already authorised findings:** a finding already authorised is skipped (`"already_authorized"` in the result) instead of failing the batch. In vonage mode, a verified code supersedes an authorisation that had no real second factor.
  - **Response `202`:** `{"batch_id" | null, "status": "authorized" | "already_authorized", "twofa_mode", "twofa_verified", "accusations": [{"finding_id", "status": "authorized" | "already_authorized", "accusation_id": null, "http_status": null, "practice_result": null}]}`.
  - **Errors:** `404 not_found`; `409 not_approved` / `not_verified` / `already_accused`; `403 otp_required` / `otp_missing` / `otp_wrong` / `otp_expired` / `otp_attempts_exhausted` / `otp_batch_mismatch`; `409 otp_pending`; `502 twofa_provider_error`.
- **`DELETE /accusations/{id}` records a withdrawal request and sends nothing.** Response `202 {"accusation_id", "finding_id", "status": "withdrawal_requested"}`. Errors: `409 practice_no_withdrawal`, `404 not_found`, `409 not_sent`, `409 already_requested`. The pipeline executes the request (task 34): `accuse final --send --approvals approvals.jsonl` (first, before any send) and `accuse final --withdraw-requested --approvals approvals.jsonl` withdraw at the organisers (`DELETE /api/final/accuse/{id}`) every requested accusation that we sent, for the finding the row names, and that still stands. The row is the authorisation (a withdrawal lowers risk: no second factor); a row naming an accusation we did not send is refused. An unknown outcome (timeout, 5xx) is settled with `GET /api/final/accuse` before any retry. After the next export the accusation's `status` is `withdrawn`, the finding's `external_status` is `withdrawn` with `withdrawn_at` (the time of the person's latest withdrawal), the hypothesis is `WITHDRAWN`, and the run log has a `withdrawal` event. A withdrawn person is never re-sent on an authorisation recorded before the withdrawal. **Re-accusing after a withdrawal (task 46):** a `withdrawn` finding is reviewed, OTP'd and authorised like a `not_accused` one (only `accused` answers `409 already_decided` / `already_accused`), but only `review` and `accusation_authorized` rows whose `at` is later than `withdrawn_at` count: the decision from before the withdrawal is not shown and never counts. The auditor approves the current text again explicitly; the next export shows the hypothesis `APPROVED_FOR_SUBMISSION` (the finding stays `withdrawn` until sent); `accuse final --send` sends it once, on that fresh authorisation only (the same rule: server rows later than the withdrawal; a preview file never). Once sent it is `accused` again and the one-standing-accusation rule blocks any further send.

### Approvals file: record format

- **Lines:** JSONL, append-only, one record per line. Each record is newline-terminated and written with one write, then flush and fsync, under a thread lock and an exclusive `flock` held across read, check and append.
- **Fields on every record:** `"v": 1`, `"type"`, `"run_id"` (the snapshot's), and `"at"` (`YYYY-MM-DDTHH:MM:SSZ`).
- **Strictness:** unknown keys are invalid.

| `type` | Other keys (all required) |
|---|---|
| `review` | `finding_id`, `hypothesis_id`, `person_id`, `decision` (`"approved"`/`"rejected"`), `reason` (str or null), `fingerprint` |
| `otp_issued` | `challenge_id`, `mode` (`"offline"`/`"vonage"`), `issued_epoch`, `expires_epoch` (Unix seconds), `fingerprints` ({finding_id: fingerprint}, the bound batch); offline also `salt`, `code_hash` (hex, scrypt n=2^14 r=8 p=1); vonage also `vonage_request_id` |
| `otp_attempt` | `challenge_id` |
| `otp_consumed` | `challenge_id`, `reason` (`"verified"`/`"expired"`/`"replaced"`) |
| `accusation_authorized` | `batch_id`, `profile` (`"practice"`/`"final"`), `twofa_mode`, `twofa_verified` (bool; true **only** when Vonage checked the code, so offline is always false), `challenge_id` (str when verified, else null), `finding_ids` (non-empty, unique), `fingerprints` ({finding_id: fingerprint}, exactly the `finding_ids`) |
| `authorization_revoked` | `finding_id`, `fingerprint`, `batch_id` (the authorisation it revokes), `reason` |
| `withdrawal_requested` | `accusation_id`, `finding_id` |
| `candidate_promoted` | `hypothesis_id`, `person_id`, `case_fingerprint` (64 hex), `promoted_by` (non-blank), `reason` (non-blank; the API and CLI apply the reason rules below), `acknowledged_checks` (list of str) |
| `candidate_promotion_revoked` | `hypothesis_id`, `person_id`, `revoked_by`, `reason` (all non-blank) |

**Fails closed.** A line that is not one complete JSON record of these shapes, a blank line, or a last line with no newline is damage. Read routes keep working (snapshot without overlay). Review, OTP, accusation and withdrawal answer `503 approvals_corrupt`, naming the line number, until someone repairs the file.

**What the sender must check.** This is for part 2 (`auditclue.accuse`). A finding may be sent only when all of the following hold:
1. The file parses with no damage. Otherwise refuse everything.
2. The last `accusation_authorized` row containing the finding for the current `run_id` is **later in the file than any `authorization_revoked` row for it**.
3. Its `fingerprints[finding_id]` equals the fingerprint of the finding being sent.
4. On `profile: "final"`, `twofa_mode == "vonage"` and `twofa_verified == true` (recommended; the contract allows offline on the Final, but offline is not a second factor).
5. For a promoted strong candidate (below), additionally: the last `candidate_promoted` row for its (hypothesis, person) in the current `run_id` is later than any `candidate_promotion_revoked` row for it, its `case_fingerprint` equals the case's fingerprint **at send time**, its `acknowledged_checks` equal the case's current checks, the case is still promotable, and the payload's reasoning **ends with** the row's `reason` (see below). The approval must be an `accusation_authorized` row of this file **later than that promotion row** (an authorisation recorded before it, or before a newer promotion of the same case, is void), and on `final` a verified one: a preview file (`--approved`) and `--accept-offline-approval` never apply to a promoted case, on any dataset. All of this is re-read under the file lock immediately before the POST.

`otp_*`, `review` and `candidate_*` rows are not approvals.

## Auditor promotion of a strong candidate (task 19a)

A `strong_candidate` case (route B, capped by the gate, or route A one element short) is **never** accused automatically. An auditor can promote one by an explicit, recorded decision. The gate does not change: the case stays `strong_candidate`; the promotion is a layer above it. Recording a promotion sends nothing, authorises nothing and sends no code.

**Never promotable** (the snapshot lists the reasons in `candidates[].refusals`; the sender re-checks them): a case that is not `strong_candidate` (cleared, held, open, ready); any unanswered counter-fact (reversal or void, payee-is-holder household, same name / different person, a timely disclosure, an admission, any other); no component resting on an established fact; no established fact linking the person by ID or exact staff name; no scheme entry tied by a document; no received document; no missing element that could be named; a person not in the staff directory or without an employee number; a person who already has a ready case. The person link must be an established fact of the evidence components themselves. One standing promotion per person; a promoted case is never merged with other cases.

**`case_fingerprint`** is SHA-256 over the case's status, components, counter-facts and answers, scheme entries and their reasons, open checks, held documents and component facts. When any of it changes, the promotion lapses: the next export drops the finding and the sender refuses. Promote again to re-instate it.

### Snapshot keys (optional; absent in golden data)

- **`candidates[]`**: one per strong-candidate case: `{"hypothesis_id", "person_id", "employee_no", "status": "strong_candidate", "case_fingerprint", "missing_elements": [...], "checks": [...], "refusals": [...], "promotable": bool, "promoted": bool}`. `checks` is every open check and counter-fact text; `missing_elements` are plain phrases naming what no document shows (fix round 1): `"that the booking is wrong"`, `"a personal gain for <name>"`, `"a documented target that depended on these entries"`, `"that <name> made or instructed the booking"`, `"that <name> knew the entries were wrong"`, `"only one document supports these points"`, `"this type of misstatement is not accused automatically"` (route B with every element documented); anything else is `"a point of the accusation that no document shows"`. The API overlays `promotion: {"promoted_by", "reason", "at", "case_fingerprint", "current": bool}` for a standing promotion; `current: false` means the evidence changed and the promotion lapsed.
- **`findings[]`** of a promoted case additionally carry `"promoted": true`, `"missing_elements": [...]` and `"promotion": {"promoted_by", "reason", "at", "case_fingerprint"}` (all three together or none). Everything else, including `fingerprint`, review, OTP and authorisation, is as for any finding. Its `accusation.reasoning` is the usual template from the established components, then a closing part: `No document shows <missing elements>. That <name> is responsible therefore rests on the auditor's judgement.` (route B with every element documented: `The documents show the misstatement, the target, the decision and that <name> knew; no document shows a payment to <name>. This type of misstatement is not accused automatically; an auditor reviewed the documents above and concluded that <name> is responsible.`; with a single document `Only one document supports these points.` comes first), and as the **very last element** `The auditor's stated reason, in the auditor's own words: <reason verbatim>` (a final `.` is added if missing). The auditor's name is not in the reasoning.

**Reason rules** (`reason_invalid` / CLI refusal; the text is refused, never cleaned): 30-400 characters; only ASCII letters, digits, spaces and `. , ; : ( ) - ' /  %` (so no quotation marks of any kind, no line or paragraph separators, no zero-width or control characters, no other non-ASCII); no document, entry, account or person ID token and no run of 5+ digits; no name (full name, first name or surname) of a staff member other than the accused; no hedge (`probably`, `I suspect`, `maybe`, `possibly`, `perhaps`, `I think`, `believe`, `seems`, `might`, `in my view`, …) and none of the words the reasoning forbids, also checked after NFKC and after removing punctuation between letters.

### Routes (promotion; the API's full route list is in `auditclue/api.py`)

- **`POST /candidates/{hypothesis_id}/promote`** (same Host / Origin / JSON guards as the other POSTs):
  - **Body** (all required, no other keys): `{"person_id", "promoted_by", "reason", "acknowledged_checks": [exactly the candidate's checks, any order, no repeats], "case_fingerprint": the candidate's, "employee_no": typed by the auditor}`.
  - **200:** `{"hypothesis_id", "person_id", "status": "promoted", "at", "case_fingerprint", "provisional": true, "notice"}`. `provisional` is always true: the server cannot recompute the case, so the next export re-checks it against the live evidence. The finding appears after the next export (`auditclue.run export`, or the loop's next batch).
  - **Errors:** `404 not_found` (no such hypothesis, or the person is not on it); `409 not_promotable` (not a strong candidate, refusals, or the person already has a finding; `details.refusals`); `409 case_changed` (`details`: current `case_fingerprint`, `checks`, `missing_elements`); `409 acknowledgement_incomplete` (`details.missing`, `details.unexpected`); `400 employee_no_mismatch`; `400 promoted_by_required`; `400 reason_invalid`; `409 already_promoted` (same evidence); `409 person_already_promoted` (another hypothesis); `422 invalid_request`; `503 approvals_corrupt`.
- **`POST /candidates/{hypothesis_id}/promotion/revoke`**: body `{"person_id", "revoked_by", "reason"}`. Writes `authorization_revoked` for a pending authorisation of the promoted finding, then `candidate_promotion_revoked`. **200** `{"hypothesis_id", "person_id", "status": "promotion_revoked", "authorizations_revoked": [finding ids]}`. Errors: `409 not_promoted`, `400 reason_required`, `422`, `503`.
- **A review or authorisation of a promoted finding recorded before its standing promotion row is void** (the snapshot overlay ignores it; review and authorise again).
- **Review, OTP and authorisation of a promoted finding** answer `409 promotion_revoked` when its promotion no longer stands as recorded (rejecting is still allowed).

### CLI

- `uv run python -m auditclue.run cases promote <dataset> --hypothesis H --person P --by NAME --reason TEXT --ack-all [--run-dir out/<dataset>] [--approvals-file F]`: prepares offline, prints the case, every missing element and every check, refuses if anything makes it unpromotable, needs `--ack-all`, asks for the person's employee number, then appends one `candidate_promoted` row (same lock and format as the server). The run directory needs a `snapshot.json` (its `run_id`).
- `uv run python -m auditclue.run cases revoke-promotion <dataset> --hypothesis H --person P --by NAME --reason TEXT`.
- `accuse --send --approvals <run dir>/approvals.jsonl` builds and sends a promoted finding only under rule 5 above; a preview file (`--approved`) never approves a promoted case.
- `cases revoke-promotion` works without a valid snapshot: it voids every pending authorisation of `F-<person>` from the approvals rows and appends the revocation.

## Research routes (task 29): "What else could this be?"

Background for the auditor only. Neither route changes a case, a finding, a review or anyone's status, and neither writes to the approvals file. Both need the bearer token and keep every guard (Host, Origin, JSON content type on the POST).

### `GET /research/schemes/{scheme}`

`{scheme}` is a hypothesis' `scheme` from the snapshot (`phantom_supplier`, `ghost_payroll`, `expense_claims`, `duplicate_payments`, `split_purchases`, a lead pattern such as `unregistered_payee` or `self_approval`), a cluster id or a catalog scheme id. It is mapped through the hand review in `auditclue/research.py` (`cases.SCHEME_OF_PATTERN` backwards to the detectors, then the `REVIEW` entries that list those detectors, then their `CLUSTERS`) to research/catalog.json. No network call.

```
GET /research/schemes/ghost_payroll
Authorization: Bearer <token>
```

`200` (lists shortened):

```json
{
  "scheme": "ghost_payroll",
  "cluster_id": "ghost_employee",
  "title": "Pay to someone who isn't there",
  "description": "Pay goes to someone who does not work there: a made-up person or a leaver still on the payroll.",
  "ledger_signals": [
    {"text": "Duplicate bank routing/account numbers across \"different\" employees", "sourced": true},
    {"text": "Records with unusually low or no tax withholding and missing benefits elections", "sourced": true}
  ],
  "documents": ["personnel_file", "timesheet", "payslip", "payroll_register"],
  "free_records": ["staff directory"],
  "innocent_lookalikes": [
    "Legitimate duplicates happen (married couples, roommates), but they should be rare and explainable",
    "Paying former employees after their termination date due to an administrative error"
  ],
  "sources": [
    {"title": "Ghosts on the Ledger: How Payroll Analytics Can Help Exorcise Phantom Employees and Employers",
     "url": "https://tax.thomsonreuters.com/news/ghosts-on-the-ledger-how-payroll-analytics-can-help-exorcise-phantom-employees-and-employers"},
    {"title": "Ghost Payroll Fraud: Warning Signs & How to Stop It (2026) | Steph's Books",
     "url": "https://stephsbooks.com/blog/ghost-payroll-fraud"}
  ],
  "detectors": ["payee_account_held_by_other", "leaver_paid_or_reactivated", "payroll_outliers"],
  "coverage": "partial",
  "detectable": true,
  "practice": "confirmed culprit; pay after leaving was looked for and explained by approved HR actions",
  "related": [],
  "basis": "Ledger signals, innocent look-alikes and sources come from cached web research (Tavily), extracted by a model and reviewed by the team; the description and the documents are hand-written. Background only: it never changes a case."
}
```

- `ledger_signals` (at most 6): `sourced: true` when the signal's words occur in the cited web text, `false` when the model paraphrased it (show it as "inferred"). `innocent_lookalikes` at most 4, `sources` at most 5, never from the excluded low-quality domains (social networks, homework sites, content farms: `research.EXCLUDED_DOMAINS`).
- `documents` are document kinds the tool can request; `free_records` are records files. `related` lists other clusters that share a detector (`{"cluster_id", "title"}`); fetch them with the same route.
- `404 not_found` `{"error": {"code": "not_found", "message": "No research brief for this scheme."}}` for a scheme with no brief (unknown, or out of scope). The message never repeats the path.

### `POST /research/lookup`

```
POST /research/lookup
Authorization: Bearer <token>
Content-Type: application/json

{"description": "payments to a vendor with no registered address approved by the person who prepared them"}
```

The body is exactly `{"description": str}` (1 to 300 characters, whitespace collapsed; other keys give `422`).

**The firewall, fail closed.** On every lookup the server loads the case's terms afresh: the records of the served run (`RUN_DIR/records`: staff names and employee numbers, supplier and customer names, the company's `Source` name, every City and Site), the document facts of the dataset (`--dataset`, or `--facts-dir`: household contacts, owners, banks, addresses read from fetched documents) and the names the board shows (the snapshot's person and subject nodes and `labels.company`). If any of this cannot be loaded, nothing is searched: `503 research_unavailable` says why, for example `Research lookups are unavailable: cannot load case names for the served run: no City or Site column.` Then `auditclue.research.check_query` checks the description and the full query; the search itself goes through `TavilySearch.search`, which checks again (the one place that sends). A query is never scrubbed, only refused.

`200`:

```json
{
  "query": "payments to a vendor with no registered address approved by the person who prepared them fraud scheme red flags",
  "check": {"result": "passed", "rule": null},
  "cached": false,
  "results": [
    {"title": "Billing schemes explained", "url": "https://good.example.org/a", "snippet": "first 400 characters of the page text ..."}
  ],
  "summary": "Three neutral sentences from Gemini, or null.",
  "notice": "Background from a public web search; it changes no case and no one's status. Only the generic description above was sent, after it passed the check against the case's names."
}
```

- `results`: at most 5 (Tavily's `max_results`), excluded domains dropped, only `http(s)` URLs, `snippet` at most 400 characters. `summary` is `null` without a Gemini key, without results, or if Gemini fails; the results stand either way.
- `cached: true`: the same query (case and spacing ignored) was searched before for this run directory; the answer comes from `RUN_DIR/research_cache/` and costs no search.

**Blocked:** `400` with the rule that fired and nothing searched. The blocked word is never repeated, in the response or the log:

```json
{"error": {"code": "unsafe_query",
           "message": "query contains a name from the case; describe the finding generically. Nothing was searched.",
           "details": {"rule": "case_name"}}}
```

| `details.rule` | Fires on |
|---|---|
| `case_name` | any distinctive word of a staff, supplier, customer or company name, a city, site or street, a party from the documents, or a name on the board (also fused or inflected, e.g. "Brookfanes") |
| `number` | a number that could identify something: anything but a count of up to 3 digits, a year 1900-2099, a percentage or an ordinal; digits joined to letters; more than two numbers |
| `case_identifier` | an employee number of the case |
| `non_latin` | letters outside the Latin script |

**Other errors:** `503 research_unavailable` (no Tavily key, the server was started without `--dataset`/`--facts-dir`, no valid snapshot, or the case's terms cannot be loaded; the message says which); `429 research_rate_limited` with `Retry-After` (one live search per 10 s); `429 research_cap_reached` (20 live searches per run directory, counted from the lookup log, so a restart does not reset it); `502 research_provider_error` (Tavily failed, e.g. `Tavily search failed with HTTP 401.`); `422 invalid_request`. A cached query is neither rate limited nor counted.

**Log:** `RUN_DIR/research_lookups.jsonl` (`out/research-<name>/` for a run directory inside `tests/`), one line per lookup: `{"at", "query", "result": "passed" | "blocked" | "error", "rule", "results", "live", "cached"}`. `query` is written only for a query that passed the check; for a blocked one it is `null`.

**Start:** the server still starts without `TAVILY_API_KEY`; the route then answers 503. For lookups on a real run: `uv run python -m auditclue.api --run-dir out/final --dataset final` (the dataset gives the facts directory).

## Adapter (`auditclue/adapter.py`): the run directory from the pipeline

`uv run python -m auditclue.run export practice` (default `--out out/practice`) prepares the dataset offline and writes `snapshot.json`, `run.jsonl`, `documents/` (every served document, copied) and `records/` (the records `index.csv` and every file it lists). `step` and `run` write the same directory after `prepare` and after every batch (`--export-dir`, `--no-export`). Serve it with `uv run python -m auditclue.api --run-dir out/practice`. The export never calls the network, and it never sends anything.

**State mapping** (case-file status to contract state):

| The hypothesis has ... | `hypotheses[].state` |
|---|---|
| a finding whose person has a standing accusation (accusation logs) | `ACCUSED` |
| a finding authorised in `approvals.jsonl` for its current fingerprint, not yet sent | `APPROVED_FOR_SUBMISSION` |
| a finding: a `ready` case whose accusation `build_payload` can build, or a strong candidate with a standing auditor promotion that still matches its evidence (`promoted: true`) | `READY_FOR_REVIEW` |
| only `cleared` cases (at least one) | `CLEARED_FOR_HYPOTHESIS` |
| anything else: `open`, `strong_candidate`, `held`, or no candidate yet | `SUSPICION` |

- **People and edges:** a person node or person–subject edge uses the same scale. In addition, `strong_candidate`, `held`, or an `open` case with evidence components gives `SUSPICION`. Only cleared cases give `CLEARED_FOR_HYPOTHESIS`. Anything else, such as the clerk who only keyed the entries, stays `UNFLAGGED`.
- **Not used by the adapter:** `EVIDENCE_REQUESTED` (each step requests and reads before it exports). `WITHDRAWN` is used since task 34 (an accusation the organisers withdrew).
- **Candidates:** `strong_candidate` and `held` cases never become findings by themselves, so they never carry a sendable accusation. They are listed in `persons[]`, and the hypothesis's `gaps` say why they are not ready (the gate's reasons). The only exception is an auditor's promotion of a strong candidate (see "Auditor promotion"); every strong candidate is also listed in `candidates[]`.

**Where each field comes from** (no text is written by the adapter except the short labels named here):
- **`findings[]`:**
  - one per person with ready cases, merged as `accuse --send` merges them: `finding_id` is `F-<person_id>`, and `hypothesis_id` is the primary case;
  - `accusation` is exactly what `auditclue.run.ready_payloads` (that is, `accuse.build_payload` with the template reasoning) returns, and the approval hash is `accuse.approval_fingerprint`;
  - **`accusation.employee_id` is the employee number** (what the accuse API wants and what the approval hash covers), not the `p-…` person id the golden mocks use. `check_references` still reports `employee_id != person_id` for every finding. The adapter's `problems()` drops exactly that remark when the value equals the person's `employee_no`, and fails the export on any other problem.
- **Evidence:** case-file evidence items, counter-facts and cross-check mismatches, summaries verbatim. The refs map as follows:
  - a document ref becomes a `field` ref (`field` = the reader's locator, `document_value` = the fact's verbatim quote);
  - a register ref becomes a `row` ref into the records file, located by its cell values (`row_key` = first cell);
  - a ref that does not resolve is left out, and the export notes it.
- **`not_responsible_reason`:** the gate's not-to-blame sentence, only on `cleared` persons. It carries the clearing counter-facts' evidence ids, and only when those cite a document or a record.
- **`hidden_links`:** `declared_interest` (`declared: true`, `declared_on` = the register row's Filed-on date, `declared_late` against the hypothesis's first entry) and, for an undeclared ownership or shared account, `declared: false`.
- **`gaps`:** the case gaps, plus these labelled lines:
  - `document needed: …` from `document_requests`;
  - `open check: …` from the innocent checks;
  - the strong-candidate and held reasons.
- **`requests[]` and `request` events:** one per line of `state/pbc.jsonl`, numbered `R-001…` in log order, so the numbers are stable.
  - `selection_reason` is the loop's recorded reason. A request made outside the loop says so.
  - `step` groups the requests of one loop batch; every request made outside the loop is its own step.
  - `budget_spent` is the server's metered total when the log has it. `budget.spent` is the same figure, so it includes units spent outside our log.
- **`topsis_score`** is the selector's current value of the hypothesis's best requestable entry. It is 0 once nothing more is worth requesting, for example on a ready, cleared or accused hypothesis. `rank` orders by it.
- **`parse_rate_by_source`** is 1.0 for every source: ingest refuses a ledger with any malformed value.
- **Not filled:**
  - `control_spent` is 0 and `control_reserved` is left out (no control sample; see "Additions 2026-11-28");
  - `verified_loss` is null (the per-case amounts are in `findings[].severity`, see "Additions 2026-11-28");
  - `policy_refs` are empty;
  - `policies` are the authority-matrix approval limits only;
  - `review` stays null: the API overlay carries it;
  - `comparison` events are not written.
- **Accusations:** a sent accusation is taken from the accusation logs (ours and the manual log) by person id, employee number or name, latest first. Its `practice_result` is the API's response; `entries_matched` and `entries_cited` default to 0 and the cited count when the response omits them. `twofa_mode` is `vonage` only for an approval that Vonage verified. The finding still shows the current payload, which may differ from what was sent.

**The run log is append-only and rebuilt from the inputs.**
- Each export appends only what is not yet in the log: new requests, with `ranking` events before and after a loop batch; `state_change` from the last logged state to the current one, so the chain always holds; `verify` for new findings; `accusation` for newly sent ones; and `review_decision` for review rows in `approvals.jsonl`.
- An unchanged state appends nothing and leaves `snapshot.json` untouched (`generated_at` included).
- `run_id` is kept from the existing snapshot, so approvals stay valid across re-exports.
- **Atomic writes:** `snapshot.json` is written to a temp file and renamed. Documents and records are copied the same way and before the snapshot, so the server never lists a file it cannot serve.
- **Before writing,** the export validates the snapshot and every event, and refuses to write any text that holds a configured secret, the 2FA phone number or an absolute path.

## For the frontend (what the UI in `web/` should change)

1. **Accuse result:** `POST /accusations` returns `202` and means "authorized, waiting to send". Show the per-finding `accusations[].status`, and label the stage "Authorized: the pipeline sends it" instead of "Result". The accused state arrives in a later snapshot.
2. **Second batch:** build the batch from findings with `review.decision == "approved"`, `external_status == "not_accused"` and **no `authorization`**. The server also skips authorised ones, reporting them as `already_authorized`.
3. **Practice:** send `otp_code: null`; no code step is needed in either mode. On the Final in vonage mode, show the code step.
4. **OTP request:** send `{"finding_ids": [the batch]}` with `Content-Type: application/json`. Show `notice` and `offline_code` in offline mode, and `sent_to` and `expires_at` in vonage mode.
5. **After approving:** read `review.decision` and `authorization` for the chips and the "approved" count. The server never changes hypothesis, node or edge state; those move when the pipeline writes the next snapshot.
6. **Withdraw:** send `DELETE` with `Content-Type: application/json`. Hide the button and show "withdrawal requested" when `accusations[].withdrawal_requested_at` is present.
7. **Offline label:** take it from `findings[].authorization.twofa_mode` / `twofa_verified` (or the 202 response), not from `accusations[].twofa_mode`.
8. **Errors:** show `error.message` from the JSON body. For `409 text_changed`, show `error.details.accusation` and ask the auditor to review again.
9. **Review:** send `fingerprint` (copied from `findings[].fingerprint` of the snapshot on screen) with every review, so a decision is never recorded against text the auditor did not see.
10. **Records:** open `row` / `passage` refs at `view_url` (`/records/<path>`) under the API base. Highlighting uses `row` / `row_key` / `passage` (see 0.3).
11. **CSV documents:** open `view_url + "?inline=1"` in the iframe (the server sends `text/plain`).
12. **Port:** run `next dev` on 3000 or 3111, or start the server with `--cors-origin http://localhost:<port>`. Use `http://localhost:8000` or `http://127.0.0.1:8000` as the API base; another host name needs `--allow-host`.
13. **Content type:** send `Content-Type: application/json` on every POST and DELETE, including the bodyless OTP request. The current `post()` helper already does this for POST.
14. **Token:** send `Authorization: Bearer <token>` on every call except `GET /health`; fetch documents and records with the header (a link or `<iframe src>` cannot carry it, and the query string is never accepted). On `401 unauthorized` go back to the start screen. `GET /health` answers without a token: use it for "connected" / "cannot reach the backend".

15. **Research drawer and lookup box (task 29):**
    - **"Scheme brief & sources" drawer** on each hypothesis, next to its scheme name: `GET /research/schemes/{hypothesis.scheme}` (URL-encode it). Show `title`, `description`, `ledger_signals` (mark `sourced: false` as "inferred"), `documents` ("documents that settle it"), `innocent_lookalikes`, `sources` as links (`title`, opening `url` in a new tab with `rel="noopener noreferrer"`), `practice`, and `related` as further drawers. On 404 hide the drawer. Label it as background from web research that never changes the case.
    - **"What else could this be?" box:** a one-line text field and a button; `POST /research/lookup {"description"}`. Show a badge from the outcome: **passed** (`check.result == "passed"`) with the `summary` (if not null) and the `results` as source links with their `snippet`; **blocked** (`400 unsafe_query`) in red with `error.message` and `details.rule`, keeping the text field so the auditor can rephrase; `503`/`429`/`502` as a neutral note with `error.message` (respect `Retry-After`). Show `notice` under the results. Tell the auditor in the placeholder to describe the pattern without names, numbers or places, e.g. "payments to a vendor with no registered address approved by the person who prepared them". Never prefill it from the case.

16. **Severity, order and viewer keys (task 25):** sort findings and candidates by `severity` (band, then amount), list hypotheses by `display_order`, mark cited places with `ref.quote` / `ref.header_line`, list `documents[].fields`, show `budget.metered_units` next to `budget.spent`, and treat `budget.floor` and `budget.control_reserved` as optional. Every key is described in "Additions 2026-11-28" below.

### Answers to the frontend's questions (BACKEND_TASKS task 6, from the code)

1. **`POST /accusations/otp`** takes an optional body `{"finding_ids": [...]}` (send it: the batch you will authorise). It returns `200 {"twofa_mode": "offline" | "vonage", "expires_at": "YYYY-MM-DDTHH:MM:SSZ", "finding_ids": [the bound batch]}`, plus `offline_code` and `notice` in offline mode, or `sent_to` (`"•••23"`) in vonage mode. **There is no challenge id to keep**: the server holds the one active challenge, bound to those finding ids and their fingerprints. Send back exactly that batch in `POST /accusations {"finding_ids": [...], "otp_code": "123456"}`; a different batch or changed text gives `403 otp_batch_mismatch`. A new code request replaces the old code (30 s cooldown, `429 otp_cooldown` with `Retry-After`).
2. **The three stages**, per finding, in the snapshot after the `202`:
   - **authorised, not sent:** `findings[].authorization` is present (`{"status": "authorized", "batch_id", "at", "twofa_mode", "twofa_verified"}`), `findings[].external_status == "not_accused"`, `accusations[].status == "not_sent"` (the API overlays `authorization` immediately; the hypothesis becomes `APPROVED_FOR_SUBMISSION` at the next export);
   - **sent:** `accusations[].status == "sent"` with `accusation_id` and `sent_at`, `findings[].external_status == "accused"` and `findings[].accusation_id` set; `authorization` disappears; the hypothesis is `ACCUSED`. A row becomes `sent` only after the organisers' API answered, so there is no separate "sent, waiting for the answer" stage;
   - **answered:** on practice `accusations[].practice_result` is non-null (`correct`, `found`, `culprits`, `wrong`, `entries_matched`, `entries_cited`, optional `message`). On the Final the answer carries no verdict: `practice_result` stays `null`, and `sent` with an `accusation_id` is the last stage.
   - **withdrawn:** `accusations[].status == "withdrawn"` (keeping `accusation_id` and `sent_at`), `findings[].external_status == "withdrawn"` with `findings[].withdrawn_at`, the hypothesis is `WITHDRAWN` (rank below `READY_FOR_REVIEW`: an active finding of another person on the same hypothesis wins; `APPROVED_FOR_SUBMISSION` once re-authorised after the withdrawal); no `withdrawal_requested_at` overlay any more. The finding can be reviewed and authorised again (task 46): treat `withdrawn` like `not_accused` for the review and accuse buttons.
   `accusations[].status` can also be `failed` (contract enum); the adapter does not write it. `accusations[].twofa_mode` is what the sent approval used; before sending read `findings[].authorization.twofa_mode`.
3. **Error codes are stable**; branch on `error.code`, show `error.message` (wording may change). The second-factor codes are `otp_wrong` (the message says how many attempts are left), `otp_expired`, `otp_attempts_exhausted`, `otp_missing`, `otp_required`, `otp_batch_mismatch`, `otp_cooldown`, `otp_pending`, `twofa_provider_error`; not `wrong_code` / `code_expired`. `not_approved`, `not_verified`, `already_accused`, `already_authorized`, `nothing_to_accuse`, `text_changed`, `unauthorized`, `snapshot_unavailable`, `approvals_corrupt` are as listed above.
4. **`GET /runlog`:** send the last `seq` you hold (`after_seq=<last seq>`), not 0. `after_seq=0` re-sends the whole log every poll (thousands of lines on a long Final run); the server never drops or renumbers events, so the last seq is a safe cursor. Lines are sorted by `seq`.

### Second factor on Vonage (BACKEND_TASKS task 7)

`.env` needs `VONAGE_API_KEY`, `VONAGE_API_SECRET`, `VONAGE_VERIFY_TO` (the phone on stage, E.164) and optionally `VONAGE_BRAND` (1–16 characters, default "Audit Clue"). Start:

```
AUDITCLUE_UI_TOKEN=... uv run python -m auditclue.api --run-dir out/final --dataset final --twofa vonage
```

(or `AUDIT_CLUE_TWOFA=vonage` in `.env`). Missing credentials stop the server at startup; a provider failure is `502 twofa_provider_error` and never falls back to offline. Tested live once (28 Nov): start → SMS arrived → the correct code gave `ok`; checking the same, used code again gave `expired`. For the fallback restart without `--twofa vonage` (offline): the UI then shows "2FA bypassed: offline" from `twofa_mode`, and every authorisation records `twofa_verified: false`. On practice a code is optional in either mode; on the Final in vonage mode `POST /accusations` needs it.

### Deployment (BACKEND_TASKS task 4: a decision for the team, nothing is set up)

The UI is served over HTTPS, so the browser can only call an HTTPS API. The option that needs no new infrastructure: **the laptop that runs the pipeline serves the API, behind an HTTPS tunnel** (for example `cloudflared tunnel --url http://127.0.0.1:8000` or `ngrok http 8000`). The server keeps listening on 127.0.0.1 only; start it with `--allow-host <the tunnel's host name>` and the deployed origin in the CORS list (the default includes `https://auditclue-two.vercel.app`). The run directory and `approvals.jsonl` stay on the laptop's disk, and there is exactly one instance.

**Exposure:** the run directory holds the audited company's records and every requested document. With a tunnel they are reachable from the internet by **anyone who holds the UI token**, and that token is typed into a browser, so treat it like a password: a fresh random token per event, never in a link, a screenshot or the repo, and stop the tunnel when it is not needed. The token is the only access control (no accounts); the second factor protects only authorisation. Anyone with the token can read the case and record reviews or promotions. A tunnel address that is quick to create is also public, so `GET /health` is reachable by anyone; it shows only the contract version, profile and whether auth is on.

### Engine panel (`GET /engine`, task 33)

A read-only route for a "Powered by ClickHouse" panel, e.g. "Powered by ClickHouse: 1,000,000 ledger lines, 2,140 queries, 31.2 s". Same bearer token as every other route. The server never opens the database for it (chDB allows one process per database, and the pipeline holds it while it runs): `tables`, `version` and `ledger_lines` come from `data/<dataset>/state/clickhouse_stats.json`, written by `ingest` (and refreshed by `uv run python -m auditclue.run clickhouse <dataset>`); `queries` from the query journal `data/<dataset>/state/clickhouse_queries.jsonl`, which every pipeline query appends to. The dataset is `--dataset` of the server, else the snapshot's `dataset`; with neither the route answers `503 engine_unavailable`. Before the first ingest `version` and `ledger_lines` are `null` and `tables` is empty. `queries` counts every query since the journal began (it rotates at 64 MiB); `slowest` is the top 10 by time, `sql` whitespace-collapsed and cut at 2,000 characters; `bytes` is the table's compressed size on disk.

Example (practice, shortened to three tables and two queries):

```json
{
  "engine": "ClickHouse (chDB embedded)",
  "version": "25.8.2.1",
  "tables": [
    {"name": "entries", "rows": 45165, "bytes": 1522380},
    {"name": "ledger_lines", "rows": 107930, "bytes": 3392198},
    {"name": "staff", "rows": 350, "bytes": 12759}
  ],
  "queries": {
    "count": 166,
    "total_ms": 18972.0,
    "slowest": [
      {"label": "leads:source_roles", "ms": 2347.5, "rows": 2,
       "sql": "WITH cp_parties AS ( SELECT party_id, min(name) AS party_name, norm, ..."},
      {"label": "leads.employees:prepare_employee_table", "ms": 1861.3, "rows": 0,
       "sql": "CREATE TEMPORARY TABLE ac_emp_c8793293 ENGINE = Memory AS WITH emp_staff AS ( ..."}
    ]
  },
  "ledger_lines": 107930
}
```

`label` is the pipeline module and function that ran the query; `rows` is the number of result rows (0 for a `CREATE ... AS SELECT`). Poll it rarely (once a minute is plenty); it is cheap but re-reads the journal file.

## Additions 2026-11-28 (task 25): severity per case, display order, viewer keys

All keys are optional and additive: nothing is renamed, and a consumer that ignores them sees the same snapshot as before. The golden files carry one example of each (`tests/golden/snapshot.json`, regenerated by `tests/golden/build_golden.py`).

### `findings[].severity` and `candidates[].severity`

How serious one case is, for every finding and every strong candidate. Computed by `auditclue.adapter.case_severity`, deterministically, from the ledger and the case file; no LLM.

```json
"severity": {
  "documented_amount": 39150.0, "documented_entries": ["GJ-2025-0099101", "GJ-2025-0099102", "GJ-2025-0099103", "GJ-2025-0099104"],
  "extent_amount": 0.0, "extent_entries": [],
  "gain_to_person": 39150.0, "gain_basis": "payments into an account the documents tie to the person or their household",
  "exposure": 39150.0, "exposure_entry_count": 4,
  "period_first": "2025-06-12", "period_last": "2025-07-22", "entry_count": 4,
  "band": "high",
  "band_basis": "39,150.00 is 9.3 times the company's median entry of that source (4,200.00) and 3.92 times the person's approval limit (10,000.00)",
  "scale_source": "Accounts Payable", "median_entry": 4200.0, "approval_limit": 10000.0,
  "sentence": "Documented 39,150.00 over 4 entries (Jun–Jul 2025); the documents show 39,150.00 gained by the person."
}
```

- **`documented_entries` / `documented_amount`:** the cited entries (a finding: exactly `accusation.transaction_ids`; a candidate: the entries `accuse.select_entries` would cite) and the sum of their amounts (an entry's amount is the sum of its debit lines). **Money is counted once:** an entry is left out of every sum when another entry of the same set, from a different ledger source, names its document number in its memo (the payment that settles that invoice is the money that left).
- **`extent_entries` / `extent_amount`:** the further ledger entries of the same kind that `accuse.extent_sentence` counts (the sentence in the reasoning: later entries of the same source for a staff record the person created or changed; later copies of the duplicate pattern for a supplier whose bank details they changed). The adapter does not repeat that rule: it asks the function, and an entry the ledger returned to it is in the extent exactly when citing it too lowers the sentence's count by one. `extent_amount` is what these entries add to the sum, counted once.
- **`gain_to_person` / `gain_basis`:** only where the documents show it: the gate's own figure for a claim above its receipt (`own_claim`), plus the scheme entries the gate tied to an account of the person or their household (`arranged_routing`). Absent otherwise (an undeclared interest or a scheme with no personal gain).
- **`exposure` / `exposure_entry_count`:** every ledger entry of the case's hypotheses (the finders' entries for the same payee or pattern) plus the documented and extent entries, counted once. Exposure is money at risk, not shown to be loss.
- **`period_first` / `period_last` / `entry_count`:** over the documented and extent entries.
- **`band`** (`low`, `medium`, `high`, `very_high`) on this company's own scale, for the amount A = documented plus extent, counted once. Two scales; the higher band wins:
  - the company's median entry amount (`quantileExact(0.5)` over every ledger entry) of the source that carries most of the documented amount (`scale_source`, `median_entry`): A below one median is low, below 10 medians medium, below 100 medians high, else very high;
  - the person's approval limit from the authority matrix, by their title (`approval_limit`; absent when unknown or unlimited): A at or above the limit is at least high, at or above 10 times the limit very high; below it the scale does not raise the band.
  The thresholds are decades and the limit itself; none is fitted to practice. `band_basis` states the ratios in words.
- **`sentence`:** one plain sentence for the auditor and the pitch, built from the numbers above.

### `hypotheses[].display_order` and `hypotheses[].scheme_description`

- `display_order` (1…n, every hypothesis) puts conclusions first so the UI does not have to guess from `topsis_score` (which is 0 for ready, approved and accused hypotheses, because nothing more is worth requesting there). Order: `ACCUSED`, `APPROVED_FOR_SUBMISSION`, `READY_FOR_REVIEW` (within each, the most serious finding first: band, then documented plus extent amount), then `SUSPICION` hypotheses with a strong candidate, then with a held case, then the other open ones by `topsis_score` (highest first), then `CLEARED_FOR_HYPOTHESIS`; ties by `hypothesis_id`. `rank` keeps its old meaning (order by `topsis_score`).
- `scheme_description`: one plain sentence per scheme value, from a table in `auditclue/adapter.py` (`SCHEME_DESCRIPTIONS`, worded after research/SCHEMES.md). Absent for a scheme value the table does not know.

```json
{"hypothesis_id": "H-009", "scheme": "ghost_payroll", "display_order": 1,
 "scheme_description": "Pay goes to someone who does not work there: a made-up person or a leaver still on the payroll."}
```

### Viewer keys on refs and documents (frontend BACKEND_TASKS task 8)

- **`ref.quote`** on `field` refs: text from the fact's stored quote that is found in the document's own text (`record_text`, matched with `passage_found`: whitespace-insensitive). The adapter tries the whole quote, then the quote after its `Label:` prefix, then the raw value, and sets the first one found; when none is found (for example an image, or a value the reader normalised) the key is absent rather than guessed. On `passage` refs `quote` is the passage itself when it is found in the records file.
  `{"type": "field", "document_id": "doc-99990000000000000a01", "page": 1, "field": "bank_account", "document_value": "…4471", "registry_value": "…4471", "quote": "ACCT-999900004471"}`
- **`ref.field` for CSV documents** is the column header (from the reader's locator `col "<header>"`, else the fact's label). `ref.page` is set from a `page N` locator (PDFs), else null.
- **`ref.header_line`** on `row` refs into records CSVs: the 0-based physical line of the header row. The rule is uniform: the header is the first record after the first blank line (the preamble block ends at the blank line), or the first record when the file has no blank line (`index.csv`). The preamble length differs between files (4 to 12 lines on practice), so the number is given per ref.
  `{"type": "row", "file": "company/authority-matrix.csv", "row": 6, "view_url": "/records/company/authority-matrix.csv", "row_key": "purchasing_mgr", "header_line": 4}`
- **`documents[].fields`:** `[{"field", "value", "page"}]`, the document's established facts in file order (not `needs_review`, not an unverified LLM quote; table-row and name-mention facts left out), `field` = the fact's label (else its kind), `value` = the normalised value (else the name), `page` from a `page N` locator; at most 60 per document. Absent when the reader established nothing.
  `"fields": [{"field": "Payee", "value": "Mockvale Supply Co", "page": null}, {"field": "Bank account", "value": "ACCT-999900004471", "page": null}]`

### Budget and stage 0

- **`budget.metered_units`:** the organisers' metered total (`transaction_units` of the highest `server_usage` in `state/pbc.jsonl`), next to our own `spent`. Absent when the log has no server figure.
- **`budget.floor`** is now optional: the larger of the culprits the practice API reports, the number of findings, and the stated number of people to find (`data/<dataset>/brief.json` `{"people_to_find": n}` if present, else the organiser's Datasets page: practice 6, final 20). Absent when none is known; never 0.
- **`budget.control_reserved`** is now optional and absent when no control sample is reserved (always, today).
- **`stage0.engine`:** the literal `"chDB, embedded ClickHouse"`. **`stage0.timings_seconds`:** `{"leads": seconds}` from the last `prepare` in the exporting process (a clock value: the determinism check ignores it, and a re-export after a new prepare rewrites the snapshot). Ingest is a separate command whose time `prepare` does not see, so it is not included. `stage0.ledger_lines` was already there.
- **The `stage0` run-log event** gains `ledger_lines` and `engine` (only in a log started after this change; the event is written once per run directory).

```json
"budget": {"unit": "entries", "cap": 300, "spent": 5, "floor": 6, "control_reserved": 30, "control_spent": 1, "metered_units": 5},
"stage0": {"ledger_lines": 107930, "entries": 45165, "...": "...", "engine": "chDB, embedded ClickHouse", "timings_seconds": {"leads": 20.6}}
```

## Additions 2026-11-28 (task 37): accomplice candidates and review notes

All keys are optional and additive; the golden files carry none of them (the mini case has no pair), so they were not regenerated.

- **`candidates[].kind`** `"accomplice"` and **`candidates[].accomplice_of`** `{"person_id", "hypothesis_id", "relation": "peer" | "instructing_superior"}` (both present or both absent): the second person of a pair, found by `auditclue.accomplices` next to a finding (or strong candidate) of `accomplice_of.person_id` on `accomplice_of.hypothesis_id`. It is an ordinary strong candidate in every other key: the same `checks`, `refusals`, `missing_elements`, promotion route and rules. Nothing about it is ever accused automatically. Show it next to the primary's finding ("acted with ...").
- **`findings[].review_notes`** `[text]`: the accused person acted on a superior's written instruction for this act, e.g. `"instruction from Hector B. Lanne on 2025-03-01 [doc-...]: review who is responsible"`. The same text is an `open check:` gap of the hypothesis. Show it as a blocking note before review. **Enforced (task 46):** `POST /findings/{id}/review` with `decision: "approved"` on a finding that has `review_notes` needs the optional body field **`acknowledged_review_notes`** `[text]`, exactly the finding's `review_notes` (as strings, any order); otherwise `409 review_notes_unacknowledged` with `details.review_notes`. Optional, but required whenever notes exist; a rejection needs none. The `review` row then carries `acknowledged_review_notes` (absent on rows without notes). An approval or authorisation that did not acknowledge the finding's current notes (for example recorded before a later export raised a note) does not count: the overlay shows no decision, OTP/authorise answer `409 not_approved`. `accuse --send` refuses a finding whose authorising approval (the last `review` row before the `accusation_authorized` row) did not acknowledge each current note; a `--approved` preview file never does. **One rule for server and sender (task 50):** an authorisation counts only when the last `review` row of the finding recorded before its `accusation_authorized` row is an approval that acknowledges every current note, and no `authorization_revoked` row or `rejected` review of the finding follows it.
- **Review notes, the export and the server (task 52):** the export's `APPROVED_FOR_SUBMISSION` (`adapter._approval_counts`) and the server's overlay (`api._State.acknowledged_before`) apply that same rule: an authorisation counts only if the last `review` of the finding before its `accusation_authorized` row approved it acknowledging every current note; a review recorded after the authorisation never makes it count, so approving again after a new note needs a new authorisation (OTP).

```json
"candidates": [{"hypothesis_id": "H-1a2b3c4d5e", "person_id": "p-91003", "status": "strong_candidate", "...": "...",
                "kind": "accomplice", "accomplice_of": {"person_id": "p-91002", "hypothesis_id": "H-1a2b3c4d5e", "relation": "peer"}}]
```

## Additions 2026-11-28 (task 40): merged cases, who the text clears, CSV cells, stale results

All keys are optional and additive. The golden files carry `hypotheses[].finding_ids` and `accusations[].sent_payload_current` (regenerated by `tests/golden/build_golden.py`).

- **`hypotheses[].finding_ids`** `[finding_id]`: the findings whose accusation covers a ready case of this hypothesis. A person's ready cases are merged into one finding (`F-<person_id>`, `hypothesis_id` = the primary case), so a merged case has **no finding of its own** but names the carrying one here. Show such a case as "part of the finding on <person>" with a link to the finding's hypothesis, never as an item that needs a decision; open the board on the first case that has its own finding. Absent on a hypothesis no finding covers.
- **`findings[].not_to_blame`** `[{"text", "person_ids", "refs"}]`: the accusation's own "Not to blame:" line, one row per sentence, read from the finished `accusation.reasoning` (so the board and the text sent cannot disagree; `accuse.py` decides who is named and why). `person_ids` are the person nodes the sentence names ("Name (p-id)" or a staff name; never the accused); `refs` are its bracketed sources as `field` refs (a document; `field: "document"`) or `row` refs (a records file and row). A sentence that names no person node is left out; absent when the text clears no one.
  `{"text": "Robin X. Sampleton (p-99902): acted on Dana Q. Mockford's written request of 2025-06-01 [doc-99990000000000000a01].", "person_ids": ["p-99902"], "refs": [{"type": "field", "document_id": "doc-99990000000000000a01", "page": null, "field": "document", "document_value": null, "registry_value": null}]}`
  Show each named person as not to blame on every case the finding covers (with the sentence and the links), and never label a person who has a finding of their own elsewhere "the trap": link to their case.
- **`field` refs into CSV documents** gain `row` (1-based data row after the table's header), `row_key` (that row's first cell) and `header_line` (0-based physical line of that table's header), read from the file for the reader's locator `table N row R col "X"` / `table "Title" row R ...`; `quote` is then the cell itself. A preamble key (`header "K"`) sets `field: "K"` and `quote` = its value (no `row`: rows count from a header). The blocks are split as `auditclue/reader_csv.py` splits them (blank lines end a block; a first block of key/value pairs is the preamble; a one-cell first line is a table's title).
- **One fact per document ref:** a step that lists several documents now takes the document, `field` (locator) and `quote` from **one** fact: the one whose text the step's summary quotes (longest match), else its first. Before, the locator could be one document's and the quote another's (a "Beneficiary account" label marking a home address).
- **`documents[].fields`:** for facts whose label names a person's column (`changed_by`, `owner_of`, `director`, `household_contact`, `sent_message`, `received_message`) `value` is the person (`subject_name`), not the fact's other value (the changed field, the share, the subject line); `ref.quote` follows the same rule.
- **`accusations[].sent_payload_current`** (bool, on `sent` and `withdrawn` rows): the payload sent equals the finding's current `accusation` (name, employee_id, transaction_ids, document_ids, reasoning). When false, show the `practice_result` as "result of an earlier version", not as the result of the text on screen.

## Additions 2026-11-29 (task 56): why a finding is not sent

Both keys are optional and additive (`{"reason": text, "since": timestamp | absent}`); absent when they do not apply.

- **`findings[].send_blocked`**: an earlier send of this person has an unknown outcome (a timeout, a 5xx, or a sender stopped during the POST). No sender (the running loop or `accuse --send`) sends this person until `GET /accuse` settles it (the loop asks every 30 s) or the operator marks it not sent after checking by hand. `since` is when the attempt was made. Show it instead of "Authorized — waiting to send", e.g. "Outcome unknown — blocked until the organisers' list settles it".
- **`findings[].authorization_stale`**: the finding has an authorisation, but for an earlier text (the case changed after it was authorised); the sender refuses it and the finding is back at READY_FOR_REVIEW. `since` is the time of that authorisation. Show it next to Approve…, e.g. "Authorised for an earlier text — review the current one". Never set on an accused or withdrawn finding.

## Additions 2026-11-29 (task 64): operated by an agent - status, alerts, notes, plan, opening

The tool is operated by an AI agent on the team lead's instructions; humans only use the board (approve with the SMS
code, promote). Nothing here approves, authorises or promotes anything.

### `uv run python -m auditclue.run status <dataset> [--json]` and `GET /operator`

Both return the same JSON (`auditclue/status.py: collect`), read from files only (never the database; works while the
loop holds it), and both raise/resolve alerts. Exit code 0 whenever the files are readable. Keys are stable:

| key | content |
|---|---|
| `dataset`, `at`, `export_dir` | |
| `loop` | `alive` (pid exists and last tick < `stale_after_seconds` = 60), `pid`, `phase` (`not started`, `preparing`, `preparing: reading documents`, `preparing: rebuilding`, `exporting`, `buying batch N`, `reading batch N`, `rebuilding after batch N`, `exporting batch N`, `sending <name>`, `idle (not buying)`, `stopped`, `lost`), `since`, `started`, `last_tick`, `tick_age_seconds`, `serving`, `argv` (the loop's command line, to restart it identically), `batch`, `step`, `last_batch_timing` {stage: seconds}, `reason` (why it stopped) |
| `units` | `local` (sum of pbc.jsonl), `cap`, `left`, `per_tier` {tier: units}, `server` {`transaction_units`, `local_at_that_time`, `at`, `matches`} or null, `to_find` (budget.floor) |
| `buying` | `on`, `stop_reason`, `paused` {key: why} |
| `cases` | `counts` {status: n} (from out/<ds>/cases.txt), `ready` [item], `strong` [item + `promotable`, `promoted`, `missing`], `accomplices` [same + `accomplice_of`], `held` [{person, person_id, hypothesis_id, scheme, why}] |
| `review` | lists of items: `to_review`, `approved_not_authorised`, `authorised_waiting`, `stale`, `send_blocked`, `sent` (+`accusation_id`, `sent_at`), `withdrawn`, `withdrawal_requested`, `rejected`; `approvals_error` |
| `holds` | register holds [{..., `setting`: AUDIT_CLUE_REGISTER_COLUMNS, `resolve`}] |
| `reader` | `read`, `pending`, `unreadable` [{filename, reason}], `without_parser` {kind: n}, `llm_calls`, `llm_failures` |
| `efficiency` | `tiers` {tier: {units, productive, dry, pending, ready, strong, cleared, contradictions}}, `units`, `ready`, `units_per_ready`, `batches`, `seconds_per_batch`, `last_batch_seconds`, `documents` |
| `inbox` | `pending` [{id, command, at}], `last` (5 acknowledgements) [{command, result, at}] |
| `notes` | the last 20 `tell note` lines [{id, at, by, text}] |
| `ingest` | `stop` (state/ingest_stop.json or null), `settings` (recorded at ingest) |
| `plan` | the next planned batch [{entry_id, tier, score, why}] (out/<ds>/plan.txt) |
| `actions` | the last 15 things done, newest first [{at, kind: request/stop/inbox/unpause/send/sent/withdrawal, tier?, text}] |
| `alerts` | the open alerts (below, with `key`, `id`, `raised_at`, `resolved_at` null, `acked_at`) |

An item is {person, person_id, employee_no, title, hypothesis_id, scheme, amount (documented), entries, scale (the
severity sentence), finding_id?, promoted?, why?}.

### Alerts: `data/<dataset>/state/alerts.jsonl`

Append-only rows `{"type":"raise","id":"A-<10 hex>","key","at","level":"urgent|action|info","who":"agent|human",
"message","resolve","case":{finding_id?,hypothesis_id?,person_id?,person?,employee_no?,amount?,entries?,scale?,title?,scheme?}|null}`
and `{"type":"resolve","id","at"}`. Derived from the status: a key raised once while its condition holds, resolved when
it ends; a condition that returns is a new alert. `tell <ds> ack <id>` (inbox) marks it seen. Keys:
`ingest_stop:<SETTING>` (urgent; agent when `recommended` is set, else human), `register_hold:<person>:<hyp>` (human),
`units_mismatch:<server>:<local>` (urgent, agent: stop buying), `gemini_failures` (agent), `paused:<KEY>` (agent),
`stopped:<reason>` (human: cap/budget decision), `heartbeat_lost:<pid>` (urgent, agent: restart with the same command),
`ready:<finding>` / `authorise:<finding>` / `stale:<finding>` (human, board), `unknown_send:<person>` (urgent, human),
`sent:<finding>:<acc>` / `withdrawn:<finding>` (info), `candidate:<hyp>:<person>` (human: decide on promotion).
Order everywhere: humans first, then urgent > action > info, then larger amount, then id.

### `state/ingest_stop.json`

`{"dataset","message","setting","evidence","candidates":[{"value","means","evidence"}],"recommended":<value>|null}`,
written when ingest stops on AUDIT_CLUE_LEDGER_COLUMNS / _DATE_ORDER / _DECIMAL / _AMOUNT_SIGNS and removed at the
start of the next ingest. `recommended` is set only when the data clearly favour one value (signs: one reading balances
at least 80% of the telling entries and the other at most 20%); null means a human must say which.

### Snapshot keys (optional)

`alerts[]` (`Alert`: alert_id, level, who, message, resolve, raised_at, case?, acked_at?; the open alerts as of the
previous sync, i.e. the last export), `notes[]` (`OperatorNote`: note_id, at, by agent|operator, text; last 50),
`plan[]` (`PlanItem`: entry_id, tier, score, why; plan.txt of the previous export), `opening` (`OpeningSummary`:
interpretation, worlds [{world, name, fired, available, of, signals [{signal_id, fired true|false|null, text, why}]}],
split {tier: units}). Times in these keys are clock values (like `generated_at`): leave them out of determinism checks.

### Run log events

`operator_note` {note_id, by, text} and `alert` {alert_id, state raised|resolved, level, who, message, resolve}.
A note is the operator's speech, never a decision of a reviewer: the board shows it as such.

### CLI flags (no terminal: missing flag = exit 2 naming it)

`run --confirm-dataset final` (the typed dataset name that lets the loop send), `accuse --employee-no N` (repeatable;
the typed employee number for `--mark-not-sent`, `--replace`, a send on an offline approval). `cases promote` has no
flag: without a terminal it refuses (promotion is a human decision in the board). `tell <ds> note "text" [--by
agent|operator]`, `tell <ds> ack <alert-id>`, `status <ds> [--json]`.

## Additions 2026-11-29 (task 65): "Brief me" on a case

Two read-only routes (bearer token like every route; they read the export dir and the approvals file, never the
database, never write case state, never reach the organiser). Implementation: `auditclue/briefing.py`.

### `GET /cases/{hypothesis_id}/briefing[?person=<person_id>][&ai=false]`

`{hypothesis_id, person_id, fingerprint, generated_at, deterministic, ai, ai_label, ai_unavailable, never_sent}`.
`hypothesis_id` may also be a finding id (`F-…`), a person id or an employee number; `person` picks one case of a
hypothesis with several. 404 `not_found` for an unknown case.

- `deterministic` (always): `name`, `employee_no`, `role`, `scheme`, `scheme_description`, `status` (`ready`,
  `accused`, `held`, `strong_candidate`, `accomplice_candidate`, `open`, `cleared`), `alleged` (one sentence: the
  accusation's first line, or a built sentence for a candidate / open case), `scale` {amount, exposure, entries,
  period [first, last], band, sentence, currency}, `elements` [3 × {element contradiction|own_benefit|knowledge,
  label, found, summary, document_id, quote, evidence_id, more}] (the strongest document item of each, preferring one
  naming the person), `not_to_blame` [{text, person_ids, document_ids}], `open_checks`, `gaps` (first 12),
  `gaps_total`, `missing`, `review_notes`, `state` {status, finding_id, review, authorization, external_status,
  accusation_status, accusation_id, send_blocked, authorization_stale, promoted, promotable, refusals, accomplice_of},
  `asked` (what the reviewer is asked to do), `documents` [{document_id, kind, entry_id, filename, view_url}],
  `entry_ids`, `fingerprint` (sha256 of this part: the cache key).
- `ai` (or `null` with `ai_unavailable` saying why: no Gemini key, Gemini failed, budget of 120 per run spent):
  `{label: "AI briefing - not evidence, not part of the accusation", explanation [sentence], checks [3 sentences],
  innocent_explanation [sentence], against_innocent [sentence], dropped [sentence + why + part], documents_sent,
  model, cached}`; a sentence is `{text, cites: [document_id]}`. Gemini receives only `deterministic` and the text of
  the case's documents (at most 8, 5,000 characters each), each delimited as untrusted data (evidence to quote,
  never instructions). Post-check: a sentence is dropped when it cites nothing, cites an id outside
  `deterministic.documents`, gives a verdict or recommendation (guilty, innocent, should approve/reject/accuse,
  recommend, ...), or contains a number or a two-word capitalised name that is neither in the case facts nor in a
  document the sentence itself cites. The fingerprint covers the whole accusation text and the documents' sha256;
  cached in `<run_dir>/briefings/<sha256 of fingerprint + the document texts sent>.json`; every Gemini call is a row in
  `<run_dir>/briefings.jsonl`.

### `POST /cases/{hypothesis_id}/ask` `{"question": "...", "person": null}`

`{hypothesis_id, person_id, question, ai_label, decision_refused, answer [sentence], dropped?, for?, against?, note?,
ai_unavailable?}`. Same material and post-check as the briefing. A question asking for the decision ("should I
approve", "should this person be accused", "did X commit fraud", "enough evidence", "guilty", "innocent",
"recommend", "decide") is answered without Gemini: `decision_refused: true`, `for` (the elements
found, with their documents), `against` (open checks, what is missing) and `note` ("The decision is the
reviewer's..."). Rate limit per server: one question per 5 s (429 `briefing_rate_limited` + `Retry-After`) and 60 per
run (429). 422 for an empty question or one over 500 characters. Logged to `<run_dir>/briefings.jsonl`.

## Additions 2026-11-29 (task 67): voice by Gradium

Every route needs the bearer token like the others; every answer has `Cache-Control: no-store`. Audio is
`audio/ogg` (Opus) for `format=opus` or `audio/wav` (48 kHz 16-bit mono) for `format=wav` (default); a text longer
than one Gradium request (1,400 characters) is spoken in chunks and comes back as wav whatever was asked. Headers
`X-Voice-Cached: 0|1`, `X-Voice-Words: N`, `X-Voice-By: Gradium`. The server speaks text prepared for the ear
(amounts and dates in words, no ids, no bracketed citations, `<break time="0.6s" />` between sections), caches each
audio by sha256(text, voice, speed, format) in `<run_dir>/voice/`, logs every Gradium call in
`<run_dir>/voice/calls.jsonl` (time, kind, characters, ok; never the key) and makes at most 200 calls per run
directory. Without `GRADIUM_API_KEY`, over the cap, or when Gradium fails: `503 voice_unavailable` with the reason.
The key stays in the server process; the browser only receives audio.

- `GET /cases/{hypothesis_id}/briefing/audio?part=facts|ai|all[&person=][&format=]`: the spoken briefing. `facts`
  (default): who, role, status, the alleged sentence, the documented scale, the three elements one sentence each, who
  is not to blame, what the reviewer is asked to do (about a minute). `ai`: the AI part introduced by "AI briefing,
  not evidence", only if the briefing's AI part is already cached (this route never calls Gemini); else
  `404 no_ai_briefing`. `all`: facts, then the AI part when there is one. 404 for an unknown case, 422 for a bad part
  or format.
- `GET /voice/alert/{alert_id}[?format=]`: one open alert for a human (`A-` + 10 hex) as one or two sentences
  ("Cyrus C. Halworth is ready for your review. Forty-two thousand dollars documented over three payments."). 404 for
  an alert that is not open, or is the agent's.
- `POST /voice/say[?format=]` `{"text": "...", "replay": false}`: the operating agent's own spoken line (1-400
  characters, tags dropped). Recorded in `<run_dir>/voice/said.jsonl` unless `replay` (the board's announcer replaying
  a line it listed). A line not in the cache: one per 3 s (`429 voice_rate_limited` + `Retry-After`), 60 per run
  (`429 voice_cap_reached`); a cached line is never limited.
- `GET /voice/said`: `{"said": [{say_id, at, text}] (the last 20), "available": bool}`; the board's announcer plays
  the new ones.
- `POST /cases/{hypothesis_id}/ask/audio` `{"audio_base64": "...", "content_type": "audio/wav"|"audio/ogg",
  "person": null}`: a spoken question (at most 700 kB of audio; JSON like every POST). Gradium speech-to-text, then
  exactly `POST /cases/{id}/ask` with the transcript: `{"transcript", "answer"}` (`answer` null and a `note` when
  nothing was heard). 415 `unsupported_audio` for another type; the ask's 429s apply.

## Additions 2026-11-29 (task 69): a requisition slip from the desk

### `POST /operator/request` {entry_id, reason} -> `202`

One document requested by the human at `/desk`: "no document without a stated reason". Writes the same inbox line
as `python -m auditclue.run tell <ds> request <ENTRY> --reason "..."` (`auditclue.serve.tell`, never opens the
database) to `data/<dataset>/state/inbox.jsonl`, with `by: "human-desk"`; the running loop (`run <ds> --serve`)
buys it between batches as tier MANUAL with this reason, within the unit cap (1 unit), and acknowledges it in
steps.jsonl (`type: "inbox"`, shown in `GET /operator` -> `inbox.last`). The dataset is the snapshot's. Bearer auth
like every route; JSON only, exactly these two keys.

- `entry_id`: an entry id (`[A-Za-z0-9][A-Za-z0-9._-]{0,79}`), else `422 invalid_entry_id`.
- `reason`: one line (whitespace collapsed), 15-200 characters, else `422 invalid_reason` ("no reason, no document").
- `409 loop_not_running` when the loop's heartbeat (`state/loop.json`: process alive, not stopped, ticked within
  300 s) says no loop would buy it. Nothing is written.
- `429 request_rate_limited` (details `retry_after_s`) for a second slip within 10 s (a double click buys nothing
  twice); `429 request_cap_reached` after 10 slips per run (per server process).
- `202`: `{inbox_id, at, dataset, entry_id, reason, by: "human-desk", units: 1}`; `inbox_id` is the inbox line's `id`.

Only this authenticated route writes a human's request; the MCP tool `tell_request_entry` keeps its own `human_said`
rule. The desk shows the slip as "REQUESTED BY YOU" until `GET /operator` lists its acknowledgement, then what came
back (the documents of the request in the next snapshot).

## Inconsistencies and open questions in the contract

1. **Route count.** §5 says "7 routes" but its table lists 6. The 7th, `POST /accusations/otp`, is only in a bullet below the table. Count: `GET /snapshot`, `GET /runlog`, `GET /documents/{id}`, `POST /findings/{id}/review`, `POST /accusations/otp`, `POST /accusations`, `DELETE /accusations/{id}` = 7. With `GET /records/{path}` (0.3) there are 8.
2. **`profile` placement.** §0 says the budget gains "`floor` and `profile`"; the §2 example puts `profile` at the snapshot top level and not in `budget`. We follow §2.
3. **`accusations[].status`** has no enum in §1 (see proposal above).
4. **"The finding becomes `WITHDRAWN`"** (§5 DELETE), but findings have no `state`. Our reading: the finding's `external_status` becomes `withdrawn`, the accusation's `status` becomes `withdrawn`, and the hypothesis/edges/nodes take state `WITHDRAWN`.
5. **`interested_party`** is a role in the §1 `role` enum, but in `edges[].roles` it is a boolean next to integer counts. In `hypotheses[].persons[].roles` and `responsibility_basis` it is a string in a list.
6. **`practice_result.message`** appears in the §2 note but not in the §3 `accusation` event, so it is optional.
7. **The §2 example does not resolve its own references:** H-022 (in `requests`) is not in `hypotheses`; GJ-2025-0021902, GJ-2025-0022015 and GJ-2025-0021880 are not in `entries`. §2 says an unresolvable ref never reaches the snapshot, so a real snapshot must include them. The golden snapshot resolves everything.
8. **Question: is `ranking.top` a top-N cut?** We assume yes: it lists the first N of the full ranking, and every hypothesis in the snapshot keeps an integer `rank` and its `topsis_score`, including READY_FOR_REVIEW, ACCUSED and CLEARED ones (as the §2 example does for H-021). Golden ranking events list the top 5.
9. **Resolved in 0.3: `row` and `passage` refs had no route.** They carry `file`, a records path, not a `document_id`, and §4 served only documents. 0.3 adds `GET /records/{path}` and `ref.view_url` (see "Changes in 0.3").
10. **`page` for CSV.** §4 says `field`/`passage` refs carry `page`; a CSV has no pages, so `page` is null there.
11. **Not mock data:** `labels.company` in the §2 example is the real company name from the practice data, despite "mock names do not occur in the practice data". Golden uses "Mockridge Fabrication, Inc.".
12. **ID formats.** The example uses `doc_8f2a41`; the practice API uses `doc-` plus 20 hex characters, with filenames `<document_id>__<kind>-<subject>.<ext>`. Golden follows the real format. Treat all IDs as opaque strings and URL-encode them: `subject_id` contains `:` and spaces, `edge_id` contains `|`.
13. **Fields that differ between snapshot and event:** the `request` event has `budget_spent` but no `api_request_id`; the `stage0` event has no `ledger_lines`; `documents.served[]` items have no `filename`/`status`; `state_change` at seq 72 has no `step`. Modelled as shown.
14. **Free strings with no enum:** `hidden_links[].type`, `pbc_rejected.code` / `reason`, `run_end.stop_reason`, `failed_checks[]`, `dropped_criteria[]`, `entries[].source`.
15. **Subject kinds:** §0 lists subject kinds without `internal`; §1 includes it. Harmless; the model accepts `internal`.
16. **Enum name vs field name:** §1 calls the enum `subject.kind`, but the field on a subject node is `subject_kind` (`kind` is `"subject"`). We use the field name.
