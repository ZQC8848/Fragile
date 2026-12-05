#!/bin/bash
# Queue C-LoRA cross-validation on CARC: one array task per held-out group, then a collect job per seed.
#   bash submit_cv.sh fold "0 1 2"                 # 5 folds x 3 seeds
#   bash submit_cv.sh pairing 0                    # 18 pairings, seed 0
#   bash submit_cv.sh beat 0                       # 9 beats, seed 0
#   ARGS="--rank 16 --epochs 2" bash submit_cv.sh fold 0
#   GRES=gpu:a40:1 bash submit_cv.sh fold 0        # another GPU type (A100 / A40 / L40S, not P100 / V100)
#   ONLY=0 bash submit_cv.sh fold 0                # one task only: a timing run before queueing everything
# Run it on the login node from anywhere; it activates the env to count the groups (no GPU, no torch needed).
set -euo pipefail
BY=${1:?usage: submit_cv.sh fold|pairing|beat "SEEDS"}
SEEDS=${2:-0}
ARGS=${ARGS:-}
HERE=/project2/yzhao010_1531/$USER/code/m1/train/slurm
source "$HERE/common.sh"
N=$(python -m m1.train.lora_rm --data "$DATA" --out "$RUNS/c_lora_s0" --cv --cv-by "$BY" --list-groups | wc -l)
[ "$N" -gt 0 ] || { echo "no groups for $BY in $DATA"; exit 1; }
ARRAY="0-$((N - 1))"
[ -n "${ONLY:-}" ] && ARRAY=$ONLY
for SEED in $SEEDS; do
  EXTRA=()
  [ -n "${GRES:-}" ] && EXTRA+=(--gres="$GRES")
  JID=$(sbatch --parsable ${EXTRA[@]+"${EXTRA[@]}"} --array="$ARRAY" --export=ALL,BY="$BY",SEED="$SEED",ARGS="$ARGS" "$HERE/lora_cv.sbatch")
  echo "seed $SEED: array job $JID ($BY, tasks $ARRAY of $N groups)"
  if [ -z "${ONLY:-}" ]; then
    CID=$(sbatch --parsable --dependency=afterany:"$JID" --export=ALL,BY="$BY",SEED="$SEED" "$HERE/lora_collect.sbatch")
    echo "seed $SEED: collect job $CID (runs after $JID)"
  fi
done
echo "watch: squeue -u $USER    logs: $M1_ROOT/logs/"
