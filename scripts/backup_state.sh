#!/usr/bin/env bash
# Continuous backup of one dataset's run state, from the operator laptop.
#
#   scripts/backup_state.sh <dataset> <target-dir | host:path> [--once] [--interval SECONDS]
#
# Every 10 minutes (default) it rsyncs, into <target>/auditclue-<dataset>/current/:
#   data/<dataset>/state/      pbc.jsonl + pbc.pending.jsonl (what was bought), steps.jsonl, refused.jsonl,
#                              accusations.jsonl + accusations_manual.jsonl (what was sent), facts/ cache
#   data/<dataset>/documents/  the bought documents
#   data/<dataset>/raw/ and records/   the free downloads (so the standby can ingest without downloading)
#   out/<dataset>/             snapshot, run.jsonl and approvals.jsonl (the UI's approvals and withdrawals)
# Not copied: data/<dataset>/db/ (a live chDB directory is not safe to copy; `ingest` rebuilds it from raw/
# in about 10 s at 1M lines).
#
# Never deletes at the target: no --delete; a file that changed since the last cycle is first moved to
# <target>/auditclue-<dataset>/history/<timestamp>/ (rsync --backup), so every earlier version is kept.
#
# Safe while the loop writes: the .jsonl logs are append-only, so a copy taken mid-write is a prefix of
# the file, at worst with one unterminated last line; the next cycle copies the rest. pbc.pending.jsonl
# is copied AFTER pbc.jsonl, so every log line in the backup has its intent in the backup (the gateway
# repairs a torn last log line it can match to an open intent). snapshot.json and the case files are
# written atomically (rename), so rsync sees the old or the new file, never half of one. rsync exit 24
# ("files vanished") is normal while the loop runs.
set -euo pipefail

usage() { echo "usage: $0 <practice|final> <target-dir|host:path> [--once] [--interval SECONDS]" >&2; exit 2; }
[[ $# -ge 2 ]] || usage
dataset=$1 target=${2%/}
shift 2
once=0 interval=600
while [[ $# -gt 0 ]]; do
  case $1 in
    --once) once=1 ;;
    --interval) interval=${2:?}; shift ;;
    *) usage ;;
  esac
  shift
done
[[ $dataset == practice || $dataset == final ]] || usage

repo=$(cd "$(dirname "$0")/.." && pwd)
data_root=${AUDIT_CLUE_DATA_DIR:-$repo/data}
case_dir=$data_root/$dataset
out_root=${AUDIT_CLUE_OUT_ROOT:-$repo/out}  # override for tests only
dest=$target/auditclue-$dataset
[[ -d $case_dir/state ]] || { echo "no $case_dir/state: nothing to back up yet" >&2; exit 1; }

remote=0
if [[ $target == *:* && $target != /* ]]; then remote=1; else mkdir -p "$dest/current" "$dest/history"; fi

# one backup loop per dataset on this laptop
exec 9>"$case_dir/.backup.lock"
flock -n 9 || { echo "another backup_state.sh for $dataset is running" >&2; exit 1; }

stamp_file=$(mktemp)
trap 'rm -f "$stamp_file"' EXIT

sync_one() {  # <source dir> <name under current/> <timestamp>
  local src=$1 name=$2 ts=$3 rc=0
  [[ -d $src ]] || return 0
  rsync -a --mkpath --exclude '*.part' --exclude '.backup.lock' \
    --backup --backup-dir="../../history/$ts/$name" \
    "$src/" "$dest/current/$name/" || rc=$?
  if [[ $rc -ne 0 && $rc -ne 24 ]]; then
    echo "$(date -Is) rsync $name failed (exit $rc)" >&2
    return 1
  fi
}

cycle() {
  local ts failed=0 units=0 lines=0
  ts=$(date +%Y%m%dT%H%M%S)
  sync_one "$case_dir/raw" raw "$ts" || failed=1
  sync_one "$case_dir/records" records "$ts" || failed=1
  sync_one "$case_dir/documents" documents "$ts" || failed=1
  sync_one "$case_dir/state" state "$ts" || failed=1
  if [[ -f $case_dir/state/pbc.pending.jsonl ]]; then  # again, last: never older than pbc.jsonl
    rsync -a --mkpath --backup --backup-dir="../../history/$ts/state" \
      "$case_dir/state/pbc.pending.jsonl" "$dest/current/state/" || failed=1
  fi
  sync_one "$out_root/$dataset" out "$ts" || failed=1
  if [[ -f $case_dir/state/pbc.jsonl ]]; then
    lines=$(grep -c . "$case_dir/state/pbc.jsonl" || true)
    units=$(grep -o '"units": *[0-9]*' "$case_dir/state/pbc.jsonl" | awk -F: '{s+=$2} END {print s+0}' || true)
  fi
  printf 'backed_up_at=%s\nhost=%s\ngit_head=%s\npbc_requests=%s\npbc_units=%s\n' \
    "$(date -Is)" "$(hostname)" "$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo '?')" "$lines" "$units" \
    >"$stamp_file"
  rsync -a -I --mkpath "$stamp_file" "$dest/current/BACKUP_STAMP" || failed=1
  if [[ $failed -eq 0 ]]; then
    echo "$(date -Is) backup ok -> $dest/current ($lines requests, $units units)"
  else
    echo "$(date -Is) backup INCOMPLETE -> $dest (see errors above; retrying next cycle)" >&2
  fi
  return $failed
}

echo "backing up $dataset to $dest every ${interval}s (remote=$remote); Ctrl-C stops"
while true; do
  cycle || [[ $once -eq 0 ]] || exit 1
  [[ $once -eq 1 ]] && exit 0
  sleep "$interval"
done
