#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=main
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=00:30:00
#SBATCH --job-name=m1_mlp
#SBATCH --array=0-2
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_mlp-%A_%a.out
# C-MLP on CPU, one seed per array task: a few dozen features and rows need no GPU (seconds on a CPU), and the
# CPU partition avoids GPU queueing and GPU / torch build mismatches. mlp_gpu.sbatch stays for larger data.
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
export CUDA_VISIBLE_DEVICES=""
SEED=${SLURM_ARRAY_TASK_ID:-0}
ARGS=${ARGS:-}
python -m m1.train.bt_mlp --data "$DATA" --out "$RUNS/c_mlp_s${SEED}" --seed "$SEED" $ARGS
