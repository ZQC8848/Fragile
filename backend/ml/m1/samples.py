"""Readable samples for the human check of the packets (acceptance item G).

    uv run python -m ml.m1.samples [--n 8] [--seed 0]

Writes $M1_DATA/samples.md: N paired decision points, spread over rounds and phases, each with the packet
exactly as the judge and M1 see it, the two-or-more candidates, the DM's actual choice (hidden from the
judge, shown here for the check only), and the command that prints the session's full transcript to compare.
"""

from __future__ import annotations

import argparse
import random
from collections import defaultdict

from .common import STAGE_FILES, data_dir, iter_jsonl


def run(n: int = 8, seed: int = 0, out_dir=None) -> str:
    out_dir = out_dir or data_dir()
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    paired = sorted({p["dp_id"] for p in iter_jsonl(out_dir / STAGE_FILES["pairs"])})
    groups = defaultdict(list)
    for dp in paired:
        groups[(packets[dp]["round"], packets[dp]["phase"])].append(dp)
    rng = random.Random(seed)
    keys = sorted(groups)
    rng.shuffle(keys)
    chosen = []
    while len(chosen) < n and any(groups.values()):
        for k in keys:
            if groups[k] and len(chosen) < n:
                chosen.append(groups[k].pop(rng.randrange(len(groups[k]))))
    md = ["# M1 packet samples", "", "Each block is what the judge and M1 see (layers 1-3 and the candidates). "
          "The DM's real choice is shown only here, for checking.", ""]
    for dp in chosen:
        p = packets[dp]
        md += [f"## {dp} · {p['round']} · {p['phase']} · split {p['split']}", "",
               f"Compare with: `uv run python -m selfplay transcript {p['session']} --round {p['round']}` (turn {p['turn']})", "",
               "```text", p["text"], "```", ""]
        for i, (bid, text) in enumerate(sorted(p["cands"].items())):
            md += [f"**Candidate {chr(65 + i)}** (`{bid}`{', the DM chose this' if bid == p['chosen'] else ''})", "", "```text", text, "```", ""]
    path = out_dir / "samples.md"
    path.write_text("\n".join(md), encoding="utf-8")
    return str(path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    print(run(a.n, a.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
