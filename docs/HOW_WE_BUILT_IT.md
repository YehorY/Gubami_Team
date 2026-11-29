# How we built it

The engineering story of Audit Clue, in facts. The numbers come from the task reports and logs written during the
weekend (28 and 29 Nov 2026). Those working files are not in the repository. The public results they produced are:
[TRAINING_RESULTS.md](TRAINING_RESULTS.md), [SECURITY_REVIEW.md](SECURITY_REVIEW.md), [CLICKHOUSE.md](CLICKHOUSE.md)
and the git history.

## The method

- **One task, one coding agent, one brief.** The work was cut into numbered tasks (Task 1 to Task 67). Each task had
  a written brief: the goal, the files it may touch, the tests to write and what to report. Coding agents
  (Claude Code) worked on separate tasks in parallel. At one point ten tasks ran at the same time (scale,
  security, opening report, accomplices, reader, selector, click-through fixes, pitch, preflight, other schemes).
- **Tests first.** A behaviour bug got a failing test before the fix. The review tables record each fix as
  "red on the old HEAD, green after". The repository has 61 test files. chDB wants one process per database, so
  each file runs in its own pytest process.
- **A separate reviewer per task.** Each task's diff went to a reviewer agent that had not written it. A task
  could take up to five fix rounds.
- **Ground truth decides, not the plan.** The practice dataset has an oracle. When early accusations were
  wrong, the rule was changed, not explained away (see "What did not work").
- **Independent release checks on clean worktrees.** For the release checks (Tasks 55 and 62), a fresh agent checked out HEAD into a clean
  git worktree with no `.env`, ran every test file, rebuilt the practice result on a scratch copy, compared the
  output across hash seeds, ran an end-to-end send against a local stub, and scanned for secrets.

## Reviews by a second model family

Claude-built code was also read by Gemini models, in read-only reviews. The models were `gemini-4-neon` and
`gemini-4-carbon`. They ran through a CLI agent harness on a clean copy of the repository without `.env` and
without data, and through the Gemini API directly (for example `scripts/neon_research.py` for the research
reports). Every claim was checked against the code before anything was changed.

| Round | What was reviewed | Findings | Outcome |
|---|---|---|---|
| Swarm | the whole repository against the track brief and the other partner challenges; 8 reviewers | 8 reports | each fed a task (ingest robustness and 1M scale, API work for the frontend, Tavily routes, frontend fixes) |
| 1 | accuse, crosschecks, gate, reader, selector, server (9 reports) | 55 | triaged in Tasks 39, 44 and 46: 50 verdict rows (some rows merge the same finding from both models). One row was "not a defect", one was already fixed, two were real but left unfixed with a stated reason, and the rest were real and fixed. |
| 2 | the same areas at commit `db928ae` (9 reports) | 57 | triaged in Tasks 49 to 52: 55 rows. 5 were "not a defect" or not reproduced, 1 was not verified, 4 were real but not (fully) fixed, and the rest were real and fixed. The blockers (an endless loop in text fitting, a sign convention with a Side column, a too-loose household benefit) were fixed. |
| 3 | serve mode: the loop that sends on its own (2 reports) | 14 (7 + 7) | all 14 confirmed, all fixed. Each fix has a test that failed on the old code. Two were blockers: a crash mid-POST followed by the fallback send could post twice, and crash recovery matched by the second instead of by attempt id. |

There were also topic reviews by Gemini (security of the server, outbound clients and web app; accusation texts read
as a forensic reader, a partner and a skimmer; design of the opening report and accomplices; gaps in scoring,
operations, detection and judging). The security reviews fed the security pass below.

## Measurements that shaped the work

- **Training suite from public fraud cases.** Fourteen public cases were researched with Tavily, and twelve were
  rebuilt as ledger + documents ([TRAINING_CASES.md](TRAINING_CASES.md)). The first measurement found **0 of 17**
  expected people at the expected tier. On commit `b1b62e2` the result was **8 of 17** (ready 1/5, strong
  candidate 5/7, accomplice 2/5). In both measurements, **no innocent person was raised**: 0 wrongly ready, 0
  wrongly strong. The median was 5 units until a culprit was found ([TRAINING_RESULTS.md](TRAINING_RESULTS.md)).
- **A real cold start on practice.** In an empty data directory, with live document requests and live Gemini, at
  the frozen release (`final-freeze-1`), the run found **6 of 6** culprits ready in **84 units** of a 90 cap. That
  took 8 min 17 s, and the loop stopped by itself. No innocent person was ready, strong, held or an accomplice
  candidate. The server's unit count matched ours (+84).
- **Determinism.** A release check found that 2 of 6 practice payloads differed between two processes: which
  supporting document was cited. Different text means a different fingerprint, so an approved accusation would
  have been refused at send time. Task 20 fixed it. `scripts/determinism_check.py` now runs the offline pipeline
  once per `PYTHONHASHSEED` and compares every stage. At the integration gate, 5 seeds gave identical output.
- **Integration gate (Task 55).** 52 test files at the time: 2617 passed, 0 failed. Practice gave exactly six ready
  and no one else. The end-to-end run against a stub sent one accusation, nothing twice. 0 secrets were found.
- **Scale.** One loop batch at 1M synthetic lines went from 245 s to 90 s (Task 45). Ingest at 1M takes 10.5 s
  ([CLICKHOUSE.md](CLICKHOUSE.md)).
- **Security pass (Task 31).** It closed one critical SQL injection: a ledger header ending in a backslash could
  break out of its quoted identifier and run as SQL. It also added records.zip caps, response headers and body
  limits. bandit High went from 10 to 0 and semgrep from 9 to 0 ([SECURITY_REVIEW.md](SECURITY_REVIEW.md)).

## What did not work, or is still weak

- **Early accusations on practice were wrong.** Manual probes accused people who held the account that was paid,
  overrode a check, self-approved under a delegation or passed a target narrowly. The oracle counts seven wrong
  test accusations. Each one became a rule: those shapes are now innocent look-alikes unless documents show more.
  An early gate version was refuted by this ground truth before review. The first review of the next version found
  four critical ways an innocent could become ready, for example ordinary household banking or a repaid
  overclaim. The second re-review found those addressed and one narrower case (spouses on a joint account). The
  third fix round closed that case by requiring both personnel files.
- **Accomplices are weak.** 2 of 5 on the training suite. Expected-ready culprits: 1 of 5 at the expected tier.
- **Schemes where nobody takes money** (revenue in the wrong period, costs booked as assets, write-offs) never
  become automatic accusations. They stop at strong candidate, and only a human can promote one.
- **Some training culprits stay invisible** in the budgeted run (T08 kickbacks, T10 fabricated pay to leavers)
  because no free signal points at their entries.
- **The offline replay underestimated the live run.** In the training benchmark's practice cold row, 3 of 6 were
  ready. The live cold start found 6 of 6.
- **A release check said NO-GO once.** A reader change made `100` and `100.00` stop agreeing (a regression found by
  a test). It was fixed in `29dfea8`.
- **Nothing has run on real 1M-line data.** The 1M numbers are from a synthetic clone of the practice company.
- **Some practice fact files are not committed.** A fresh clone shows 70 documents waiting for a Gemini reading.
- **The Final result is unknown** until it is judged.

## Numbers you can check in the repository

```bash
git log --oneline | wc -l
ls tests/test_*.py | wc -l
uv run python scripts/training_benchmark.py
uv run python scripts/determinism_check.py mini
```

On 29 Nov at `c64ae53`: 273 commits and 61 test files. The training benchmark and the determinism check run offline. They take
minutes.
