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
  pairing   leave one two-beat pairing out: tested on a pairing it never saw (pair rows only; a fits row has
            one beat, so it gets the group "fits" and is held out on its own)
  beat      leave one beat out: tested on every pair holding a beat it never saw. Not a partition (a pair holds
            two beats and is tested twice), so it has its own function, beat_holdouts(); the trainers loop over
            it like over cv_groups()

Read r1 results against the `pair majority` baseline (eval.py): with ~20 distinct pairings, "which of the two
beats usually wins" already scores high under fold CV; pairing and beat are the tests that cannot be passed by
remembering beats (EVAL_PROTOCOL.md).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

SPLITS = ("train", "dev", "test", "legacy", "nonstandard_test")
STANDARD = ("train", "dev", "test")
CV_BY = ("fold", "session", "engine", "pairing", "beat")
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
    if by == "pairing":
        return "|".join(pairing_of(row)) if "chosen_beat" in (row.get("meta") or {}) else "fits"
    raise ValueError(f"cv by {by!r}: one of {CV_BY}")


def pairing_of(row: Mapping[str, Any]) -> tuple[str, str]:
    """The two beats of a pair row, sorted: the same pairing whichever won."""
    a, b = sorted((row["meta"]["chosen_beat"], row["meta"]["rejected_beat"]))
    return a, b


def beat_holdouts(rows: Sequence[Mapping[str, Any]]) -> dict[str, list[int]]:
    """Beat -> indices of the rows that hold it (pair rows: either side; fits rows: meta.beat). Train on the
    rows outside a beat's list, test on its pair rows."""
    out: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        m = r.get("meta") or {}
        for b in (pairing_of(r) if "chosen_beat" in m else (m.get("beat") or r.get("beat"),)):
            out[str(b)].append(i)
    return dict(sorted(out.items()))


def cv_groups(rows: Sequence[Mapping[str, Any]], by: str = "fold") -> dict[str, list[int]]:
    """Held-out group name -> indices of its rows. With fold, session and engine a row's whole session lands in
    one group; with pairing it does not (that test is about beats, not sessions). `beat`: see beat_holdouts()."""
    if by == "beat":
        raise ValueError("leave-one-beat-out is not a partition: use beat_holdouts()")
    out: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        out[group_of(r, by)].append(i)
    return dict(sorted(out.items()))
