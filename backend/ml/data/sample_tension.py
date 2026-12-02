"""Choose the windows humans rate: the pilot and the frozen test set (Task 5 brief §4, §6; task5-m4-work.md §5.2).

Rules:
  - sessions come from the frozen split (data/m4/splits.json): pilot from dev, test from test;
  - standard rounds only unless --include-nonstandard (a round whose manifest has a `nonstandard` note, e.g.
    r1-haosen with its Sonnet narrator, is kept out of the main test set);
  - at most --per-session windows per session, and windows from one session never share a turn;
  - spread over story phase x declared-tension band (the authored value is used ONLY to stratify; raters
    never see it), with minimum quotas for endings, drops after a peak, and quiet high-pressure scenes.

    uv run python -m ml.data.sample_tension --set pilot --n 30 --per-session 5
    uv run python -m ml.data.sample_tension --set test  --n 40 --per-session 4

A task set is frozen once written: re-running refuses to overwrite it (--force replaces a set that has no
ratings yet; a set with ratings can never be replaced).
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from engine.models.tension_window import WINDOW_VERSION
from ml.annotate.tension_store import ANNOT_DIR, RUBRIC, read_ratings, task_path
from ml.data import splits as splits_mod
from ml.data.extract_windows import OUT_DIR
from selfplay.manifest import MANIFESTS_DIR

SET_SPLIT = {"pilot": "dev", "test": "test", "practice": "train"}
TAGS = ("ending", "drop", "quiet_high")


def nonstandard_rounds(manifests_dir: Path = MANIFESTS_DIR) -> set[str]:
    out = set()
    for f in manifests_dir.glob("*/manifest.json"):
        if json.loads(f.read_text(encoding="utf-8")).get("nonstandard"):
            out.add(f.parent.name)
    return out


def load_windows(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        rows += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return rows


def band(declared: float | None) -> str:
    d = float(declared or 0)
    return "low" if d < 2 else "mid" if d < 4 else "high"


def annotate(rows: list[dict[str, Any]]) -> None:
    """Add `_cell` (phase x band), `_tags` and `_turns` to each row in place."""
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_session[r["session"]].append(r)
    for ws in by_session.values():
        ws.sort(key=lambda r: r["turn"])
        prev = None
        for r in ws:
            h, f = r["hidden"], r["features"]
            declared = h.get("declared_tension")
            phase = "late" if h.get("story_phase") == "ended" else (h.get("story_phase") or "?")
            tags = set()
            if r.get("is_last_turn"):
                tags.add("ending")
            if prev is not None and declared is not None and declared < prev:
                tags.add("drop")
            if declared is not None and declared >= 3 and f["confront_terms"] <= 1 and f["exclamations"] <= 1:
                tags.add("quiet_high")
            r["_cell"] = (phase, band(declared))
            r["_tags"] = tags
            r["_turns"] = {t["turn"] for t in r["packet"]["turns"]}
            prev = declared


def eligible(rows: list[dict[str, Any]], split: str, frozen: dict[str, Any], skip_rounds: set[str]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        s = frozen["sessions"].get(r["session"])
        if not s or s["split"] != split or r.get("status") != "ended" or r.get("round") in skip_rounds:
            continue
        if r["packet"].get("truncated") and r["turn"] == 0:
            continue  # the opening passage alone: nothing to rate yet
        out.append(r)
    return out


def sample(rows: list[dict[str, Any]], n: int, per_session: int, seed: int) -> list[dict[str, Any]]:
    """Greedy stratified draw: tag quotas first, then round-robin over phase x band cells."""
    annotate(rows)
    rng = random.Random(seed)
    pool = rows[:]
    rng.shuffle(pool)
    chosen: list[dict[str, Any]] = []
    used: dict[str, set[int]] = defaultdict(set)
    count: Counter[str] = Counter()

    def ok(r: dict[str, Any]) -> bool:
        return count[r["session"]] < per_session and not (used[r["session"]] & r["_turns"]) and r not in chosen

    def take(r: dict[str, Any]) -> None:
        chosen.append(r)
        used[r["session"]] |= r["_turns"]
        count[r["session"]] += 1

    quota = max(2, n // 10)
    for tag in TAGS:
        have = sum(tag in c["_tags"] for c in chosen)
        for r in pool:
            if have >= quota or len(chosen) >= n:
                break
            if tag in r["_tags"] and ok(r):
                take(r)
                have += 1
    cells = sorted({r["_cell"] for r in pool})
    while len(chosen) < n:
        progress = False
        for cell in sorted(cells, key=lambda c: sum(x["_cell"] == c for x in chosen)):
            r = next((x for x in pool if x["_cell"] == cell and ok(x)), None)
            if r is not None:
                take(r)
                progress = True
                if len(chosen) >= n:
                    break
        if not progress:
            break
    return chosen


def build_set(name: str, chosen: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    chosen = sorted(chosen, key=lambda r: (r["session"], r["turn"]))
    items, hidden = [], {}
    for k, r in enumerate(chosen):
        iid = f"{name}-{k:03d}"
        items.append({"item_id": iid, "window_id": r["id"], "session": r["session"], "round": r.get("round"),
                      "packet": r["packet"], "text": r["text"]})
        hidden[iid] = {"phase": r["_cell"][0], "band": r["_cell"][1], "tags": sorted(r["_tags"]),
                       "declared_tension": r["hidden"].get("declared_tension"), "words_window": r["features"]["words_window"]}
    words = [h["words_window"] for h in hidden.values()]
    summary = {
        "items": len(items), "sessions": len({i["session"] for i in items}),
        "by_phase": dict(Counter(h["phase"] for h in hidden.values())),
        "by_band": dict(Counter(h["band"] for h in hidden.values())),
        "tags": {t: sum(t in h["tags"] for h in hidden.values()) for t in TAGS},
        "median_words": statistics.median(words) if words else 0,
    }
    return {"set": name, "version": 1, **meta, "window_version": WINDOW_VERSION, "rubric_version": RUBRIC["version"],
            "summary": summary, "items": items, "hidden": hidden}


def write_set(task: dict[str, Any], root: Path = ANNOT_DIR, force: bool = False) -> Path:
    path = task_path(task["set"], root)
    if path.exists():
        if read_ratings(root, task["set"]):
            raise FileExistsError(f"{path.name} already has ratings; a rated set is frozen for good")
        if not force:
            raise FileExistsError(f"{path.name} exists; it is frozen (pass --force to replace an unrated set)")
    root.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(task, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, help="pilot | test | practice (or any name with --split)")
    ap.add_argument("--split", help="override the split this set draws from")
    ap.add_argument("--n", type=int, required=True)
    ap.add_argument("--per-session", type=int, default=3)
    ap.add_argument("--seed", type=int, default=566)
    ap.add_argument("--windows", nargs="*", type=Path, help="window files (default: data/m4/windows-*.jsonl)")
    ap.add_argument("--include-nonstandard", action="store_true", help="also draw from rounds marked nonstandard")
    ap.add_argument("--force", action="store_true", help="replace an existing set that has no ratings")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    split = args.split or SET_SPLIT.get(args.set)
    if split is None:
        ap.error(f"no default split for set {args.set!r}; pass --split")
    frozen = splits_mod.load()
    if not frozen["sessions"]:
        ap.error("data/m4/splits.json is empty; run `python -m ml.data.splits` first")
    paths = args.windows or sorted(OUT_DIR.glob("windows-*.jsonl"))
    skip = set() if args.include_nonstandard else nonstandard_rounds()
    pool = eligible(load_windows(paths), split, frozen, skip)
    chosen = sample(pool, args.n, args.per_session, args.seed)
    task = build_set(args.set, chosen, {
        "created": date.today().isoformat(), "split": split, "seed": args.seed, "per_session": args.per_session,
        "requested": args.n, "sources": [p.name for p in paths], "skipped_rounds": sorted(skip),
        "eligible_windows": len(pool), "eligible_sessions": len({r["session"] for r in pool}),
    })
    print(json.dumps({k: task[k] for k in ("set", "split", "requested", "eligible_windows", "eligible_sessions", "skipped_rounds", "summary")}, indent=1))
    if len(chosen) < args.n:
        print(f"warning: only {len(chosen)} of {args.n} windows fit the per-session cap and the no-overlap rule; "
              f"more {split} sessions are needed (task5-m4-work.md §5.1)", file=sys.stderr)
    if not args.dry_run:
        try:
            print(f"wrote {write_set(task, force=args.force)}")
        except FileExistsError as e:
            print(e, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
