"""The whole M1 data pipeline in one command.

    uv run python -m ml.m1.run                                    # every stage, mock judge, no cost
    uv run python -m ml.m1.run --live --budget-usd 2              # every stage, the real judge
    uv run python -m ml.m1.run --stage extract --stage packet     # some stages only

Stages, in order: extract (packs -> decision points), packet, pairs, judge, dataset, stats. Re-running is
safe: the rendering stages are deterministic and rewrite their files; the judge skips every label it has.
"""

from __future__ import annotations

import argparse
import json

from . import dataset, extract, judge, packet, pairs, stats
from .common import data_dir, dumps

STAGES = ("extract", "packet", "pairs", "judge", "dataset", "stats")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stage", action="append", choices=(*STAGES, "all"), help="stages to run (repeatable); default all")
    ap.add_argument("--live", action="store_true", help="the judge stage calls the real judge (needs --budget-usd)")
    ap.add_argument("--budget-usd", type=float)
    ap.add_argument("--annotator", help="whose labels the dataset stage uses (default: the live judge)")
    ap.add_argument("--allow-unchecked", action="store_true", help="include rounds that fail `selfplay check`")
    a = ap.parse_args()
    todo = STAGES if not a.stage or "all" in a.stage else [s for s in STAGES if s in a.stage]
    print(f"M1_DATA = {data_dir()}")
    for s in todo:
        if s == "extract":
            rep = extract.run(allow_unchecked=a.allow_unchecked)
            print("extract:", dumps({k: v for k, v in rep.items() if k != "rounds"}))
            for r in rep["rounds"]:
                if r.get("skipped") or r.get("problems"):
                    print("  round", r["round"], "skipped:" if r.get("skipped") else "", r.get("skipped") or "", r.get("problems") or "")
        elif s == "packet":
            print("packet:", dumps(packet.run()))
        elif s == "pairs":
            print("pairs:", dumps(pairs.run()))
        elif s == "judge":
            print("judge:", dumps(judge.run(live=a.live, budget_usd=a.budget_usd)))
        elif s == "dataset":
            print("dataset:", dumps(dataset.run(annotator=a.annotator)))
        elif s == "stats":
            res = stats.run()
            print("stats:", json.dumps(res["stats"], ensure_ascii=False))
            if res["changed_since_previous"]:
                print("changed since the previous run:")
                for k, v in res["changed_since_previous"].items():
                    print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
