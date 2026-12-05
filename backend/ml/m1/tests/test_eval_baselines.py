"""The pair-majority baseline and the unseen pairing / unseen beat hold-outs of ml/m1/eval.py, on tiny rows."""

from __future__ import annotations

from ml.m1.eval import majority_cv_hits, pair_majority, unseen_beat, unseen_pair_hits


def _feat(fit: float) -> dict[str, float]:
    return {"fit": fit, "slope_gap": 0.0, "tension_slope": 0.0, "target_slope": 0.0, "priority": 0.0, "weight": 1.0,
            "minutes": 1.0, "n_steps": 1.0, "n_asks": 0.0, "max_turns": 1.0, "n_reveals": 0.0, "is_spine": 0.0}


def _row(i: int, win: str, lose: str, fold: int) -> dict:
    fits = {"a": 0.9, "b": 0.5, "c": 0.1}  # the judge always prefers the higher fit: a > b > c
    return {"session": f"s{i}", "chosen_feat": _feat(fits[win]), "rejected_feat": _feat(fits[lose]),
            "context_features": {}, "meta": {"chosen_beat": win, "rejected_beat": lose, "fold": fold}}


ROWS = [_row(i, *wl, fold=i % 5) for i, wl in enumerate([("a", "b"), ("b", "c"), ("a", "c")] * 10)]


def test_pair_majority_prefers_the_usual_winner_and_is_neutral_when_unseen() -> None:
    f = pair_majority([r for r in ROWS if r["meta"]["chosen_beat"] == "a"])  # a-b and a-c seen, b-c not
    assert f(_row(0, "a", "b", 0)) == 1.0
    assert f(_row(0, "b", "a", 0)) == 0.0  # judge chose b this time: the baseline still says a
    assert f(_row(0, "b", "c", 0)) == 0.5
    assert majority_cv_hits(ROWS, "fold") == [1.0] * len(ROWS)


def test_unseen_hold_outs_never_train_on_the_held_out_pairing_or_beat() -> None:
    hits = unseen_pair_hits(ROWS, epochs=300)
    assert len(hits) == len(ROWS) and sum(hits) / len(hits) > 0.9  # fit generalizes to an unseen pairing
    inst, ub, per = unseen_beat(ROWS, (), epochs=300)
    assert set(per) == {"a", "b", "c"}
    assert len(inst) == 2 * len(ROWS)  # every pair is tested once per beat it holds
    assert all(b in (r["meta"]["chosen_beat"], r["meta"]["rejected_beat"]) for b, ix in per.items() for r in (inst[i] for i in ix))
    assert len(ub) == len(inst)


def test_feature_sets_keep_weights_outside_the_set_at_zero() -> None:
    from ml.m1.train.bt_linear import fit
    from ml.m1.train.features import FEATURE_NAMES, FEATURE_SETS, STATIC_CAND

    assert not set(STATIC_CAND) & set(FEATURE_SETS["no_static"])
    assert not any(n.startswith("weight*") or n.endswith("phase_early") and n.split("*")[0] in STATIC_CAND
                   for n in FEATURE_SETS["no_static"])
    m = fit(ROWS, epochs=50, features="dynamic")
    keep = set(FEATURE_SETS["dynamic"])
    assert all(w == 0.0 for n, w in zip(FEATURE_NAMES, m.w, strict=True) if n not in keep)
    assert m.meta["features"] == "dynamic"


def test_pairing_groups_and_beat_holdouts() -> None:
    from ml.m1.train.splits import beat_holdouts, cv_groups

    g = cv_groups(ROWS, "pairing")
    assert set(g) == {"a|b", "b|c", "a|c"} and sum(map(len, g.values())) == len(ROWS)
    gen = [{"session": "s0", "beat": "a", "meta": {"beat": "a"}}]
    assert cv_groups(gen, "pairing") == {"fits": [0]}
    h = beat_holdouts(ROWS)
    assert set(h) == {"a", "b", "c"} and sum(map(len, h.values())) == 2 * len(ROWS)
    assert beat_holdouts(gen) == {"a": [0]}


def test_paired_diff() -> None:
    from ml.m1.eval import paired_diff

    d = paired_diff(ROWS, [1.0] * len(ROWS), [0.5] * len(ROWS))
    assert d["diff"] == 0.5 and d["ci95"] == (0.5, 0.5)
