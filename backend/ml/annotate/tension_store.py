"""Human tension ratings: task sets, the rubric, and the append-only ratings file (Task 5 brief §4).

Files, all under backend/data/annotations/:

  m4_tasks-<set>.json   a frozen task set made by `ml.data.sample_tension` (pilot, test, ...). Items carry the
                        player-visible packet only; stratification info lives under `hidden`, never served.
  m4_ratings.jsonl      one line per rating, appended, never rewritten. A rater cannot rate an item twice:
                        originals are kept, adjudication (if any) is a separate file.

Rating record (annotation.md §10 style):
  {"set", "item_id", "window_id", "session", "rater", "score": 0..5, "insufficient_context": bool,
   "confidence": 1..3, "seconds", "comment", "window_version", "rubric_version", "created"}
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engine.paths import DATA_DIR

ANNOT_DIR = DATA_DIR / "annotations"
RATINGS_NAME = "m4_ratings.jsonl"
RATER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,15}$")

#: the rubric annotators see (the same anchors as ml/judge/prompts/tension_v2.md). Bump `version` when the wording
#: changes; ratings carry it so pilot and test ratings made under different rubrics are never pooled.
RUBRIC: dict[str, Any] = {
    "version": 1,
    "question": "How much dramatic tension would a first-time player perceive at the END of the last turn?",
    "anchors": [
        {"score": 0, "text": "No apparent unresolved pressure or consequential anticipation."},
        {"score": 1, "text": "Mild unease or curiosity with little immediate pressure."},
        {"score": 2, "text": "A clear unresolved concern with meaningful stakes."},
        {"score": 3, "text": "Sustained pressure as consequential possibilities become salient."},
        {"score": 4, "text": "Acute pressure, with confrontation, exposure or loss appearing close."},
        {"score": 5, "text": "Peak pressure around an imminent consequential outcome or decision."},
    ],
    "rules": [
        "Rate the endpoint, not the most intense moment in the window. A real drop after a partial resolution scores lower.",
        "Quiet scenes can be tense: polite talk around something avoided, a silence after a question, a guarded answer.",
        "Use only what the packet shows the player. Set aside what you know about the story's secret and how it ends.",
        "Tension is not sad or angry language, shouting, length, or how late in the story it is.",
        "If you cannot tell what is at stake because earlier events are missing, tick 'insufficient context' and still give your best score.",
    ],
    "confidence": {"1": "unsure", "2": "fairly sure", "3": "sure"},
}


class RatingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_lock = threading.Lock()


def task_path(name: str, root: Path = ANNOT_DIR) -> Path:
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", name):
        raise RatingError("bad_set", f"invalid set name {name!r}")
    return root / f"m4_tasks-{name}.json"


def list_sets(root: Path = ANNOT_DIR) -> list[str]:
    return sorted(p.name.removeprefix("m4_tasks-").removesuffix(".json") for p in root.glob("m4_tasks-*.json"))


def load_set(name: str, root: Path = ANNOT_DIR) -> dict[str, Any]:
    path = task_path(name, root)
    if not path.exists():
        raise RatingError("no_set", f"no task set {name!r}")
    return json.loads(path.read_text(encoding="utf-8"))


def read_ratings(root: Path = ANNOT_DIR, set_name: str | None = None) -> list[dict[str, Any]]:
    path = root / RATINGS_NAME
    if not path.exists():
        return []
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if set_name is None or r.get("set") == set_name]


def rater_order(items: list[dict[str, Any]], rater: str) -> list[dict[str, Any]]:
    """A fixed, per-rater shuffle, so raters do not all meet the same items first (order effects)."""
    return sorted(items, key=lambda it: hashlib.sha256(f"{rater}|{it['item_id']}".encode()).hexdigest())


def public_item(item: dict[str, Any]) -> dict[str, Any]:
    """What a rater may see of an item: the packet, nothing else."""
    p = item["packet"]
    return {"item_id": item["item_id"], "premise": p["premise"], "recap": p["recap"],
            "turns": [t["lines"] for t in p["turns"]], "truncated": p.get("truncated", False)}


def rater_view(name: str, rater: str, root: Path = ANNOT_DIR) -> dict[str, Any]:
    """The set in this rater's order, with which items THIS rater has already rated (never anyone's scores)."""
    if not RATER_RE.match(rater):
        raise RatingError("bad_rater", "rater code: 1-16 lowercase letters, digits, - or _")
    task = load_set(name, root)
    done = {r["item_id"] for r in read_ratings(root, name) if r["rater"] == rater}
    items = rater_order(task["items"], rater)
    return {"set": name, "rubric": RUBRIC, "total": len(items), "done": len(done & {i["item_id"] for i in items}),
            "items": [{**public_item(i), "rated": i["item_id"] in done} for i in items]}


def add_rating(name: str, body: dict[str, Any], root: Path = ANNOT_DIR, now: str | None = None) -> dict[str, Any]:
    rater = str(body.get("rater", ""))
    if not RATER_RE.match(rater):
        raise RatingError("bad_rater", "rater code: 1-16 lowercase letters, digits, - or _")
    score = body.get("score")
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 5:
        raise RatingError("bad_score", "score must be an integer 0-5")
    conf = body.get("confidence")
    if not isinstance(conf, int) or isinstance(conf, bool) or not 1 <= conf <= 3:
        raise RatingError("bad_confidence", "confidence must be 1, 2 or 3")
    task = load_set(name, root)
    item = next((i for i in task["items"] if i["item_id"] == body.get("item_id")), None)
    if item is None:
        raise RatingError("no_item", f"no item {body.get('item_id')!r} in {name}")
    seconds = body.get("seconds")
    record = {
        "set": name, "item_id": item["item_id"], "window_id": item["window_id"], "session": item["session"],
        "rater": rater, "score": score, "insufficient_context": bool(body.get("insufficient_context", False)),
        "confidence": conf, "seconds": round(float(seconds), 1) if isinstance(seconds, int | float) else None,
        # the rater had already read this game (e.g. in a whole-game review): their knowledge goes beyond the player's
        "seen_before": bool(body.get("seen_before", False)),
        "comment": str(body.get("comment") or "")[:1000],
        "window_version": item["packet"].get("window_version"), "rubric_version": RUBRIC["version"],
        "created": now or datetime.now(UTC).isoformat(timespec="seconds"),
    }
    with _lock:
        if any(r["item_id"] == record["item_id"] and r["rater"] == rater for r in read_ratings(root, name)):
            raise RatingError("already_rated", "this rater has already rated this item; originals are never changed")
        root.mkdir(parents=True, exist_ok=True)
        with (root / RATINGS_NAME).open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
