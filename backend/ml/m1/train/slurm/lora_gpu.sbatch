#!/bin/bash
#SBATCH --account=yzhao010_1531
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=02:00:00
#SBATCH --job-name=m1_lora
#SBATCH --array=0-2
#SBATCH --output=/project2/yzhao010_1531/%u/logs/m1_lora-%A_%a.out
# C-LoRA on the 0.5B base, one seed per array task (ml/m1/README.md, CARC). The env's torch (2.15, CUDA 13.2) has kernels
# for sm_75 and newer: A100, A40 and L40S work, P100 and V100 do not. Default A100; bf16 where supported. Another type: sbatch --gres=gpu:a40:1 (or l40s) lora_gpu.sbatch (sinfo -p gpu -o "%20N %30G"). Extra flags go in ARGS, e.g. sbatch --export=ALL,ARGS="--rank 16 --epochs 5" lora_gpu.sbatch
set -euo pipefail
source /project2/yzhao010_1531/$USER/code/m1/train/slurm/common.sh
SEED=${SLURM_ARRAY_TASK_ID:-0}
ARGS=${ARGS:-}
nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv || true
# fail fast, and say why, when this torch build has no kernels for the GPU we were given
python - <<'CHECK'
import sys, torch
cap = torch.cuda.get_device_capability(0)
arch = f"sm_{cap[0]}{cap[1]}"
print("torch", torch.__version__, "cuda", torch.version.cuda, "| GPU", torch.cuda.get_device_name(0), arch,
      "| built for", torch.cuda.get_arch_list(), flush=True)
def runs(entry):  # a cubin runs on the same major, same or newer minor; PTX (compute_XY) on any newer GPU
    kind, _, ver = entry.partition("_")
    major, minor = int(ver[:-1]), int(ver[-1])
    if kind == "sm":
        return major == cap[0] and minor <= cap[1]
    return (major, minor) <= cap
if not any(runs(e) for e in torch.cuda.get_arch_list()):
    sys.exit(f"this torch build has no kernels for {arch}: ask for another GPU type (sbatch --gres=gpu:<type>:1) "
             f"or install a torch build for it (ml/m1/README.md)")
CHECK
python -m m1.train.lora_rm --data "$DATA" --out "$RUNS/c_lora_s${SEED}" --seed "$SEED" $ARGS
