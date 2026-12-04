"""Stage 3: annotation packets -> candidate pairs (annotation.md §3).

    uv run python -m ml.m1.pairs

A pair is two candidates of the same decision. The decision log only keeps the top priority tier (the DM drops
the lower tiers before scoring, engine/dm/manager.py), so every logged candidate is a same-tier candidate.

Kept: scored / generate decisions after the opening. Left out as the R28 bug (the opening is a must-follow
beat since afa4b9c): turn 0 decisions, and later decisions that still offer the opening beat. Both candidates with recoverable content (authored, or a generated beat whose
YAML was logged). Not paired: GENERATE_NEW (no content) and generated beats without logged YAML; both are
counted in the report.

`fit_items.jsonl` holds one row per written (recoverable) candidate of every kept decision, paired or not:
the judge answers for each, on its own, whether it fits now or the moment should be improvised (judge.py, task
`fits`). Most decisions have a single written candidate besides GENERATE_NEW: they make no pair, only fit items.

Every decision's pairs are all kept for the judge (annotation.md §7 uses the same protocol for synthetic
labels). The human sample (annotation.md §3: the DM's top candidate plus one other, 2-3 decisions per session)
is drawn later from these rows (`dm_top`).

`pair_id` depends on the session, the decision and the two beats only, so it stays the same when new rounds
arrive or the packet rendering changes; `shown_order` is drawn from it, so it is stable too.
"""

from __future__ import annotations

import argparse
import random
from itertools import combinations
from typing import Any

from engine.beats import GENERATE_NEW_ID

from .common import SESSION_FIELDS, STAGE_FILES, data_dir, iter_jsonl, stable_id, write_jsonl

#: Since afa4b9c (plan.md R28) the evening's opening beat is a must-follow beat whenever it is eligible, so it is
#: never a scored candidate. A decision that offers it was made by the older engine before the evening had
#: opened (the session opened with another beat): a situation the current engine cannot produce, left out.
OPENING_BEAT = "the_door"


def pre_r28_opening(packet: dict[str, Any]) -> bool:
    return packet["flags"].get("turn0") or OPENING_BEAT in packet["dm"]


def pairs_of(packet: dict[str, Any]) -> list[dict[str, Any]]:
    if pre_r28_opening(packet):
        return []
    ids = sorted(packet["cands"])
    out = []
    for a, b in combinations(ids, 2):
        pid = stable_id(packet["session"], packet["decision_idx"], a, b)
        shown = [a, b] if random.Random(pid).random() < 0.5 else [b, a]
        dm = packet["dm"]
        out.append({
            "pair_id": pid, "dp_id": packet["dp_id"], "round": packet["round"], "session": packet["session"],
            "split": packet["split"], "pool": packet["pool"], "engine_era": packet["engine_era"],
            "data_version": packet["data_version"], "turn": packet["turn"], "decision_idx": packet["decision_idx"],
            "phase": packet["phase"], **{k: packet.get(k) for k in SESSION_FIELDS},
            "kind": "authored", "a": a, "b": b, "shown_order": shown, "stratum": "random",
            "dm_top": next((x for x in (a, b) if dm[x]["dm_top"]), None), "dm_chosen": packet["chosen"] if packet["chosen"] in (a, b) else None,
        })
    return out


def fit_items_of(packet: dict[str, Any]) -> list[dict[str, Any]]:
    """One item per written candidate: does it fit now, or should the moment be improvised (prompts/judge_fit_v1.md).
    Asked on its own, not inside a pair: asked beside another candidate, the judge's answer followed its preference
    (and so the position), not the candidate (the r1 trial)."""
    return [{"fit_id": stable_id("fit", packet["session"], packet["decision_idx"], beat), "dp_id": packet["dp_id"],
             "round": packet["round"], "session": packet["session"], "split": packet["split"], "pool": packet["pool"],
             "engine_era": packet["engine_era"], "data_version": packet["data_version"], "turn": packet["turn"],
             "decision_idx": packet["decision_idx"], "phase": packet["phase"], **{k: packet.get(k) for k in SESSION_FIELDS},
             "beat": beat, "n_written": len(packet["cands"]), "has_generate_new": GENERATE_NEW_ID in packet["dm"],
             "dm_chosen": packet["chosen"]} for beat in sorted(packet["cands"])]


def run(out_dir=None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    rows: list[dict[str, Any]] = []
    fit_items: list[dict[str, Any]] = []
    skipped = {"turn0_decisions": 0, "opening_beat_offered": 0, "decisions_lt2_recoverable": 0, "generate_new_pairs": 0, "unrecoverable_candidates": 0}
    for p in iter_jsonl(out_dir / STAGE_FILES["packets"]):
        n = len(p["cands"])
        if p["flags"].get("turn0"):
            skipped["turn0_decisions"] += 1
            continue
        if OPENING_BEAT in p["dm"]:
            skipped["opening_beat_offered"] += 1
            continue
        skipped["generate_new_pairs"] += n if GENERATE_NEW_ID in p["dm"] else 0
        skipped["unrecoverable_candidates"] += sum(1 for k in p["dm"] if k != GENERATE_NEW_ID and k not in p["cands"])
        fit_items += fit_items_of(p)
        if n < 2:
            skipped["decisions_lt2_recoverable"] += 1
            continue
        rows += pairs_of(p)
    rows.sort(key=lambda r: (r["round"], r["session"], r["decision_idx"], r["a"], r["b"]))
    n = write_jsonl(out_dir / STAGE_FILES["pairs"], rows)
    fit_items.sort(key=lambda r: (r["round"], r["session"], r["decision_idx"], r["beat"]))
    n_fit = write_jsonl(out_dir / STAGE_FILES["fit_items"], fit_items)
    by: dict[str, int] = {}
    for r in rows:
        key = f"{r['pool']}/{r['split']}"
        by[key] = by.get(key, 0) + 1
    fam: dict[str, int] = {}
    for r in rows:
        key = f"{r['engine_family']}/{r['split']}"
        fam[key] = fam.get(key, 0) + 1
    return {"pairs": n, "decision_points": len({r["dp_id"] for r in rows}), "by_pool_split": dict(sorted(by.items())),
            "by_engine_family_split": dict(sorted(fam.items())), "not_paired": skipped,
            "fit_items": n_fit, "fit_items_single_written": sum(1 for s in fit_items if s["n_written"] == 1)}


def main() -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    print(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
