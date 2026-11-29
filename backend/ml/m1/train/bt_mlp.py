"""C-MLP: r(s, b) = MLP(standardize(x(s, b))) on the same features as C-linear (features.py), trained with the
Bradley-Terry loss. Needs torch (see ml/m1/README.md).

    python -m m1.train.bt_mlp --data $DATA --out $RUNS/c_mlp_s0 --seed 0          # on CARC
    python -m ml.m1.train.bt_mlp --data ~/fragile_m1_data --out /tmp/c_mlp        # anywhere with torch

Writes <out>/model.pt (weights + standardization + feature names), metrics.json (accuracy per split) and
predictions.jsonl (r of both beats of every pair, for the offline evaluation).
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

import torch
from torch import nn

from .bt_linear import pair_vectors, read_rows
from .features import FEATURE_NAMES

SPLITS = ("train", "dev", "test", "nonstandard_test")


class MLPReward(nn.Module):
    def __init__(self, dim: int, hidden: int = 32, dropout: float = 0.1):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(dim, hidden), nn.ReLU(), nn.Dropout(dropout), nn.Linear(hidden, 1))
        self.register_buffer("mean", torch.zeros(dim))
        self.register_buffer("std", torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net((x - self.mean) / self.std).squeeze(-1)


def tensors(rows):
    a, b = zip(*(pair_vectors(r) for r in rows), strict=True)
    return torch.tensor(a, dtype=torch.float32), torch.tensor(b, dtype=torch.float32)


def fit_mlp(train_rows, *, seed: int = 0, hidden: int = 32, epochs: int = 300, lr: float = 1e-3,
            weight_decay: float = 1e-2, dev: str = "cpu") -> tuple[MLPReward, list[dict]]:
    """One C-MLP on these rows (full batch, Bradley-Terry loss); returns the model in eval mode and the loss log."""
    random.seed(seed)
    torch.manual_seed(seed)
    xa, xb = tensors(train_rows)
    allx = torch.cat([xa, xb])
    model = MLPReward(len(FEATURE_NAMES), hidden).to(dev)
    model.mean.copy_(allx.mean(0))
    model.std.copy_(allx.std(0).clamp_min(1e-6))
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    xa, xb = xa.to(dev), xb.to(dev)
    log = []
    for epoch in range(epochs):
        model.train()
        loss = -nn.functional.logsigmoid(model(xa) - model(xb)).mean()
        opt.zero_grad()
        loss.backward()
        opt.step()
        if epoch % 50 == 0 or epoch == epochs - 1:
            log.append({"epoch": epoch, "loss": round(loss.item(), 5)})
    model.eval()
    return model, log


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--hidden", type=int, default=32)
    ap.add_argument("--epochs", type=int, default=300)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-2)
    a = ap.parse_args()
    rows = {s: read_rows(a.data, s) for s in SPLITS}
    if not rows["train"]:
        raise SystemExit(f"no bt_train.jsonl rows in {a.data}")
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model, log = fit_mlp(rows["train"], seed=a.seed, hidden=a.hidden, epochs=a.epochs, lr=a.lr,
                         weight_decay=a.weight_decay, dev=dev)
    metrics: dict[str, object] = {"device": dev, "seed": a.seed, "train_log": log}
    a.out.mkdir(parents=True, exist_ok=True)
    with (a.out / "predictions.jsonl").open("w", encoding="utf-8") as f, torch.no_grad():
        for s, rs in rows.items():
            if not rs:
                metrics[s] = {"n": 0, "acc": None}
                continue
            ca, cb = (t.to(dev) for t in tensors(rs))
            ra, rb = model(ca).tolist(), model(cb).tolist()
            hits = [1.0 if x > y else 0.5 if x == y else 0.0 for x, y in zip(ra, rb, strict=True)]
            metrics[s] = {"n": len(rs), "acc": round(sum(hits) / len(hits), 3)}
            for r, x, y in zip(rs, ra, rb, strict=True):
                f.write(json.dumps({"pair_id": r["pair_id"], "split": s, "r_chosen": x, "r_rejected": y}) + "\n")
    torch.save({"kind": "c_mlp", "features": FEATURE_NAMES, "hidden": a.hidden, "state_dict": model.state_dict()},
               a.out / "model.pt")
    metrics["label_source"] = sorted({r["label_source"] for r in rows["train"]})
    (a.out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in metrics.items() if k != "train_log"}))
    return 0 if math.isfinite(log[-1]["loss"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
