#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=00:30:00
#SBATCH --job-name=m1_mlp
#SBATCH --array=0-2
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_mlp-%A_%a.out
# C-MLP, one seed per array task (ml/m1/README.md, CARC). Extra flags go in ARGS, e.g.
#   sbatch --export=ALL,ARGS="--hidden 16" mlp_gpu.sbatch
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
SEED=${SLURM_ARRAY_TASK_ID:-0}
ARGS=${ARGS:-}
python -m m1.train.bt_mlp --data "$DATA" --out "$RUNS/c_mlp_s${SEED}" --seed "$SEED" $ARGS
