"""Shared paths, versions and small helpers of the M1 data pipeline.

Data lives outside the repository, like task 2: $M1_DATA, default ~/fragile_m1_data/. Every stage reads and
writes JSONL there; nothing in the repository is written.

Versions written into every record:
    PACKET_VERSION    how the annotation packet is rendered (annotation.md §4); bump it when the rendering
                      changes, then re-render every round so a training set holds one format only
    PROTOCOL_VERSION  the labelling protocol (annotation.md §5): labels a / b / tie / both_bad, confidence 1-3,
                      reason tags
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from engine.paths import REPO_ROOT

PACKET_VERSION = 1
PROTOCOL_VERSION = 1

#: the commit with the engine fixes R28-R35 (plan.md); rounds played on it or later are `post_r28`
POST_R28_COMMIT = "afa4b9c"

STAGE_FILES = {
    "extract": "decision_points.jsonl",
    "packets": "packets.jsonl",
    "pairs": "pairs.jsonl",
    "judge": "judge_labels.jsonl",
}


def data_dir() -> Path:
    """$M1_DATA, default ~/fragile_m1_data (read at call time, so tests can point it at a temp dir)."""
    return Path(os.environ.get("M1_DATA") or Path.home() / "fragile_m1_data")


def stable_id(*parts: Any, n: int = 16) -> str:
    """A short hash that depends only on its parts: ids stay the same when new data is added."""
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:n]


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    """Write rows (one JSON object per line, sorted keys) atomically; returns the count."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    n = 0
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(dumps(r) + "\n")
            n += 1
    tmp.replace(path)
    return n


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False)


def commit_known(commit: str | None) -> bool:
    return bool(commit) and git("cat-file", "-e", f"{commit}^{{commit}}").returncode == 0


def engine_era(commit: str | None) -> str:
    """`post_r28` when the commit contains the R28-R35 fixes, `legacy` when it does not, `unknown` otherwise."""
    if not commit_known(commit):
        return "unknown"
    return "post_r28" if git("merge-base", "--is-ancestor", POST_R28_COMMIT, commit).returncode == 0 else "legacy"


def phase_of(story_min: float) -> str:
    """annotation.md §3: early 0-6, mid 6-12, late 12+ story minutes."""
    return "early" if story_min < 6 else "mid" if story_min < 12 else "late"
