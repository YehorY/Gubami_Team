# Backend tasks from the frontend

What the frontend (`web/`) needs from the API server (`auditclue/api.py`) to run against a
deployed backend. Written 28 Nov 2026 against `origin/main` at `5c6acca`.

The routes already exist. What is missing is access control, a deployment the browser can reach,
and a few confirmations. Tasks are ordered by priority.

## What exists today

Eight routes, as documented at the top of `auditclue/api.py`:

| Method | Route | The frontend uses it for |
|---|---|---|
| GET | `/snapshot` | The whole board. Polled every 5 seconds. |
| GET | `/runlog?after_seq=N` | The run feed and the "+27 at step 7" notes. |
| GET | `/documents/{document_id}` | The document viewer. |
| GET | `/records/{path}` | Opening a company-records file a `row` or `passage` ref points to. |
| POST | `/findings/{finding_id}/review` | Approve or reject a finding. Body `{"decision", "reason"}`. |
| POST | `/accusations/otp` | Start the second factor for a batch. |
| POST | `/accusations` | Authorize a batch. Body `{"finding_ids", "otp_code"}`. |
| DELETE | `/accusations/{accusation_id}` | Request a withdrawal (Final only). |

No route needs to be added for the board itself. One small route is requested in task 3.

## Task 1 — Bearer token on every route (blocker for a public deployment)

Today anyone who knows the address can read the case and approve or authorize accusations.

**Wanted**

- Every route requires `Authorization: Bearer <token>`, except `GET /health` (task 3) and CORS
  preflight (`OPTIONS`).
- One static token is enough for the demo. It comes from the environment, for example
  `AUDITCLUE_UI_TOKEN`. Please do not reuse `AUDIT_CLUE_TOKEN`: that is the organisers' token and
  must never reach a browser.
- No accounts, login or roles. This is a demo; the second factor on sending (task 7) covers the
  one action that cannot be undone.
- The server refuses to start without the token unless a flag such as `--no-auth` is passed for
  local work.
- Compare with `hmac.compare_digest`.
- Never accept the token in the query string. The frontend fetches documents and records with the
  header and shows them from memory, so no link ever carries the token.

**Responses**

| Case | Status | Body |
|---|---|---|
| No or malformed header | 401, with `WWW-Authenticate: Bearer` | `{"error": {"code": "unauthorized", "message": "..."}}` |
| Wrong token | 401 | same shape |

**Done when** a request without the header gets 401 on all eight routes and the golden tests still
pass with the token.

## Task 2 — CORS for the deployed frontend

The frontend is served from `https://auditclue-two.vercel.app`; local development uses
`http://localhost:3000` and `http://localhost:3111`.

**Wanted**

- Those three origins in the allowed list, configurable by an environment variable.
- `allow_headers` includes `Authorization` and `Content-Type`. With a bearer header every request
  is preflighted, so this is required, not optional.
- `allow_methods` includes `GET`, `POST`, `DELETE`, `OPTIONS`.
- `expose_headers` includes `Content-Type` and `Content-Disposition`, so the viewer can tell a PDF
  from a CSV.

**Done when** the deployed page can load `/snapshot` from the deployed API with a token.

## Task 3 — `GET /health`

One unauthenticated route the start screen can call to say "connected" or "cannot reach the
backend" before the auditor opens the board.

```json
{ "status": "ok", "contract_version": "0.3", "profile": "practice", "auth": "required" }
```

No case data in it.

## Task 4 — Deploy the API where the browser can reach it

- **HTTPS.** The page is HTTPS, and browsers block calls from it to an HTTP address.
- **One instance** with a persistent disk for the run directory and `approvals.jsonl`.
- **A stable address** to put into the frontend's start screen.

A laptop with an HTTPS tunnel is an acceptable fallback for the run itself.

## Task 5 — Contract 0.3 golden files

Already promised, listed here so nothing is lost:

- `tests/golden` regenerated with the 0.3 keys: `entries[].memo`, `ref.view_url`, `ref.row_key`,
  `hidden_links[].declared` and `declared_on`, `persons[].not_responsible_reason` and
  `not_responsible_evidence_ids`.
- Two sample record files under `tests/golden/records/`. The frontend needs them to render a
  records CSV as a table with the referenced row highlighted: the preamble block at the top of
  those files has to be seen, not guessed.

## Task 6 — Confirm these shapes

The frontend was written from the contract text. Please confirm or correct:

1. **`POST /accusations/otp`** — does it take a body (the finding ids of the batch)? What does it
   return: `{"twofa_mode": "offline" | "vonage"}` and anything else the UI must keep and send
   back with `POST /accusations`, such as a challenge id?
2. **`POST /accusations` returns 202 and sends nothing.** The pipeline sends later. Which field in
   the next snapshot tells the UI the three stages apart: authorized but not sent, sent, answered?
   Today the UI reads `accusations[].status` and only knows `not_sent`.
3. **Errors.** The UI will show `error.message` from `{"error": {"code", "message"}}`. Is `code`
   stable enough to branch on (`wrong_code`, `code_expired`, `not_approved`)?
4. **`GET /runlog`** — the UI asks for `after_seq=0` on every poll. Is that acceptable for a Final
   run, or should it send the last `seq` it has?

## Task 7 — Run the second factor on Vonage for the demo and the Final

`auditclue/api.py` defaults to `offline`, which by its own description is not a second factor.
Vonage is one of the four partner technologies the event requires, so it has to be really used:

- Start the server with the Vonage mode for the demo, the video and the Final run.
- Try one real SMS early, on the phone that will be on stage.
- Keep `offline` as the fallback if the SMS does not arrive; the UI then shows
  "2FA bypassed: offline".

## Task 8 — Let the viewer mark the cited place inside the file

The viewer now opens the file itself and marks what a reference points to. It works on the mock
today; on real data it needs three small optional keys. All are additions; nothing is renamed.

**How the frontend marks things**

| File type | What it does | What it needs |
|---|---|---|
| CSV (documents and records) | Renders a table, marks the row and the cell | `ref.row_key` or `ref.row`, and `ref.field` named as the column header |
| HTML | Shows the page in a frame that cannot run scripts, marks the cited text | the cited text exactly as it stands in the file |
| PDF, image | Opens the file on `ref.page`; no mark inside the file | `ref.page` |

**Wanted**

1. **`ref.quote`** on `field` and `passage` refs: the text exactly as it appears in the file.
   `document_value` is often normalised or masked (`"•••• 4471"`, `"9800.00"`), so it cannot be
   found word for word. Example: `"quote": "0098 2231 4471"`.
2. **`ref.header_line`** on `row` refs into a CSV that has a preamble block: the 0-based line of the
   header row. Without it the table treats line 0 as the header. If every records CSV has the same
   preamble shape, tell us the rule instead and the key is not needed.
3. **`documents[].fields`**: what the reader extracted, as `[{"field", "value", "page"}]`. The
   viewer lists it next to the file under "What was read from this document" and marks the cited
   field. For a PDF or an image this is the only way to show which value was used.
4. **`ref.field` equals the CSV column header** when the ref points into a CSV (any case, spaces,
   `_` and `-` are treated alike).

**Serving the files**

- `GET /documents/{id}` and `GET /records/{path}` must send the real `Content-Type`
  (`text/csv`, `text/html`, `application/pdf`, `image/...`). The viewer picks its mode from it.
- CSV and HTML as UTF-8 text.

**Later, only if there is time**

- `ref.bbox` (`[x0, y0, x1, y1]` as fractions of the page) for PDFs and images, to draw the mark
  on the page itself.

**Done when** the golden snapshot has one `field` ref with `quote` into an HTML document, one
`row` ref with `row_key` into a records CSV, and one document with `fields`.

## Nice to have

- **`budget.metered_units`** from the organisers' `GET /usage`: the number the team is scored on,
  next to our own count.
- **`scheme_description`** on a hypothesis, so a new scheme is not shown by name only.

## What the frontend does on its side

So both ends agree on who does what:

- Sends `Authorization: Bearer <token>` on every call. The auditor types the token on the start
  screen; it is kept for the browser tab only and never written into a link.
- Fetches documents and records with that header and shows them from memory.
- Shows the backend's `error.message` as it is.
- Never calls the organisers' API and never requests a document.
