"""Frozen session splits for M4 (Task 5 brief §4 "Annotation and reporting protocol"; annotation.md §3).

The self-play manifests already assign every session to train / dev / test (selfplay/manifest.py, stratified
by player model and DM policy). This module does not re-split; it FREEZES that assignment in
data/m4/splits.json and refuses any later change, so a session can never drift from test into training.

What each split is for in M4:

  train  LLM-teacher labels only; model training
  dev    the human PILOT (rubric calibration), the judge audit and prompt changes; may be reused
  test   the frozen human TEST set; never used for prompts, thresholds, checkpoints or model selection

Overlapping windows from one session are correlated, so the unit of splitting (and of bootstrap resampling)
is the session.

    uv run python -m ml.data.splits                 # freeze / refresh from every manifest, print readiness
    uv run python -m ml.data.splits --rounds base20
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from engine.paths import DATA_DIR
from selfplay.manifest import MANIFESTS_DIR

SPLITS_PATH = DATA_DIR / "m4" / "splits.json"
SPLITS = ("train", "dev", "test")

#: the human budget agreed for Task 5 (middle option): pilot ~30 windows x 3 raters from dev sessions, frozen
#: test ~40 windows x 3 raters from test sessions, at most `per_session` windows per session
HUMAN_TARGETS = {"pilot": {"split": "dev", "windows": 30, "raters": 3, "per_session": 3},
                 "test": {"split": "test", "windows": 40, "raters": 3, "per_session": 3}}


class SplitConflict(RuntimeError):
    pass


def manifest_sessions(rounds: list[str] | None = None, manifests_dir: Path = MANIFESTS_DIR) -> dict[str, dict[str, Any]]:
    """{session id: {split, round, dm_policy, player_profile}} from the shard files of each round."""
    out: dict[str, dict[str, Any]] = {}
    dirs = [manifests_dir / r for r in rounds] if rounds else sorted(p for p in manifests_dir.iterdir() if p.is_dir())
    for d in dirs:
        for f in sorted(d.glob("shard-*.json")):
            for s in json.loads(f.read_text(encoding="utf-8"))["sessions"]:
                out[s["id"]] = {"split": s["split"], "round": d.name, "dm_policy": (s.get("dm") or {}).get("policy"),
                                "player_profile": s.get("player_profile")}
    return out


def load(path: Path = SPLITS_PATH) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "source": "selfplay manifests", "sessions": {}}
    return json.loads(path.read_text(encoding="utf-8"))


UNASSIGNED = "unassigned"
#: rounds whose manifests leave the split open (schema 2): drawn here, once, before anyone looks at the data.
#: No model is trained any more (task5-m4-work.md §11), so these sessions go to dev and test only.
ASSIGN_SEED = 566
ASSIGN_SHARE = {"dev": 0.5, "test": 0.5}


def assign_unassigned(found: dict[str, dict[str, Any]], seed: int = ASSIGN_SEED) -> dict[str, dict[str, Any]]:
    """Give every `unassigned` manifest session a split by a seeded shuffle of its round's ids (dev/test by
    ASSIGN_SHARE). It depends only on the ids, not on how a session played, so it can be done before any are
    played. The entry keeps `assigned_from` so `freeze` can tell it from a manifest change."""
    import random

    out = dict(found)
    by_round: dict[str, list[str]] = {}
    for sid, info in found.items():
        if info["split"] == UNASSIGNED:
            by_round.setdefault(info["round"], []).append(sid)
    for rnd, ids in by_round.items():
        ids = sorted(ids)
        random.Random(f"{seed}:{rnd}").shuffle(ids)
        n_dev = round(len(ids) * ASSIGN_SHARE["dev"])
        for i, sid in enumerate(ids):
            out[sid] = {**found[sid], "split": "dev" if i < n_dev else "test", "assigned_from": UNASSIGNED,
                        "assign_rule": f"seeded shuffle {seed}, dev {ASSIGN_SHARE['dev']:.0%} / test {ASSIGN_SHARE['test']:.0%}"}
    return out


def freeze(found: dict[str, dict[str, Any]], path: Path = SPLITS_PATH, today: str | None = None) -> dict[str, Any]:
    """Add new sessions to the frozen file; raise SplitConflict if a frozen session's split would change."""
    frozen = load(path)
    # a session moved by `reassign` is compared by the split it was moved from (its manifest split); a session
    # whose manifest leaves the split open keeps whatever split it was frozen with
    conflicts = [f"{sid}: frozen as {frozen['sessions'][sid]['split']}, manifest says {info['split']}"
                 for sid, info in found.items()
                 if sid in frozen["sessions"] and info["split"] != UNASSIGNED
                 and frozen["sessions"][sid].get("moved_from", frozen["sessions"][sid]["split"]) != info["split"]]
    if conflicts:
        raise SplitConflict("split changes are not allowed:\n  " + "\n  ".join(conflicts))
    stamp = today or date.today().isoformat()
    for sid, info in sorted(found.items()):
        frozen["sessions"].setdefault(sid, {**info, "frozen": stamp})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(frozen, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return frozen


def reassign(sessions: list[str], to: str, reason: str, path: Path = SPLITS_PATH, labelled: set[str] | None = None,
             today: str | None = None) -> dict[str, Any]:
    """Move sessions to another split, ONCE, before anything has used them, and record it.

    Allowed only while no teacher label exists for the session (`labelled`, from ml/judge/label.py). Each move
    is written into the session's entry (`moved_from`, `reason`, `moved`) and to the file's `moves` log, so
    the deviation from the manifest is visible. A session can be moved only once."""
    if to not in SPLITS:
        raise SplitConflict(f"unknown split {to!r}")
    frozen = load(path)
    problems = []
    for s in sessions:
        entry = frozen["sessions"].get(s)
        if entry is None:
            problems.append(f"{s}: not frozen yet")
        elif "moved_from" in entry:
            problems.append(f"{s}: already moved once ({entry['moved_from']} -> {entry['split']})")
        elif labelled and s in labelled:
            problems.append(f"{s}: already has teacher labels")
    if problems:
        raise SplitConflict("cannot reassign:\n  " + "\n  ".join(problems))
    stamp = today or date.today().isoformat()
    for s in sessions:
        entry = frozen["sessions"][s]
        frozen["sessions"][s] = {**entry, "split": to, "moved_from": entry["split"], "reason": reason, "moved": stamp}
    frozen.setdefault("moves", []).append({"sessions": sessions, "to": to, "reason": reason, "date": stamp})
    path.write_text(json.dumps(frozen, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return frozen


def split_of(session: str, frozen: dict[str, Any] | None = None) -> str:
    frozen = frozen or load()
    try:
        return frozen["sessions"][session]["split"]
    except KeyError:
        raise KeyError(f"{session} is not in {SPLITS_PATH.name}; run `python -m ml.data.splits` first") from None


def assert_not_test(sessions: list[str], frozen: dict[str, Any] | None = None, purpose: str = "this use") -> None:
    """Guard for prompt tuning, threshold choice and model selection: none of it may touch a test session."""
    frozen = frozen or load()
    bad = sorted({s for s in sessions if frozen["sessions"].get(s, {}).get("split") == "test"})
    if bad:
        raise SplitConflict(f"test sessions may not be used for {purpose}: {', '.join(bad)}")


def readiness(frozen: dict[str, Any], usable: set[str] | None = None) -> dict[str, Any]:
    """Session counts per split and whether there are enough for the human targets. `usable` (e.g. sessions
    that ended normally) narrows the count."""
    sess = {sid: v for sid, v in frozen["sessions"].items() if usable is None or sid in usable}
    counts = Counter(v["split"] for v in sess.values())
    out: dict[str, Any] = {"sessions": dict(counts), "targets": {}}
    for name, t in HUMAN_TARGETS.items():
        need = -(-t["windows"] // t["per_session"])
        have = counts.get(t["split"], 0)
        out["targets"][name] = {"split": t["split"], "windows": t["windows"], "ratings": t["windows"] * t["raters"],
                                "sessions_needed": need, "sessions_have": have, "ready": have >= need}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rounds", nargs="*", help="manifest rounds to read (default: all)")
    ap.add_argument("--reassign", nargs="+", metavar="SESSION", help="move these sessions (once, before any labels)")
    ap.add_argument("--to", choices=SPLITS, help="target split for --reassign")
    ap.add_argument("--reason", help="why (recorded in splits.json)")
    args = ap.parse_args(argv)
    if args.reassign:
        if not (args.to and args.reason):
            ap.error("--reassign needs --to and --reason")
        from ml.judge.label import labelled_sessions

        try:
            frozen = reassign(args.reassign, args.to, args.reason, labelled=labelled_sessions())
        except SplitConflict as e:
            print(e, file=sys.stderr)
            return 1
        print(f"moved {len(args.reassign)} sessions to {args.to}")
        print(json.dumps(readiness(frozen, usable=played_sessions()), indent=1))
        return 0
    try:
        frozen = freeze(assign_unassigned(manifest_sessions(args.rounds)))
    except SplitConflict as e:
        print(e, file=sys.stderr)
        return 1
    played = played_sessions()
    print(json.dumps({"frozen_sessions": len(frozen["sessions"]), "packed_and_ended": len(played),
                      **readiness(frozen, usable=played)}, indent=1))
    return 0


def played_sessions(packs_dir: Path | None = None) -> set[str]:
    """Sessions that are packed and ended normally (status `ended`); errored or unfinished ones are left out
    of the readiness count, though their windows are still extracted (with their status)."""
    from selfplay.pack import PACKS_DIR, read_pack

    out = set()
    for path in sorted(Path(packs_dir or PACKS_DIR).glob("*/*/*.tar.gz")):
        info = read_pack(path).get("selfplay.json") or {}
        if info.get("status") == "ended":
            out.add(info.get("session") or path.name.removesuffix(".tar.gz"))
    return out


if __name__ == "__main__":
    raise SystemExit(main())
