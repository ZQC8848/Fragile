"""Agreement statistics (ml/eval/agreement.py) against published and hand-computed values."""

from __future__ import annotations

import math

import pytest

from ml.eval import agreement as ag

N = None
# Krippendorff (2011), "Computing Krippendorff's Alpha-Reliability", the 4-observer, 12-unit example with
# missing data; published alphas: nominal .743, ordinal .815, interval .849, ratio .797
K_A = [1, 2, 3, 3, 2, 1, 4, 1, 2, N, N, N]
K_B = [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, N, 3]
K_C = [N, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, N]
K_D = [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, N]
UNITS = list(zip(K_A, K_B, K_C, K_D, strict=True))


@pytest.mark.parametrize("metric,expected", [("nominal", 0.743), ("ordinal", 0.815), ("interval", 0.849), ("ratio", 0.797)])
def test_alpha_matches_krippendorff_worked_example(metric, expected):
    assert round(ag.krippendorff_alpha(UNITS, metric), 3) == expected


def test_alpha_perfect_and_degenerate():
    assert ag.krippendorff_alpha([[1, 1, 1], [3, 3, 3], [5, 5]]) == 1.0
    assert math.isnan(ag.krippendorff_alpha([[2, 2], [2, 2]]))  # no variation
    assert math.isnan(ag.krippendorff_alpha([[1], [2]]))  # nothing pairable


def test_weighted_kappa():
    assert ag.weighted_kappa([0, 1, 2, 3, 4, 5], [0, 1, 2, 3, 4, 5]) == 1.0
    k = ag.weighted_kappa([0, 1, 2, 3, 4, 5], [1, 1, 2, 3, 5, 5])
    assert 0.9 < k < 1.0
    assert ag.weighted_kappa([0, 5, 0, 5], [5, 0, 5, 0]) < 0


def test_spearman_with_ties_and_mae():
    assert ag.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert ag.spearman([1, 2, 2, 3], [1, 3, 2, 4]) == pytest.approx(0.9486833)
    assert ag.mae([1, 2, 3], [1, 3, 5]) == 1.0


def records(rows):
    return [{"item": i, "session": s, "rater": r, "score": v} for i, s, ratings in rows for r, v in ratings.items()]


RECS = records([
    ("w1", "s1", {"a": 1, "b": 1, "c": 2}),
    ("w2", "s1", {"a": 3, "b": 4, "c": 3}),
    ("w3", "s2", {"a": 5, "b": 5, "c": 4}),
    ("w4", "s2", {"a": 0, "b": 1, "c": 0}),
    ("w5", "s3", {"a": 2, "b": 2, "c": 2}),
])


def test_table_keeps_original_ratings():
    dup = [*RECS, {"item": "w1", "session": "s1", "rater": "a", "score": 5}]
    assert ag.table(dup)["w1"]["a"] == 1.0


def test_human_reference_and_model_on_the_same_footing():
    tab = ag.table(RECS)
    ref = ag.human_reference(tab)
    assert ref["n"] == 15
    # a model that predicts each window's full consensus beats the human leave-one-out reference on MAE
    oracle = {i: ag.consensus(v.values()) for i, v in tab.items()}
    m = ag.model_vs_loo(oracle, tab)
    assert m["n"] == 15 and m["mae"] <= ref["mae"]
    full = ag.model_vs_consensus(oracle, tab)
    assert full["mae"] == 0.0 and full["n"] == 5


def test_cluster_bootstrap_resamples_sessions():
    tab = ag.table(RECS)
    sess = ag.sessions_of(RECS)
    res = ag.cluster_bootstrap(list(tab), sess, lambda its: len(its), n_boot=200, seed=1)
    assert res["n_clusters"] == 3 and res["point"] == 5
    assert res["lo"] >= 3 and res["hi"] <= 6  # session sizes are 2, 2, 1
    ci = ag.alpha_with_ci(RECS, n_boot=200)
    assert ci["lo"] <= ci["point"] <= ci["hi"]


def test_breakdown_and_diagnostics():
    tab = ag.table(RECS)
    phase = {"w1": "early", "w2": "early", "w3": "late", "w4": "late", "w5": "mid"}
    out = ag.breakdown(tab, phase.get, len)
    assert out["early"] == {"n": 2, "value": 2}
    assert ag.disagreement(tab)["w5"] == 0 and ag.disagreement(tab)["w2"] == 1
    assert set(ag.pairwise_kappas(tab)) == {"a~b", "a~c", "b~c"}
