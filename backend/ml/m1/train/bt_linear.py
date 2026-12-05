"""C-linear: a linear reward r(s, b) = w . standardize(x(s, b)) trained with the Bradley-Terry loss
-log sigmoid(r(s, chosen) - r(s, rejected)) plus L2, by full-batch gradient descent. Standard library only.

    python -m ml.m1.train.bt_linear --data ~/fragile_m1_data --out ~/fragile_m1_data/runs/c_linear
    (on CARC: python -m m1.train.bt_linear --data $DATA --out $RUNS/c_linear)

Writes <out>/model.json: feature names, the standardization (mean, std from the training rows), the weights and
the training settings. `LinearReward.load(path).score(cand_feat, ctx_feat)` gives the reward of one candidate.

The generate score (an outside option). A reward trained on pairs only says which candidate is better, never
whether either should be played: the drama manager can also improvise (GENERATE_NEW). With rows of
bt_gen_<split>.jsonl (the judge's "does it fit now", dataset.py) the model also learns
r0(s) = u . standardize(g(s)) + b over the situation features g (features.GEN_FEATURES), with
P(fits) = sigmoid(r(s, c) - r0(s)), trained jointly with the pairs: the candidate is worth playing when
r(s, c) > r0(s). `gen_score(ctx)` gives r0; the model file holds it under "gen" (older files have none).
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .features import FEATURE_NAMES, GEN_FEATURES, feature_mask, gen_vector, vector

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
    def __init__(self, w: Sequence[float], mean: Sequence[float], std: Sequence[float], meta: dict[str, Any] | None = None,
                 gen: dict[str, Any] | None = None):
        self.w, self.mean, self.std, self.meta = list(w), list(mean), list(std), meta or {}
        #: the generate score r0(s): {"u", "b", "mean", "std"} over GEN_FEATURES, or None
        self.gen = gen

    def gen_raw(self, g: Sequence[float]) -> float | None:
        if not self.gen:
            return None
        return self.gen["b"] + sum(u * (x - m) / sd for u, x, m, sd in zip(self.gen["u"], g, self.gen["mean"], self.gen["std"], strict=True))

    def gen_score(self, ctx: Mapping[str, float]) -> float | None:
        """r0(s): a candidate with score(cand, ctx) above it is worth playing rather than improvising."""
        return self.gen_raw(gen_vector(ctx))

    def raw(self, x: Sequence[float]) -> float:
        return sum(wi * (xi - m) / s for wi, xi, m, s in zip(self.w, x, self.mean, self.std, strict=True))

    def score(self, cand: Mapping[str, float], ctx: Mapping[str, float]) -> float:
        return self.raw(vector(cand, ctx))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"kind": KIND, "features": FEATURE_NAMES, "mean": self.mean, "std": self.std, "w": self.w, "meta": self.meta}
        if self.gen:
            doc["gen"] = {"features": list(GEN_FEATURES), **self.gen}
        path.write_text(json.dumps(doc, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> LinearReward:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        if d.get("kind") != KIND or d.get("features") != FEATURE_NAMES:
            raise ValueError(f"{path}: not a {KIND} model for this feature set")
        gen = d.get("gen")
        if gen and gen.get("features") != list(GEN_FEATURES):
            raise ValueError(f"{path}: generate score over another situation feature set")
        return cls(d["w"], d["mean"], d["std"], d.get("meta"), {k: gen[k] for k in ("u", "b", "mean", "std")} if gen else None)


def _standardization(xs: Sequence[Sequence[float]], dim: int) -> tuple[list[float], list[float]]:
    n = len(xs)
    mean = [sum(x[i] for x in xs) / n for i in range(dim)]
    std = [math.sqrt(sum((x[i] - mean[i]) ** 2 for x in xs) / n) or 1.0 for i in range(dim)]
    return mean, std


def fit(rows: Sequence[Mapping[str, Any]], *, l2: float = 1.0, lr: float = 0.1, epochs: int = 2000,
        gen_rows: Sequence[Mapping[str, Any]] = (), gen_weight: float = 1.0, features: str = "full") -> LinearReward:
    """Bradley-Terry on `rows`; with `gen_rows` also the generate score r0, jointly (module docstring). Each part
    is averaged over its own rows, the generate part scaled by `gen_weight`, so neither drowns the other.
    `features` names a features.FEATURE_SETS entry: weights outside it stay 0 (the vector layout is unchanged)."""
    mask = feature_mask(features)
    vecs = [pair_vectors(r) for r in rows]
    gvecs = [(vector(r["cand_feat"], r["context_features"]), gen_vector(r["context_features"]), 1.0 if r["fits"] else 0.0)
             for r in gen_rows]
    if not vecs and not gvecs:
        raise ValueError("no training rows")
    weights = [float(r.get("weight", 1.0)) for r in rows]
    dim, gdim = len(FEATURE_NAMES), len(GEN_FEATURES)
    mean, std = _standardization([x for pair in vecs for x in pair] + [c for c, _, _ in gvecs], dim)
    diffs = [[(a[i] - b[i]) / std[i] for i in range(dim)] for a, b in vecs]
    gmean, gstd = _standardization([g for _, g, _ in gvecs], gdim) if gvecs else ([0.0] * gdim, [1.0] * gdim)
    gx = [([(c[i] - mean[i]) / std[i] for i in range(dim)], [(g[i] - gmean[i]) / gstd[i] for i in range(gdim)], y)
          for c, g, y in gvecs]
    w, u, b = [0.0] * dim, [0.0] * gdim, 0.0
    total = sum(weights) or 1.0
    gtotal = (len(gx) / gen_weight) if gx else 1.0
    for _ in range(epochs):
        grad = [l2 * wi / total for wi in w]
        gu = [l2 * ui / gtotal for ui in u]
        gb = 0.0
        for d, wt in zip(diffs, weights, strict=True):
            g = wt * (1.0 - _sigmoid(sum(wi * di for wi, di in zip(w, d, strict=True))))
            for i, di in enumerate(d):
                grad[i] -= g * di / total
        for xc, xg, y in gx:  # logistic on r(s, c) - r0(s)
            z = sum(wi * xi for wi, xi in zip(w, xc, strict=True)) - b - sum(ui * xi for ui, xi in zip(u, xg, strict=True))
            e = (_sigmoid(z) - y) / gtotal
            for i, xi in enumerate(xc):
                grad[i] += e * xi
            for i, xi in enumerate(xg):
                gu[i] -= e * xi
            gb -= e
        w = [wi - lr * gi if keep else 0.0 for wi, gi, keep in zip(w, grad, mask, strict=True)]
        u = [ui - lr * gi for ui, gi in zip(u, gu, strict=True)]
        b -= lr * gb
    gen = {"u": u, "b": b, "mean": gmean, "std": gstd} if gx else None
    return LinearReward(w, mean, std, {"l2": l2, "lr": lr, "epochs": epochs, "rows": len(rows), "gen_rows": len(gx),
                                       "gen_weight": gen_weight, "features": features}, gen)


def fits_margin(model: LinearReward, row: Mapping[str, Any]) -> float | None:
    """r(s, c) - r0(s) for a bt_gen row: > 0 means play the candidate rather than improvise."""
    r0 = model.gen_score(row["context_features"])
    return None if r0 is None else model.score(row["cand_feat"], row["context_features"]) - r0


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
    ap.add_argument("--no-gen", action="store_true", help="pairs only: no generate score even when bt_gen_train.jsonl exists")
    ap.add_argument("--gen-weight", type=float, default=1.0)
    ap.add_argument("--features", default="full", help="feature set (features.FEATURE_SETS): full, no_static, dynamic")
    a = ap.parse_args()
    train = read_rows(a.data, "train")
    gen_train = [] if a.no_gen else read_rows(a.data, "gen_train")
    model = fit(train, l2=a.l2, epochs=a.epochs, gen_rows=gen_train, gen_weight=a.gen_weight, features=a.features)
    model.meta["label_source"] = sorted({r["label_source"] for r in train})
    model.meta["data_version"] = sorted({r["data_version"] for r in train})
    model.save(a.out / "model.json")
    metrics = {"train_acc": accuracy(model, train), "dev_acc": accuracy(model, read_rows(a.data, "dev")),
               "train_rows": len(train), "dev_rows": len(read_rows(a.data, "dev")), "gen_train_rows": len(gen_train)}
    (a.out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    print(json.dumps(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
