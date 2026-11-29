"""C-linear: a linear reward r(s, b) = w . standardize(x(s, b)) trained with the Bradley-Terry loss
-log sigmoid(r(s, chosen) - r(s, rejected)) plus L2, by full-batch gradient descent. Standard library only.

    python -m ml.m1.train.bt_linear --data ~/fragile_m1_data --out ~/fragile_m1_data/runs/c_linear
    (on CARC: python -m m1.train.bt_linear --data $DATA --out $RUNS/c_linear)

Writes <out>/model.json: feature names, the standardization (mean, std from the training rows), the weights and
the training settings. `LinearReward.load(path).score(cand_feat, ctx_feat)` gives the reward of one candidate.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .features import FEATURE_NAMES, vector

KIND = "c_linear"


def read_rows(data: Path, split: str) -> list[dict[str, Any]]:
    path = Path(data) / f"bt_{split}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def pair_vectors(row: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    return vector(row["chosen_feat"], row["context_features"]), vector(row["rejected_feat"], row["context_features"])


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z)) if z >= 0 else math.exp(z) / (1.0 + math.exp(z))


class LinearReward:
    def __init__(self, w: Sequence[float], mean: Sequence[float], std: Sequence[float], meta: dict[str, Any] | None = None):
        self.w, self.mean, self.std, self.meta = list(w), list(mean), list(std), meta or {}

    def raw(self, x: Sequence[float]) -> float:
        return sum(wi * (xi - m) / s for wi, xi, m, s in zip(self.w, x, self.mean, self.std, strict=True))

    def score(self, cand: Mapping[str, float], ctx: Mapping[str, float]) -> float:
        return self.raw(vector(cand, ctx))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"kind": KIND, "features": FEATURE_NAMES, "mean": self.mean, "std": self.std,
                                    "w": self.w, "meta": self.meta}, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> LinearReward:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        if d.get("kind") != KIND or d.get("features") != FEATURE_NAMES:
            raise ValueError(f"{path}: not a {KIND} model for this feature set")
        return cls(d["w"], d["mean"], d["std"], d.get("meta"))


def fit(rows: Sequence[Mapping[str, Any]], *, l2: float = 1.0, lr: float = 0.1, epochs: int = 2000) -> LinearReward:
    vecs = [pair_vectors(r) for r in rows]
    if not vecs:
        raise ValueError("no training rows")
    weights = [float(r.get("weight", 1.0)) for r in rows]
    allx = [x for pair in vecs for x in pair]
    n, dim = len(allx), len(FEATURE_NAMES)
    mean = [sum(x[i] for x in allx) / n for i in range(dim)]
    std = [math.sqrt(sum((x[i] - mean[i]) ** 2 for x in allx) / n) or 1.0 for i in range(dim)]
    diffs = [[(a[i] - b[i]) / std[i] for i in range(dim)] for a, b in vecs]
    w = [0.0] * dim
    total = sum(weights)
    for _ in range(epochs):
        grad = [l2 * wi / total for wi in w]
        for d, wt in zip(diffs, weights, strict=True):
            g = wt * (1.0 - _sigmoid(sum(wi * di for wi, di in zip(w, d, strict=True))))
            for i, di in enumerate(d):
                grad[i] -= g * di / total
        w = [wi - lr * gi for wi, gi in zip(w, grad, strict=True)]
    return LinearReward(w, mean, std, {"l2": l2, "lr": lr, "epochs": epochs, "rows": len(rows)})


def accuracy(model: LinearReward, rows: Sequence[Mapping[str, Any]]) -> float | None:
    if not rows:
        return None
    hits = 0.0
    for r in rows:
        a, b = pair_vectors(r)
        d = model.raw(a) - model.raw(b)
        hits += 1.0 if d > 0 else 0.5 if d == 0 else 0.0
    return hits / len(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True, help="directory with bt_train.jsonl (and bt_dev.jsonl)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--l2", type=float, default=1.0)
    ap.add_argument("--epochs", type=int, default=2000)
    a = ap.parse_args()
    train = read_rows(a.data, "train")
    model = fit(train, l2=a.l2, epochs=a.epochs)
    model.meta["label_source"] = sorted({r["label_source"] for r in train})
    model.meta["data_version"] = sorted({r["data_version"] for r in train})
    model.save(a.out / "model.json")
    metrics = {"train_acc": accuracy(model, train), "dev_acc": accuracy(model, read_rows(a.data, "dev")),
               "train_rows": len(train), "dev_rows": len(read_rows(a.data, "dev"))}
    (a.out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    print(json.dumps(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
