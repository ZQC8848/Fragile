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
  C-linear CV leave one session out over every standard row (train + dev + test), because the standard test
              split is tiny; each session's rows are scored by a model that never saw that session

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

from .common import STAGE_FILES, data_dir, iter_jsonl
from .train.bt_linear import LinearReward, fit, pair_vectors, read_rows
from .train.features import a_score

SPLITS = ("train", "dev", "test", "nonstandard_test")
BOOT = 2000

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


def loso(rows: Sequence[dict[str, Any]], **fit_kw: Any) -> list[float]:
    """Leave-one-session-out C-linear: every row is scored by a model trained without its session."""
    by_session: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        by_session[r["session"]].append(i)
    hits = [0.5] * len(rows)
    for s, idx in sorted(by_session.items()):
        train = [x for x in rows if x["session"] != s]
        if not train:
            continue
        m = fit(train, **fit_kw)  # one model per held-out session
        for i in idx:
            hits[i] = _cmp(*(m.raw(v) for v in pair_vectors(rows[i])))
    return hits


def run(*, model_path: Path | None = None, out_dir: Path | None = None, l2: float = 1.0, epochs: int = 2000) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    rows = {s: read_rows(out_dir, s) for s in SPLITS}
    sources = sorted({r["label_source"] for rs in rows.values() for r in rs})
    if model_path is not None:
        model = LinearReward.load(model_path)
    elif rows["train"]:
        model = fit(rows["train"], l2=l2, epochs=epochs)
    else:
        model = None
    meths = methods(packets, model)
    report: dict[str, Any] = {"label_source": sources, "rows": {s: len(r) for s, r in rows.items()}, "splits": {}}
    for s, rs in rows.items():
        report["splits"][s] = {name: score_method(rs, f) for name, f in meths.items()}
    standard = rows["train"] + rows["dev"] + rows["test"]
    if len({r["session"] for r in standard}) >= 2:
        hits = loso(standard, l2=l2, epochs=epochs)
        report["splits"]["standard_cv"] = {
            **{name: score_method(standard, f) for name, f in meths.items() if name != "C-linear"},
            "C-linear CV": {"n": len(hits), "acc": round(sum(hits) / len(hits), 3), "ci95": boot_ci(standard, hits),
                            "sessions": len({r["session"] for r in standard})},
        }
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
        lines += [f"## {split}", "", "| method | n | sessions | acc | 95% CI |", "|---|---|---|---|---|"]
        for name, m in res.items():
            ci = f"{m['ci95'][0]}-{m['ci95'][1]}" if m.get("ci95") else "-"
            lines.append(f"| {name} | {m['n']} | {m['sessions']} | {m['acc'] if m['acc'] is not None else '-'} | {ci} |")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", type=Path, help="a C-linear model.json; default: train one on bt_train.jsonl")
    ap.add_argument("--l2", type=float, default=1.0)
    a = ap.parse_args()
    rep = run(model_path=a.model, l2=a.l2)
    print(to_markdown(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
