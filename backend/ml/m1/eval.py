"""Pairwise evaluation of the M1 scorers on the judge's preferences (backend-design.md §4.1, annotation.md §6).

    uv run python -m ml.m1.eval [--model PATH/model.json]

Every method is scored on the same rows of each split: the share of pairs where it prefers the beat the judge
preferred (a tie counts half). 95 % intervals come from a bootstrap over sessions, not over pairs: the pairs
of one session are not independent (annotation.md §6).

Methods:
  random      0.5 by definition
  A           the rule scorer, recomputed from the candidate features (engine/models/scorer.py)
  B (logged)  the LLM scorer's logged score; only rows from sessions whose DM ran B (n is shown)
  DM prob     the probability the DM gave each candidate, whatever scorer it ran
  spine       prefer the spine beat
  pair majority
              no situation at all: the beat the judge preferred most often in the same two-beat pairing on other
              rows (the train split, or the other CV groups); a pairing it never saw, or a tie, counts 0.5. Only
              ~20 distinct pairings exist in r1, so this is the bar C-linear must clear to show it reads the
              situation and not just which of two beats usually wins
  C-linear    trained on the standard train split (or the --model given)
  C-linear CV cross-validation over every standard row (train + dev + test): each row is scored by a model that
              never saw its session (--cv-by fold: the 5 folds of rounds.yaml, default; session: leave one out)

Also reported, on the cross-validated standard rows:
  groups      every method per engine family, player, DM policy and logged scorer model (B's model differs by
              engine). Small groups are descriptive only: read their n and CI
  by_beat_pair
              the cross-validated methods per two-beat pairing, with the judge's majority share in it
  unseen_pair C-linear tested on a pairing it never saw: one model per pairing, trained on the pair rows of all
              other pairings (pairs only; each beat is still seen in other pairings). Pair majority is 0.5 by
              definition
  unseen_beat C-linear tested on pairs with a beat it never saw: one model per beat, trained on the rows (pairs
              and fits) without it. A pair holds two beats, so it is tested twice; acc is over (pair, held-out
              beat) instances, the CI still by session
  leave_one_engine_out
              C-linear trained on the other engine families' standard rows, tested on this family's: does what
              it learned carry over to an engine it never saw (the baselines on the same rows beside it)
  generate    play the written candidate or improvise (GENERATE_NEW)? On the judge's `fits` answers
              (bt_gen_<split>.jsonl, dataset.py). Per candidate: does the method call it playable as the judge
              did; per decision: should the moment be improvised (no written candidate fits). C-linear: its
              generate score, r(s, c) > r0(s); A and B (logged): the candidate's logged score above the logged
              score of GENERATE_NEW (sessions that ran that scorer only); "always play" never improvises. The
              hybrid the engine would run this round (C ranks the written candidates, B decides to improvise)
              is C's pairwise rows plus B's generate rows. C-linear is trained on pairs and fits jointly.

Writes $M1_DATA/eval_report.json and eval_report.md.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from engine.beats import GENERATE_NEW_ID

from .common import STAGE_FILES, data_dir, iter_jsonl
from .train.bt_linear import LinearReward, fit, fits_margin, pair_vectors, read_rows
from .train.features import FEATURE_SETS, a_score
from .train.splits import SPLITS, STANDARD, beat_holdouts, cv_groups, pairing_of

BOOT = 2000
#: the metadata fields `groups` breaks the cross-validated rows down by
GROUP_FIELDS = ("engine_family", "player_profile", "dm_policy", "scorer_model")

Pref = Callable[[dict[str, Any]], float | None]  # 1 = agrees with the judge, 0 = disagrees, 0.5 = tie, None = n/a


def _cmp(x: float | None, y: float | None) -> float | None:
    if x is None or y is None:
        return None
    return 1.0 if x > y else 0.5 if x == y else 0.0


def boot_ci(rows: Sequence[dict[str, Any]], hits: Sequence[float], seed: int = 0) -> tuple[float, float] | None:
    by: dict[str, list[float]] = defaultdict(list)
    for r, h in zip(rows, hits, strict=True):
        by[r["session"]].append(h)
    sessions = sorted(by)
    if len(sessions) < 2:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(BOOT):
        pick = [h for s in rng.choices(sessions, k=len(sessions)) for h in by[s]]
        means.append(sum(pick) / len(pick))
    means.sort()
    return round(means[int(0.025 * BOOT)], 3), round(means[int(0.975 * BOOT) - 1], 3)


def score_method(rows: Sequence[dict[str, Any]], f: Pref) -> dict[str, Any]:
    used, hits = [], []
    for r in rows:
        h = f(r)
        if h is not None:
            used.append(r)
            hits.append(h)
    if not hits:
        return {"n": 0, "acc": None, "ci95": None, "sessions": 0}
    return {"n": len(hits), "acc": round(sum(hits) / len(hits), 3), "ci95": boot_ci(used, hits),
            "sessions": len({r["session"] for r in used})}


beat_pair = pairing_of


def pair_majority(train: Sequence[dict[str, Any]]) -> Pref:
    """Prefer the beat that won this two-beat pairing most often in `train` (0.5 if unseen or tied)."""
    wins: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in train:
        wins[beat_pair(r)][r["meta"]["chosen_beat"]] += 1

    def f(r: dict[str, Any]) -> float:
        w = wins.get(beat_pair(r))
        if not w:
            return 0.5
        mine, other = w[r["meta"]["chosen_beat"]], w[r["meta"]["rejected_beat"]]
        return 1.0 if mine > other else 0.5 if mine == other else 0.0
    return f


def majority_cv_hits(rows: Sequence[dict[str, Any]], by: str) -> list[float]:
    hits = [0.5] * len(rows)
    for ix in cv_groups(rows, by).values():
        held = set(ix)
        f = pair_majority([x for i, x in enumerate(rows) if i not in held])
        for i in ix:
            hits[i] = f(rows[i])
    return hits


def methods(packets: dict[str, dict[str, Any]], model: LinearReward | None,
            train: Sequence[dict[str, Any]] = ()) -> dict[str, Pref]:
    def dm(r: dict[str, Any], key: str) -> tuple[Any, Any]:
        d = packets[r["meta"]["dp_id"]]["dm"]
        return d[r["meta"]["chosen_beat"]], d[r["meta"]["rejected_beat"]]

    out: dict[str, Pref] = {
        "random": lambda r: 0.5,
        "A": lambda r: _cmp(a_score(r["chosen_feat"]), a_score(r["rejected_feat"])),
        "B (logged)": lambda r: _cmp(*(c["scores"].get("B") for c in dm(r, "B"))),
        "DM prob": lambda r: _cmp(*(c["probability"] for c in dm(r, "p"))),
        "spine": lambda r: _cmp(r["chosen_feat"]["is_spine"], r["rejected_feat"]["is_spine"]),
    }
    if train:
        out["pair majority"] = pair_majority(train)
    if model is not None:
        out["C-linear"] = lambda r: _cmp(*(model.raw(v) for v in pair_vectors(r)))
    return out


def holdout_hits(rows: Sequence[dict[str, Any]], gen: Sequence[dict[str, Any]], groups_p: dict[str, list[int]],
                 groups_g: dict[str, list[int]], **fit_kw: Any) -> tuple[dict[str, list[float]], list[float | None]]:
    """One C-linear per group, trained on the rows outside it (pairs and fits), scoring the rows inside it.
    Returns (group -> hits of its pair rows, fits margins by gen index)."""
    hits: dict[str, list[float]] = {}
    margins: list[float | None] = [None] * len(gen)
    for name in sorted(set(groups_p) | set(groups_g)):
        held_p, held_g = set(groups_p.get(name, ())), set(groups_g.get(name, ()))
        train = [x for i, x in enumerate(rows) if i not in held_p]
        train_g = [x for i, x in enumerate(gen) if i not in held_g]
        if not train and not train_g:
            continue
        m = fit(train, gen_rows=train_g, **fit_kw)
        hits[name] = [_cmp(*(m.raw(v) for v in pair_vectors(rows[i]))) for i in groups_p.get(name, ())]
        for i in held_g:
            margins[i] = fits_margin(m, gen[i])
    return hits, margins


def cv_hits(rows: Sequence[dict[str, Any]], by: str = "fold", gen: Sequence[dict[str, Any]] = (),
            **fit_kw: Any) -> tuple[list[float], list[float | None]]:
    """Cross-validated C-linear: every pair row and every generate row is scored by a model trained without its
    group (splits.cv_groups; a session's pairs and fits rows share the group). Returns (pair hits, fits margins)."""
    pg = cv_groups(rows, by)
    by_group_hits, margins = holdout_hits(rows, gen, pg, cv_groups(gen, by), **fit_kw)
    hits: list[float] = [0.5] * len(rows)
    for name, ix in pg.items():
        for i, h in zip(ix, by_group_hits.get(name, [0.5] * len(ix)), strict=True):
            hits[i] = h
    return hits, margins


def unseen_pair_hits(rows: Sequence[dict[str, Any]], **fit_kw: Any) -> list[float]:
    """Each row scored by a C-linear trained on the pair rows of the other two-beat pairings."""
    groups = cv_groups(rows, "pairing")
    by, _ = holdout_hits(rows, (), groups, {}, **fit_kw)
    hits = [0.5] * len(rows)
    for name, ix in groups.items():
        for i, h in zip(ix, by[name], strict=True):
            hits[i] = h
    return hits


def unseen_beat(rows: Sequence[dict[str, Any]], gen: Sequence[dict[str, Any]], **fit_kw: Any
                ) -> tuple[list[dict[str, Any]], list[float], dict[str, list[int]]]:
    """(pair, held-out beat) instances: the pair rows, C-linear hits from a model that never saw that beat (neither
    in pairs nor in fits rows), and beat -> instance indices."""
    gp = beat_holdouts(rows)
    gg = {b: ix for b, ix in beat_holdouts(gen).items() if b in gp}
    by, _ = holdout_hits(rows, gen, gp, gg, **fit_kw)
    inst, hits, per = [], [], {}
    for b, ix in sorted(gp.items()):
        per[b] = list(range(len(inst), len(inst) + len(ix)))
        inst += [rows[i] for i in ix]
        hits += by.get(b, [0.5] * len(ix))
    return inst, hits, per


Fits = Callable[[dict[str, Any]], bool | None]  # predicted "play it" for a generate row, None = n/a


def gen_methods(packets: dict[str, dict[str, Any]]) -> dict[str, Fits]:
    def logged(scorer: str) -> Fits:
        def f(r: dict[str, Any]) -> bool | None:
            dm = packets[r["dp_id"]]["dm"]
            c, g = dm[r["beat"]]["scores"].get(scorer), (dm.get(GENERATE_NEW_ID) or {}).get("scores", {}).get(scorer)
            return None if c is None or g is None else c > g
        return f

    return {"always play": lambda r: True, "A (logged)": logged("A"), "B (logged)": logged("B")}


def score_fits(rows: Sequence[dict[str, Any]], preds: Sequence[bool | None]) -> dict[str, Any]:
    """Candidates: accuracy, balanced accuracy (mean of the recall on fits and on not-fits), how often the
    method says improvise against how often the judge did."""
    used = [(r, p) for r, p in zip(rows, preds, strict=True) if p is not None]
    if not used:
        return {"n": 0, "acc": None, "ci95": None, "sessions": 0}
    hits = [1.0 if p == r["fits"] else 0.0 for r, p in used]
    rec = [sum(1 for r, p in used if r["fits"] == y and p == y) / max(1, sum(1 for r, _ in used if r["fits"] == y)) for y in (True, False)]
    return {"n": len(used), "acc": round(sum(hits) / len(hits), 3), "ci95": boot_ci([r for r, _ in used], hits),
            "sessions": len({r["session"] for r, _ in used}), "balanced_acc": round(sum(rec) / 2, 3),
            "says_improvise": round(sum(1 for _, p in used if not p) / len(used), 3),
            "judge_improvise": round(sum(1 for r, _ in used if not r["fits"]) / len(used), 3)}


def score_decisions(rows: Sequence[dict[str, Any]], preds: Sequence[bool | None]) -> dict[str, Any]:
    """Decisions whose every written candidate has a fits row: improvise when none fits (judge) / none is
    called playable (method)."""
    by: dict[str, list[tuple[dict[str, Any], bool | None]]] = defaultdict(list)
    for r, p in zip(rows, preds, strict=True):
        by[r["dp_id"]].append((r, p))
    dec = [({"session": v[0][0]["session"], "fits": any(r["fits"] for r, _ in v)}, any(p for _, p in v))
           for v in by.values() if len(v) == v[0][0]["meta"]["n_written"] and all(p is not None for _, p in v)]
    return score_fits([d for d, _ in dec], [p for _, p in dec])


def generate_report(gen: dict[str, list[dict[str, Any]]], packets: dict[str, dict[str, Any]], model: LinearReward | None,
                    cv: tuple[list[dict[str, Any]], list[float | None]] | None) -> dict[str, Any]:
    meths = gen_methods(packets)
    out: dict[str, Any] = {}

    def block(rows: list[dict[str, Any]], c_preds: list[bool | None] | None, c_name: str) -> dict[str, Any]:
        preds = {name: [f(r) for r in rows] for name, f in meths.items()}
        if c_preds is not None:
            preds[c_name] = c_preds
        return {"candidates": {k: score_fits(rows, v) for k, v in preds.items()},
                "decisions": {k: score_decisions(rows, v) for k, v in preds.items()}}

    for split, rows in gen.items():
        if rows:
            c = None
            if model is not None and model.gen is not None and split != "train":
                c = [m > 0 if (m := fits_margin(model, r)) is not None else None for r in rows]
            out[split] = block(rows, c, "C-linear")
    if cv is not None and cv[0]:
        rows, margins = cv
        out["standard_cv"] = block(rows, [None if m is None else m > 0 for m in margins], "C-linear CV")
    return out


def paired_diff(rows: Sequence[dict[str, Any]], h1: Sequence[float], h2: Sequence[float], seed: int = 0) -> dict[str, Any]:
    """Mean of h1 - h2 on the same rows, 95 % CI by session bootstrap (the two methods share every resample)."""
    d = [a - b for a, b in zip(h1, h2, strict=True)]
    return {"n": len(d), "diff": round(sum(d) / len(d), 3) if d else None, "ci95": boot_ci(rows, d, seed) if d else None}


def situational(rows: Sequence[dict[str, Any]], c: Sequence[float], maj: Sequence[float]) -> dict[str, Any]:
    """Does C read the situation? Its gain over pair majority on the same CV rows, overall and within the
    largest pairing (where the beats are fixed, so only the situation can separate the judge's answers)."""
    groups = cv_groups(rows, "pairing")
    top, ix = max(groups.items(), key=lambda kv: len(kv[1]))
    sub = [rows[i] for i in ix]
    return {"gain_over_pair_majority": paired_diff(rows, c, maj),
            "largest_pairing": {"pairing": top, "n": len(ix),
                                "C": score_hits(sub, [c[i] for i in ix]), "pair majority": score_hits(sub, [maj[i] for i in ix]),
                                "gain": paired_diff(sub, [c[i] for i in ix], [maj[i] for i in ix])}}


def score_hits(rows: Sequence[dict[str, Any]], hits: Sequence[float]) -> dict[str, Any]:
    return {"n": len(hits), "acc": round(sum(hits) / len(hits), 3) if hits else None,
            "ci95": boot_ci(rows, hits) if hits else None, "sessions": len({r["session"] for r in rows})}


def by_group(rows: Sequence[dict[str, Any]], meths: dict[str, Pref], cv: dict[str, Sequence[float]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in GROUP_FIELDS:
        idx: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(rows):
            idx[str(r["meta"].get(field))].append(i)
        out[field] = {}
        for value, ix in sorted(idx.items()):
            sub = [rows[i] for i in ix]
            out[field][value] = {**{name: score_method(sub, f) for name, f in meths.items() if name not in CV_REPLACED},
                                 **{name: score_hits(sub, [h[i] for i in ix]) for name, h in cv.items()}}
    return out


def by_pair(rows: Sequence[dict[str, Any]], meths: dict[str, Pref], cv: dict[str, Sequence[float]]) -> dict[str, Any]:
    idx: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        idx[" vs ".join(beat_pair(r))].append(i)
    out: dict[str, Any] = {}
    for key, ix in sorted(idx.items(), key=lambda kv: -len(kv[1])):
        sub = [rows[i] for i in ix]
        top = Counter(r["meta"]["chosen_beat"] for r in sub).most_common(1)[0]
        out[key] = {"n": len(ix), "judge_majority": top[0], "judge_majority_share": round(top[1] / len(ix), 3),
                    "acc": {**{name: score_method(sub, meths[name])["acc"] for name in ("A",) if name in meths},
                            **{name: score_hits(sub, [h[i] for i in ix])["acc"] for name, h in cv.items()}}}
    return out


#: fixed-split methods that the cross-validated sections replace by their CV version
CV_REPLACED = ("C-linear", "pair majority")


def run(*, model_path: Path | None = None, out_dir: Path | None = None, l2: float = 1.0, epochs: int = 2000,
        cv_by: str = "fold", features: str = "full") -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    rows = {s: read_rows(out_dir, s) for s in SPLITS}
    gen = {s: read_rows(out_dir, f"gen_{s}") for s in SPLITS}
    sources = sorted({r["label_source"] for rs in rows.values() for r in rs})
    if model_path is not None:
        model = LinearReward.load(model_path)
    elif rows["train"] or gen["train"]:
        model = fit(rows["train"], l2=l2, epochs=epochs, gen_rows=gen["train"], features=features)
    else:
        model = None
    meths = methods(packets, model, rows["train"])
    kw: dict[str, Any] = {"l2": l2, "epochs": epochs, "features": features}
    report: dict[str, Any] = {"label_source": sources, "features": features, "rows": {s: len(r) for s, r in rows.items()}, "splits": {}}
    for s, rs in rows.items():
        report["splits"][s] = {name: score_method(rs, f) for name, f in meths.items()}
    standard = [r for s in STANDARD for r in rows[s]]
    standard_gen = [r for s in STANDARD for r in gen[s]]
    report["gen_rows"] = {s: len(r) for s, r in gen.items()}
    cv_gen = None
    if len(cv_groups(standard, cv_by)) >= 2:
        hits, margins = cv_hits(standard, cv_by, standard_gen, **kw)
        cv_gen = (standard_gen, margins)
        cv = {"pair majority CV": majority_cv_hits(standard, cv_by), "C-linear CV": hits}
        report["cv_by"] = cv_by
        report["splits"]["standard_cv"] = {
            **{name: score_method(standard, f) for name, f in meths.items() if name not in CV_REPLACED},
            **{name: score_hits(standard, h) for name, h in cv.items()},
        }
        report["groups"] = by_group(standard, meths, cv)
        report["situational"] = situational(standard, hits, cv["pair majority CV"])
        report["by_beat_pair"] = by_pair(standard, meths, cv)
        base = {name: score_method(standard, f) for name, f in meths.items() if name not in CV_REPLACED}
        report["unseen_pair"] = {**base, "pair majority (unseen = 0.5)": score_hits(standard, [0.5] * len(standard)),
                                 "C-linear (unseen pairing)": score_hits(standard, unseen_pair_hits(standard, **kw))}
        inst, ub_hits, per_beat = unseen_beat(standard, standard_gen, **kw)
        report["unseen_beat"] = {
            "overall": {**{name: score_method(inst, f) for name, f in meths.items() if name not in CV_REPLACED},
                        "C-linear (unseen beat)": score_hits(inst, ub_hits)},
            "per_beat": {b: {"A": score_method([inst[i] for i in ix], meths["A"]),
                             "C-linear (unseen beat)": score_hits([inst[i] for i in ix], [ub_hits[i] for i in ix])}
                         for b, ix in per_beat.items()}}
    engines = cv_groups(standard, "engine")
    if len(engines) >= 2:
        loeo, _ = cv_hits(standard, "engine", standard_gen, **kw)
        maj = majority_cv_hits(standard, "engine")
        report["leave_one_engine_out"] = {}
        for fam, ix in engines.items():
            sub = [standard[i] for i in ix]
            report["leave_one_engine_out"][fam] = {
                **{name: score_method(sub, f) for name, f in meths.items() if name not in CV_REPLACED},
                "pair majority (other engines)": score_hits(sub, [maj[i] for i in ix]),
                "C-linear (other engines)": score_hits(sub, [loeo[i] for i in ix])}
    if any(gen.values()):
        report["generate"] = generate_report(gen, packets, model, cv_gen)
    ds = out_dir / "dataset_report.json"
    if ds.exists():
        d = json.loads(ds.read_text(encoding="utf-8"))
        report["judge"] = {"verdicts": d.get("verdicts"), "position_bias_first_shown": d.get("position_bias_first_shown")}
    (out_dir / "eval_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (out_dir / "eval_report.md").write_text(to_markdown(report), encoding="utf-8")
    return report


def ablation(*, out_dir: Path | None = None, sets: Sequence[str] = tuple(FEATURE_SETS), l2: float = 1.0,
             epochs: int = 2000, cv_by: str = "fold") -> dict[str, Any]:
    """C-linear per feature set (features.FEATURE_SETS), on the standard rows: fold CV, its gain over pair
    majority (overall and in the largest pairing), unseen pairing, unseen beat, and the generate decision.
    Writes eval_ablation.json / .md; the test split is not looked at separately (EVAL_PROTOCOL.md)."""
    out_dir = out_dir or data_dir()
    standard = [r for s in STANDARD for r in read_rows(out_dir, s)]
    standard_gen = [r for s in STANDARD for r in read_rows(out_dir, f"gen_{s}")]
    maj = majority_cv_hits(standard, cv_by)
    out: dict[str, Any] = {"cv_by": cv_by, "rows": len(standard), "gen_rows": len(standard_gen),
                           "pair majority CV": score_hits(standard, maj), "sets": {}}
    for name in sets:
        kw = {"l2": l2, "epochs": epochs, "features": name}
        hits, margins = cv_hits(standard, cv_by, standard_gen, **kw)
        inst, ub, _ = unseen_beat(standard, standard_gen, **kw)
        out["sets"][name] = {
            "n_features": len(FEATURE_SETS[name]),
            "cv": score_hits(standard, hits),
            "situational": situational(standard, hits, maj),
            "unseen_pairing": score_hits(standard, unseen_pair_hits(standard, **kw)),
            "unseen_beat": score_hits(inst, ub),
            "generate_decisions": score_decisions(standard_gen, [None if m is None else m > 0 for m in margins]),
        }
        print(json.dumps({"set": name, "cv": out["sets"][name]["cv"]["acc"]}), flush=True)
    (out_dir / "eval_ablation.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    (out_dir / "eval_ablation.md").write_text(ablation_markdown(out), encoding="utf-8")
    return out


LORA_FILES = {"fold": "predictions_cv.jsonl", "pairing": "predictions_cv_pairing.jsonl", "beat": "predictions_cv_beat.jsonl"}


def lora_report(runs: Path, *, out_dir: Path | None = None, cv_by: str = "fold", clinear: bool = False,
                l2: float = 1.0, epochs: int = 2000) -> dict[str, Any]:
    """C-LoRA cross-validation results (lora_rm --cv, from CARC / a laptop / Colab) on the protocol's metrics, per
    run family (<name>_s<seed> dirs): per seed, mean and sd over seeds, and the seed ensemble (mean reward margin).
    fold: accuracy, gain over pair majority (paired bootstrap), largest pairing; pairing / beat: accuracy and the
    paired difference against A on the same rows (beat: also per held-out beat). clinear=True also trains C-linear
    on the same unseen pairing / unseen beat hold-outs and adds the paired difference against it.
    Writes <runs>/lora_report.json / .md."""
    import re
    import statistics

    out_dir = out_dir or data_dir()
    standard = [r for s in STANDARD for r in read_rows(out_dir, s)]
    a_pref = methods({}, None)["A"]
    maj = majority_cv_hits(standard, cv_by)
    lin: dict[str, dict[tuple[str | None, str], float]] = {}
    if clinear:
        kw = {"l2": l2, "epochs": epochs}
        lin["pairing"] = {(None, r["pair_id"]): h for r, h in zip(standard, unseen_pair_hits(standard, **kw), strict=True)}
        gen = [r for s in STANDARD for r in read_rows(out_dir, f"gen_{s}")]
        inst_l, hits_l, per_l = unseen_beat(standard, gen, **kw)
        lin["beat"] = {(b, inst_l[i]["pair_id"]): hits_l[i] for b, ix in per_l.items() for i in ix}
    fams: dict[str, list[Path]] = defaultdict(list)
    for d in sorted(p for p in runs.iterdir() if p.is_dir()):
        m = re.fullmatch(r"(.+)_s(\d+)", d.name)
        if m and any((d / f).exists() for f in LORA_FILES.values()):
            fams[m.group(1)].append(d)
    report: dict[str, Any] = {"runs": str(runs), "rows": len(standard), "families": {}}

    def hits_of(margins: list[float | None]) -> list[float]:
        return [0.5 if m is None or m == 0 else 1.0 if m > 0 else 0.0 for m in margins]

    for fam, dirs in fams.items():
        res: dict[str, Any] = {"seeds": [d.name for d in dirs]}
        for by, fname in LORA_FILES.items():
            per_seed: list[list[float | None]] = []
            inst: list[dict[str, Any]] = []
            for d in dirs:
                f = d / fname
                if not f.exists():
                    continue
                preds = {(p.get("group") if by == "beat" else None, p["pair_id"]): p["r_chosen"] - p["r_rejected"]
                         for p in iter_jsonl(f)}
                if by == "beat":
                    hold = beat_holdouts(standard)
                    keys = [(b, standard[i]["pair_id"]) for b, ix in hold.items() for i in ix]
                    inst = [standard[i] for _, ix in hold.items() for i in ix]
                else:
                    keys = [(None, r["pair_id"]) for r in standard]
                    inst = standard
                per_seed.append([preds.get(k) for k in keys])
            if not per_seed:
                continue
            accs = [score_hits(inst, hits_of(m))["acc"] for m in per_seed]
            ens = [None if any(m[i] is None for m in per_seed) else sum(m[i] for m in per_seed) for i in range(len(inst))]
            blk: dict[str, Any] = {"seeds": len(per_seed), "acc_per_seed": accs,
                                   "acc_mean": round(statistics.mean(accs), 3),
                                   "acc_sd": round(statistics.stdev(accs), 3) if len(accs) > 1 else None,
                                   "ensemble": score_hits(inst, hits_of(ens)),
                                   "missing": sum(1 for x in ens if x is None),
                                   "A same rows": score_method(inst, a_pref)}
            eh = hits_of(ens)
            if by == "fold":
                blk["situational_ensemble"] = situational(standard, eh, maj)
                blk["gain_per_seed"] = [paired_diff(standard, hits_of(m), maj)["diff"] for m in per_seed]
            else:
                ah = [0.5 if (h := a_pref(r)) is None else h for r in inst]
                blk["vs A (ensemble)"] = paired_diff(inst, eh, ah)
                if by in lin:
                    lh = [lin[by].get(k, 0.5) for k in keys]
                    blk["C-linear same rows"] = score_hits(inst, lh)
                    blk["vs C-linear (ensemble)"] = paired_diff(inst, eh, lh)
                if by == "beat":
                    per: dict[str, Any] = {}
                    for b in sorted({k[0] for k in keys if k[0]}):
                        ix = [i for i, k in enumerate(keys) if k[0] == b]
                        sub = [inst[i] for i in ix]
                        per[b] = {"n": len(ix), "C-LoRA": score_hits(sub, [eh[i] for i in ix])["acc"],
                                  "A": score_hits(sub, [ah[i] for i in ix])["acc"]}
                        if by in lin:
                            per[b]["C-linear"] = score_hits(sub, [lh[i] for i in ix])["acc"]
                    blk["per_beat"] = per
            res[by] = blk
        report["families"][fam] = res
    report["pair majority CV"] = score_hits(standard, maj)
    (runs / "lora_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (runs / "lora_report.md").write_text(lora_markdown(report), encoding="utf-8")
    return report


def lora_markdown(rep: dict[str, Any]) -> str:
    pm = rep["pair majority CV"]
    lines = [f"# C-LoRA cross-validation ({rep['runs']})", "",
             f"pair majority CV (fold): {_acc(pm)} ({_ci(pm)}), n {pm['n']}", ""]
    for fam, res in rep["families"].items():
        lines += [f"## {fam} (seeds: {', '.join(res['seeds'])})", "",
                  "| hold-out | seeds | acc mean (sd) | ensemble acc (95% CI) | A on the same rows | missing |",
                  "|---|---|---|---|---|---|"]
        for by in LORA_FILES:
            b = res.get(by)
            if b:
                lines.append(f"| {by} | {b['seeds']} | {b['acc_mean']} ({b['acc_sd']}) | {_acc(b['ensemble'])} "
                             f"({_ci(b['ensemble'])}) | {_acc(b['A same rows'])} | {b['missing']} |")
        f = res.get("fold")
        if f:
            g, lp = f["situational_ensemble"]["gain_over_pair_majority"], f["situational_ensemble"]["largest_pairing"]
            lines += ["", f"- gain over pair majority (ensemble): {g['diff']} ({_ci(g)}); per seed: {f['gain_per_seed']}",
                      f"- largest pairing {lp['pairing']}: C-LoRA {_acc(lp['C'])}, pair majority {_acc(lp['pair majority'])}, "
                      f"gain {lp['gain']['diff']} ({_ci(lp['gain'])})"]
        for by in ("pairing", "beat"):
            b = res.get(by)
            if not b:
                continue
            va = b["vs A (ensemble)"]
            line = f"- unseen {by} (ensemble): vs A {va['diff']} ({_ci(va)})"
            if "vs C-linear (ensemble)" in b:
                vl = b["vs C-linear (ensemble)"]
                line += f"; C-linear {_acc(b['C-linear same rows'])}, vs C-linear {vl['diff']} ({_ci(vl)})"
            lines.append(line)
        pb = (res.get("beat") or {}).get("per_beat")
        if pb:
            cols = [c for c in ("C-LoRA", "A", "C-linear") if c in next(iter(pb.values()))]
            lines += ["", "| held-out beat | n | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
            lines += [f"| {b} | {v['n']} | " + " | ".join(str(v[c]) for c in cols) + " |" for b, v in pb.items()]
        lines.append("")
    return "\n".join(lines) + "\n"


def ablation_markdown(out: dict[str, Any]) -> str:
    pm = out["pair majority CV"]
    lines = ["# C-linear feature-set ablation (standard rows, cross-validation by " + str(out["cv_by"]) + ")", "",
             f"pair majority CV: {_acc(pm)} ({_ci(pm)}), n {pm['n']}", "",
             "| features | n feat | CV acc | gain over pair majority (95% CI) | largest pairing: C / majority "
             "| unseen pairing | unseen beat | generate: balanced acc (decisions) |",
             "|---|---|---|---|---|---|---|---|"]
    for name, r in out["sets"].items():
        g, lp = r["situational"]["gain_over_pair_majority"], r["situational"]["largest_pairing"]
        lines.append(f"| {name} | {r['n_features']} | {_acc(r['cv'])} | {g['diff']} ({_ci(g)}) | "
                     f"{_acc(lp['C'])} / {_acc(lp['pair majority'])} (gain {lp['gain']['diff']}, {_ci(lp['gain'])}) | "
                     f"{_acc(r['unseen_pairing'])} | {_acc(r['unseen_beat'])} | {r['generate_decisions'].get('balanced_acc')} |")
    if out["sets"]:
        lines += ["", "largest pairing: " + next(iter(out["sets"].values()))["situational"]["largest_pairing"]["pairing"]]
    return "\n".join(lines) + "\n"


def to_markdown(report: dict[str, Any]) -> str:
    lines = [f"# M1 pairwise evaluation (labels: {', '.join(report['label_source']) or 'none'}; "
             f"C-linear features: {report.get('features', 'full')})", "",
             "Accuracy = share of pairs where the method prefers the judge's beat (tie = 0.5); 95 % CI by session bootstrap.", ""]
    for split, res in report["splits"].items():
        title = f"{split} (cross-validation by {report.get('cv_by')})" if split == "standard_cv" else split
        lines += _table(title, res)
    for field, values in (report.get("groups") or {}).items():
        lines += [f"## standard_cv by {field}", "", "| " + field + " | method | n | sessions | acc | 95% CI |",
                  "|---|---|---|---|---|---|"]
        for value, res in values.items():
            lines += [f"| {value} | {name} | {m['n']} | {m['sessions']} | {_acc(m)} | {_ci(m)} |" for name, m in res.items() if m["n"]]
        lines.append("")
    if report.get("situational"):
        st = report["situational"]
        g, lp = st["gain_over_pair_majority"], st["largest_pairing"]
        lines += ["## situational: C-linear CV minus pair majority CV (same rows, paired session bootstrap)", "",
                  f"- all standard rows: {g['diff']} ({_ci(g)}), n {g['n']}",
                  f"- largest pairing {lp['pairing']}: C {_acc(lp['C'])}, pair majority {_acc(lp['pair majority'])}, "
                  f"gain {lp['gain']['diff']} ({_ci(lp['gain'])}), n {lp['n']}", ""]
    if report.get("by_beat_pair"):
        names = list(next(iter(report["by_beat_pair"].values()))["acc"])
        lines += ["## standard_cv by beat pairing", "",
                  "| pairing | n | judge's majority (share) | " + " | ".join(names) + " |",
                  "|---|---|---|" + "---|" * len(names)]
        for key, v in report["by_beat_pair"].items():
            lines.append(f"| {key} | {v['n']} | {v['judge_majority']} ({v['judge_majority_share']}) | "
                         + " | ".join(str(v["acc"][n]) for n in names) + " |")
        lines.append("")
    if report.get("unseen_pair"):
        lines += _table("unseen pairing: each pairing held out in turn (standard rows)", report["unseen_pair"])
    if report.get("unseen_beat"):
        ub = report["unseen_beat"]
        lines += _table("unseen beat: each beat held out in turn, (pair, beat) instances", ub["overall"])
        lines += ["### unseen beat, per held-out beat", "", "| beat | n | A | C-linear (unseen beat) |", "|---|---|---|---|"]
        lines += [f"| {b} | {v['A']['n']} | {_acc(v['A'])} | {_acc(v['C-linear (unseen beat)'])} |" for b, v in ub["per_beat"].items()]
        lines.append("")
    for fam, res in (report.get("leave_one_engine_out") or {}).items():
        lines += _table(f"leave one engine out: tested on {fam}", res)
    for split, blocks in (report.get("generate") or {}).items():
        for level, res in blocks.items():
            lines += [f"## generate: {level}, {split}", "",
                      "| method | n | sessions | acc | 95% CI | balanced acc | says improvise | judge improvises |",
                      "|---|---|---|---|---|---|---|---|"]
            lines += [f"| {name} | {m['n']} | {m['sessions']} | {_acc(m)} | {_ci(m)} | {m.get('balanced_acc', '-')} | "
                      f"{m.get('says_improvise', '-')} | {m.get('judge_improvise', '-')} |" for name, m in res.items()]
            lines.append("")
    return "\n".join(lines)


def _acc(m: dict[str, Any]) -> str:
    return str(m["acc"]) if m.get("acc") is not None else "-"


def _ci(m: dict[str, Any]) -> str:
    return f"{m['ci95'][0]}-{m['ci95'][1]}" if m.get("ci95") else "-"


def _table(title: str, res: dict[str, Any]) -> list[str]:
    lines = [f"## {title}", "", "| method | n | sessions | acc | 95% CI |", "|---|---|---|---|---|"]
    lines += [f"| {name} | {m['n']} | {m['sessions']} | {_acc(m)} | {_ci(m)} |" for name, m in res.items()]
    return lines + [""]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", type=Path, help="a C-linear model.json; default: train one on bt_train.jsonl")
    ap.add_argument("--l2", type=float, default=1.0)
    ap.add_argument("--cv-by", choices=("fold", "session"), default="fold",
                    help="cross-validation groups: the 5 balanced folds (default) or leave one session out")
    ap.add_argument("--features", default="full", choices=sorted(FEATURE_SETS), help="C-linear feature set")
    ap.add_argument("--ablation", action="store_true",
                    help="instead: C-linear per feature set on the standard rows only (eval_ablation.md)")
    ap.add_argument("--lora", type=Path, metavar="RUNS",
                    help="instead: report C-LoRA cross-validation runs (<RUNS>/<name>_s<seed>/predictions_cv*.jsonl)")
    a = ap.parse_args()
    if a.lora:
        print(lora_markdown(lora_report(a.lora, cv_by=a.cv_by, clinear=True, l2=a.l2)))
        return 0
    if a.ablation:
        print(ablation_markdown(ablation(l2=a.l2, cv_by=a.cv_by)))
        return 0
    rep = run(model_path=a.model, l2=a.l2, cv_by=a.cv_by, features=a.features)
    print(to_markdown(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
