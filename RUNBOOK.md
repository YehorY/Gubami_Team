# Sunday runbook: Final dataset, 09:00–14:00

One runbook for the team. Commands run from the repo root on the **operator laptop**. Every command below was
checked against `uv run python -m auditclue.run <command> --help` and `uv run python -m auditclue.api --help` on
28 Nov; where a needed command does not exist, the line says "not available" and what to do instead. Budget numbers
that were not measured say "set after tonight's cold start".

## Owners (fill in tonight)

| Role | Does | NAME |
|---|---|---|
| Operator (keyboard) | the only person who requests documents, runs the loop, holds the budget, sends | NAME: |
| Reviewer 1 (evidence check) | reads every ready case and its cited documents as a judge would | NAME: |
| Reviewer 2 (candidate triage) | strong candidates and held cases; drafts promotions | NAME: |
| Pitch and submission | opening report section 8 and the Final brief at 09:05, submission form and opt-ins at 13:15, the pitch | NAME: |

## Rules that do not bend

1. **One machine requests documents and sends accusations.** `AUDIT_CLUE_TOKEN` is only on the operator laptop.
   Everyone else works read-only in the UI. A second pipeline on the same token pays twice and can send conflicting
   accusations.
2. **Nothing goes to `final` without a human decision:** document requests need `--allow-final`; sending needs an
   approval (UI review, SMS code, authorise) plus `--allow-final --confirm`.
3. **No CLI `cases` or `accuse` while a loop batch is rebuilding.** The loop holds the chDB database and rewrites the
   case files; fingerprints change. Review in the UI, or between batches.
4. **A later batch can change a case and void its approval** (the payload changes, so the fingerprint no longer
   matches and the sender skips it). Approve a case only after buying has stopped for it.
5. **Do not switch branches or pull during the run.** `data/final/state/` belongs to the running process.
6. **Wrong accusations cost points; units cost points.** When in doubt, do not accuse. Accusations on `final` can be
   withdrawn until 14:00 (see "Withdraw"); withdraw rather than leave a doubtful one.
7. **Promoting a strong candidate** (a scheme where nobody takes money) needs all of: a document that contradicts the
   booking, the person's own act (not the Preparer field), no unresolved counter-fact, and two people agreeing. One
   veto means skip, or withdraw if already sent.

## 08:45 go / no-go (at most twelve lines; any "no" is fixed or decided before 09:00)

1. Operator laptop: `uv run python scripts/preflight.py --dataset final`: all PASS, or a named person accepts each WARN.
2. Laptop #2: `uv run python scripts/preflight.py --dataset final --offline --standby` the same way (STANDBY.md).
3. One test SMS arrived on the stage phone (preflight sends none); other terminals closed.
4. Phone tethering tested on the operator laptop (venue Wi-Fi fallback).
5. Backup target (laptop #2 or USB) reachable: `scripts/backup_state.sh practice <TARGET> --once` printed "backup ok".
6. `uv run pytest tests/test_adapter.py` and `tests/test_accuse.py` green (separate processes).
7. `RUNBOOK.md` commands for pbc-resolve, `--replace` and withdraw read by the operator.
8. `cases promote` rehearsed once on practice (it sends nothing).
9. Owners table filled in; unit caps agreed (loop, sweep, demo reserve).
10. Alarms set: 11:00 checkpoint, 11:30 wave 1, 12:00 stop buying, 12:45 wave 2, 13:15 submission, 13:45 hard stop.
11. Recorded backup demo video exists and plays.
12. The four on-site questions below have an owner.

## Timeline

| Time | Step | Who |
|---|---|---|
| 08:45 | go / no-go list | all |
| 09:00 | download, ingest, `opening` (below) | operator |
| 09:05–09:20 | **read the opening report together**, each their sections; brief and records in parallel | all |
| 09:20 | **Decision 1**: which world, budget split of the first 60 units, loop cap, sweep budget; `plan` | operator + reviewers |
| 09:30 | first paid request: loop in batches | operator |
| from 10:00 | rolling two-person review as cases become ready | reviewers |
| from 10:30 | promotion drafts for strong candidates | reviewer 2 |
| 11:00 | **checkpoint**: fewer than 5 ready or strong cases after 60 units → pause buying 15 minutes, look at the data by hand, redirect | all |
| 11:30 | **Wave 1**: send settled ready cases (still withdrawable until 14:00) | operator |
| 12:00 | **stop buying** | operator |
| 12:15 | promotions decided (two people agree, one veto skips) | reviewers |
| 12:30 | one final export; review everything once more | operator |
| 12:45 | **Wave 2**: send the rest that is approved | operator |
| 13:15 | submission form and side-challenge opt-ins, on another laptop | pitch |
| 13:45 | hard stop for changes; withdraw anything doubtful | operator |
| 14:00 | submission closes; **Competition Opt-In** deadline (side challenges) | pitch |
| 15:30 | pitches | pitch |

## 09:00–09:30: download, ingest, opening, read, decide; only then the first paid request

Nothing in this block spends a unit. No `pbc`, `step` or `run` before Decision 1.

```bash
mkdir -p data/final/raw && cd data/final/raw
for f in ledger records; do
  curl -fsS -OJ -H "Authorization: Bearer $AUDIT_CLUE_TOKEN" \
    "https://audit-clue.exe.xyz/api/final/downloads/$f"
done
cd -
ls data/final/raw        # ingest expects ledger.csv.gz and records.zip; rename if the server named them otherwise
uv run python -m auditclue.run ingest final       # prints the columns it found by meaning; stops on anything unclear
scripts/backup_state.sh final <TARGET>            # OWN terminal, until 14:00: state, documents, out/ every 10 min (STANDBY.md)
uv run python -m auditclue.run opening final      # free, offline, ~2 min at 1M lines: writes data/final/state/opening.md
uv run python -m auditclue.run coverage final     # free: parse rates per ledger source (while the others read)
uv run python -m auditclue.run leads final        # free: leads, notes, top of the payee sweep list
```

The download URL is the organisers' (Datasets page), not our CLI; check it against the Final brief at 09:00. One
command at a time: chDB lets one process open the database. `opening` took 1m46s to 2m35s on the synthetic
1M-line ledger, depending on what else the laptop ran, so close other jobs and start it right after ingest. If
ingest stopped on a column or format, fix that first (the message names the variable to set). Read the notes `coverage` and `leads` print: a note such as "no payroll source found" means a finder is degraded on this
company; say so in the team channel.

**09:05–09:20, read `data/final/state/opening.md` together** (print it or put it on the big screen). Every part ends
in one line `-> ...` with its threshold; "not available: <reason>" means the part could not be computed, not that
the company is clean.

| Who | Reads | Says in the team channel |
|---|---|---|
| Operator | 1 (columns, period, sources and their roles), 2 (reversal rate) | any source with no role, any blank preparer/approver column, the reversal rate |
| Reviewer 1 | 4 (payees in no list), 5 (duplicates, limits), 7 (payroll) | how many unexplained payees (more than 30: no broad sweep), which cash signals fired |
| Reviewer 2 | 3 (month by month, cut-off), 6 (people) | which year-end streams fired, any routed pair, senior people keying journals |
| Pitch | 8 (motive files) and the Final brief; opens the listed board, financing and bonus files | the covenant or target nearest its threshold, in one sentence |

Then all four read 9 (verdict) and 10 (what not to conclude) together.

**09:20, Decision 1.** Section 9 lists, per world, the signals that fired (no weighting) and a recommended split of
the first 60 units over the selector's tiers (T1 intersection, T2 single strong signal, T3 gap closing, T4 payee
sweep), with the rule behind every move. It is a recommendation: agree or change it, then write the numbers down.

```bash
uv run python -m auditclue.run plan final --n 30                      # requests nothing
uv run python -m auditclue.run plan final --n 30 --sweep-budget 20    # what a payee sweep would add
```

- **Loop cap**: set after tonight's cold start. The floor is one unit per person to find (20 on the Final).
- **Sweep budget** (`--sweep-budget`, tier T4: one request per unexplained payee returns its payee setup and account
  holder): the T4 number of the agreed split, 0 unless the report shows cash diversion. On practice, three of six
  culprits were found only this way. More than 30 unexplained payees: no broad sweep (person-prepared repeat payees
  only).
- Only T4 has a budget flag (`--sweep-budget`); for T1–T3 the split is a target the operator checks against the
  `plan` output and the `run` batches (each choice prints its tier); the 11:00 checkpoint compares what the first
  60 units bought with it.

**Two worlds that would make the default plan wrong** (brainstorm, section 6) and how the opening report shows each:

| World | What it is | How `opening` shows it | What changes |
|---|---|---|---|
| A: scaled-up practice | nearly all 20 are solo cash/asset thieves, hidden in 25x volume and decoys; no books cooked | cash signals fire (unexplained payees, duplicates bunching at short gaps, near-limit piles, self-approval, payroll), books signals do not: no year-end spike in revenue, additions, stock gains or manual journals, no cut-off credits, section 8 finds no covenant or target met narrowly | T4 sweep and T2 cash finders get the units; statement-scheme strong candidates are reviewed last. Practice reads like this (cash 2 of 5, books 0 of 9, group 0 of 2) |
| B: one executive conspiracy | 8–14 of the 20 in one or two coordinated rings (C-suite, finance, sales, operations) dressing the books near a covenant breach | section 8 lists a covenant or target met by less than 10% and the board/financing files; section 3 fires on year-end revenue, additions or manual journals and on sales credited after year-end; section 6 shows senior people keying journals and a preparer routing flagged entries to one approver | T2 statement finders and T3 gap closing get the units, to follow the second and third person of each case; expect strong candidates for a human, so promotions start early; T4 stays small |

Both can hold at once (a ring plus solo thieves): when two worlds fire, keep T3 at 15 or more and decide at 11:00.

## Loop

```bash
uv run python -m auditclue.run run final --allow-final --unit-cap <CAP> --batch 10 --sweep-budget <SWEEP>
```

- Each batch requests up to `--batch` entries, reads them (Gemini for PDFs, scans and correspondence), rebuilds
  cross-checks and case files, and exports to `out/final/`.
- It stops at the cap, when nothing is left worth requesting, or after `--dry-batches` (default 3) batches without
  progress. Do not restart it blindly: look at the cases first.
- A crash is safe: restart the same command. Paid documents are downloaded again for free; nothing is charged twice.
- **A PBC request stuck as pending** (the error names its Idempotency-Key and `data/final/state/pbc.pending.jsonl`):

  ```bash
  uv run python -m auditclue.run pbc-resolve final <KEY> --allow-final
  ```

  It compares the server's unit total with ours. If the server charged it, the command refuses and says so; then
  run it again with `--charged` (its entries are marked held and never re-sent).
- **Backup every 15 minutes** (from the operator laptop; replace the target):

  ```bash
  rsync -a data/final/state data/final/documents out/final /media/BACKUP/auditclue-final/
  ```

## API server and UI (operator laptop, second terminal)

```bash
AUDITCLUE_UI_TOKEN=<random, 16+ characters> uv run python -m auditclue.api --run-dir out/final --dataset final --twofa vonage
(cd web && pnpm dev)     # http://localhost:3000/?api=http://127.0.0.1:8000, token typed on the start screen
```

- Default for the demo: UI and API on localhost on the operator laptop. A public tunnel only if the team decides so
  (API_CONTRACT.md "Deployment": `--allow-host`, `--cors-origin`).
- `--no-auth` serves without the token: local work only, never with a tunnel.
- Offline 2FA (`--twofa offline`, the default) is not a second factor. Use it only if Vonage is down; sending then
  needs `--accept-offline-approval`.

## Reviewing cases (between batches, or in the UI)

```bash
uv run python -m auditclue.run cases final --status ready
uv run python -m auditclue.run cases final --status strong_candidate
uv run python -m auditclue.run accuse final            # prints payloads, sends nothing
```

A case is **ready** only when documents show all three: a contradiction between a document and the booking, the
person's own benefit (money owed to someone else routed to their own or household account by their own act, or their
own material overclaim), and knowledge (they arranged it, or were told and kept it, or repeated it materially).

Before approving, read the reasoning as a judge would and open the cited documents. Check the open checks on the
case. Known innocent look-alikes from practice: the passive holder of an account, the clerk who keyed or released on
request, self-approval under a valid delegation, a declared interest, round allowances under a limit, a target
passed narrowly with no contradicting document. The UI sorts findings by severity (`findings[].severity`).

## Promoting a strong candidate (rule 7 first)

Through the UI (Candidates → promote), or:

```bash
uv run python -m auditclue.run cases promote final --hypothesis H-… --person p-… \
  --by "NAME" --reason "…" --ack-all
```

It prints every open check, asks for the person's employee number, and sends nothing; the promoted finding appears
after the next export and needs review, the code and authorisation like any finding. The reason is sent to the judges
verbatim: plain words, at least 30 characters, no document numbers, no other names, no "probably". Revoke:
`uv run python -m auditclue.run cases revoke-promotion final --hypothesis H-… --person p-… --by "NAME" --reason "…"`.

## Sending (waves at 11:30 and 12:45)

Approve in the UI (review → code by SMS → authorise), then:

```bash
uv run python -m auditclue.run accuse final --send --allow-final --confirm --approvals out/final/approvals.jsonl
```

The command rebuilds each payload and sends it only if it matches what was approved; anything changed since approval
is skipped and named. If a send times out, do not resend blindly: run the same command again, it checks
`GET /accuse` first. After checking `GET /accuse` by hand, an attempt that did not arrive can be cleared with
`--mark-not-sent <PERSON>`.

## Withdraw

- **Replace** one person's standing accusation with a corrected, approved one (withdraws the old one only if the new
  one passes every send check; the operator types the person's employee number to confirm). The UI cannot record
  an approval of a new text for a finding that is `accused` (review answers `already_accused`), so on Sunday a
  correction is done as **withdraw -> approve again in the UI -> send** (`--withdraw`, then the normal review and
  2FA, then `accuse --send`; implemented and tested, `tests/test_withdrawal.py`); `--replace` says so when it
  refuses:

  ```bash
  uv run python -m auditclue.run accuse final --replace <PERSON_ID> --allow-final --confirm \
    --approvals out/final/approvals.jsonl
  ```

- **Withdraw one accusation now** (no replacement), by accusation ID, person ID or employee number. Final only;
  it withdraws only an accusation we sent (logged in `data/final/state/accusations.jsonl` or
  `accusations_manual.jsonl`):

  ```bash
  uv run python -m auditclue.run accuse final --withdraw <ACCUSATION_ID|PERSON_ID> --allow-final --confirm
  ```

  It prints `<id>: withdrawn` or `<id>: already withdrawn` (nothing sent the second time). On a timeout or 5xx it
  says "outcome unknown": run the same command again; it checks `GET /accuse` first and only re-sends the DELETE if
  the accusation is still listed. A DELETE answered 404/409 is checked the same way: no longer listed means
  withdrawn; still listed is printed as an error, so check `GET /accuse` by hand.

- **Execute the UI's Withdraw requests.** The UI's Withdraw button only records a `withdrawal_requested` row in
  `approvals.jsonl`. `accuse final --send ... --approvals out/final/approvals.jsonl` withdraws every requested,
  still-standing accusation first; to do only that:

  ```bash
  uv run python -m auditclue.run accuse final --withdraw-requested --allow-final --confirm \
    --approvals out/final/approvals.jsonl
  ```

  A request must name an accusation we sent, for the finding it names; others are printed as `refused`. Run
  `export` afterwards (or let the loop export) and the UI shows the accusation as `withdrawn`.

- A withdrawn person is **not re-sent** by a later `--send` on an approval from before the withdrawal. To accuse them
  again (task 46): `export` (the finding shows `withdrawn`, its old approval gone), the auditor reads the current text
  and approves it again in the UI, then OTP and authorise as usual (the hypothesis turns `APPROVED_FOR_SUBMISSION`);
  `accuse final --send ... --approvals out/final/approvals.jsonl` sends it once. Only approvals recorded after the
  withdrawal count, on the server and in the sender; a `--approved` preview file never does.
- Never run against the live API before Sunday. The first live DELETE is on the Final: after it, check
  `GET /api/final/accuse` by hand that the accusation is gone (or marked withdrawn).

## Demo

- Do **not** run `step final` or `run final` live: each batch is a full rebuild (minutes at one million lines).
- The live request on stage is one cheap call: `uv run python -m auditclue.run pbc final <ENTRY> --unit-cap <CAP>
  --allow-final` for one entry from the reserve, then open its document in the UI. Its duration was not measured
  (this check ran offline); time it tonight on practice.
- For the SMS approval: a copy of the run directory with empty approvals, served separately:
  `cp -r out/final out/demo && rm -f out/demo/approvals.jsonl`, then
  `AUDITCLUE_UI_TOKEN=… uv run python -m auditclue.api --run-dir out/demo --dataset final --twofa vonage --port 8001`.
  Approving there never sends anything (only `accuse --send` sends, and it reads `out/final/approvals.jsonl`).
- The recorded backup video is on the go / no-go list.

## Ask on site by 09:30

| Question | Owner |
|---|---|
| Do requests after 14:00 (demo) count against the budget? | NAME: |
| How is "how serious each case is" judged? Is our severity line enough, or do they want an amount per person? | NAME: |
| Does embedded chDB count for the ClickHouse prize? What are the Tavily criteria? | NAME: |
| Where is the 14:00 Competition Opt-In form? | NAME: |

## If something breaks

| Symptom | Do |
|---|---|
| Loop stops "no progress" early | `cases final --status open` (between batches) for document requests; raise the cap only with a reason |
| A finder prints "degraded" | Expected on a different company; note it, continue |
| Gemini errors | Documents stay pending and are retried on the next batch; `--no-llm` keeps the loop going but nobody becomes ready from correspondence |
| Rebuild takes minutes | Raise `--batch` to 20, or `--no-export` and run `export final` once when needed |
| Server says `approvals_corrupt` | Do not edit by hand under time pressure; restart the server with a fresh `--approvals-file` and re-approve |
| Vonage down | Restart the server with `--twofa offline`; send with `--accept-offline-approval` |
| Database locked | A loop batch is running; wait for it, never run a second pipeline |

## What this run cannot find (say so in the pitch)

- Schemes where nobody takes money produce strong candidates for a human, not automatic accusations.
- A payee paid into an employee-linked account is found only if its payee file was bought (loop or sweep). A
  preparer who records the approval in a manager's name is invisible in the ledger.
- A single expense structurer may be missed at this size when no allowance population exists.
