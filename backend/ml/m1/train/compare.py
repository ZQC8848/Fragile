"""Put the trained runs next to the baselines of eval_report.json, on the same pairs and with the same session
bootstrap (ml/m1/eval.py). Needs torch only for --mlp-cv.

    python -m ml.m1.train.compare --runs ~/fragile_m1_data/runs_local [--mlp-cv]

The standard_cv column of a run family comes from predictions_cv.jsonl in its seed dirs (lora_rm --cv --out
<the same dir>), of c_mlp from --mlp-cv.

For every run family (<runs>/c_mlp_s*, <runs>/c_lora_s*, ...) it reads predictions.jsonl of each seed and reports,
per split: the mean accuracy over seeds, its range, and the 95 % CI of the seed-averaged reward. --mlp-cv adds
C-MLP cross-validated on the standard rows with the groups eval.py used (eval_report.json `cv_by`: the 5 folds
by default), comparable with "C-linear CV" (one model per held-out group and seed). Writes <runs>/compare.json and compare.md.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ml.m1.common import data_dir, read_jsonl
from ml.m1.eval import _cmp, boot_ci

from .bt_linear import read_rows
from .splits import SPLITS, STANDARD, cv_groups


def families(runs: Path) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = defaultdict(list)
    for d in sorted(runs.iterdir()):
        m = re.fullmatch(r"(.+)_s(\d+)", d.name)
        if m and (d / "predictions.jsonl").exists():
            out[m.group(1)].append(d)
    return dict(out)


def score(rows: list[dict], preds: list[dict[str, tuple[float, float]]]) -> dict[str, Any] | None:
    rows = [r for r in rows if all(r["pair_id"] in p for p in preds)]
    if not rows:
        return None
    per_seed = [sum(_cmp(*p[r["pair_id"]]) for r in rows) / len(rows) for p in preds]
    mean_r = [_cmp(*(sum(p[r["pair_id"]][k] for p in preds) / len(preds) for k in (0, 1))) for r in rows]
    return {"n": len(rows), "acc": round(sum(per_seed) / len(per_seed), 3),
            "seed_range": [round(min(per_seed), 3), round(max(per_seed), 3)],
            "ensemble_acc": round(sum(mean_r) / len(mean_r), 3), "ci95": boot_ci(rows, mean_r)}


def mlp_cv(rows: list[dict], seeds: list[int], cv_by: str = "fold") -> dict[str, Any]:
    import torch

    from .bt_mlp import fit_mlp, tensors

    groups = cv_groups(rows, cv_by)
    per_seed = []
    for seed in seeds:
        hits = []
        for idx in groups.values():
            held = set(idx)
            test = [rows[i] for i in idx]
            model, _ = fit_mlp([r for i, r in enumerate(rows) if i not in held], seed=seed)
            with torch.no_grad():
                a, b = (model(t).tolist() for t in tensors(test))
            hits += [(r, _cmp(x, y)) for r, x, y in zip(test, a, b, strict=True)]
        per_seed.append(hits)
    accs = [sum(h for _, h in hs) / len(hs) for hs in per_seed]
    first = per_seed[0]
    return {"n": len(first), "acc": round(sum(accs) / len(accs), 3), "seed_range": [round(min(accs), 3), round(max(accs), 3)],
            "ci95_seed0": boot_ci([r for r, _ in first], [h for _, h in first]),
            "sessions": len({r["session"] for r in rows}), "cv_by": cv_by, "groups": len(groups)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--mlp-cv", action="store_true")
    a = ap.parse_args()
    data = a.data or data_dir()
    rows = {s: read_rows(data, s) for s in SPLITS}
    base = json.loads((data / "eval_report.json").read_text(encoding="utf-8"))
    out: dict[str, Any] = {"baselines": base["splits"], "runs": {}}
    for fam, dirs in families(a.runs).items():
        preds = [{p["pair_id"]: (p["r_chosen"], p["r_rejected"]) for p in read_jsonl(d / "predictions.jsonl")} for d in dirs]
        out["runs"][fam] = {"seeds": [d.name for d in dirs], **{s: score(rows[s], preds) for s in SPLITS}}
        if all((d / "predictions_cv.jsonl").exists() for d in dirs):  # lora_rm --cv into the same run dirs
            cv = [{p["pair_id"]: (p["r_chosen"], p["r_rejected"]) for p in read_jsonl(d / "predictions_cv.jsonl")} for d in dirs]
            out["runs"][fam]["standard_cv"] = score([r for s in STANDARD for r in rows[s]], cv)
        meta = json.loads((dirs[0] / "metrics.json").read_text(encoding="utf-8"))
        out["runs"][fam]["meta"] = {k: meta.get(k) for k in ("base", "device", "bf16", "max_len", "max_gpu_mem_gb", "trainable_params")
                                    if k in meta}
    if a.mlp_cv:
        out["mlp_cv"] = mlp_cv([r for s in STANDARD for r in rows[s]], seeds=[0, 1, 2], cv_by=base.get("cv_by") or "fold")
    (a.runs / "compare.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    (a.runs / "compare.md").write_text(to_markdown(out), encoding="utf-8")
    print(to_markdown(out))
    return 0


def _fmt(x: dict[str, Any] | None) -> str:
    if not x or x.get("acc") is None:
        return "–"
    ci = x.get("ci95") or x.get("ci95_seed0")
    return f"{x['acc']:.3f}" + (f" [{ci[0]:.2f}–{ci[1]:.2f}]" if ci else "") + f" (n={x['n']})"


def to_markdown(out: dict[str, Any]) -> str:
    cols = ("dev", "test", "legacy", "nonstandard_test", "standard_cv")
    lines = ["| method | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for name in ("random", "A", "B (logged)", "DM prob", "spine", "C-linear"):
        cells = []
        for c in cols:
            sp = out["baselines"].get(c, {})
            cells.append(_fmt(sp.get("C-linear CV" if (c == "standard_cv" and name == "C-linear") else name)))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    for fam, r in out["runs"].items():
        cv = _fmt(r.get("standard_cv") or (out.get("mlp_cv") if fam == "c_mlp" else None))
        lines.append(f"| {fam} ({len(r['seeds'])} seeds) | " + " | ".join(_fmt(r.get(c)) for c in cols[:-1]) + f" | {cv} |")
    lines += ["", "Runs: mean accuracy over seeds; CI = session bootstrap of the seed-averaged reward. Train accuracy:"]
    lines += [f"- {fam}: train {_fmt(r.get('train'))}, seed range per split "
              + ", ".join(f"{s} {r[s]['seed_range']}" for s in SPLITS if r.get(s)) + f"; {r.get('meta')}"
              for fam, r in out["runs"].items()]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
