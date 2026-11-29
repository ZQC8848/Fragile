#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=main
#SBATCH --cpus-per-task=16
#SBATCH --mem=32G
#SBATCH --time=08:00:00
#SBATCH --job-name=m1_lora_cpu
#SBATCH --array=0-2
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_lora_cpu-%A_%a.out
# C-LoRA on CPU, one seed per array task, for when the GPU queue is long. Same code and settings as
# lora_gpu.sbatch, but fp32 instead of bf16 (so the numbers can differ slightly from a GPU run). 30 training
# pairs x 3 epochs of ~2-4k tokens: roughly 1-3 h per seed on 16 cores. The time limit leaves room; the first
# {"epoch": 0, ...} line in the log tells how long one epoch really takes.
# Faster but sees less context: ARGS="--max-len 2048" sbatch lora_cpu.sbatch
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
export CUDA_VISIBLE_DEVICES=""
export OMP_NUM_THREADS=${SLURM_CPUS_PER_TASK:-16} MKL_NUM_THREADS=${SLURM_CPUS_PER_TASK:-16}
SEED=${SLURM_ARRAY_TASK_ID:-0}
ARGS=${ARGS:-}
python -m m1.train.lora_rm --data "$DATA" --out "$RUNS/c_lora_s${SEED}" --seed "$SEED" $ARGS
