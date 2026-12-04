#!/usr/bin/env bash
# Speed + accuracy suite against any OpenAI-compatible server (about an hour on a fast local engine).
#   BASE=http://127.0.0.1:8000/v1 MODEL=my-model suite/run_suite.sh LABEL
# Env: BASE (default http://127.0.0.1:8000/v1), MODEL (required), KEY (API key, default "none").
# Output: suite/bench-results/*_LABEL.json, engineering-eval/results/<date>_LABEL_medium.json,
#         suite/bench-results/suite_LABEL.log. Compare two runs: python3 suite/compare_suite.py A B
# Run it with nothing else using the server: other traffic skews the speed numbers.
set -uo pipefail
cd "$(dirname "$0")"
LABEL="${1:?usage: run_suite.sh LABEL}"
BASE="${BASE:-http://127.0.0.1:8000/v1}"
MODEL="${MODEL:?set MODEL to the model id your server serves}"
export KEY="${KEY:-none}"
SEED=20261120          # same contexts and facts in every run of state_ab.py
mkdir -p bench-results ../engineering-eval/results
LOG="bench-results/suite_${LABEL}.log"

{
  echo "== suite $LABEL  $(date '+%F %T')  base=$BASE model=$MODEL"
  echo; echo "== act_ab (ABCDE, reps 2)";   python3 -I act_ab.py "$LABEL" "$BASE" "$MODEL"
  echo; echo "== state_ab (RFT)";            python3 -I state_ab.py "$LABEL" "$BASE" "$MODEL" --seed "$SEED"
  echo; echo "== bench";                     python3 -I bench.py "$LABEL" "$BASE" "$MODEL" --out "bench-results/results_${LABEL}.json"
  echo; echo "== longctx";                   python3 -I longctx.py "$LABEL" "$BASE" "$MODEL" && mv "longctx_${LABEL}.json" bench-results/
  echo; echo "== engineering-eval 8 tasks, medium"
  ( cd ../engineering-eval && python3 -I run.py "$LABEL" "$BASE" "$MODEL" 1 '{"reasoning_effort":"medium"}' \
      && mv "results_${LABEL}.json" "results/$(date +%F)_${LABEL}_medium.json" )
  echo; echo "== gcloud_nodepools x5";       ( cd ../engineering-eval && python3 -I one.py "$BASE" "$MODEL" gcloud_nodepools 5 8000 )
  echo; echo "== kubectl_restarts x3";       ( cd ../engineering-eval && python3 -I one.py "$BASE" "$MODEL" kubectl_restarts 3 8000 )
  echo; echo "== done $(date '+%F %T')"
} 2>&1 | tee "$LOG"
