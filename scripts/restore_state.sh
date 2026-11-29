#!/usr/bin/env bash
# Take over a run on the standby laptop from a backup written by scripts/backup_state.sh.
#
#   scripts/restore_state.sh <dataset> <backup-dir | host:path>
#
# (the same <target> that was given to backup_state.sh; it reads <target>/auditclue-<dataset>/current/)
#
# Why nothing is requested twice: the PBC gateway (auditclue/pbc.py) sends an entry ID only if no line of
# data/<dataset>/state/pbc.jsonl lists it in `entry_ids` (PbcGateway.held); an intent in
# state/pbc.pending.jsonl that is neither logged nor resolved is replayed with the SAME Idempotency-Key and
# body, which the organiser API answers for free; documents named in pbc.jsonl are downloaded again for free
# from their download_path. So what must be present here is a COMPLETE pbc.jsonl and pbc.pending.jsonl.
# The server keeps no list of the entry IDs we bought (GET /usage only counts units), so the only proof the
# backup is complete is: server transaction_units == units in this pbc.jsonl. The preflight (step 4 below)
# checks exactly that. Also restored: steps.jsonl / refused.jsonl (loop history), accusations*.jsonl (what
# was sent; withdraw needs it), facts/ (no re-reading by Gemini), out/<dataset>/approvals.jsonl.
#
# Rule: only ONE laptop holds AUDIT_CLUE_TOKEN at any time. This script refuses to run while this laptop has
# it; the token comes here only after the operator laptop's loop is stopped and its token removed.
set -euo pipefail

[[ $# -eq 2 ]] || { echo "usage: $0 <practice|final> <backup-dir|host:path>" >&2; exit 2; }
dataset=$1 source=${2%/}/auditclue-$1/current
[[ $dataset == practice || $dataset == final ]] || { echo "dataset must be practice or final" >&2; exit 2; }
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
data_root=${AUDIT_CLUE_DATA_DIR:-$repo/data}
case_dir=$data_root/$dataset
out_root=${AUDIT_CLUE_OUT_ROOT:-$repo/out}       # override for tests only
env_file=${AUDIT_CLUE_ENV_FILE:-$repo/.env}      # override for tests only

if [[ -n ${AUDIT_CLUE_TOKEN:-} ]] || grep -qE '^[[:space:]]*(export[[:space:]]+)?AUDIT_CLUE_TOKEN=.+' "$env_file" 2>/dev/null; then
  echo "REFUSED: this laptop already holds AUDIT_CLUE_TOKEN. Restore first, then move the token here" >&2
  echo "after the operator laptop's loop is stopped and its token removed (one token holder at a time)." >&2
  exit 1
fi
running='^[^ ]*python[0-9.]* (-[^ ]+ )*-m auditclue\.(run|api)'
if [[ ${RESTORE_TEST_ALLOW_RUNNING:-} != 1 ]] && pgrep -f "$running" >/dev/null; then
  echo "REFUSED: an auditclue process runs on this laptop; stop it first:" >&2
  for pid in $(pgrep -f "$running"); do  # pid and command only: arguments may carry secrets
    echo "  pid $pid: $(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -oE 'auditclue\.[a-z]+( [a-z-]+){0,2}' | head -1)" >&2
  done
  exit 1
fi

ts=$(date +%Y%m%dT%H%M%S)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

echo "== 1. backup stamp"
rsync -a "$source/BACKUP_STAMP" "$work/" || { echo "no backup at $source" >&2; exit 1; }
cat "$work/BACKUP_STAMP"

echo "== 2. never replace a longer local log with a shorter backup"
rsync -a "$source/state/pbc.jsonl" "$work/" 2>/dev/null || : >"$work/pbc.jsonl"
backup_lines=$(grep -c . "$work/pbc.jsonl" || true)
local_lines=0
[[ -f $case_dir/state/pbc.jsonl ]] && local_lines=$(grep -c . "$case_dir/state/pbc.jsonl" || true)
if (( local_lines > backup_lines )); then
  echo "REFUSED: local pbc.jsonl has $local_lines lines, the backup $backup_lines: the local state is newer." >&2
  exit 1
fi
echo "pbc.jsonl: backup $backup_lines lines, local $local_lines lines"

echo "== 3. copy (nothing deleted; replaced local files kept in data/$dataset/.restore-replaced-$ts/)"
mkdir -p "$case_dir" "$out_root/$dataset"
for name in raw records documents state; do
  rsync -a --exclude '*.part' --backup --backup-dir="$case_dir/.restore-replaced-$ts/$name" \
    "$source/$name/" "$case_dir/$name/" || [[ $name == records ]] || { echo "rsync $name failed" >&2; exit 1; }
done
rsync -a --backup --backup-dir="$out_root/.restore-replaced-$ts-$dataset" "$source/out/" "$out_root/$dataset/" \
  || echo "note: no out/$dataset in the backup (no export yet)"

echo "== 4. check the logs (every line parses; a torn last line is reported)"
uv run python - "$case_dir/state" <<'PY'
import json, sys
from pathlib import Path
state = Path(sys.argv[1])
for path in sorted(state.glob("*.jsonl")):
    text = path.read_text(encoding="utf-8", errors="replace")
    bad = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                json.loads(line)
            except json.JSONDecodeError:
                bad.append(n)
    torn = bool(text) and not text.endswith("\n")
    if bad or torn:
        print(f"  {path.name}: unparseable line(s) {bad[:5]}, torn tail={torn}")
log = [json.loads(l) for l in (state / "pbc.jsonl").read_text().splitlines() if l.strip()] if (state / "pbc.jsonl").exists() else []
print(f"  pbc.jsonl: {len(log)} requests, {sum(int(r.get('units') or 0) for r in log)} units")
PY

echo "== 5. rebuild the chDB database from raw/ (free, offline; the db is never backed up)"
# task 56: the backed-up ingest_summary.json is the source of truth for the operator's overrides; the re-ingest
# uses exactly those (shell and .env values are overridden here), so payload fingerprints match the operator's
settings=$(uv run python - "$case_dir/state/ingest_summary.json" <<'PY'
import json, shlex, sys
from pathlib import Path
path = Path(sys.argv[1])
if not path.exists():
    print("echo '  no ingest_summary.json in the backup: ingest uses this shell and .env' >&2")
    sys.exit(0)
try:
    recorded = json.loads(path.read_text(encoding="utf-8")).get("settings")
except ValueError:
    print("echo 'REFUSED: ingest_summary.json in the backup is unreadable' >&2; exit 1")
    sys.exit(0)
if not isinstance(recorded, dict):
    print("echo '  ingest_summary.json records no settings (before task 56): ingest uses this shell and .env' >&2")
    sys.exit(0)
for name, value in sorted(recorded.items()):
    if name.startswith("AUDIT_CLUE_"):
        print(f"export {name}={shlex.quote(value or '')}")
        print(f"echo {shlex.quote('  ' + name + '=' + (value if value else '(unset)'))}")
PY
) || { echo "reading the recorded settings failed" >&2; exit 1; }
echo "settings recorded at the operator's ingest (used now; put the same lines into .env here):"
eval "$settings"
uv run python -m auditclue.run ingest "$dataset"

cat <<EOF

Restored $dataset. Next, in this order (STANDBY.md):
  a. Operator laptop: loop and API server stopped (Ctrl-C), AUDIT_CLUE_TOKEN removed from its .env
     (or the laptop is off). Say it out loud in the team channel.
  b. Here: add AUDIT_CLUE_TOKEN to .env.
  c. uv run python scripts/preflight.py --dataset $dataset
     The row "organiser API /$dataset/usage" MUST be PASS (server units == local units).
     FAIL "N unit(s) this laptop does not know": requests after the last backup are missing. Get
     data/$dataset/state/pbc.jsonl and pbc.pending.jsonl off the operator laptop's disk (USB) and run this
     script again. If that is impossible, the operator decides: those N entries are unknown and may be
     bought again if the selector picks them.
  d. Restart exactly the command that was running (RUNBOOK "Loop"); then the API server (RUNBOOK).
EOF
