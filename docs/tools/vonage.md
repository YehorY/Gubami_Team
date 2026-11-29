# Vonage Verify (the second factor)

Part of the [tools hub](../TOOLS.md).

## What we use it for

No accusation leaves the machine without a human. The auditor approves a finding on the board and then
authorises the batch with a one-time code that Vonage Verify v2 sends by SMS. Vonage generates and checks the
code. Our server never sees it.

## Where it runs

- `auditclue/api.py`, `VonageProvider`: `start` (`POST /v2/verify`, SMS workflow, Basic auth), `check`
  (`POST /v2/verify/{request_id}` with the code) and `cancel` (`DELETE` of a replaced request).
- `auditclue/api.py`, routes: `POST /findings/{id}/review` (approve or reject, bound to the fingerprint the
  auditor saw), `POST /accusations/otp` (start the code for a batch), `POST /accusations` (check the code and
  record `accusation_authorized`). The server records decisions in `out/<dataset>/approvals.jsonl`. It never sends.
- `auditclue/api.py`, `fingerprint`, and `auditclue/accuse.py`, `approval_fingerprint`: the same SHA-256 definition
  on both sides.
- `auditclue/accuse.py`, `check_send` and `send`, run by the loop (`auditclue/serve.py`, `Serve.sends`) or by
  `accuse --send`: re-read the approvals, rebuild the payload, compare fingerprints, then POST.
- Start the server with real SMS: `uv run python -m auditclue.api --run-dir out/final --dataset final --twofa vonage`.

## Why it is in the core path

The Cortea track penalises accusing an innocent person, and the organiser takes accusations at once. The code
makes the last step a deliberate human act. A wrong click is not enough, and an agent cannot do it: the MCP server
has no approve, authorise or code tool ([mcp.md](mcp.md)).

## The rules we built around it

- **Code bound to the batch.** `otp_issued` stores `{finding_id: fingerprint}` for every finding in the batch. At
  check time the same map is rebuilt. If one text changed or another finding was added, the code is refused
  (`otp_batch_mismatch`).
- **Authorisation bound to the text.** The fingerprint is the SHA-256 of `hypothesis_id`, `person_id` and the full
  accusation (name, employee id, entry ids, document ids, reasoning). Before each send the sender rebuilds the
  payload. If the fingerprint differs, nothing is sent, and the board shows "approve again: the text changed".
- **Attempt limits.** A code has 6 digits and expires after 300 s. 3 wrong codes end the code (Vonage also ends a
  request after 3). A new code needs a 30 s wait. Vonage mode sends at most 30 SMS per run (`otp_cap_reached`).
  These are the constants `OTP_*` in `auditclue/api.py`.
- **Only a real check counts on Final.** `twofa_verified` is true only for a code Vonage checked (the row model
  rejects anything else). On `final` the sender refuses an approval without it, unless the operator passes
  `--accept-offline-approval`. That flag is a "MUST ASK the human" step in AGENT_OPERATOR.md.
- **Offline mode is labelled.** `--twofa offline` (the default) prints and returns the code with "OFFLINE MODE: no
  SMS was sent and this code is not a second factor". It is for development and practice.
- **Secrets.** The key and secret go only in the Basic auth header. The phone number is masked in every log and
  response (`mask_phone`).
- **Exactly once.** The sender writes an `outcome: pending` row before the POST. A crash mid-POST becomes an
  unknown outcome that blocks every sender until the organiser's listing settles it ([OPERATING.md](../OPERATING.md)).

## See it yourself

Offline mode works without any key. First run the ingest in [clickhouse.md](clickhouse.md), then
`uv run python -m auditclue.run export practice`, then start the server:

```bash
uv run python -m auditclue.api --run-dir out/practice --dataset practice --no-auth &
B=http://127.0.0.1:8000; J='Content-Type: application/json'
F=$(curl -s $B/snapshot | python3 -c "import json,sys; f=json.load(sys.stdin)['findings'][-1]; print(f['finding_id'], f['fingerprint'])")
set -- $F
curl -s -X POST -H "$J" $B/findings/$1/review -d "{\"decision\":\"approved\",\"fingerprint\":\"$2\"}" >/dev/null
curl -s -X POST -H "$J" $B/accusations/otp -d "{\"finding_ids\":[\"$1\"]}"
curl -s -X POST -H "$J" $B/accusations -d "{\"finding_ids\":[\"$1\"],\"otp_code\":\"000000\"}"
curl -s -X POST -H "$J" $B/accusations/otp -d "{\"finding_ids\":[\"$1\"]}"
```

Output on 29 Nov (trimmed):

```
{"twofa_mode":"offline","expires_at":"2026-11-29T03:22:40Z","finding_ids":["F-p-00326"],"offline_code":"023669",
 "notice":"OFFLINE MODE: no SMS was sent and this code is not a second factor. ..."}
{"error":{"code":"otp_wrong","message":"Wrong code; 2 attempts left."}}
{"error":{"code":"otp_cooldown","message":"A code was just issued; wait 30 s."}}
```

The right code then gives `"status":"authorized","twofa_mode":"offline","twofa_verified":false`, and
`uv run python -m auditclue.run status practice` lists the person under "authorised, waiting to send". Nothing is
sent until a loop with `--send-approved` (or `accuse --send`) runs. Real SMS needs `VONAGE_API_KEY`,
`VONAGE_API_SECRET` and `VONAGE_VERIFY_TO` in `.env`, and `--twofa vonage`.

The tests: `uv run pytest tests/test_api.py -k "vonage or otp"` (30 passed on 29 Nov). No test reaches the
network. Vonage is driven by a mock transport.

## Measured

| What | Number | Where measured |
|---|---|---|
| Live Vonage test | 1 SMS: `start` accepted, SMS delivered, `check` with the received code returned ok | 28 Nov, one approved test SMS |
| Not verified live | the wrong-code mapping, a pending request (409) with cancel, expiry | same test notes |
| End-to-end send (stub organiser) | after authorising in the browser, the loop posted exactly once within 4 s. Stale text, revoked authorisation and unknown outcome were all refused. | Task 59, 29 Nov (offline 2FA, local stub) |
| OTP and Vonage tests | 30 passed | `pytest -k "vonage or otp"`, 29 Nov |

## Limits and what we would do next

- One phone number per server (`VONAGE_VERIFY_TO`): the code goes to one auditor. Two reviewers share it.
- The Vonage status mapping for wrong codes and expiry follows the documentation and has not been seen live.
- If Vonage is down, the fallback is a team decision: offline 2FA plus `--accept-offline-approval` (RUNBOOK.md).
