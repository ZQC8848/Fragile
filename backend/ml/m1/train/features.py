"""The feature vector of one candidate in one situation, for C-linear and C-MLP.

    vector(cand_feat, ctx_feat) -> list[float]       in FEATURE_NAMES order

`cand_feat` and `ctx_feat` are the dicts the packet renderer makes (ml/m1/packet.py `candidate_features`,
`context_features`); the engine's trained scorer will build the same dicts at runtime, so training and serving
share this function. Standard library only (it runs on CARC without the engine).

In Bradley-Terry only r(s, a) - r(s, b) matters, so a feature that depends on the situation alone cancels out.
The situation therefore enters through products with candidate features: "a rising beat early" and "a rising
beat after the truth is out" get different weights.
"""

from __future__ import annotations

from collections.abc import Mapping

CAND_KEYS = ("fit", "slope_gap", "tension_slope", "target_slope", "priority", "weight", "minutes", "n_steps", "n_asks",
             "max_turns", "n_reveals", "is_spine")
#: candidate features crossed with the situation, and the situation features they are crossed with
CROSS_CAND = ("fit", "tension_slope", "is_spine", "n_reveals", "priority")
CROSS_CTX = ("phase_early", "phase_mid", "phase_late", "tension_measured", "leo_dead_revealed", "julian_composure",
             "mia_composure")

FEATURE_NAMES = [*CAND_KEYS, *(f"{c}*{x}" for c in CROSS_CAND for x in CROSS_CTX)]

#: the situation alone, for the generate score r0(s) of C-linear (train/bt_linear.py): unlike r(s, c) it is not
#: differenced away, it is compared with r(s, c) ("play the candidate, or improvise?"). ml/m1/packet.py
#: `context_features` keys.
GEN_FEATURES = ("story_min", "turn", "tension_measured", "phase_early", "phase_mid", "phase_late", "julian_composure",
                "mia_composure", "side", "couple_unity", "player_suspicion", "nora_pressure", "n_revealed",
                "leo_dead_revealed", "n_claims", "n_scenes", "crate_opened")


def vector(cand: Mapping[str, float], ctx: Mapping[str, float]) -> list[float]:
    out = [float(cand.get(k, 0.0)) for k in CAND_KEYS]
    out += [float(cand.get(c, 0.0)) * float(ctx.get(x, 0.0)) for c in CROSS_CAND for x in CROSS_CTX]
    return out


def gen_vector(ctx: Mapping[str, float]) -> list[float]:
    return [float(ctx.get(k, 0.0)) for k in GEN_FEATURES]


def a_score(cand: Mapping[str, float]) -> float:
    """Scorer A on the same features: weight * (1 + priority) * exp(-|target_slope - slope|)
    (engine/models/scorer.py HandwrittenScorer); `fit` is the exp term."""
    return float(cand["weight"]) * (1.0 + float(cand["priority"])) * float(cand["fit"])
