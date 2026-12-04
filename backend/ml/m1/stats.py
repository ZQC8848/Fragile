"""Counts of every stage, and how they moved since the previous run.

    uv run python -m ml.m1.stats

Writes $M1_DATA/stats.json; the previous one is kept as stats.prev.json, and the change of every number is
printed, so a new round's contribution is visible at a glance.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from typing import Any

from .common import STAGE_FILES, data_dir, dumps, iter_jsonl


def collect(out_dir=None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    ext = json.loads((out_dir / "extract_report.json").read_text(encoding="utf-8")) if (out_dir / "extract_report.json").exists() else {}
    kinds: Counter[str] = Counter()
    for r in ext.get("rounds", []):
        kinds.update(r.get("decisions_by_kind") or {})
    pairs = list(iter_jsonl(out_dir / STAGE_FILES["pairs"]))
    dps = list(iter_jsonl(out_dir / STAGE_FILES["extract"]))
    labels = Counter(r["annotator"] for r in iter_jsonl(out_dir / STAGE_FILES["judge"]))
    ds = json.loads((out_dir / "dataset_report.json").read_text(encoding="utf-8")) if (out_dir / "dataset_report.json").exists() else {}
    return {
        "data_version": ext.get("data_version"),
        "sessions": ext.get("sessions", 0),
        "player_turns": sum(int(r.get("player_turns") or 0) for r in ext.get("rounds", [])),
        "decisions_by_kind": dict(sorted(kinds.items())),
        "decision_points": len(dps),
        "state_check_failed": len(ext.get("state_check_failed") or []),
        "rounds": {r["round"]: {"sessions": r.get("packs"), "pool": r.get("pool"), "used": "skipped" not in r,
                                "decision_points": r.get("decision_points", 0)} for r in ext.get("rounds", [])},
        "paired_decision_points": len({p["dp_id"] for p in pairs}),
        "pairs": len(pairs),
        "pairs_by_pool_split": dict(sorted(Counter(f"{p['pool']}/{p['split']}" for p in pairs).items())),
        "pairs_by_round": dict(sorted(Counter(p["round"] for p in pairs).items())),
        "pairs_by_phase": dict(sorted(Counter(p["phase"] for p in pairs).items())),
        "pairs_by_engine_family": dict(sorted(Counter(str(p.get("engine_family")) for p in pairs).items())),
        "pairs_by_player_profile": dict(sorted(Counter(str(p.get("player_profile")) for p in pairs).items())),
        "pairs_by_dm_policy": dict(sorted(Counter(str(p.get("dm_policy")) for p in pairs).items())),
        "excluded_sessions": sum(len(r.get("excluded_sessions") or {}) for r in ext.get("rounds", [])),
        "distinct_beat_pairs": len({(p["a"], p["b"]) for p in pairs}),
        "labels_by_annotator": dict(sorted(labels.items())),
        "bt_rows": ds.get("by_split", {}),
        "bt_annotator": ds.get("annotator"),
    }


def _flat(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def delta(prev: dict[str, Any], now: dict[str, Any]) -> dict[str, str]:
    a, b = _flat(prev), _flat(now)
    out = {}
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
            out[k] = f"{x} -> {y} ({y - x:+g})"
        else:
            out[k] = f"{x} -> {y}"
    return out


def run(out_dir=None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    now = collect(out_dir)
    cur, prev_path = out_dir / "stats.json", out_dir / "stats.prev.json"
    last = json.loads(cur.read_text(encoding="utf-8")) if cur.exists() else None
    if last is not None and last != now:
        # the numbers moved: the last run becomes the baseline to compare with
        prev_path.write_text(dumps(last), encoding="utf-8")
        base = last
    else:
        # nothing moved (or first run): compare with the baseline of the last change, if any
        base = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
    cur.write_text(dumps(now), encoding="utf-8")
    return {"stats": now, "changed_since_previous": delta(base, now) if base else None}


def main() -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    res = run()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
