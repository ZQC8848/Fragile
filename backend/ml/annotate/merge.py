"""Merge tension ratings collected on several machines into this machine's ratings file.

When each rater runs the backend on their own laptop, their ratings land in their own
backend/data/annotations/m4_ratings.jsonl. Collect those files and merge them here:

    uv run python -m ml.annotate.merge path/to/r1_ratings.jsonl path/to/r2_ratings.jsonl

Rules: a rating already present (same set, item and rater) is skipped, never replaced, so merging twice is
harmless; a rating whose item is not in the local task set is rejected (the sets must be the same files).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ml.annotate.tension_store import ANNOT_DIR, RATINGS_NAME, RatingError, load_set, read_ratings


def merge(paths: list[Path], root: Path = ANNOT_DIR) -> dict[str, int]:
    have = {(r["set"], r["item_id"], r["rater"]) for r in read_ratings(root)}
    items: dict[str, set[str]] = {}
    added = skipped = rejected = 0
    new: list[dict] = []
    for p in paths:
        for line in Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            key = (r["set"], r["item_id"], r["rater"])
            if key in have:
                skipped += 1
                continue
            if r["set"] not in items:
                try:
                    items[r["set"]] = {i["item_id"] for i in load_set(r["set"], root)["items"]}
                except RatingError:
                    items[r["set"]] = set()
            if r["item_id"] not in items[r["set"]]:
                rejected += 1
                continue
            have.add(key)
            new.append(r)
            added += 1
    if new:
        root.mkdir(parents=True, exist_ok=True)
        with (root / RATINGS_NAME).open("a", encoding="utf-8", newline="\n") as f:
            for r in new:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return {"added": added, "skipped_existing": skipped, "rejected_unknown_item": rejected}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="+", type=Path)
    args = ap.parse_args(argv)
    out = merge(args.files)
    print(json.dumps(out, indent=1))
    return 1 if out["rejected_unknown_item"] else 0


if __name__ == "__main__":
    sys.exit(main())
