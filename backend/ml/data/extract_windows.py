"""Tension windows from packed self-play sessions (Task 5 brief §1, §3; backend-design.md §4.4, §5).

Every turn with a narrated passage is one window endpoint. Each output row holds the player-visible packet
(engine/models/tension_window.py) and, kept apart under `hidden`, the fields a rater must never see but the
analysis needs: declared tension (the authored-effects baseline), story minutes and phase (for breakdowns),
and the runtime v1 estimate when one was taken at that turn.

    uv run python -m ml.data.extract_windows --round base20              # -> data/m4/windows-base20.jsonl
    uv run python -m ml.data.extract_windows --round base20 --n 4 --stride 1

Rows are written in a stable order (session, turn), so re-running on the same packs gives the same file.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from engine.models import tension_window
from engine.paths import DATA_DIR
from ml.data import splits as splits_mod
from selfplay.pack import PACKS_DIR, read_pack

OUT_DIR = DATA_DIR / "m4"
#: DM policies that are deliberate stress settings (random scoring / hot sampling), not normal play
STRESS_POLICIES = ("explore_random", "explore_hot")
#: confrontation vocabulary for the length/style shortcut audit (brief §3); a feature, never a label
CONFRONT = re.compile(r"\b(liar|lying|lie|police|dead|body|kill|killed|crate|blood|stop|truth|confess|threat\w*|accus\w*)\b", re.I)


def _words(text: str) -> int:
    return len(text.split())


def features(packet: dict[str, Any]) -> dict[str, Any]:
    """Surface features of the window for the shortcut audit: length, punctuation, vocabulary."""
    lines = [ln for t in packet["turns"] for ln in t["lines"]]
    last = packet["turns"][-1]["lines"] if packet["turns"] else []
    text = " ".join(lines)
    return {
        "words_window": _words(text),
        "words_last_turn": _words(" ".join(last)),
        "narration_words_last_turn": sum(_words(ln) for ln in last if ln.startswith("NARRATION")),
        "player_words_last_turn": sum(_words(ln) for ln in last if ln.startswith("PLAYER")),
        "npc_lines_last_turn": sum(1 for ln in last if not ln.startswith(("NARRATION", "PLAYER"))),
        "exclamations": text.count("!"),
        "questions": text.count("?"),
        "confront_terms": len(CONFRONT.findall(text)),
        "recap_lines": len(packet["recap"]),
    }


def session_windows(pack: dict[str, Any], n: int, stride: int = 1, frozen: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    info = pack.get("selfplay.json") or {}
    sid = info.get("session")
    records = sorted(pack.get("turns.jsonl") or [], key=lambda r: r["turn"])
    trace = {t["turn"]: t for t in (pack.get("session.json") or {}).get("tension_trace") or []}
    violate = {p["turn"]: p.get("violate") for p in pack.get("player.jsonl") or [] if p.get("outcome") == "played"}
    split = (frozen["sessions"].get(sid) or {}).get("split") if frozen else None
    policy = (info.get("dm") or {}).get("policy")
    narrated = [i for i, r in enumerate(records) if (r.get("narrator") or {}).get("segments")]
    for k, end in enumerate(narrated):
        if k % stride:
            continue
        r = records[end]
        packet = tension_window.from_turn_records(records, end, n)
        turns_in = [t["turn"] for t in packet["turns"]]
        state = r.get("state") or {}
        est = trace.get(state.get("turn_count"))
        yield {
            "id": f"{sid}:t{r['turn']:03d}:n{n}",
            "session": sid,
            "round": info.get("round"),
            "split": split or info.get("split"),
            "status": info.get("status"),
            "turn": r["turn"],
            "is_last_turn": end == len(records) - 1,
            "window_version": packet["window_version"],
            "packet": packet,
            "text": tension_window.render(packet),
            "features": features(packet),
            "stress": {
                "dm_policy": policy,
                "stress_policy": policy in STRESS_POLICIES,
                "forced_violation_in_window": any(violate.get(t) for t in turns_in),
            },
            "player_model": info.get("player_model"),
            # never shown to raters or models; analysis only
            "hidden": {
                "declared_tension": state.get("tension"),
                "story_min": state.get("story_min"),
                "story_phase": state.get("story_phase"),
                "current_beat": state.get("current_beat"),
                "ending": info.get("ending") if end == len(records) - 1 else None,
                "runtime_estimate_v1": ({"tension": est["tension"], "active": (est.get("estimate") or {}).get("active")}
                                        if est else None),
            },
        }


def extract(round_name: str, n: int = tension_window.DEFAULT_TURNS, stride: int = 1, packs_dir: Path = PACKS_DIR,
            out_dir: Path = OUT_DIR, frozen: dict[str, Any] | None = None) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for path in sorted((Path(packs_dir) / round_name).glob("*/*.tar.gz")):
        rows.extend(session_windows(read_pack(path), n, stride, frozen))
    rows.sort(key=lambda w: (w["session"], w["turn"]))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"windows-{round_name}.jsonl"
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for w in rows:
            f.write(json.dumps(w, ensure_ascii=False) + "\n")
    return {
        "out": str(out), "windows": len(rows), "sessions": len({w["session"] for w in rows}),
        "by_split": dict(Counter(w["split"] for w in rows)),
        "by_status": dict(Counter(w["status"] for w in rows)),
        "by_phase": dict(Counter(w["hidden"]["story_phase"] for w in rows)),
        "declared": dict(sorted(Counter(w["hidden"]["declared_tension"] for w in rows).items())),
        "stress_policy_windows": sum(w["stress"]["stress_policy"] for w in rows),
        "median_words_window": sorted(w["features"]["words_window"] for w in rows)[len(rows) // 2] if rows else 0,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--round", required=True)
    ap.add_argument("--n", type=int, default=tension_window.DEFAULT_TURNS, help="turns per window")
    ap.add_argument("--stride", type=int, default=1, help="keep every k-th endpoint")
    args = ap.parse_args(argv)
    frozen = splits_mod.load()
    if not frozen["sessions"]:
        print("note: data/m4/splits.json is empty; using each pack's own split. Run `python -m ml.data.splits` first.")
    print(json.dumps(extract(args.round, args.n, args.stride, frozen=frozen if frozen["sessions"] else None), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
