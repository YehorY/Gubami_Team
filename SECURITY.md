# Security

## Scope

Audit Clue is a hackathon entry: a Python engine (`auditclue/`) that reads a company's ledger and documents, a
local FastAPI server (`auditclue/api.py`) that the auditor's board talks to, and a Next.js frontend (`web/`). The
server is meant to run on the auditor's own machine. It binds to `127.0.0.1` by default. A public bind needs
`--allow-host` and is refused with `--no-auth`.

## Secrets

- Keys are read from `.env` or from the process environment (`auditclue/config.py`), and `.env` is git-ignored.
  `.env.example` lists the variable names with placeholders only.
- The tokens and keys are those of the organiser API, Gemini, Tavily and Vonage, plus the board's bearer token.
  They are sent only in request headers, never in URLs. They are kept out of `repr`, logs, error messages, the
  query journal and the run log. Tests check this (`tests/test_api.py`, `tests/test_security.py`).
- The board's bearer token (`AUDITCLUE_UI_TOKEN`) is compared in constant time. The server refuses it at startup
  if it is short or equal to the organiser token. The browser keeps it in `sessionStorage`, stored per backend
  origin, and never puts it in a URL.

## The human-approval control

Nothing accuses anyone automatically. The auditor reviews each finding on the board and approves it. An
accusation batch is then authorised with a second factor (an SMS code through Vonage Verify). The approval is
bound to a SHA-256 fingerprint of the exact accusation text. The sender checks that fingerprint again before
anything leaves. If the text changes, the approval no longer counts. The `offline` 2FA mode is for development
only and is not a second factor.

## Untrusted input

Company files (ledger, records, documents) are treated as hostile:

- A ledger header reaches SQL only as a quoted identifier, and every cell value only as a string literal.
- `records.zip` is extracted one member at a time. A member with a path outside `records/`, a symlink, or more
  than the size or count caps is refused.
- Served documents get a sandbox CSP and `nosniff`.
- Web-search queries pass a firewall first, so case names, places and IDs never leave the machine.

See `tests/test_ingest_hostile.py`.

## What was scanned

On 2026-11-28 we scanned with bandit, semgrep (`p/default`, the same rule family as Aikido's opengrep),
pip-audit, `pnpm audit`, detect-secrets and a fixed-string search of git history for the `.env` values. Results
and what remains: `docs/SECURITY_REVIEW.md`.

## Reporting

Please report a vulnerability privately through GitHub's "Report a vulnerability" (Security tab) on this
repository, or by opening an issue that asks for a contact without describing the problem.
