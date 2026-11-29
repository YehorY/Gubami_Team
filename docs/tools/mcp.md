# Model Context Protocol (the operating agent's hands)

Part of the [tools hub](../TOOLS.md). How the day runs with it: [OPERATING.md](../OPERATING.md) and
[AGENT_OPERATOR.md](../../AGENT_OPERATOR.md).

## What we use it for

An AI coding agent (Claude Code) operates the run while the humans watch the board in a browser. The agent calls
the tool through an MCP server over stdio. The server offers 30 tools: status, alerts, ingest, opening, plan,
starting and stopping the loop, the `tell` commands, reading cases and documents, the briefing, backups and one
spoken line (`say`). It offers
nothing that approves, authorises or promotes.

## Where it runs

- `auditclue/mcp_server.py`: `build_server` registers every entry of `TOOLS` on the official `mcp` SDK (2.3.0,
  `MCPServer`). `Ops` holds the tool bodies. `call` checks, runs, scrubs and logs each call.
- `.mcp.json` at the repo root: registers the server as `auditclue` (`uv run python -m auditclue.mcp_server`), so
  Claude Code finds it in the project.
- Each tool is a thin wrapper. It shells out to `python -m auditclue.run ...` with non-interactive flags, or reads
  the files the loop writes (`out/<ds>/snapshot.json`, `cases.txt`, `plan.txt`, `alerts.jsonl`, `state/loop.json`).
- Logs: `out/<ds>/agent_actions.jsonl` (every call), and a `tell note` for every call that changes something, so the
  board's agent panel shows it. Long output is cut, and the full text goes to `out/<ds>/agent_output/`.

## Why it is in the core path

On Final day the operator is an agent. It runs ingest, reads stop files, starts the loop with the budget the
humans gave, watches `status` and answers alerts. MCP gives it typed tools with refusals it can read, instead of
free shell access to the case directory. The CLI fallback is the same commands (AGENT_OPERATOR.md).

## The rules we built around it

- **Human-only actions are not tools.** There is no approve, reject, authorise, code (OTP), promote or
  revoke-promotion tool, and no tool edits the approvals file. Those happen in the browser.
- **`human_said` for consequential calls.** These need the human's own words, quoted, at least 8 characters:
  `start_loop` on final (the words must contain the cap and the sweep budget numbers), `tell_resume_buying`,
  `tell_request_entry` on final, `tell_resend`, `withdraw`, `mark_not_sent`, and `apply_ingest_setting` unless the
  ingest stop marks that value `recommended`. The words are logged as a note on the board.
- **Never two holders of the database.** `ingest`, `opening` and `plan` refuse while a loop is alive. `start_loop`
  refuses a second loop. `stop_loop` sends SIGINT and waits, never `kill -9`.
- **No secrets in results.** Every output is scrubbed of the organiser token and the Gemini, Vonage, Tavily and UI
  token values. Board notes carry no absolute paths.
- **Two tests enforce the design** (`tests/test_mcp_server.py`):
  - `test_no_tool_approves_authorises_or_promotes`: no tool name matches the forbidden actions, and no string in the
    server's code (outside its descriptions) names the review, accusation, promote, revoke or OTP routes.
  - `test_tools_leave_the_approvals_file_alone`: after the read and tell tools run, the approvals file's SHA-256 is
    unchanged.
  - Also: `test_human_said_is_required` (7 tools, a missing or too-short `human_said` is refused) and
    `test_handshake_tools_list_and_call_over_stdio` (a real stdio handshake lists exactly 30 tools).

## See it yourself

```bash
uv run pytest tests/test_mcp_server.py
claude            # in the repo root; accept the project MCP server "auditclue"; then type /mcp
```

Output on 29 Nov at `c64ae53`: `20 passed, 1 skipped`. In Claude Code, `/mcp` shows `auditclue` connected with 30 tools named
`mcp__auditclue__<tool>`. Then ask the agent "status of practice": it calls `status` and reads the `summary` aloud.

The 30 tools: `status`, `alerts`, `ack_alert`, `preflight`, `download`, `ingest`, `apply_ingest_setting`,
`opening`, `plan`, `planned_batch`, `start_loop`, `loop_log`, `stop_loop`, `tell_note`, `tell_export`,
`tell_stop_buying`, `tell_resume_buying`, `tell_request_entry`, `tell_unpause`, `tell_resend`, `list_cases`,
`get_case`, `brief_case`, `get_document_text`, `usage`, `backup_once`, `engine`, `withdraw`, `mark_not_sent`, `say`.

`say` (added in `c64ae53`) speaks at most 400 characters through the board server's `POST /voice/say`
([gradium.md](gradium.md)). AGENT_OPERATOR.md limits it to a decision that has waited two minutes, never an id or a code.

## Measured

| What | Number | Where measured |
|---|---|---|
| Tools | 30, checked by the stdio handshake test | `tests/test_mcp_server.py` |
| Tests | 20 passed, 1 skipped | this page's command at `c64ae53`, 29 Nov |
| Full suite with the loop lifecycle (before `say`) | 20 passed in 197 s, including `start_loop`/`stop_loop` on a practice copy | Task 65, 29 Nov |
| Agent rehearsal (CLI route, the same commands the tools wrap) | ingest 5 s, opening 12 s, loop to idle 47 s (51 units, 2 ready); the human approved and authorised one finding and the loop sent it within 5 s | AGENT_OPERATOR.md, Task 64 rehearsal on a scratch copy served as `final` by a replay stub |

## Limits and what we would do next

- Long tools (ingest, opening, plan: minutes at 1M lines) block the call. Raise the client timeout
  (`MCP_TOOL_TIMEOUT=1800000 claude`).
- `human_said` is the agent's quotation of the human. The server checks that it exists and contains the numbers,
  not that a human really said it. The browser actions stay human because no tool exists for them.
- A full rehearsal of the day through the MCP tools themselves (not the CLI) was planned after Tasks 64 and 65.
  It is not reported at HEAD.
