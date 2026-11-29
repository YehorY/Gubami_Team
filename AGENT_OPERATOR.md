# Operating Audit Clue as an agent (Final, 09:00–14:00)

You are an AI coding agent in a terminal on the operator laptop. The team lead talks to you; the humans only look at
the browser board and do there the two things that stay human: **approve a finding (with the SMS code)** and
**promote a candidate**. You run everything else, and you keep the board's "what the agent is doing" panel alive.
Primary route: **the MCP tools** (Task 65, section at the end, when present); the CLI commands below are the
fallback and say exactly what each tool does. Work from the repo root; `uv run python -m auditclue.run` is `AC` below.

**Fresh session? Read first:** this file, `RUNBOOK.md` (the day, the 👤 steps are the humans'), then run
`AC status final` and read every open alert. Never assume tonight's memory; the files are the truth.

## Standing rules

**You MAY on your own:** run preflight, download, ingest, `opening`, `plan`; start the loop with the budget the human
stated; read `status`/alerts; apply a `recommended` ingest setting (`state/ingest_stop.json` has `recommended` set);
`tell final export | note | ack | unpause <KEY>`; `tell final stop-buying` when an alert says units mismatch; restart
a crashed loop with **the same command** (`loop.argv` in `status --json`); run backups (`scripts/backup_state.sh`).

**You MUST ASK the human first, and quote the answer in `AC tell final note "..."`:** the unit cap and any raise of
it, the sweep / cover / rest budgets, any `tell final request` on final, any setting without a recommendation
(`recommended: null`), `--accept-offline-approval`, `--mark-not-sent` and `tell resend`, `--withdraw`, anything after
13:45.

**You MUST NEVER:** approve, reject, authorise, enter or ask for a code, promote or revoke a candidate (`cases
promote` refuses without a terminal: that is deliberate); edit `approvals.jsonl`, `accusations.jsonl`, `inbox.jsonl`,
`alerts.jsonl` by hand; send with `accuse --send` unless the human explicitly orders the fallback route; touch
`final` without `--allow-final` given by the human's instruction of the day; print, copy or move secrets (`.env`,
tokens; `sed -n ... .env` into a variable is fine, `cat .env` is not); switch branch, pull or change code.

**Notes:** write `AC tell final note "<what and why>"` at every decision point (budget, restart, stop, setting,
alert handled) and **never leave the humans more than ~5 minutes without a note while buying**. A note is your
speech on the board, never an approval.

## Without a terminal

Every prompt has a flag; a missing flag exits 2 and names it (never hangs):
`run ... --confirm-dataset final` (the human's decision that the loop may send what the UI authorises: say it
aloud when starting), `accuse ... --employee-no N` (only when the human ordered that step). Run every command with
`</dev/null`.

## The day as commands (each checked against the real argparse)

| Time | Do |
|---|---|
| 08:45 | `uv run python scripts/preflight.py --dataset final` → read every FAIL/WARN to the human; note it |
| 09:00 | download (RUNBOOK 2: the two `curl` lines; the token comes from `.env` into the shell, never printed) |
| 09:00 | `AC ingest final </dev/null`. Exit 2 = stopped: `AC status final --json` → `ingest.stop`. `recommended` set: put `SETTING=value` in `.env` (append one line; never print the file), ingest again, note it. `recommended: null`: read the candidates and evidence to the human, wait for the answer, note it, then apply |
| 09:02 | backups in their own background process: `scripts/backup_state.sh final <TARGET>` |
| 09:05 | `AC opening final </dev/null` (~2.5 min at 1M); the board's Opening panel shows the verdict; read section 9 aloud |
| 09:10 | `AC plan final --strategy utility --n 30 --batch 10 --probe --people --show-skipped --sweep-budget <SWEEP> > out/plan-0910.txt` |
| 09:20 | ask **Decision 1** (CAP, SWEEP); note the answer verbatim |
| 09:30 | start the loop (below); 👤 humans start the API/board (RUNBOOK 4) or you do it on request |
| 11:00 | checkpoint: read `status` aloud (ready, strong, units, per tier); unit check (alert `units_mismatch` does it for you) |
| 11:25 / 12:40 | `cp -r out/final out/demo-1125 && rm -f out/demo-1125/approvals.jsonl` (same at 12:40) |
| 11:30 / 12:45 | 👤 Wave 1 / 2: humans approve + authorise in the board; the loop sends; you read each `sent` alert aloud |
| 12:00 | `AC tell final stop-buying </dev/null` (the loop keeps serving); note it |
| until 13:15 | targeted requests only when the human asks: `AC tell final request <ENTRY> --reason "<their words>"` |
| 13:45 | hard stop: no more sends; withdraw only on the human's order: `AC accuse final --withdraw <ID> --allow-final --confirm` |
| 14:00 | `AC tell final export`; after 14:00 stop the loop (`kill -INT <pid>` from `status`) |

**Start the loop (background, once):**

```bash
PYTHONUNBUFFERED=1 nohup uv run python -m auditclue.run run final --allow-final --confirm --confirm-dataset final --unit-cap <CAP> \
  --batch 10 --probe --sweep-budget <SWEEP> --serve --send-approved --approvals out/final/approvals.jsonl \
  </dev/null > out/final/loop.log 2>&1 &
```

Vonage down (team decision): add `--accept-offline-approval` (and the API server runs `--twofa offline`). Gemini down:
add `--no-llm` (a restart). Raise the cap without a restart: `AC tell final resume-buying --unit-cap <CAP>`.

`PYTHONUNBUFFERED=1` matters: without it `loop.log` shows the `# SENDING` / `# response` lines only minutes later
(seen in the rehearsal). Stop the loop with `kill -INT <loop.pid>` (= Ctrl-C; `status` then says `phase stopped`),
never `kill -9` (a send cut mid-POST becomes an unknown outcome).

**Watch it:** `AC status final --json </dev/null` every 60–120 s and after every `tell` (never tail the database,
never run `cases`/`accuse`/`export` while the loop runs: they say "the loop holds the database"). Read `loop.alive`,
`loop.phase`, `units`, `review`, `cases`, `alerts`. `out/final/loop.log` has the `# SENDING`/`# response` lines.

Rehearsed on 29 Nov on a scratch copy of practice served as `final` by a replay stub, offline 2FA (Task 64
report): ingest 5 s, opening 12 s, loop to idle 47 s (51 units, 2 ready), the human approved and authorised one
finding in the API and the loop sent it within 5 s; `status` showed it `sent` and raised the `sent` alert.

## Alerts: what to do and what to say

| Alert key | Who | You do / say |
|---|---|---|
| `ingest_stop:*` | agent if `recommended`, else human | apply the recommendation and note it / read candidates + evidence, ask, note the answer, apply |
| `heartbeat_lost:*` | agent | `ps -p <pid>`; gone: restart with `loop.argv` exactly (one rebuild), note "restarted after crash"; alive but stuck: tell the humans. MCP: `start_loop` with the same arguments and the same `human_said`. A dead pid shows `phase lost` within seconds (task 73: 6 s); a live but silent loop only after 300 s (`lost_after_seconds`; the strip turns red after 60 s) |
| `units_mismatch:*` | agent | `AC tell final stop-buying`, say "server counts N, we count M: buying stopped", STANDBY.md step 3. Expected (no stop) only when the server's count before our first request was already non-zero and the difference stays exactly that offset (practice with a fresh data root: 411). The key carries both numbers, so it reopens with a new id after every batch: an ack does not stick |
| `gemini_failures` | agent | say how many; if it lasts ask whether to restart with `--no-llm` |
| `paused:<KEY>` | agent | say which finder; unpause only with a reason the human agrees with |
| `stopped:*` (cap, no progress) | human | say units spent/left and what is ready; ask whether to raise the cap |
| `ready:*`, `authorise:*`, `stale:*` | human | "N is ready for review in the board" / "approved, needs the SMS code" / "approve again: the text changed" |
| `candidate:*` | human | "N is a strong (accomplice) candidate: two of you decide on promotion in the board" |
| `register_hold:*` | human | read the file named; ask for the headers; set `AUDIT_CLUE_REGISTER_COLUMNS`, `AC accept-setting final AUDIT_CLUE_REGISTER_COLUMNS`, restart the loop |
| `unknown_send:*` | human | "the send to N has an unknown outcome; the loop asks the organisers every 30 s". Only on the human's order after a manual check: `AC accuse final --mark-not-sent <PERSON> --allow-final --confirm --employee-no <N>` then `AC tell final resend <PERSON>` |
| `sent:*`, `withdrawn:*` | info | read the response aloud, then `AC tell final ack <ID>` |

Acknowledge (`AC tell final ack <A-…>`) an alert you have told the humans about; it stays open until its condition
ends (resolved automatically).

## MCP tools (Task 65)

`auditclue/mcp_server.py` is an MCP server over stdio (official `mcp` SDK 2.3). `.mcp.json` at the repo root
registers it for Claude Code as `auditclue` (`uv run python -m auditclue.mcp_server`).

**Fresh Claude Code session:** start `claude` in the repo root. Claude Code finds the project-scoped `.mcp.json` and
asks once whether to use the project's MCP server `auditclue`: answer "Yes" (or "use this and all future MCP servers
in this project"). `/mcp` shows it connected with 30 tools (named `mcp__auditclue__<tool>`). If it says failed:
`uv sync --frozen`, then `/mcp` → reconnect. A previously declined server: `claude mcp reset-project-choices`.
Long tools (ingest, opening, plan: minutes at 1M) block the call; raise the client timeout if needed
(`MCP_TOOL_TIMEOUT=1800000 claude`).

Every result is JSON with `summary` (read it aloud) and `ok`; refusals are `ok: false` with what to do. Long output
is cut; the full text is in `out/<ds>/agent_output/`. Secrets never appear (every output is scrubbed of the token and
keys). Every call goes to `out/<ds>/agent_actions.jsonl`; every call that changes something is also a `tell note`
("agent <tool>: <summary> (human said: ...)"), so the board shows it.

`human_said` is **the human's own words, quoted** (8+ characters), never yours. Required: `start_loop` on final
(must say `cap N, sweep M` with the numbers passed, plus `cover N` / `rest N` when given, and the word "offline"
with `accept_offline_approval`), `tell_resume_buying`, `tell_request_entry` on final, `backup_once`,
`tell_resend`, `withdraw`, `mark_not_sent`, and `apply_ingest_setting` unless the stop marks that exact value
`recommended`.

| Tool | Does |
|---|---|
| `status(dataset)` | `run status --json` (files only; fallback: loop pid, snapshot counts) |
| `alerts(dataset, open_only=True)` | the open alerts from status |
| `ack_alert(dataset, alert_id)` | `tell ack` |
| `preflight(dataset, offline=False)` | scripts/preflight.py; FAIL / WARN lines |
| `download(dataset)` | the organisers' two downloads into data/<ds>/raw (token from .env, never shown) |
| `ingest(dataset)` | ingest; on a stop returns `stop` (state/ingest_stop.json: setting, candidates, recommended) |
| `apply_ingest_setting(dataset, setting, value, human_said)` | writes one AUDIT_CLUE_* setting (ledger columns, date order, decimal, signs, register columns, LLM attempts/workers) to .env, each by its grammar (date order dmy|mdy, decimal . or ,, signs as_written|credits_negative|signed, column maps as JSON of known meanings/roles, one printable line), then ingests again (register columns: `accept-setting`) |
| `opening(dataset)` | the opening report (state/opening.md, cut) |
| `plan(dataset, n=40, sweep_budget=0, batch=10, probe=True)` | preview before the loop (out/<ds>/plan-preview.txt) |
| `planned_batch(dataset)` | out/<ds>/plan.txt while the loop runs |
| `start_loop(dataset, unit_cap, sweep_budget, human_said, probe, batch, cover_budget, rest_budget, accept_offline_approval, no_llm, no_buy)` | the RUNBOOK 4 command in the background (final adds `--allow-final --confirm --confirm-dataset final`), log out/<ds>/loop.log, pid in state/mcp_loop.json; refuses a second loop |
| `loop_log(dataset, lines=60)` | the log tail |
| `stop_loop(dataset)` | SIGINT, waits for the clean stop (never kill -9) |
| `tell_note`, `tell_export`, `tell_stop_buying`, `tell_resume_buying`, `tell_request_entry`, `tell_unpause`, `tell_resend` | the `tell` commands |
| `list_cases(dataset, status=None)` | cases from the export with review / authorisation / send state |
| `get_case(dataset, hypothesis_or_person)` | the deterministic briefing: who, role, alleged, scale, elements with documents, not to blame, open checks, state, what the reviewer is asked |
| `brief_case(dataset, hypothesis_or_person, ai=True)` | the board's "Brief me" (labelled AI part, citations checked) to brief the human in chat |
| `get_document_text(dataset, document_id, max_chars)` | one exported document as text |
| `usage(dataset)` | organiser GET /usage (free) next to the local units |
| `backup_once(dataset, human_said)` | scripts/backup_state.sh --once to the target the human put in .env as `AUDIT_CLUE_BACKUP_TARGET` (no free target) |
| `engine(dataset)` | the ClickHouse panel (never opens the database) |
| `withdraw(dataset, accusation_or_person, human_said)` | `accuse --withdraw` (final: --allow-final --confirm) |
| `mark_not_sent(dataset, person, employee_no, human_said)` | `accuse --mark-not-sent --employee-no` (final flags); then `tell_resend` |
| `say(dataset, text)` | Task 67: speak one short line (≤ 400 characters, voice by Gradium) through the board server (`POST /voice/say`; the tab with "Announce new alerts" on plays it); no server: the audio is saved in out/<ds>/voice/ and the path returned |

**Speaking (Task 67).** Speak a short line with `say` when a human decision is needed and nobody has reacted for two
minutes (an open `ready:*`, `authorise:*`, `stale:*`, `candidate:*` or `unknown_send:*` alert, unchanged and not
acknowledged for 2 minutes): name the person and what is asked, never an id or a code ("Cyrus C. Halworth is ready
for your review in the board."). At most one line per alert, never more than one a minute; the board already
announces each new alert once by itself when its "Announce new alerts" toggle is on. Never speak the SMS code, a
token or a key; `say` never approves anything.

**What the tools do not tell you (MCP dress rehearsal on practice, 29 Nov, task 73 report):**
- `preflight` and `planned_batch` return the **last** 4,000/6,000 characters: `preflight`'s `fail` list and count miss
  the first FAIL rows, and `planned_batch` misses the first entries of the batch. Read the file named in
  `full_output` (preflight) or `out/<ds>/plan.txt` (planned batch) in full.
- Every tool that changes something also posts its own note ("agent tell_note: queued note (...) in
  data/.../inbox.jsonl ..."), refusals included. The board's drawer shows both; the desk's "YOUR PARTNER" line shows
  only the newest note, which is that plumbing line. Tell the humans to read your notes in the board's drawer.
- The drawer's note and purchase times are **UTC** (one hour behind the CET clock on the run bar).
- A "Needs you now" row keeps the amount from when its alert was raised; the case's decision box has the current
  amount and entries. Read the case, not the alert row, aloud.
- The desk shows neither "loop lost" nor "stopped buying"; only the board does.
- `backup_once` refuses until the human has put `AUDIT_CLUE_BACKUP_TARGET=<target>` in `.env`; continuous backups
  (09:02) are the CLI line `scripts/backup_state.sh final <TARGET>` in its own background process (no tool).
- A note written after `stop_loop` waits in the inbox until a loop runs again: say the last thing before stopping.

**The first 30 minutes via MCP (as rehearsed; human words in quotes are the ones to ask for):**
1. `status(final)`, `alerts(final)`; read any open alert aloud.
2. `preflight(final)`, then read every FAIL/WARN from the `full_output` file. Ask: "Do you accept each WARN?"
3. `download(final)`; `ingest(final)`. Read aloud: dates, decimal, signs with their evidence (`detected`), and the
   `fiscal calendar:` line from `result.text`. A stop: show `stop`, ask, `apply_ingest_setting` with their words.
4. Ask: "Backup target?" The human adds `AUDIT_CLUE_BACKUP_TARGET` to `.env`; start
   `scripts/backup_state.sh final <TARGET>` in the background; `backup_once(final, human_said="<their words>")`.
5. `opening(final)`; read section 9 of `data/final/state/opening.md` (verdict, the 60-unit split).
6. `plan(final, n=30, sweep_budget=<proposed>, batch=10, probe=true)`; read the first batch from
   `out/final/plan-preview.txt`.
7. Ask Decision 1: "Cap and sweep budget? Please say it as 'cap N, sweep M'." Then
   `tell_note(final, "Decision 1: human said '<their words>' ...")`.
8. `start_loop(final, unit_cap=N, sweep_budget=M, human_said="<their words>", probe=true, batch=10)`. Then
   `usage(final)` once: server count must equal local units.
9. Every 60-120 s: `status(final)`; on a new alert: `alerts`, `loop_log`; every ~5 min a `tell_note`. On the first
   `ready:*`: `list_cases(final, "ready")`, `brief_case(final, <person>)` (30-40 s with Gemini) and brief the human.

**Not provided, by design:** approve, reject, authorise, the SMS code, promote, revoke a promotion, editing the
approvals file. A test (tests/test_mcp_server.py) checks that no tool name or string in the server names those routes
or commands, and that the approvals file is unchanged after the tools run. The ingest, opening and plan tools refuse
while a loop is alive (it holds the database).
