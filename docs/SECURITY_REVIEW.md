# Security review (Task 31, 2026-11-28)

This review is for the "Most Secure Build" judging. Aikido scans the public repository with SAST (opengrep),
secrets, dependency and IaC checks. We cannot see Aikido's result list from here, so we reproduced it locally
and had three model reviews read the server, the outbound clients and the web app. Every model claim was checked
against the code. Where a claim was a real behaviour bug, we wrote a failing test first.

## Tools and versions

| Tool | Version | Scope |
|---|---|---|
| bandit | 1.9.4 | `auditclue/`, `scripts/` |
| semgrep (`p/default`, community rules; Aikido's SAST is opengrep, which uses this rule family) | 1.187.0 | `auditclue/`, `scripts/`, `web/src`, `web/next.config.ts`; then the whole repository without `data/` |
| pip-audit | 2.10.1 | `uv export --frozen --no-dev` (126 pins) |
| pnpm audit | pnpm 10.19.0 | `web/` |
| detect-secrets | 1.5.0 | tracked source, tests, docs |
| fixed-string search for the `.env` values (values never printed) | git, grep | `git log origin/main..HEAD -p`, all history, tracked and untracked files, `out/`, `data/*/state`, `research/` |
| Model reviews (Gemini) | — | `api.py`/`config.py`/`chlog.py`, `research.py`/`gemini.py`/`ingest.py`/`pbc.py`, `web/src` |

## Counts

| Scanner | Before | After |
|---|---|---|
| bandit (all severities) | 113: 87 B608, 9 B324, 5 B106, 1 B105, 3 B110, 3 B101, 2 B311, 1 B613, 1 B603, 1 B404 | 87: 81 B608, 2 B106, 1 B101, 1 B311, 1 B404, 1 B603 |
| bandit High | 10 (9 SHA-1, 1 trojan source) | 0 |
| semgrep `p/default` | 9 (all `insecure-hash-algorithm-sha1`), 0 in `web/src` | 0; whole repository without `data/`: 496 rules on 251 files, 0 findings |
| pip-audit | 0 known vulnerabilities | 0 |
| pnpm audit | 0 | 0 |
| `.env` values in unpushed commits (74), all history, the tree, run state | 0 | 0 |
| detect-secrets | 16 candidates, all test placeholders, sha256 hex or docs examples | unchanged (no real secret) |

## What was real and is fixed

1. **SQL injection from a ledger header (critical).** `ingest._ident` doubled backticks. ClickHouse reads
   backslash escapes inside backticks, so a header ending in `\` closed the quote early, and the rest of the
   header ran as SQL. The test shows the header text being parsed as SQL. Fixed: the backslash is escaped first,
   then the backtick. `tests/test_ingest_hostile.py` round-trips quotes, backticks, backslashes, `;`, `--`, `/*`,
   newlines and a real injection payload as identifiers, as structure strings and as values. It also ingests a
   ledger and a staff file whose headers, cells and folder names are hostile.
2. **records.zip (high).** Python's `extractall` already strips `..` and absolute paths, so zip slip was not
   exploitable. But there was no size or count cap (decompression bomb). Now each member is extracted on its
   own. A member with `..`, an absolute path, a backslash, a drive letter or a NUL is refused before anything is
   written, and so is a symlink. Files are capped at 20,000 and the uncompressed total at 512 MiB, counted while
   inflating. A failure removes what was written. The ledger header line is capped at 64 KiB.
3. **API response headers (medium).** Only document responses had `nosniff`. Every response now has `nosniff`,
   `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` and `Cache-Control: no-store`. JSON responses also get
   `default-src 'none'; frame-ancestors 'none'`. Documents keep their sandbox CSP. PDFs keep no CSP: the board
   shows them from a blob, and Task 30's viewer needs that.
4. **Request bodies (medium).** Bodies had no size limit. Every body is now capped at 1 MiB, including a chunked
   body without `Content-Length` (413). Review and revoke reasons are limited to 2,000 characters, `otp_code` to
   32 and `finding_ids` to 500.
5. **SMS cost (medium).** Only the 30 s cooldown limited codes. Vonage mode now sends at most 30 codes per run
   (429 `otp_cap_reached`). Offline mode is not capped.
6. **Bind address (low).** `--host 0.0.0.0` was accepted with `--no-auth`. A host other than loopback now needs
   `--allow-host`, and `--no-auth` is loopback only.
7. **Host header parsing (low).** `[::1]evil.com` was read as `::1`. A malformed Host header is now refused.
8. **Research sources (medium).** A `javascript:` or `data:` URL in a Tavily result passed the domain filter.
   Sources now must be `http(s)` URLs with a host. The current research corpus (690 URLs) has none of these, so
   the outputs are unchanged.
9. **Research firewall (medium).** A party seen only in a document and named with dictionary words could be
   searched. Examples: "Silver Oak Bank", or a person written without a middle initial, "Frank Miller". Such a
   name is now blocked as a phrase, unless every word in it is generic ("Head Office"). All 55 generic reviewer
   descriptions still pass, both with these terms and with the practice terms. We also probed 23 more Unicode
   spellings (ZWJ, word joiner, combining marks, Greek and Cyrillic look-alikes, tag characters, RTL override,
   Hangul fillers, NBSP, script letters). All were already blocked, and they are now in a test.
10. **Small integrity fixes.** `GET /documents` serves the bytes it hashed: one read, no TOCTOU. The Tavily cache is
    written atomically. Control characters are removed from the path in the 500 log line.
11. **Web (the Task 31 web commits).** The bearer token was not tied to the backend it was entered for, so
    `/board?api=https://evil` would have sent it there. It is now stored per backend origin, only for http(s),
    and cleared on a 401. `view_url` is limited to `/documents/…` and `/records/…` without dot segments. The HTML
    document frame gets a CSP meta tag and loses scripts, frames, forms, links, meta refresh and `on*` handlers,
    so it loads nothing. The `/golden` route stays inside its folder and serves inert responses. `next.config.ts`
    sends a CSP, `nosniff`, `no-referrer`, `SAMEORIGIN` framing and a Permissions-Policy, and drops
    `x-powered-by`.
12. **Repository hygiene.** Added `SECURITY.md` and `.env.example` with placeholders only. `.gitignore` now covers
    `.env*`, approvals files and research lookup logs.

## Scanner-only, marked in the scanners' own idiom

- **SHA-1 (B324, semgrep `insecure-hash-algorithm-sha1`):** fact ids, case ids, lead ids and the synthetic
  ledger's ids are content ids, not security. We added `usedforsecurity=False`. Semgrep ignores that flag, so
  there is also a `# nosemgrep: …sha1 (content id, not security)` line above each call. The algorithm is
  unchanged: `tests/test_determinism.py` and the golden contract tests pass with byte-identical output. Approval
  fingerprints are SHA-256.
- **B613 trojan source:** `accuse.CONTROL_CHARS` had the invisible characters it rejects as literal characters.
  They are now `\u` escapes. We checked that the pattern matches the same set over every code point. The same
  was done for the invisible-character test data in `tests/test_research.py` and `tests/test_promotion.py`.
- **B608 in `ingest.py`:** each f-string takes headers through `_ident`, values through `_quote`, and table names
  as snake-case or constants. `# nosec B608` names which one.
- **B105/B106, B110, B101, B311, B404/B603:** the "passwords" are `token=""` for dry runs with no network, and
  `TOKEN_SPLIT`, which is SQL. The bare `except: pass` blocks are best-effort cleanup. The asserts are type
  narrowing. The random generator is seeded for test data. The subprocess is the script re-running itself with
  `sys.executable`. These are marked `# nosec` with the reason, in files nobody else was editing.

## What remains and why it is acceptable

- **81 bandit B608** outside `ingest.py`, in about 25 detection modules. We reviewed every interpolated
  expression. Each one is a constant, an internal column or table name, or a value that went through `sql_str`,
  `sql_list`, `_q` or `_in`. Column and table names come from our own database, and ingest snake-cases them to
  `[a-z0-9_]`. No value from a company file is interpolated raw. Semgrep and opengrep report none of these. The
  files are under active work by other tasks, so we did not add 80 suppression comments.
- **6 low bandit findings** in files other tasks were editing (`accuse.py`, `adapter.py`: `token=""` dry run;
  `contract.py`: type-narrowing assert; `selector.py`: seeded random baseline; the new `scripts/preflight.py`:
  subprocess). They are the same patterns as above.
- **Offline 2FA code in the server log.** This is by design and tested. Offline mode is for development only,
  is labelled "not a second factor", and returns the same code in its response. Vonage codes are never seen by
  the server.
- **No 401 rate limiter.** The token must be at least 16 characters (`secrets.token_urlsafe(32)` is suggested),
  and it is compared in constant time. Brute force is not practical.
- **`AUDIT_CLUE_BASE_URL` is not forced to https.** The default is https, and the operator sets this value.
  `config.py` was being changed by another task (env precedence, which also fixes the model review's claim that
  `.env` overrode the environment).
- **`next start` returns 500** for `/golden/records/%zz`, from Next's own decoding before the route runs. It
  shows no stack trace.

## Not verified

- The Aikido result list itself. Connect Aikido and re-scan after the push.
- Whether a PDF displays in real Chrome and Firefox under the new web CSP. Headless Chromium has no PDF viewer.
- The Vercel deployment with a tunnel backend under the new CSP (`connect-src https:` should cover it).
