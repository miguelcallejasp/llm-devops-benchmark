#!/usr/bin/env bash
# Workload eval: 38 single-turn tasks + 6 multi-turn agent tasks against any OpenAI-compatible server.
#   BASE=http://127.0.0.1:8000/v1 MODEL=my-model workload/run_workload.sh LABEL [--effort low|medium|high|none] [--par 3] [--one] [--baseline]
# Env: BASE (default http://127.0.0.1:8000/v1), MODEL (required), KEY (API key, default "none"),
#      EXTRA (more JSON request fields, e.g. EXTRA='"temperature":1.0,"top_p":0.95'), PY (Python >= 3.11).
# --effort sends reasoning_effort (default medium); --effort none leaves it out for servers that reject it.
# --baseline also copies the result to workload/BASELINE.json (the bar compare2.py compares against).
set -uo pipefail
cd "$(dirname "$0")"
LABEL="${1:?usage: run_workload.sh LABEL [flags]}"; shift || true
BASELINE=0; EFFORT=medium; ONE=""; PAR=${PAR:-3}
while [ $# -gt 0 ]; do
  case "$1" in
    --baseline) BASELINE=1 ;;
    --effort) EFFORT="$2"; shift ;;
    --one) ONE="--one" ;;
    --par) PAR="$2"; shift ;;
    *) echo "unknown flag $1"; exit 1 ;;
  esac; shift
done
BASE="${BASE:-http://127.0.0.1:8000/v1}"
MODEL="${MODEL:?set MODEL to the model id your server serves}"
export KEY="${KEY:-none}"
LOG="results/run_${LABEL}_$(date +%H%M%S).log"; mkdir -p results
echo "label=$LABEL base=$BASE model=$MODEL effort=$EFFORT par=$PAR"
# Graders run under this interpreter; p_iso_normalize's reference needs Python >= 3.11.
PY="${PY:-$(command -v python3)}"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "need Python >= 3.11 (got $("$PY" --version 2>&1)); set PY=/path/to/python3.11+"; exit 1; }
if [ "$EFFORT" = none ]; then BODY="{${EXTRA:-}}"; else BODY="{\"reasoning_effort\":\"$EFFORT\"${EXTRA:+,$EXTRA}}"; fi
"$PY" -I run2.py "$LABEL" "$BASE" "$MODEL" "$PAR" "$BODY" $ONE 2>&1 | tee "$LOG"
[ -f "results_${LABEL}.json" ] || { echo "no results file written"; exit 1; }
OUT="results/$(date +%F)_${LABEL}_${EFFORT}.json"
mv "results_${LABEL}.json" "$OUT"
[ "$BASELINE" = 1 ] && { cp "$OUT" BASELINE.json; echo "BASELINE.json updated from $OUT"; }
echo "saved: $OUT  (log: $LOG)"
