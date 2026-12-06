"""How much the DM's scorer moves the tension arc, and what scorer B costs, from the self-play logs alone.

    uv run python -m ml.m1.arc_report                # round r1 -> $M1_DATA/arc_report.{md,json}

Arc error (backend-design.md RQ1): each session's `session.json` `arc_distance`, the mean |measured tension -
target arc(story minute)| over the beat boundaries (engine/dm/tension.py). The tension is the one M4 measured
(`tension_trace[].estimate.active`, the llm path in r1), never the beats' declared effects. Sessions are grouped by
the DM policy they ran (`selfplay.json` dm.policy: A, B, explore_*) and engine family; sessions with content edits
(rounds.yaml `content_paths`) are left out, as everywhere in M1. Intervals: session bootstrap.

Also from the same logs: how many DM decisions the scorer actually decides between written beats (a tier with two or
more), and scorer B's latency, tokens and cost per call (turns.jsonl `llm_calls`, role `scorer`). Read only: no
engine code runs, no API is called.
"""

from __future__ import annotations

import argparse
import random
import statistics
from collections import Counter, defaultdict
from typing import Any

from engine.beats import GENERATE_NEW_ID
from selfplay.manifest import MANIFESTS_DIR
from selfplay.pack import PACKS_DIR, read_pack

from .common import data_dir, dumps
from .extract import session_meta
from .rounds import discover

Z80 = 1.96 + 0.84  # two-sided 5 %, power 80 %


def boot_mean(xs: list[float], seed: int = 0, n: int = 2000) -> tuple[float, float]:
    rng = random.Random(seed)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return round(ms[int(0.025 * n)], 3), round(ms[int(0.975 * n) - 1], 3)


def boot_diff(xs: list[float], ys: list[float], seed: int = 0, n: int = 2000) -> tuple[float, float]:
    rng = random.Random(seed)
    ds = sorted(statistics.fmean(rng.choices(ys, k=len(ys))) - statistics.fmean(rng.choices(xs, k=len(xs)))
                for _ in range(n))
    return round(ds[int(0.025 * n)], 3), round(ds[int(0.975 * n) - 1], 3)


def summary(xs: list[float]) -> dict[str, Any]:
    return {"sessions": len(xs), "mean": round(statistics.fmean(xs), 3),
            "ci95": boot_mean(xs) if len(xs) > 1 else None,
            "sd": round(statistics.stdev(xs), 3) if len(xs) > 1 else None}


def q(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[round(p * (len(xs) - 1))]


def run(round_name: str = "r1") -> dict[str, Any]:
    rnd = next((r for r in discover(PACKS_DIR, MANIFESTS_DIR) if r.public()["round"] == round_name), None)
    if rnd is None:
        raise SystemExit(f"round {round_name} not found in {PACKS_DIR}")
    arc: dict[tuple[str, str], list[float]] = defaultdict(list)
    kinds: Counter[str] = Counter()
    ready: Counter[str] = Counter()
    paths: Counter[str] = Counter()
    calls: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    skipped = Counter()
    for p in rnd.packs:
        pk = read_pack(p)
        meta = session_meta(pk, rnd)
        if meta["content_edits"]:
            skipped["content_edits"] += 1
            continue
        sess, sp = pk.get("session.json") or {}, pk.get("selfplay.json") or {}
        policy, fam = (sp.get("dm") or {}).get("policy"), meta["engine_family"]
        for d in pk.get("decisions.jsonl") or []:
            kinds[d["kind"]] += 1
            if d["kind"] in ("scored", "generate"):
                n = sum(1 for c in d["candidates"] if c["beat_id"] != GENERATE_NEW_ID)
                ready["2+" if n >= 2 else str(n)] += 1
        if sess.get("arc_distance") is None or policy is None:
            skipped["no_arc_distance"] += 1
            continue
        arc[(policy, fam)].append(float(sess["arc_distance"]))
        arc[(policy, "all")].append(float(sess["arc_distance"]))
        paths.update((t.get("estimate") or {}).get("active", "?") for t in sess.get("tension_trace") or [])
        if policy != "B":
            continue
        by_model = ((sp.get("usage") or {}).get("by_model")) or {}
        for t in pk.get("turns.jsonl") or []:
            for c in t.get("llm_calls") or []:
                if c.get("role") != "scorer" or c.get("cached"):
                    continue
                m = f"{c['provider']}:{c['model']}"
                u = c.get("usage") or {}
                tok = u.get("input_tokens", 0) + u.get("output_tokens", 0)
                calls[m]["ms"].append(c["latency_ms"])
                calls[m]["tokens"].append(tok)
                b = by_model.get(m) or {}
                total = b.get("input_tokens", 0) + b.get("output_tokens", 0)
                if b.get("priced") and b.get("cost_usd") and total:
                    calls[m]["usd"].append(b["cost_usd"] / total * tok)  # the session's blended price for this model

    by_policy = {f"{pol}|{fam}": summary(xs) for (pol, fam), xs in sorted(arc.items())}
    a, b = arc.get(("A", "all"), []), arc.get(("B", "all"), [])
    sd = statistics.stdev(a + b) if len(a + b) > 1 else None
    scored = sum(ready.values())
    out = {
        "round": round_name, "sessions_skipped": dict(skipped), "tension_path": dict(paths),
        "arc_error": by_policy,
        "B_minus_A": {"diff": round(statistics.fmean(b) - statistics.fmean(a), 3), "ci95": boot_diff(a, b)} if a and b else None,
        "sessions_per_arm_to_detect": {str(d): round(2 * (Z80 * sd / d) ** 2) for d in (0.05, 0.1)} if sd else None,
        "decision_kinds": dict(kinds),
        "scored_decisions_by_written_candidates": dict(ready),
        "share_choosing_between_written": round(ready["2+"] / scored, 3) if scored else None,
        "scorer_B_calls": {m: {"calls": len(v["ms"]), "ms_median": round(statistics.median(v["ms"])),
                               "ms_p90": round(q(v["ms"], 0.9)), "tokens_median": statistics.median(v["tokens"]),
                               "usd_per_call": round(statistics.fmean(v["usd"]), 5) if v["usd"] else None}
                           for m, v in sorted(calls.items())},
    }
    d = data_dir()
    (d / "arc_report.json").write_text(dumps(out), encoding="utf-8")
    (d / "arc_report.md").write_text(markdown(out), encoding="utf-8")
    return out


def markdown(r: dict[str, Any]) -> str:
    lines = [f"# Arc error by DM policy ({r['round']})", "",
             f"Tension measured by M4 path(s) {r['tension_path']}; skipped sessions {r['sessions_skipped']}.", "",
             "| policy | engine | sessions | mean arc error | 95% CI | sd |", "|---|---|---|---|---|---|"]
    for k, s in r["arc_error"].items():
        pol, fam = k.split("|")
        lines.append(f"| {pol} | {fam} | {s['sessions']} | {s['mean']} | {s['ci95']} | {s['sd']} |")
    lines += ["", f"B - A: {r['B_minus_A']}; sessions per arm to detect a difference of 0.05 / 0.1 "
              f"(80% power): {r['sessions_per_arm_to_detect']}", "",
              f"DM decisions: {r['decision_kinds']}; scored decisions by written candidates in the tier: "
              f"{r['scored_decisions_by_written_candidates']} (share with a choice between written beats: "
              f"{r['share_choosing_between_written']})", "",
              "| scorer B model | calls | median ms | p90 ms | median tokens | USD per call |", "|---|---|---|---|---|---|"]
    for m, c in r["scorer_B_calls"].items():
        lines.append(f"| {m} | {c['calls']} | {c['ms_median']} | {c['ms_p90']} | {c['tokens_median']} | {c['usd_per_call']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--round", default="r1")
    a = ap.parse_args()
    print(markdown(run(a.round)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
