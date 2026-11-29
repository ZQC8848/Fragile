#!/bin/bash
# One-time setup of the M1 training environment on CARC (ml/m1/README.md, CARC). Run it yourself, once:
#   bash /project2/yzhao010_1531/$USER/code/m1/train/slurm/env_setup.sh
# It makes the directories, a conda env under the project directory (not the small home quota), installs
# torch / transformers / peft / accelerate, downloads the base model into the Hugging Face cache on /scratch1
# (compute nodes may have no internet), and checks that it all imports.
set -euo pipefail
M1_ACCOUNT=${M1_ACCOUNT:-yzhao010_1531}
M1_ROOT=/project2/$M1_ACCOUNT/$USER
BASE_MODEL=${BASE_MODEL:-Qwen/Qwen2.5-0.5B-Instruct}
# Note (2026-11-28): the env this built on CARC ended up with torch 2.15 + CUDA 13.2, whose kernels start at sm_75:
# use A100 / A40 / L40S (lora_gpu.sbatch asks for A100), not P100 / V100.
TORCH_INDEX=${TORCH_INDEX:-https://download.pytorch.org/whl/cu121}

mkdir -p "$M1_ROOT"/{code/m1,data/m1,runs/m1,logs,envs}
mkdir -p /scratch1/$USER/.cache/huggingface

set +u
module purge
module load conda
source "$(conda info --base)/etc/profile.d/conda.sh"
if [ ! -d "$M1_ROOT/envs/m1" ]; then
  conda create -y -p "$M1_ROOT/envs/m1" python=3.11
fi
conda activate "$M1_ROOT/envs/m1"
set -u

python -m pip install --upgrade pip
python -m pip install torch --index-url "$TORCH_INDEX"
python -m pip install "transformers>=4.44" "peft>=0.12" "accelerate>=0.33" safetensors huggingface_hub

export HF_HOME=/scratch1/$USER/.cache/huggingface
python - <<PY
from huggingface_hub import snapshot_download
path = snapshot_download("$BASE_MODEL")
print("base model in", path)
PY
python - <<'PY'
import torch, transformers, peft
print("torch", torch.__version__, "| cuda build", torch.version.cuda, "| GPU visible here:", torch.cuda.is_available())
print("transformers", transformers.__version__, "| peft", peft.__version__)
PY
echo "M1 env ready: $M1_ROOT/envs/m1 (the login node has no GPU, so 'GPU visible here: False' is expected)"
