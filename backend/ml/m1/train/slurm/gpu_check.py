"""Fail fast, and say why, when this torch build has no kernels for the GPU slurm gave us (sourced by the M1
GPU job scripts: python gpu_check.py)."""
import sys

import torch

cap = torch.cuda.get_device_capability(0)
arch = f"sm_{cap[0]}{cap[1]}"
print("torch", torch.__version__, "cuda", torch.version.cuda, "| GPU", torch.cuda.get_device_name(0), arch,
      "| built for", torch.cuda.get_arch_list(), flush=True)


def runs(entry: str) -> bool:  # a cubin runs on the same major, same or newer minor; PTX (compute_XY) on any newer GPU
    kind, _, ver = entry.partition("_")
    major, minor = int(ver[:-1]), int(ver[-1])
    if kind == "sm":
        return major == cap[0] and minor <= cap[1]
    return (major, minor) <= cap


if not any(runs(e) for e in torch.cuda.get_arch_list()):
    sys.exit(f"this torch build has no kernels for {arch}: ask for another GPU type (sbatch --gres=gpu:<type>:1) "
             f"or install a torch build for it (ml/m1/README.md)")
