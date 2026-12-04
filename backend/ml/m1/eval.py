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
  C-linear    trained on the standard train split (or the --model given)
  C-linear CV cross-validation over every standard row (train + dev + test): each row is scored by a model that
              never saw its session (--cv-by fold: the 5 folds of rounds.yaml, default; session: leave one out)

Also reported, on the cross-validated standard rows:
  groups      every method per engine family, player, DM policy and logged scorer model (B's model differs by
              engine). Small groups are descriptive only: read their n and CI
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
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from engine.beats import GENERATE_NEW_ID

from .common import STAGE_FILES, data_dir, iter_jsonl
from .train.bt_linear import LinearReward, fit, fits_margin, pair_vectors, read_rows
from .train.features import a_score
from .train.splits import SPLITS, STANDARD, cv_groups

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


def methods(packets: dict[str, dict[str, Any]], model: LinearReward | None) -> dict[str, Pref]:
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
    if model is not None:
        out["C-linear"] = lambda r: _cmp(*(model.raw(v) for v in pair_vectors(r)))
    return out


def cv_hits(rows: Sequence[dict[str, Any]], by: str = "fold", gen: Sequence[dict[str, Any]] = (),
            **fit_kw: Any) -> tuple[list[float], list[float | None]]:
    """Cross-validated C-linear: every pair row and every generate row is scored by a model trained without its
    group (splits.cv_groups; a session's pairs and fits rows share the group). Returns (pair hits, fits margins)."""
    hits: list[float] = [0.5] * len(rows)
    margins: list[float | None] = [None] * len(gen)
    pg, gg = cv_groups(rows, by), cv_groups(gen, by)
    for name in sorted(set(pg) | set(gg)):
        held_p, held_g = set(pg.get(name, ())), set(gg.get(name, ()))
        train = [x for i, x in enumerate(rows) if i not in held_p]
        train_g = [x for i, x in enumerate(gen) if i not in held_g]
        if not train and not train_g:
            continue
        m = fit(train, gen_rows=train_g, **fit_kw)  # one model per held-out group
        for i in held_p:
            hits[i] = _cmp(*(m.raw(v) for v in pair_vectors(rows[i])))
        for i in held_g:
            margins[i] = fits_margin(m, gen[i])
    return hits, margins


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


def score_hits(rows: Sequence[dict[str, Any]], hits: Sequence[float]) -> dict[str, Any]:
    return {"n": len(hits), "acc": round(sum(hits) / len(hits), 3) if hits else None,
            "ci95": boot_ci(rows, hits) if hits else None, "sessions": len({r["session"] for r in rows})}


def by_group(rows: Sequence[dict[str, Any]], meths: dict[str, Pref], cv: Sequence[float]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in GROUP_FIELDS:
        idx: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(rows):
            idx[str(r["meta"].get(field))].append(i)
        out[field] = {}
        for value, ix in sorted(idx.items()):
            sub = [rows[i] for i in ix]
            out[field][value] = {**{name: score_method(sub, f) for name, f in meths.items() if name != "C-linear"},
                                 "C-linear CV": score_hits(sub, [cv[i] for i in ix])}
    return out


def run(*, model_path: Path | None = None, out_dir: Path | None = None, l2: float = 1.0, epochs: int = 2000,
        cv_by: str = "fold") -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    rows = {s: read_rows(out_dir, s) for s in SPLITS}
    gen = {s: read_rows(out_dir, f"gen_{s}") for s in SPLITS}
    sources = sorted({r["label_source"] for rs in rows.values() for r in rs})
    if model_path is not None:
        model = LinearReward.load(model_path)
    elif rows["train"] or gen["train"]:
        model = fit(rows["train"], l2=l2, epochs=epochs, gen_rows=gen["train"])
    else:
        model = None
    meths = methods(packets, model)
    report: dict[str, Any] = {"label_source": sources, "rows": {s: len(r) for s, r in rows.items()}, "splits": {}}
    for s, rs in rows.items():
        report["splits"][s] = {name: score_method(rs, f) for name, f in meths.items()}
    standard = [r for s in STANDARD for r in rows[s]]
    standard_gen = [r for s in STANDARD for r in gen[s]]
    report["gen_rows"] = {s: len(r) for s, r in gen.items()}
    cv_gen = None
    if len(cv_groups(standard, cv_by)) >= 2:
        hits, margins = cv_hits(standard, cv_by, standard_gen, l2=l2, epochs=epochs)
        cv_gen = (standard_gen, margins)
        report["cv_by"] = cv_by
        report["splits"]["standard_cv"] = {
            **{name: score_method(standard, f) for name, f in meths.items() if name != "C-linear"},
            "C-linear CV": score_hits(standard, hits),
        }
        report["groups"] = by_group(standard, meths, hits)
    engines = cv_groups(standard, "engine")
    if len(engines) >= 2:
        loeo, _ = cv_hits(standard, "engine", standard_gen, l2=l2, epochs=epochs)
        report["leave_one_engine_out"] = {}
        for fam, ix in engines.items():
            sub = [standard[i] for i in ix]
            report["leave_one_engine_out"][fam] = {
                **{name: score_method(sub, f) for name, f in meths.items() if name != "C-linear"},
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


def to_markdown(report: dict[str, Any]) -> str:
    lines = [f"# M1 pairwise evaluation (labels: {', '.join(report['label_source']) or 'none'})", "",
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
    a = ap.parse_args()
    rep = run(model_path=a.model, l2=a.l2, cv_by=a.cv_by)
    print(to_markdown(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
