# Sunday runbook: Final dataset, 09:00–14:00

> **Operated by an agent: see AGENT_OPERATOR.md; humans do only the browser steps marked 👤.**
> The agent runs every command below on the team lead's instructions, quotes each human decision in
> `tell final note`, and watches `uv run python -m auditclue.run status final --json` (files only, never the
> database). The board shows what it does ("Operated by agent" strip, alerts tray, notes in the run feed).
> 👤 steps stay human: approve a finding with the SMS code, authorise, promote or revoke a candidate, Withdraw in the
> board. Non-interactive flags: `run ... --confirm-dataset final` (the typed dataset name), `accuse ...
> --employee-no N` (the typed employee number). There is no flag for promoting. Fresh agent session: read
> AGENT_OPERATOR.md, this file, then `status final`.

For the person at the keyboard. Run everything from the repo root on the **operator laptop**. Every command line
was checked against the CLI on 29 Nov (argparse; free commands also run on a copy of practice). Fill in `<...>`.
On this laptop `pnpm` is `~/.hermes/tools/pnpm-12.15.0-linux-x64/pnpm`.

## Rules that do not bend

1. **One laptop holds `AUDIT_CLUE_TOKEN`**; only it requests documents or sends (STANDBY.md).
2. **One pipeline process, started once, never stopped** (Task 56). The loop holds the database; it runs with
   `--serve --send-approved` (section 4) and does sends, UI withdrawals, promotions and targeted requests itself,
   between batches and every 5 s when idle. Talk to it with `tell` (never opens the database). `plan`, `cases`,
   `accuse`, `export` and `cases promote` say "the loop holds the database" while it runs; read
   `out/final/cases.txt`, `payloads.json`, `plan.txt` instead (rewritten at every export). Stopping it costs a
   5–7 minute rebuild at 1M lines on restart.
3. Requests need `--allow-final`; sending needs a UI approval with SMS code plus `--allow-final --confirm`.
4. An approval counts only for the exact text. If a batch changes a case, the sender skips it: approve again.
5. Wrong accusations and units cost points. In doubt, do not accuse; withdraw a doubtful one before 14:00.
6. **Promoting a strong candidate** needs a document contradicting the booking, the person's own act (not the
   Preparer field), no unresolved counter-fact, and two people agreeing. One veto: skip.
7. No branch switch, pull or code change during the run.

## Seats and timeline

| Seat | Does | NAME |
|---|---|---|
| Operator | the keyboard: loop, budget, sending, withdrawals | |
| 👤 Reviewer 1 | reads every ready case and its documents as a judge would; approves | |
| 👤 Reviewer 2 | strong, accomplice and held cases; drafts promotions | |
| Pitch / submission | opening section 8, organiser questions, submission, opt-ins, demo | |

| Time | Step |
|---|---|
| 08:45 | go / no-go (section 1) |
| 09:00 | download, ingest, backup loop, `opening` (operator) |
| 09:05–09:20 | read the opening report (all); `plan` preview runs meanwhile |
| 09:20 | **Decision 1**: cap and sweep budget |
| 09:30 | loop starts: first paid request |
| 11:00 | **checkpoint**: under 5 ready or strong cases after 60 units: stop, look at the data, redirect |
| 11:25 / 11:30 | demo copy `out/demo-1125`, then 👤 **Wave 1** (approvals in the UI; the loop sends) |
| 12:00 | **stop buying**: `tell final stop-buying` (the loop keeps serving) |
| 12:15 | 👤 promotions decided |
| 12:40 / 12:45 | demo copy `out/demo-1240`, then 👤 **Wave 2** (approvals in the UI) |
| until 13:15 | targeted single requests only, each with a written reason |
| 13:15 | submission form and opt-ins (pitch, PITCH.md section 6) |
| 13:45 | **hard stop**: no more sends; withdraw anything doubtful |
| 14:00 | submission and Competition Opt-In close; accusations frozen |

## 1. 08:45 go / no-go

1. `uv run python scripts/preflight.py --dataset final`: all PASS, or a named person accepts each WARN aloud.

   | FAIL row | Do |
   |---|---|
   | python, uv, node, pnpm, web dependencies, chDB | the FIX column (`uv sync --frozen`, `pnpm install`) |
   | free RAM (< 3.5 GB), disk (< 2 GB) | close apps, free space: the 1M rebuild can die mid-batch |
   | env `<NAME>`, UI token rules | add the key to `.env`; UI token 16+ characters, never the organiser token |
   | organiser token expiry | expired or < 6 h left: new token from the organisers |
   | organiser API `/final/usage` | the server counts units we do not know: another machine or old state. No request (STANDBY.md) |
   | gemini, vonage | key or model rejected, no phone or credit: fix `.env` or plan the fallback |
   | git branch, git tree clean | not `main` or uncommitted changes: commit or stash |

2. Laptop #2: `uv run python scripts/preflight.py --dataset final --offline --standby`: no FAIL.
3. `scripts/backup_state.sh practice <TARGET> --once` prints `backup ok` (`<TARGET>`: USB path or
   `<laptop2>:auditclue-backup`). Put the same target in `.env` as `AUDIT_CLUE_BACKUP_TARGET=<TARGET>`: the agent's
   `backup_once` tool refuses without it (it is not there on 29 Nov 07:00).
4. UI token: `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"` into `.env` as
   `AUDITCLUE_UI_TOKEN=...`; give it to the reviewers on paper, never in chat or a screenshot.
5. UI build once: `(cd web && NEXT_PUBLIC_API_URL=http://127.0.0.1:8000 pnpm build)`.
6. Test SMS arrived on the stage phone; tethering works; backup video plays; `cases promote` rehearsed on practice.

## 2. 09:00 download and ingest

```bash
export AUDIT_CLUE_TOKEN="$(sed -n 's/^AUDIT_CLUE_TOKEN=//p' .env)"   # in this terminal, for the curl lines
mkdir -p data/final/raw && cd data/final/raw
for f in ledger records; do
  curl -fsS -OJ -H "Authorization: Bearer $AUDIT_CLUE_TOKEN" "https://audit-clue.exe.xyz/api/final/downloads/$f"
done
cd -
ls data/final/raw          # needs ledger.csv.gz (or ledger.csv) and records.zip; rename if not
uv run python -m auditclue.run ingest final
```

The download lines are the organisers' (Datasets page): compare with the Final brief. Then, in its **own
terminal** until 14:00: `scripts/backup_state.sh final <TARGET>` (every 10 minutes).

**If ingest stops**, the last error line names the problem and the setting. Put it in **`.env`** (`NAME=value`,
no `export`; every pipeline command, the API server and the reader now read `AUDIT_CLUE_*` from `.env`, the shell
still wins), ingest again, and write it down for the standby. Ingest records the five values in
`ingest_summary.json`; any later process that sees a different value stops with `stopped: <NAME> is ... in this
process but ... at ingest` (otherwise every fingerprint would differ and every send be skipped):

| Setting | When | Example |
|---|---|---|
| `AUDIT_CLUE_LEDGER_COLUMNS` | "no column found for <meaning>" (`""` = absent) | `AUDIT_CLUE_LEDGER_COLUMNS='{"posting_date": "Buchungsdatum", "source": ""}'` |
| `AUDIT_CLUE_DATE_ORDER` | no date shows day or month first | `AUDIT_CLUE_DATE_ORDER=dmy` (or `mdy`) |
| `AUDIT_CLUE_DECIMAL` | only values like "1,234" | `AUDIT_CLUE_DECIMAL=,` (or `.`) |
| `AUDIT_CLUE_AMOUNT_SIGNS` | no sign reading balances; look at a few entries | `AUDIT_CLUE_AMOUNT_SIGNS=credits_negative` (or `as_written`, `signed`) |
| `AUDIT_CLUE_REGISTER_COLUMNS` | later: a case **held** on an unreadable register (section 5) | `AUDIT_CLUE_REGISTER_COLUMNS='{"delegations": {"grantee": "Delegate", "grantor": "Delegated by", "start": "Valid from", "end": "Valid to"}}'` |

Ledger meanings: `entry_number posting_date account memo source debit credit amount side preparer preparer_id
approver approver_id document_number line line_id status company company_code`.

**Check what ingest detected** and read it aloud (practice: `signs: debit_credit_columns - 45165 of 45165 entries
balance`, `dates: mdy`):

```bash
python3 -c "import json;l=json.load(open('data/final/state/ingest_summary.json'))['ledger'];print('dates:',l['date_format'],'-',l['date_evidence']);print('decimal:',l['decimal'],'-',l['decimal_evidence']);print('signs:',l.get('sign_convention'),'-',l.get('sign_evidence'));print('absent:',l['absent'],'ignored:',l['ignored'])"
```

Ingest also prints `fiscal calendar: fiscal year starts in ...`: check year start and period against the brief.

## 3. 09:05–09:30 opening, preview, questions, Decision 1 (free)

```bash
uv run python -m auditclue.run opening final      # ~2.5 min at 1M; writes data/final/state/opening.md
uv run python -m auditclue.run plan final --strategy utility --n 30 --batch 10 --probe --people --show-skipped --sweep-budget <SWEEP> > out/plan-0910.txt
```

`plan` buys nothing and takes as long as a rebuild. It shows the probe batch (one entry per scheme family), the
budget per tier, the 15 people with most weak signals and `skipped (...)`: leads not bought and why.

**Read `opening.md` together.** Each part ends in `-> ...` with its threshold; `not available` means not computed,
not clean; a signal that did not fire says `why:`.

| Who | Reads | Says in the channel |
|---|---|---|
| Operator | 1 (columns, period, sources), 2 (reversals) | sources with no role, blank preparer/approver columns |
| Reviewer 1 | 4 (payees in no list), 5 (duplicates, limits), 7 (payroll) | unexplained payees (over 30: no broad sweep) |
| Reviewer 2 | 3 (month by month, cut-off), 6 (people) | year-end spikes, routed pairs, senior people keying journals |
| Pitch | 8 (motive files), the brief | the target missed or nearest its threshold |

Then all read 9 and 10. Section 9 scores **three worlds** as "k of n signals fired": cash diversion, books cooked
without cash, people acting together, and recommends a split of the first 60 units over T1–T4. Section 10: the
report names nobody; one signal is no fraud; a quiet world is not clean; one world never excludes another.
Thresholds come from practice; no real books or group world has been tested.

**Ask the organisers by 09:30** (pitch): the cost of a wrong accusation (and of a withdrawn one); do requests after
14:00 count; how seriousness is judged (is our severity band enough); does embedded chDB count for ClickHouse (and
Tavily's criteria); where the 14:00 opt-in is.

**Decision 1.** **CAP** ____ (`--unit-cap`, total units ever; raise later by rerunning with a higher number).
**SWEEP** ____ (`--sweep-budget`, T4, one unit per unexplained payee; 0 unless the opening shows cash diversion;
over 30 payees: person-prepared repeat payees only). Reference numbers, **practice and synthetic only**:

| Measurement | Result |
|---|---|
| Practice cold replay, current code, batch 10 (Tasks 51, 49) | sweep 0: 55 units, 3 of 6 ready; sweep 24: 83 units, 4 of 6 (fourth at 70); no innocent ready; cached documents only |
| Practice history | 327 units over several rounds with instant answers |
| Training suite, 12 cases of 2,000 lines (Task 49) | ready 1/5, strong 5/7, accomplice 2/5; never wrongly ready; 5–13 units each |
| Floor | 20: one unit per person to find |

## 4. 09:30–14:00 the loop (started once)

```bash
uv run python -m auditclue.run run final --allow-final --confirm --unit-cap <CAP> --batch 10 --probe --sweep-budget <SWEEP> --serve --send-approved --approvals out/final/approvals.jsonl
```

It asks `type the dataset name (final) to let this loop send`: type `final` (an agent or a background process
passes `--confirm-dataset final` instead; without a terminal and without it, it exits 2) (the operator's one decision that
this process may send what the UI authorises). It rebuilds and exports first (minutes), then per batch: buy 10,
read, rebuild, export to `out/final/` (`step N:` lines, then `timing`), and between batches it handles the inbox,
UI withdrawals and sends. When it stops buying (`# loop stopped buying: ...`: cap, dry stop, `tell stop-buying`)
it keeps serving every 5 s until Ctrl-C. A batch at 1M took about 90 s plus reading (Task 45). **A batch over 5
minutes**: `tell final stop-buying`, Ctrl-C after the `# loop stopped buying` line, start again with `--batch 20`
(one rebuild, 5–7 min). Started with `--no-buy` it only serves until `tell final resume-buying`. `resume-buying`
clears any stop (cap, dry stop), also when it arrives during a batch; `--dry-run` cannot be combined with
`--send-approved` or `--approvals` (refused at start: a dry run sends and withdraws nothing).

Talk to the running loop from any terminal (each prints `queued ...`; the loop prints `# inbox ...: <result>` after
its current batch or within 5 s when idle; each line is done once, also across a restart):

| Want | Command |
|---|---|
| stop buying, keep serving | `uv run python -m auditclue.run tell final stop-buying` |
| buy again / raise the cap | `uv run python -m auditclue.run tell final resume-buying --unit-cap <CAP> --sweep-budget <SWEEP>` |
| one targeted request (section 6) | `uv run python -m auditclue.run tell final request <ENTRY> --reason "..."` |
| resume a paused finder | `uv run python -m auditclue.run tell final unpause <KEY>` |
| export now | `uv run python -m auditclue.run tell final export` |
| send a person again after `--mark-not-sent` | `uv run python -m auditclue.run tell final resend <PERSON_ID>` |

Board, each in its own terminal (the token comes from `.env`):

```bash
uv run python -m auditclue.api --run-dir out/final --dataset final --twofa vonage
(cd web && pnpm start -p 3000)        # open http://localhost:3000/?api=http://127.0.0.1:8000 (localhost, not 127.0.0.1)
```

Reviewers on their own laptop (optional, needs sshd here):
`ssh -N -L 3000:localhost:3000 -L 8000:localhost:8000 <user>@<operator-laptop>`, then the same URL.

- **Tiers** (each `step` line names its tier): T1 two independent finders on one entry; T2 a finder's strongest
  signal; T3 a gap one document settles; T4 payee sweep; T5 the next single signals; T_COVER blind looks per stratum.
- **Automatic budgets**: T5 one per finder (5 to a tenth of the cap), T_COVER 2 per stratum (at most 12). Off:
  `--rest-budget 0 --cover-budget 0`. Budgets count over the whole dataset, across restarts.
- **Breakers**: `paused: <KEY> after N dry units (resume with --unpause <KEY>)` after 5 dry units of a T1 pair or a
  T2 finder. Resume only with a reason: `tell final unpause <KEY>`, then `tell final resume-buying`.
- **Dry stop**: `# loop stopped buying: stopped: no progress ...` after 3 batches with no change (blind
  T4/T5/T_COVER batches do not count); `... no entry has a reason ...`. Look at the cases; `tell final
  resume-buying` is a decision.
- **Crash or Ctrl-C**: same command again (one rebuild). Nothing is bought twice; open requests replay for free;
  a send cut off mid-POST is recorded as an unknown outcome (section 6).
- `documents read without a parser: N (kinds)`: new kinds, read by Gemini twice, only agreeing readings count.
  `documents unreadable: N`: Gemini failed 3 batches on them; they stay open checks.
- **Gemini down**: same command plus `--no-llm` (PDFs and scans stay pending; a restart). Later, loop stopped:
  `uv run python -m auditclue.reader final --retry-unreadable`. More tries: `AUDIT_CLUE_LLM_MAX_ATTEMPTS=5` in `.env`.
- **Unit check** at 11:00, after a crash, before raising the cap; `transaction_units` must equal the second number,
  else **stop buying** (STANDBY.md step 3):

  ```bash
  curl -fsS -H "Authorization: Bearer $AUDIT_CLUE_TOKEN" https://audit-clue.exe.xyz/api/final/usage
  python3 -c "import json;print(sum(int(json.loads(l).get('units') or 0) for l in open('data/final/state/pbc.jsonl') if l.strip()))"
  ```

- **Request stuck as pending** (the error names the key; if the server charged it, add `--charged`):
  `uv run python -m auditclue.run pbc-resolve final <KEY> --allow-final`

## 5. Reviewing (UI while the loop runs)

| Status | Means |
|---|---|
| ready | documents show contradiction, own benefit and knowledge; may be approved |
| strong candidate | all but the person's own gain (nobody takes money); sent only if promoted |
| accomplice candidate | second person next to a ready or strong case ("acted together with"); never automatic; read its wording |
| held | all elements found, but an open counter-fact (e.g. a same-name owner) or an unreadable register blocks it |
| not examined | someone around a ready case whose role no document explains; T3 buys one settling document each |

- **Review notes** ("instruction from <name> ...: review who is responsible"): tick each before Approve. An approval
  older than a new note does not count: approve again, new code.
- **"Not to blame"**: each person cleared by a document has its source in brackets; a reason with no source is left
  out, except the generic "keyed the entries as their job" / "only holds the account" lines. Doubt a name: reject.
- **Innocent look-alikes**: the passive account holder, the clerk who keyed on request, a declared interest, round
  allowances under a limit, a target passed narrowly with no contradicting document.
- 👤 **Promotion** (rule 6): UI, Candidates, "Promote to a finding…": your own words, 30+ characters, no document
  numbers, other names or "probably" (sent verbatim). It sends nothing; after the next export it is a finding that
  needs review, code and authorisation. The running loop sees the promotion row within 5 s and exports it
  (`# promotions changed`). Fallback, loop stopped (asks the employee number):
  `uv run python -m auditclue.run cases promote final --hypothesis H-… --person p-… --by "NAME" --reason "…" --ack-all`.
  Revoke: `uv run python -m auditclue.run cases revoke-promotion final --hypothesis H-… --person p-… --by "NAME" --reason "…"`
  (writes only the approvals file; works while the loop runs).
- **Register hold**: its note names the file and `AUDIT_CLUE_REGISTER_COLUMNS`. Open the file, put the setting with
  its headers (delegations: grantee, grantor, start, end; disclosures: employee, filed, party, party_id) in `.env`,
  record it with `uv run python -m auditclue.run accept-setting final AUDIT_CLUE_REGISTER_COLUMNS`, then restart the
  loop (one rebuild). The hold should be gone.
- **While the loop runs**: `out/final/cases.txt` (what `cases final` prints, all statuses: `grep '| ready'
  out/final/cases.txt`), `out/final/payloads.json` (what `accuse final` previews; not an approval file),
  `out/final/plan.txt` (the next batch and why). Loop stopped: `uv run python -m auditclue.run cases final --status ready`
  (or `strong_candidate`, `held`, `open`); `uv run python -m auditclue.run accuse final` prints every payload.

## 6. Sending: Wave 1 at 11:30, Wave 2 at 12:45

1. 👤 Reviewers approve: Approve… → Confirm → "Authorize N approved…" → "Send one-time code" → SMS code → Authorize.
   30 s between codes, 300 s valid, 3 tries, 30 SMS per run: authorise several findings with one code.
2. **Demo copy first**: a sent case answers `already_accused` forever, so the stage demo needs a copy where it is
   unsent. Approving in a copy never sends (the sender reads only `out/final/approvals.jsonl`).

   ```bash
   cp -r out/final out/demo-1125 && rm -f out/demo-1125/approvals.jsonl     # 11:25
   cp -r out/final out/demo-1240 && rm -f out/demo-1240/approvals.jsonl     # 12:40
   ```

3. **The wave is the authorisation.** Nothing to run: after its current batch (or within 5 s when idle) the loop
   sends, once each, every authorised finding whose rebuilt text equals the authorised one. Per send it prints
   `# SENDING <name> (employee <number>, <person>): N entries, M documents, K characters, authorisation ...`, then
   `# response: ...`; read it aloud. Skipped ones print `# not sent: <why>` once (an older text: approve again;
   review notes not ticked; an unknown outcome pending; already accused; withdrawn: needs an authorisation recorded
   after the withdrawal). Every send rule of `accuse --send` holds (same code).
4. **Unknown outcome** (timeout, 5xx, or a sender killed mid-send: `# unknown outcome of an earlier send ...`):
   every send writes a `pending` line to `accusations.jsonl` before the POST, so the person is blocked for **every**
   sender (the loop and the fallback `accuse --send`). The loop asks `GET /accuse` every 30 s (even with nothing to
   send) and exports when it settles; the board shows it as `send_blocked`. It counts the attempt as standing only
   if the listing shows **its** entries; another accusation of the person listed instead stands (one per person):
   keep it, or Withdraw it in the UI and approve the new text. Listed nowhere after checking by hand (section 7),
   two explicit steps: `uv run python -m auditclue.run accuse final --mark-not-sent <PERSON_ID> --allow-final --confirm`
   (prints the attempt, asks the employee number), then `uv run python -m auditclue.run tell final resend <PERSON_ID>`
   (the running loop never posts one text twice on its own). Loop stopped: `accuse --send` after the mark.
   A POST that gets no answer within 30 s is an unknown outcome; nothing else runs during those 30 s.

**Vonage down** (offline is not a second factor; team decision): restart the server with
`uv run python -m auditclue.api --run-dir out/final --dataset final --twofa offline`, then `tell final stop-buying`,
Ctrl-C the loop and start it again with `--accept-offline-approval` added (one rebuild):
`uv run python -m auditclue.run run final --allow-final --confirm --unit-cap <CAP> --batch 10 --sweep-budget <SWEEP> --serve --send-approved --approvals out/final/approvals.jsonl --accept-offline-approval`.

**Fallback, loop stopped** (loop broken, or started without `--serve`): Ctrl-C after a `timing` line, then
`uv run python -m auditclue.run accuse final --send --allow-final --confirm --approvals out/final/approvals.jsonl`
(withdrawal requests first, a rebuild, `# response:` / `# not sent:` per finding; add `--accept-offline-approval`
when Vonage is down), then start the loop again.

**Targeted request after 12:00** (until 13:15, written reason; one unit, tier MANUAL in the log):
`uv run python -m auditclue.run tell final request <ENTRY> --reason "..."` → `# inbox 'request': bought <ENTRY>: N
documents, ... units S of cap C` after the read, rebuild and export (practice offline, full state of 313 units,
7 documents: 28 s from `tell` to the line, of which export 8 s and views 3 s; Task 59 saw 7–29 s; at 1M expect
minutes, about one batch). An entry already held answers `already held ... nothing requested`. Over the cap: add
`--unit-cap <SPENT+1>` (raises it for this request only). Fallback, loop stopped: `uv run python -m auditclue.run pbc final <ENTRY> --unit-cap <SPENT+1> --allow-final`,
then `uv run python -m auditclue.run run final --allow-final --unit-cap <N> --batch 10 --sweep-budget <SWEEP>`.

## 7. Withdrawing and correcting

- One accusation we sent (accusation ID, person ID or employee number):
  `uv run python -m auditclue.run accuse final --withdraw <ACCUSATION_ID|PERSON_ID> --allow-final --confirm`.
  Prints `withdrawn` or `already withdrawn`; "outcome unknown": run it again.
  (`accuse --withdraw` does not open the database: it works while the loop runs.)
- 👤 The UI's Withdraw only records a request; the running loop executes it within 5 s (`# withdrawal requested at
  ... for <ID>: withdrawn`) and exports. Fallback, loop stopped:
  `uv run python -m auditclue.run accuse final --withdraw-requested --allow-final --confirm --approvals out/final/approvals.jsonl`.
- **Correct a sent accusation**: Withdraw in the UI (the loop executes it and exports: `withdrawn`) → approve the
  current text again → code → authorise → the loop sends it. An authorisation from before the withdrawal never
  re-sends. `--replace` refuses on Sunday and prints this route.
- **The live DELETE has never run against the real service.** After the first one, check by hand that it is gone
  or marked withdrawn; still standing: stop withdrawing and tell the team.

  ```bash
  curl -fsS -H "Authorization: Bearer $AUDIT_CLUE_TOKEN" https://audit-clue.exe.xyz/api/final/accuse | python3 -m json.tool
  ```

## 8. 13:15–14:00

1. Last export: `uv run python -m auditclue.run tell final export` (loop stopped:
   `uv run python -m auditclue.run export final`); pitch fills `[FILL]` from it.
2. Pitch, another laptop: PITCH.md section 6 (submission; opt-ins Gemini, ClickHouse, Vonage, Tavily, Aikido by 14:00).
3. 13:45 hard stop: no more authorisations (the loop sends only what the UI authorised); withdraw anything doubtful
   in the UI; unit check once more. After 14:00 Ctrl-C the loop.
4. Keep the API and UI running for the demo (PITCH.md: API on 8001 over `out/demo-XXXX`).

## 9. If something breaks

| Symptom | Do |
|---|---|
| `the loop holds the database` / `Failed to create connection ... EmbeddedServer` | the running loop holds it: read `out/final/cases.txt` or use `tell` |
| `stopped: AUDIT_CLUE_... is ... in this process but ... at ingest` | a setting differs between terminals: put the ingest value in `.env` (or `unset` it in this shell) |
| ingest stops | section 2 |
| `stopped: no progress` / `no entry has a reason` | review; raise cap or budgets only with a reason |
| `stopped: downloads pending` | paid documents not on disk yet: check network, rerun (free) |
| `stopped: all refused`, `entries the API refused` | the organisers refuse those IDs: ask on site |
| `stopped: unit cap` | unit check, team decision, `tell final resume-buying --unit-cap <CAP>` |
| `pbc: ... 401` | token expired: new token into `.env`, `export` again |
| batch over 5 minutes | `--batch 20` |
| Gemini 429 or errors | wait; `--no-llm` if it lasts |
| server units ≠ local units | stop buying; STANDBY.md step 3 |
| UI 409 `review_notes_unacknowledged` | tick every review note, approve again |
| `approvals_corrupt` (loop: `refusing every send: the approvals file is damaged`) | no hand edits: restart the server with `--approvals-file out/final/approvals-2.jsonl`, re-approve; restart the loop with `--approvals out/final/approvals-2.jsonl` (its exports then read that file too); a fallback export: `uv run python -m auditclue.run export final --approvals-file out/final/approvals-2.jsonl` |
| Vonage down, `otp_cap_reached` | offline mode (section 6), team decision |
| UI cannot reach the backend / 401 | server not running, wrong `?api=` address, or token mistyped |
| operator laptop dead | STANDBY.md (about 3 minutes) |

## 10. What this run cannot find (say so in the pitch)

- Schemes where nobody takes money: strong candidates for a human, never an automatic accusation.
- Accomplices: 2 of 5 on the training suite, both only as candidates; no real ring has been seen.
- A payee paid into an employee-linked account only if its payee file was bought; an approval recorded in a
  manager's name is invisible in the ledger.
- No cross-check for lapping, unrecorded liabilities, debit memos or goods shipped to an employee; a round trip
  through a vendor stays open.
- Word and Excel documents have no parser: two Gemini readings rarely agree, so their facts stay on review.
- Scans and photos need two Gemini readings (9–23 s each); any disagreement stays on review.
- A same-name owner on a registry holds the case until an auditor answers it.
- Thresholds come from one practice company and 12 synthetic cases; severity bands are decades, not calibrated.
