# Aikido and the security tooling

Part of the [tools hub](../TOOLS.md). The full review, with every finding, is
[docs/SECURITY_REVIEW.md](../SECURITY_REVIEW.md). The policy is [SECURITY.md](../../SECURITY.md).

## What we use it for

The tool reads files from a company under suspicion and holds keys to four outside services. So we treat every
company file as hostile and every secret as something that must never reach a log or a page. Aikido scans the
public repository for the "Most Secure Build" judging. We could not see Aikido's result list, so we ran the same
classes of scanner locally and fixed what they found.

## Where it runs

- Scanners, run on 28 Nov (Task 31): bandit 1.9.4, semgrep 1.187.0 with `p/default` (the rule family of Aikido's
  opengrep), pip-audit 2.10.1, `pnpm audit`, detect-secrets 1.5.0, and a fixed-string search of git history for the
  `.env` values (values never printed).
- `auditclue/ingest.py`: `_ident` and `_quote` (SQL), `_zip_members` and `_unzip_records_if_missing` (records.zip).
- `auditclue/api.py`: response headers, body size cap, Host and Origin checks, bind rules, constant-time token check.
- `auditclue/research.py`: the case-name firewall ([tavily.md](tavily.md)).
- `auditclue/mcp_server.py`: every tool result is scrubbed of the token and keys ([mcp.md](mcp.md)).
- Tests: `tests/test_ingest_hostile.py`, `tests/test_security.py`, `tests/test_api.py`.

## Why it is in the core path

Ingest is the first step of every run, and it builds SQL from the ledger's own header. The API server holds the
approvals that let an accusation go out. A hole in either one would let a company file run code in the
investigation, or let someone forge an approval.

## The rules we built around it

- **Ledger header to SQL only as a quoted identifier, cell values only as string literals.** This closed the one
  critical finding: ClickHouse reads backslash escapes inside backticks, so a header ending in `\` closed the
  quote early and the rest ran as SQL. `_ident` now escapes the backslash first, then the backtick.
- **records.zip.** Each member is extracted on its own. A member with `..`, an absolute path, a backslash, a drive
  letter, a NUL or a symlink is refused before anything is written. The caps are 20,000 files and 512 MiB
  uncompressed, counted while inflating. The ledger header line is capped at 64 KiB.
- **API.** `nosniff`, `no-referrer`, `DENY` framing and `no-store` on every response. Bodies are capped at 1 MiB,
  including chunked ones. A bind other than loopback needs `--allow-host`, and `--no-auth` is loopback only. The
  bearer token must have 16 or more characters and is compared in constant time.
- **Secrets.** Keys are read from `.env` or the environment and sent only in headers. They are kept out of `repr`,
  logs, errors, the query journal, the run log and MCP results. `.env.example` has placeholders only.
- **Content ids are not security.** SHA-1 is used for fact, case and lead ids, marked
  `usedforsecurity=False`. Approval fingerprints are SHA-256.

## See it yourself

Offline, no key:

```bash
uv run pytest tests/test_ingest_hostile.py
uv run pytest tests/test_security.py
uvx bandit==1.9.4 -q -r auditclue scripts -f json | python3 -c "import json,sys,collections; r=json.load(sys.stdin)['results']; print(len(r), collections.Counter(x['issue_severity'] for x in r))"
```

Results on 29 Nov at HEAD `ae42452`: `53 passed`, `42 passed`, and bandit `107 Counter({'MEDIUM': 83, 'LOW': 24})`:
no High finding. That is 20 more than after the Task 31 fixes, because the code grew since (MCP server, status,
briefing, voice). We did not re-run semgrep, pip-audit or pnpm audit for this page.

## Measured

From [docs/SECURITY_REVIEW.md](../SECURITY_REVIEW.md), 28 Nov:

| Scanner | Before | After |
|---|---|---|
| bandit, all severities | 113 | 87 (81 of them B608, each reviewed: the interpolated parts are constants or quoted) |
| bandit, High | 10 (9 SHA-1, 1 trojan source) | 0 |
| semgrep `p/default` | 9 (all SHA-1) | 0; whole repository without `data/`: 496 rules on 251 files, 0 findings |
| pip-audit, pnpm audit | 0 | 0 |
| `.env` values in history, tree and run state | 0 | 0 |

Fixed: 1 critical (the SQL injection above), 1 high (records.zip caps), 5 medium, 2 low, plus integrity and
repository-hygiene items. The list is in SECURITY_REVIEW.md, "What was real and is fixed". Each push since then was
preceded by a fixed-string scan for the `.env` values (0 hits in the release checks of 28 and 29 Nov).

## Limits and what we would do next

- **Aikido's own result list was not seen.** The counts above come from our local scanners, not from Aikido.
  Next: connect Aikido to the repository and compare its findings with this table.
- 81 bandit B608 warnings remain in the detection modules. We reviewed them by hand and did not suppress them.
- A PDF's display under the web CSP was checked in headless Chromium only, which has no PDF viewer.
- `AUDIT_CLUE_BASE_URL` is not forced to https. The default is https, and the operator sets it.
