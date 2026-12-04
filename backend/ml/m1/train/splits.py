"""The splits every M1 script reads, and the cross-validation groups (shared by eval, compare and the trainers).

Imports nothing from the engine, so it travels with ml/m1/train/ to CARC.

Splits (rounds.yaml): train / dev / test are the standard pool; `legacy` holds the pre-r1 rounds (another engine
version, an extra out-of-distribution test); `nonstandard_test` holds nonstandard rounds (r1-haosen). `excluded`
(sessions with content edits) and `unassigned` are written by dataset.py for inspection but read by nothing here.

Cross-validation runs over the standard rows (train + dev + test), one model per held-out group:
  fold      the session's fold from rounds.yaml `assign_split` (balanced over engine, player and DM policy);
            a session without one gets a fold from a hash of its id. The default: 5 models, not one per session
  session   leave one session out (the only choice while there were ~50 sessions)
  engine    leave one engine family out: trained on the other engines, tested on this one (generalization
            to an unseen engine)
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

SPLITS = ("train", "dev", "test", "legacy", "nonstandard_test")
STANDARD = ("train", "dev", "test")
CV_BY = ("fold", "session", "engine")
K_FOLDS = 5


def fold_of(row: Mapping[str, Any], k: int = K_FOLDS) -> int:
    f = (row.get("meta") or {}).get("fold")
    if f is None:
        f = int(hashlib.sha1(str(row["session"]).encode("utf-8")).hexdigest(), 16) % k
    return int(f)


def group_of(row: Mapping[str, Any], by: str) -> str:
    if by == "fold":
        return f"fold{fold_of(row)}"
    if by == "session":
        return str(row["session"])
    if by == "engine":
        return str((row.get("meta") or {}).get("engine_family") or "unknown")
    raise ValueError(f"cv by {by!r}: one of {CV_BY}")


def cv_groups(rows: Sequence[Mapping[str, Any]], by: str = "fold") -> dict[str, list[int]]:
    """Held-out group name -> indices of its rows. A row's whole session always lands in one group."""
    out: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        out[group_of(r, by)].append(i)
    return dict(sorted(out.items()))
