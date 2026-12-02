"""Agreement and accuracy statistics for M4 tension ratings (Task 5 brief §4; annotation.md §9).

Pure Python on purpose (no numpy): the data are a few hundred ratings, and the game install stays light.

Data shape used throughout: a list of rating records

    {"item": <window id>, "session": <session id>, "rater": <rater code>, "score": <0..5>}

`table(records)` turns that into {item: {rater: score}}. Windows from one session overlap and are correlated,
so every confidence interval here resamples SESSIONS, not windows (`cluster_bootstrap`).

What each number means, and why they are not on one scale:
  krippendorff_alpha   chance-corrected agreement among raters (primary: ordinal metric, missing ratings ok)
  weighted_kappa       pairwise, two raters only; a secondary diagnostic, never the main reliability figure
  mae                  error in score units against a declared consensus (assumes equal steps)
  spearman             ordering only; high rho does not mean calibrated
  human_reference      each rater against the consensus of the OTHER raters: the human-to-human yardstick
  model_vs_loo         a model against exactly the same leave-one-out consensuses, so it is comparable to
                       human_reference (the full 3-rater consensus would favour the model)
"""

from __future__ import annotations

import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from typing import Any

Units = Sequence[Sequence[float | None]]


# --------------------------------------------------------------------------- shapes
def table(records: Iterable[dict[str, Any]]) -> dict[Hashable, dict[Hashable, float]]:
    """{item: {rater: score}}; a rater who rated an item twice keeps the first rating (originals are never
    overwritten; adjudicated scores belong in a separate field)."""
    out: dict[Hashable, dict[Hashable, float]] = defaultdict(dict)
    for r in records:
        if r.get("score") is None:
            continue
        out[r["item"]].setdefault(r["rater"], float(r["score"]))
    return dict(out)


def sessions_of(records: Iterable[dict[str, Any]]) -> dict[Hashable, Hashable]:
    return {r["item"]: r["session"] for r in records}


def units_from_table(tab: dict[Hashable, dict[Hashable, float]], items: Iterable[Hashable] | None = None) -> list[list[float]]:
    return [list(tab[i].values()) for i in (items if items is not None else tab)]


# --------------------------------------------------------------------------- Krippendorff's alpha
def _delta2(metric: str, values: list[float], n_v: dict[float, float]) -> Callable[[float, float], float]:
    if metric == "nominal":
        return lambda c, k: 0.0 if c == k else 1.0
    if metric == "interval":
        return lambda c, k: (c - k) ** 2
    if metric == "ratio":
        return lambda c, k: 0.0 if c + k == 0 else ((c - k) / (c + k)) ** 2
    if metric == "ordinal":
        idx = {v: i for i, v in enumerate(values)}
        cum = [0.0]
        for v in values:
            cum.append(cum[-1] + n_v[v])

        def d(c: float, k: float) -> float:
            if c == k:
                return 0.0
            i, j = sorted((idx[c], idx[k]))
            between = cum[j + 1] - cum[i]  # n_g summed over g from c to k inclusive
            return (between - (n_v[c] + n_v[k]) / 2) ** 2

        return d
    raise ValueError(f"unknown metric {metric!r}")


def krippendorff_alpha(units: Units, metric: str = "ordinal") -> float:
    """Krippendorff's alpha for any number of raters with missing ratings (Krippendorff 2011, "Computing
    Krippendorff's Alpha-Reliability"). `units` is one list of ratings per item; None (or absence) is missing.
    Items with fewer than two ratings are not pairable and drop out. Returns nan when there is no variation."""
    pairable = [[float(v) for v in u if v is not None] for u in units]
    pairable = [u for u in pairable if len(u) >= 2]
    if not pairable:
        return float("nan")
    # coincidence matrix
    o: dict[tuple[float, float], float] = defaultdict(float)
    for u in pairable:
        m = len(u)
        for a in range(m):
            for b in range(m):
                if a != b:
                    o[(u[a], u[b])] += 1.0 / (m - 1)
    n_v: dict[float, float] = defaultdict(float)
    for (c, _k), w in o.items():
        n_v[c] += w
    values = sorted(n_v)
    n = sum(n_v.values())
    d2 = _delta2(metric, values, n_v)
    observed = sum(w * d2(c, k) for (c, k), w in o.items())
    expected = sum(n_v[c] * n_v[k] * d2(c, k) for c in values for k in values)
    if expected == 0:
        return float("nan")
    return 1.0 - (n - 1) * observed / expected


# --------------------------------------------------------------------------- pairwise and model statistics
def weighted_kappa(a: Sequence[float], b: Sequence[float], categories: Sequence[float] = tuple(range(6)),
                   weights: str = "quadratic") -> float:
    """Cohen's weighted kappa for two raters on the same items (a secondary, pairwise diagnostic)."""
    if len(a) != len(b) or not a:
        raise ValueError("need two equal, non-empty rating lists")
    cats = list(categories)
    idx = {float(c): i for i, c in enumerate(cats)}
    k = len(cats)
    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b, strict=True):
        obs[idx[float(x)]][idx[float(y)]] += 1
    n = len(a)
    ra = [sum(row) / n for row in obs]
    cb = [sum(obs[i][j] for i in range(k)) / n for j in range(k)]
    span = (k - 1) or 1

    def w(i: int, j: int) -> float:
        d = abs(i - j) / span
        return d * d if weights == "quadratic" else d

    num = sum(w(i, j) * obs[i][j] / n for i in range(k) for j in range(k))
    den = sum(w(i, j) * ra[i] * cb[j] for i in range(k) for j in range(k))
    return float("nan") if den == 0 else 1.0 - num / den


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for t in range(i, j + 1):
            r[order[t]] = (i + j) / 2
        i = j + 1
    return r


def pearson(a: Sequence[float], b: Sequence[float]) -> float:
    n = len(a)
    if n < 2:
        return float("nan")
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    va = sum((x - ma) ** 2 for x in a) ** 0.5
    vb = sum((y - mb) ** 2 for y in b) ** 0.5
    return cov / (va * vb) if va and vb else float("nan")


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    """Spearman's rho with average ranks for ties."""
    return pearson(_ranks(a), _ranks(b))


def mae(pred: Sequence[float], gold: Sequence[float]) -> float:
    return sum(abs(p - g) for p, g in zip(pred, gold, strict=True)) / len(pred) if pred else float("nan")


def consensus(scores: Iterable[float], rule: str = "median") -> float:
    """The declared consensus. median keeps an ordinal reading (an integer with 3 raters); mean assumes equal
    spacing between levels."""
    s = list(scores)
    if rule == "median":
        return float(statistics.median(s))
    if rule == "mean":
        return sum(s) / len(s)
    raise ValueError(f"unknown consensus rule {rule!r}")


# --------------------------------------------------------------------------- human reference and models
def _loo_pairs(tab: dict[Hashable, dict[Hashable, float]], items: Iterable[Hashable], rule: str):
    """(item, held-out rater, held-out score, consensus of the others) for every item with >= 3 raters."""
    for i in items:
        r = tab.get(i) or {}
        if len(r) < 3:
            continue
        for rater, score in r.items():
            others = [s for k, s in r.items() if k != rater]
            yield i, rater, score, consensus(others, rule)


def human_reference(tab: dict[Hashable, dict[Hashable, float]], items: Iterable[Hashable] | None = None,
                    rule: str = "median") -> dict[str, float]:
    """Each rater against the consensus of the other raters, pooled over items and raters."""
    rows = list(_loo_pairs(tab, items if items is not None else tab, rule))
    held, cons = [r[2] for r in rows], [r[3] for r in rows]
    return {"n": len(rows), "mae": mae(held, cons), "spearman": spearman(held, cons)}


def model_vs_loo(pred: dict[Hashable, float], tab: dict[Hashable, dict[Hashable, float]],
                 items: Iterable[Hashable] | None = None, rule: str = "median") -> dict[str, float]:
    """A model scored against the same leave-one-out consensuses as `human_reference`, so the two numbers
    answer the same question ("how close is X to a consensus of the other raters?")."""
    rows = [r for r in _loo_pairs(tab, items if items is not None else tab, rule) if r[0] in pred]
    p, cons = [pred[r[0]] for r in rows], [r[3] for r in rows]
    return {"n": len(rows), "mae": mae(p, cons), "spearman": spearman(p, cons)}


def model_vs_consensus(pred: dict[Hashable, float], tab: dict[Hashable, dict[Hashable, float]],
                       items: Iterable[Hashable] | None = None, rule: str = "median") -> dict[str, float]:
    """A model against the full consensus of all raters (the headline test-set numbers)."""
    keep = [i for i in (items if items is not None else tab) if i in pred and tab.get(i)]
    p, gold = [pred[i] for i in keep], [consensus(tab[i].values(), rule) for i in keep]
    return {"n": len(keep), "mae": mae(p, gold), "spearman": spearman(p, gold)}


# --------------------------------------------------------------------------- uncertainty and breakdowns
def cluster_bootstrap(items: Sequence[Hashable], cluster_of: dict[Hashable, Hashable],
                      stat: Callable[[list[Hashable]], float], n_boot: int = 2000, seed: int = 566,
                      level: float = 0.95) -> dict[str, float]:
    """Point estimate and percentile interval of `stat(items)`, resampling whole clusters (sessions) with
    replacement. An item drawn twice appears twice. Resamples where the statistic is nan are dropped and
    counted."""
    by_cluster: dict[Hashable, list[Hashable]] = defaultdict(list)
    for i in items:
        by_cluster[cluster_of[i]].append(i)
    clusters = list(by_cluster)
    rng = random.Random(seed)
    point = stat(list(items))
    draws: list[float] = []
    for _ in range(n_boot):
        sample: list[Hashable] = []
        for c in rng.choices(clusters, k=len(clusters)):
            sample.extend(by_cluster[c])
        v = stat(sample)
        if v == v:  # not nan
            draws.append(v)
    if not draws:
        return {"point": point, "lo": float("nan"), "hi": float("nan"), "n_clusters": len(clusters), "dropped": n_boot}
    draws.sort()
    lo_i = int((1 - level) / 2 * (len(draws) - 1))
    hi_i = int((1 + level) / 2 * (len(draws) - 1))
    return {"point": point, "lo": draws[lo_i], "hi": draws[hi_i], "n_clusters": len(clusters), "dropped": n_boot - len(draws)}


def alpha_with_ci(records: list[dict[str, Any]], metric: str = "ordinal", n_boot: int = 2000, seed: int = 566) -> dict[str, float]:
    """Krippendorff's alpha of a set of rating records, with a session-cluster bootstrap interval."""
    tab = table(records)
    sess = sessions_of(records)
    items = list(tab)
    return cluster_bootstrap(items, sess, lambda its: krippendorff_alpha([list(tab[i].values()) for i in its], metric),
                             n_boot=n_boot, seed=seed)


def breakdown(items: Iterable[Hashable], key: Callable[[Hashable], Hashable],
              stat: Callable[[list[Hashable]], float]) -> dict[Hashable, dict[str, float]]:
    """`stat` per group (phase, score band, length band...), with each group's size."""
    groups: dict[Hashable, list[Hashable]] = defaultdict(list)
    for i in items:
        groups[key(i)].append(i)
    return {g: {"n": len(v), "value": stat(v)} for g, v in sorted(groups.items(), key=lambda kv: str(kv[0]))}


def disagreement(tab: dict[Hashable, dict[Hashable, float]]) -> dict[Hashable, float]:
    """Per item: max minus min rating (0 = all raters agree). For finding unclear anchors in the pilot."""
    return {i: max(r.values()) - min(r.values()) for i, r in tab.items() if len(r) >= 2}


def pairwise_kappas(tab: dict[Hashable, dict[Hashable, float]], categories: Sequence[float] = tuple(range(6))) -> dict[str, float]:
    """Quadratic-weighted kappa for every pair of raters on the items both rated."""
    raters = sorted({r for v in tab.values() for r in v}, key=str)
    out: dict[str, float] = {}
    for i, a in enumerate(raters):
        for b in raters[i + 1:]:
            common = [it for it, v in tab.items() if a in v and b in v]
            if len(common) >= 2:
                out[f"{a}~{b}"] = weighted_kappa([tab[it][a] for it in common], [tab[it][b] for it in common], categories)
    return out
