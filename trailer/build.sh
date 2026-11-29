#!/usr/bin/env bash
# Task 66: rebuild the noir trailer. See trailer/BUILD.md.
#   trailer/build.sh [--record] [--frames DIR] [--voice provider:voice] [--cut full|60] [--no-fx]
# --record re-records every beat from the running board first (needs WEB, API, AUDITCLUE_UI_TOKEN, PLAYWRIGHT, CHROME,
# and for B13 a finding still waiting for approval: CASE_PAYEE).
set -euo pipefail
cd "$(dirname "$0")/.."
FRAMES="${FRAMES:-trailer/out/frames}"
RECORD=0
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --record) RECORD=1 ;;
    --frames) FRAMES="$2"; shift ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done
if [ "$RECORD" = 1 ]; then node trailer/record.js "$FRAMES"; fi
PY="${PY:-.venv/bin/python}"
"$PY" trailer/build.py --frames "$FRAMES" "${ARGS[@]}"
