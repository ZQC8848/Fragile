#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=main
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=00:10:00
#SBATCH --job-name=m1_lora_collect
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_lora_collect-%j.out
# Merge the per-group parts of one C-LoRA cross-validation into predictions_cv*.jsonl / metrics_cv*.json.
# submit_cv.sh queues it after the array (afterany: it lists the groups that failed instead of never running).
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
: "${BY:?set BY}"
SEED=${SEED:-0}
python -m m1.train.lora_rm --data "$DATA" --out "$RUNS/c_lora_s${SEED}" --seed "$SEED" --cv --cv-by "$BY" --collect
