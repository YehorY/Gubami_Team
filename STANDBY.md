# Standby laptop (#2): prepare tonight, take over in 3 minutes

**Rule: only ONE laptop holds `AUDIT_CLUE_TOKEN` at any time.** The standby has every other secret, never that one, until takeover.

**Tonight (laptop #2):**
1. `git clone https://github.com/YehorY/Gubami_Team.git && cd Gubami_Team && git checkout <commit the operator runs>`; `uv sync --frozen`.
2. `cd web && pnpm install --frozen-lockfile && pnpm build && cd ..` (pnpm missing: `npm i -g pnpm`).
3. `.env` copied from the operator laptop **with the `AUDIT_CLUE_TOKEN` line deleted**; `chmod 600 .env`.
4. `uv run python scripts/preflight.py --dataset final --offline --standby`: no FAIL. Enable SSH (`sshd`) if the backup goes over the network.
5. Sunday 09:00, operator laptop: `scripts/backup_state.sh final <laptop2>:auditclue-backup` (or a USB path) runs all day, every 10 min.

**Takeover (operator laptop dead or unusable), about 3 minutes:**
1. Operator laptop, if it still runs: Ctrl-C the loop, the API server and the backup loop (`--once` refuses while the loop's lock is held), `scripts/backup_state.sh final <target> --once`, delete `AUDIT_CLUE_TOKEN` from its `.env` (or switch it off). Say "token off #1" in the channel.
2. Laptop #2: `scripts/restore_state.sh final ~/auditclue-backup` (copies state, documents, raw, out; checks logs; re-ingests with the `AUDIT_CLUE_*` overrides recorded in the backed-up `ingest_summary.json` and prints them: put the same lines into this laptop's `.env`, or every later command stops with `stopped: AUDIT_CLUE_... is ... at ingest`). It refuses while this laptop holds the token.
3. Laptop #2: add `AUDIT_CLUE_TOKEN` to `.env`, run `uv run python scripts/preflight.py --dataset final`: the `/final/usage` row must PASS (server units == local units). FAIL = requests after the last backup are missing: copy `data/final/state/pbc*.jsonl` off #1's disk first, or the operator accepts re-buying up to that many units.
4. Restart the exact loop command and the API server from RUNBOOK.md; the UI token stays the same, approvals were restored with `out/final/`.
