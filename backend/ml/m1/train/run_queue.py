"""Run C-LoRA cross-validation groups one after another on a single GPU (a laptop, Colab), resumable.

Each job is <cv-by>:<seeds>, e.g. fold:0,1,2 or pairing:0. For every (cv-by, seed) the held-out groups run one at a
time, each in its own process (`lora_rm --group-index`), writing <runs>/<name>_s<seed>/cv_parts/<by>/<group>.jsonl.
A group whose part already exists is skipped, so a run that was stopped or disconnected picks up where it left off,
and parts copied in from another machine count as done. When every group of a (cv-by, seed) has its part, the
parts are merged (`lora_rm --collect`). Arguments this script does not know (--base, --rank, --epochs ...) go to
lora_rm unchanged.

    python -m ml.m1.train.run_queue --data ~/fragile_m1_data --runs ~/fragile_m1_data/runs_r1 --job fold:0,1,2 --job pairing:0
    python -m m1.train.run_queue --data $DATA --runs $RUNS --job beat:0,1,2 --dry-run      # on Colab / CARC
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from .lora_rm import CV_BY, SPLITS, STANDARD, cv_plan, read_rows, safe_name

LORA = f"{__package__}.lora_rm"


def parse_job(spec: str) -> tuple[str, list[int]]:
    by, _, seeds = spec.partition(":")
    if by not in CV_BY or not seeds:
        raise argparse.ArgumentTypeError(f"--job {spec!r}: expected <{'|'.join(CV_BY)}>:<seed>[,<seed>...]")
    return by, [int(s) for s in seeds.split(",")]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--job", type=parse_job, action="append", required=True, help="<cv-by>:<seeds>, repeatable, run in order")
    ap.add_argument("--name", default="c_lora", help="run directory prefix: <runs>/<name>_s<seed> (one per configuration)")
    ap.add_argument("--dry-run", action="store_true", help="print what is done and what would run, then exit")
    a, extra = ap.parse_known_args()

    rows = {s: read_rows(a.data, s) for s in SPLITS}
    standard = [r for s in STANDARD for r in rows[s]]
    t0, ran = time.time(), 0
    for by, seeds in a.job:
        plan = cv_plan(standard, by)
        for seed in seeds:
            out = a.runs / f"{a.name}_s{seed}"
            parts = out / "cv_parts" / by
            todo = [k for k, (g, _) in enumerate(plan) if not (parts / f"{safe_name(g)}.jsonl").exists()]
            print(json.dumps({"job": f"{by}:{seed}", "out": str(out), "groups": len(plan), "todo": len(todo)}), flush=True)
            if a.dry_run:
                continue
            base = [sys.executable, "-m", LORA, "--data", str(a.data), "--out", str(out), "--seed", str(seed),
                    "--cv", "--cv-by", by, *extra]
            for k in todo:
                t = time.time()
                if subprocess.run([*base, "--group-index", str(k)]).returncode:
                    print(json.dumps({"failed": f"{by}:{seed}", "group_index": k, "group": plan[k][0]}), flush=True)
                    return 1
                ran += 1
                print(json.dumps({"done": f"{by}:{seed}", "group_index": k, "of": len(plan), "group": plan[k][0],
                                  "min": round((time.time() - t) / 60, 1),
                                  "total_h": round((time.time() - t0) / 3600, 2)}), flush=True)
            if subprocess.run([*base, "--collect"]).returncode:
                return 1
    print(json.dumps({"finished": True, "ran": ran, "hours": round((time.time() - t0) / 3600, 2)}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
