#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=02:00:00
#SBATCH --job-name=m1_lora_cv
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_lora_cv-%A_%a.out
# C-LoRA cross-validation, one held-out group per array task (ml/m1/EVAL_PROTOCOL.md). Submitted by submit_cv.sh,
# which sets the array size from the number of groups and passes BY (fold | pairing | beat), SEED and ARGS.
# Each task writes $RUNS/c_lora_s$SEED/cv_parts/$BY/<group>.jsonl; lora_collect.sbatch merges them.
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
: "${BY:?set BY=fold|pairing|beat (submit_cv.sh does)}"
SEED=${SEED:-0}
ARGS=${ARGS:-}
nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv || true
python "$M1_ROOT/code/m1/train/slurm/gpu_check.py"
python -m m1.train.lora_rm --data "$DATA" --out "$RUNS/c_lora_s${SEED}" --seed "$SEED" \
  --cv --cv-by "$BY" --group-index "$SLURM_ARRAY_TASK_ID" $ARGS
