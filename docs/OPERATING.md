# Operating Audit Clue

For a newcomer who has to run it or explain it. The timetable is in [RUNBOOK.md](../RUNBOOK.md). The agent's
standing rules and the exact commands are in [AGENT_OPERATOR.md](../AGENT_OPERATOR.md). This page explains how the
parts fit together, and it does not repeat them.

## Three roles

| Role | Who | How it acts | What it may do |
|---|---|---|---|
| Operating agent | Claude Code in a terminal on the operator laptop | MCP tools ([tools/mcp.md](tools/mcp.md)), or the same CLI commands as fallback | preflight, download, ingest, opening, plan, start and stop the loop with the budget the humans gave, read `status` and alerts, `tell` commands, notes |
| Humans | the team, at the browser board | clicks in the board | approve or reject a finding, authorise a batch with the SMS code, promote or revoke a candidate, and every decision the agent must ask for |
| The loop | `python -m auditclue.run run <ds> --serve --send-approved`, started once | between batches and every 5 s while idle (`auditclue/serve.py`, `Serve.tick`) | buy documents, read them, rebuild cases, export; then withdrawals (Final only), sends of authorised findings, promotions, the `tell` inbox |

The API server (`auditclue/api.py`) sits between the board and the files. It records the humans' decisions in
`out/<ds>/approvals.jsonl`. It never sends anything.

## Only a human can do these

- Approve or reject a finding. The approval is bound to the SHA-256 fingerprint of the exact text the human read.
- Authorise a batch with the code Vonage sends ([tools/vonage.md](tools/vonage.md)).
- Promote a strong or accomplice candidate (own words, 30 or more characters), or revoke a promotion.
- Decide: the unit cap and any raise, the sweep, cover and rest budgets, targeted requests on Final, offline
  approval, mark-not-sent and resend, withdrawals, anything after 13:45. The agent asks, and quotes the answer in
  a note (`human_said` in MCP).

None of the first three has an MCP tool or a non-interactive flag. `cases promote` refuses without a terminal.

## The day in ten lines

1. 08:45: preflight. Every FAIL and WARN is read out.
2. 09:00: download, then ingest. If ingest stops, see "When something stops" below.
3. 09:02: backups run in their own process (`scripts/backup_state.sh`).
4. 09:05: the opening report: which kind of fraud the free signals point to.
5. 09:10: the plan preview: what would be bought first, and why.
6. 09:20: the humans give the unit cap and sweep budget (Decision 1).
7. 09:30: the agent starts the loop once, in the background. The humans open the board.
8. 11:30 and 12:45: the humans approve and authorise (Waves 1 and 2). The loop sends each one, once.
9. 12:00: stop buying. The loop keeps serving. Targeted requests only on a human's order.
10. 13:45: no more sends. 14:00: final export, then the loop is stopped with SIGINT.

## The board

| Panel | What it tells you |
|---|---|
| Operator strip | the loop's phase, batch, units and last tick. It turns red when the loop has not ticked for 60 s. |
| Run bar | the clock, the countdown to 11:30, 12:00, 12:45, 13:45 and 14:00, units per tier, and the people to find: sent, authorised and waiting, ready for you, candidates, held |
| Needs you now | every open alert for a human, urgent first, then by amount. One click opens the case. "Nothing waits for a human." when empty. |
| What the agent is doing (drawer) | the agent's notes as speech, its last actions, the next batch before it is bought, what each unit bought, reader and Gemini counts, the opening verdict |
| Case list and case view | the findings and candidates, the accusation text, the documents with highlighted fields, "Not to blame" |
| Briefing ("Brief me") | the facts first, then the labelled AI part with clickable citations, and a question box ([tools/gemini.md](tools/gemini.md)). "Read aloud" speaks it, and a spoken question can be asked ([tools/gradium.md](tools/gradium.md)). |
| Announce new alerts (toggle) | when on, the board speaks each new alert for a human once |
| Candidates | strong and accomplice candidates, what no document shows, and the promote form |
| Research | the scheme brief: signals in a ledger, documents that settle it, innocent look-alikes, sources ([tools/tavily.md](tools/tavily.md)) |
| Header | accusations, culprits found, metered units, and "Powered by ClickHouse" ([tools/clickhouse.md](tools/clickhouse.md)) |

The same state is available as text: `uv run python -m auditclue.run status <ds>` (or `--json`, or `GET /operator`).
It reads files only, so it works while the loop holds the database. On a scratch copy of the practice data in a
fresh clone (29 Nov, trimmed):

```
loop: NOT RUNNING phase not started since -; last tick - (None s ago); pid -; step 6
units: 312 of cap 327 (left 15); per tier -
server units: 327 at 2026-11-28T16:43:18+00:00 (local then 312: MISMATCH)
ready to review (6): Callum E. Northwood (685615), Lucas K. Fairmore (170658), Clara N. Merwell (286351), Nora S. Keston (903900) +2
reader: read 2614, pending 70, unreadable 0; without a parser -; gemini calls 189, failures 0
alerts open: 7 (6 for a human, 7 not acknowledged)
  [urgent] A-88c3d09806 agent: server counted 327 units, our log 312 at 2026-11-28T16:43:18+00:00 -> `uv run python -m auditclue.run tell practice stop-buying`, ...
  [action] A-0de88160f7 human: Cyrus C. Halworth is ready: review it (...) -> board: open the finding, read it, Approve... then authorise with the SMS code
```

The mismatch alert is real for the committed practice log: the organiser counted 327 units and the committed
request log holds 312. It is an example of an alert the agent handles. Practice units do not count.

## The `tell` commands

`tell` appends one line to `data/<ds>/state/inbox.jsonl`. It never opens the database. The running loop acts on
each line once, after its current batch or within its poll interval, and prints `# inbox ...`.

| Command | Effect |
|---|---|
| `tell <ds> note "text"` | a line on the board and in the run log (the agent's speech) |
| `tell <ds> ack <A-id>` | marks an alert as seen. It stays open while its condition holds. |
| `tell <ds> export` | exports the run directory and the views now |
| `tell <ds> stop-buying` / `resume-buying [--unit-cap N] [--sweep-budget N]` | stop or restart buying, and keep serving |
| `tell <ds> request <ENTRY> --reason "..."` | one targeted request (tier MANUAL) |
| `tell <ds> unpause <FINDER>` | resumes a finder that the circuit breaker paused |
| `tell <ds> resend <PERSON>` | after `accuse --mark-not-sent`: lets the loop send that person again |

## When something stops

- **Ingest stops (exit 2).** The file's layout is unclear: columns, date order, decimal mark or signs.
  `state/ingest_stop.json` names the setting, the candidates and the evidence. If it marks one `recommended`, the
  agent applies it. If `recommended` is null, a human decides. Then ingest runs again.
- **Register hold.** A case has all its elements, but a register (delegations, disclosures) could not be read. The
  alert names the file. A human gives the headers in `AUDIT_CLUE_REGISTER_COLUMNS`, the agent records them with
  `accept-setting` and restarts the loop (one rebuild).
- **Unknown send outcome.** The POST to the organiser was cut, for example by a crash mid-send. The sender wrote a
  `pending` row before the POST, so every sender now refuses that person. The loop asks the organiser's listing
  every 30 s. Only after a manual check, and only on a human's order: `accuse --mark-not-sent`, then `tell resend`.
- **Loop lost (no heartbeat for 60 s).** The agent checks the pid and restarts with the same command
  (`loop.argv` in `status --json`).
- **Units mismatch, Gemini failures, Vonage down.** The alert table in AGENT_OPERATOR.md says what to do and say
  for each.

## One approval, end to end

```mermaid
sequenceDiagram
    participant H as Human (board)
    participant A as Agent (Claude Code)
    participant M as MCP server
    participant L as Loop (run --serve)
    participant S as API server
    participant V as Vonage Verify
    participant O as Organiser API
    H->>A: "Start with cap 60, sweep 20"
    A->>M: start_loop(final, 60, 20, human_said)
    M->>L: starts run --serve --send-approved
    L->>L: buy, read, rebuild, export
    L-->>S: snapshot.json and alerts
    S-->>H: board shows "ready: review it"
    H->>S: Approve (fingerprint of the text read)
    H->>S: Request code
    S->>V: start SMS
    V-->>H: SMS code
    H->>S: Authorise with the code
    S->>V: check code
    S->>S: write accusation_authorized
    L->>L: rebuild payload, compare fingerprint
    L->>O: POST accusation (once)
    L-->>S: export: sent
    S-->>H: board shows sent
    A->>M: status, then tell_note "sent"
```
