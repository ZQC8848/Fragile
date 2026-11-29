# Sourced by the M1 job scripts: the conda env, caches and the code / data / run locations on CARC.
# Same layout as task 2 (ml/task2/train/slurm/common.sh), with the env kept under the project directory.
# conda's own activation scripts reference unset variables, so strict mode is off while they run.
set +u
module purge
module load conda
source "$(conda info --base)/etc/profile.d/conda.sh"
export M1_ACCOUNT=${M1_ACCOUNT:-yzhao010_1531}
export M1_ROOT=/project2/$M1_ACCOUNT/$USER
conda activate "$M1_ROOT/envs/m1"
set -u
export HF_HOME=/scratch1/$USER/.cache/huggingface
export HF_HUB_OFFLINE=1          # compute nodes may have no internet: the model was downloaded by env_setup.sh
export TRANSFORMERS_OFFLINE=1
export PYTHONPATH=$M1_ROOT/code${PYTHONPATH:+:$PYTHONPATH}
export DATA=$M1_ROOT/data/m1
export RUNS=$M1_ROOT/runs/m1
mkdir -p "$RUNS" "$M1_ROOT/logs"
cd "$M1_ROOT/code"
