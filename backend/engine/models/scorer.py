"""M1, the beat scorer, behind one interface with three paths (backend-design.md §4.1, §7.2).

    score(ctx, candidates) -> list[ScoreResult]

    rule     A  Façade handwritten: weight * (1 + priority) * exp(-|target_slope - slope|)
    llm      B  A's base weight + an integer offset (-5..+5) a frozen LLM assigns per candidate
    trained  C  the LoRA reward model; until it exists it delegates to B and says so in `reason`
    random      uniform, the report's floor

The target slope is per candidate: the tension arc is indexed by story minutes, so a 1.5-minute beat and a
1-minute beat aim at different points on it (data/tension_curve.yaml). The pseudo-candidate GENERATE_NEW is
present unless the convergence rule removed it.
"""

from __future__ import annotations

import json
import math
import os
import random
from dataclasses import dataclass, field
from typing import Any

from engine.beats import GENERATE_NEW_ID, Beat
from engine.llm import LLMOutputError, get_client
from engine.models.prompts import BUILTIN_V0, system_prompt
from engine.paths import BACKEND_DIR, SCHEMAS_DIR

SCORER_SCHEMA = json.loads((SCHEMAS_DIR / "llm" / "scorer.json").read_text(encoding="utf-8"))

#: scorer letters used in logs and the Console, by path
LETTER = {"rule": "A", "llm": "B", "trained": "C", "random": "random"}


@dataclass
class Candidate:
    beat: Beat | None  # None => GENERATE_NEW
    priority: float = 0.0
    entry: dict[str, Any] | None = None
    #: desired tension change, in slope units, if this beat is played now
    target_slope: float = 0.0

    @property
    def id(self) -> str:
        return self.beat.id if self.beat else GENERATE_NEW_ID

    @property
    def title(self) -> str:
        return self.beat.title if self.beat else "Generate a new beat (LLM)"

    @property
    def origin(self) -> str:
        return self.beat.origin if self.beat else "generated"

    @property
    def type(self) -> str:
        return self.beat.type if self.beat else "generated"

    @property
    def tension_slope(self) -> float:
        return self.beat.tension_slope if self.beat else 0.0

    def base_weight(self) -> float:
        w = self.beat.weight if self.beat else 1.0
        return w * (1.0 + self.priority)

    def text(self) -> str:
        if self.beat:
            entry = f" entry: {self.entry['opening']}" if self.entry else ""
            return self.beat.text_for_scorer() + entry
        return (
            "type=generated; slope=?; a brand-new beat the LLM would author now, fitting the current state; "
            "choose this only when no shelf beat above fits the moment."
        )


@dataclass
class ScoreResult:
    candidate_id: str
    score: float
    reason: str = ""


@dataclass
class ScoringContext:
    state: dict[str, Any]
    state_text: str
    decision_idx: int
    tension: float
    recent_dialogue: list[str] = field(default_factory=list)
    last_input: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
class HandwrittenScorer:
    id = "A"

    async def score(self, ctx: ScoringContext, cands: list[Candidate]) -> list[ScoreResult]:
        n_shelf = sum(1 for c in cands if c.beat)
        out = []
        for c in cands:
            if c.beat is None:
                s = 1.0 if n_shelf == 0 else 0.08
                out.append(ScoreResult(c.id, s, "fallback only" if n_shelf else "nothing eligible"))
                continue
            fit = math.exp(-abs(c.target_slope - c.tension_slope))
            out.append(ScoreResult(c.id, c.base_weight() * fit, f"fit={fit:.2f} target_slope={c.target_slope:+.1f}"))
        return out


class RandomScorer:
    id = "random"

    def __init__(self, seed: int | None = None):
        self.rng = random.Random(seed)

    async def score(self, ctx: ScoringContext, cands: list[Candidate]) -> list[ScoreResult]:
        return [ScoreResult(c.id, self.rng.random(), "random") for c in cands]


_SCORER_SYSTEM = """You are the drama manager of an interactive drama. Re-weight candidate beats so the story follows
its intended tension arc while staying coherent with what the player just did. You never write dialogue here; you
only judge which mini-scene should come next.

Return ONLY JSON of the form:
{"offsets": [{"id": "<candidate id>", "offset": <integer -5..5>, "reason": "<one short sentence>"}]}
Rules:
- Positive offset = this beat fits the moment and the arc. Negative = wrong moment, tone-deaf, or redundant.
- If NO shelf beat plausibly follows the player's last input, give GENERATE_NEW a high positive offset.
- Otherwise keep GENERATE_NEW at or below 0.
- Each candidate has a target_slope: the tension change the arc wants if that beat is played now."""
BUILTIN_V0.setdefault("scorer", _SCORER_SYSTEM)


class LLMOffsetScorer:
    id = "B"

    def __init__(self, temperature: float = 0.2):
        self.client = get_client("scorer", temperature, mock_handler=_mock_scorer)
        self.last_meta: dict[str, Any] = {}

    async def score(self, ctx: ScoringContext, cands: list[Candidate]) -> list[ScoreResult]:
        listing = "\n".join(
            f"- id={c.id} | base_weight={c.base_weight():.2f} | target_slope={c.target_slope:+.1f} | {c.text()}" for c in cands
        )
        user = (
            f"STATE: {ctx.state_text}\n"
            f"MEASURED_TENSION: {ctx.tension:.2f} (decision #{ctx.decision_idx})\n"
            "RECENT_DIALOGUE:\n" + ("\n".join(ctx.recent_dialogue[-6:]) or "(none)") + "\n"
            f"LAST_PLAYER_INPUT: {json.dumps(ctx.last_input, ensure_ascii=False) if ctx.last_input else '(none)'}\n\n"
            f"CANDIDATES:\n{listing}"
        )
        err = ""
        try:
            prompt = system_prompt("scorer")
            res = await self.client.call_json(prompt.text, user, schema=SCORER_SCHEMA, prompt_version=prompt.version)
            offsets = {o["id"]: o for o in res.data.get("offsets", [])}
            self.last_meta = res.meta()
        except LLMOutputError as e:
            offsets = {}
            self.last_meta = e.result.meta()
            err = "scorer B output unusable; base weights"
        out = []
        for c in cands:
            o = offsets.get(c.id, {})
            off = max(-5.0, min(5.0, float(o.get("offset", 0) or 0)))
            base = c.base_weight() if c.beat else 1.0
            out.append(ScoreResult(c.id, max(0.05, base + off), str(o.get("reason") or err)))
        return out


#: trained M1 models, one directory per version: backend/ml/registry/m1/<version>/model.json (backend-design.md §7.1)
M1_REGISTRY = BACKEND_DIR / "ml" / "registry" / "m1"
#: GENERATE_NEW has no features the trained model could score. A reward is only defined up to a shift (only
#: differences are trained), so a fixed score would be arbitrary against exp(r); it gets this share of the best
#: shelf candidate's score instead, the same odds as under scorer A (0.08 against shelf scores near 1)
C_GENERATE_NEW_SHARE = 0.08


def _m1_version() -> str | None:
    """MODEL_SCORER=trained@v1 (or C@v1) names the version; without one, the newest in the registry."""
    raw = (os.getenv("MODEL_SCORER") or "").strip()
    if "@" in raw:
        return raw.split("@", 1)[1].strip() or None
    if not M1_REGISTRY.is_dir():
        return None
    versions = sorted((d.name for d in M1_REGISTRY.iterdir() if (d / "model.json").exists()),
                      key=lambda v: (len(v), v))
    return versions[-1] if versions else None


class LearnedScorer:
    """M1, the trained reward model (C). Loads backend/ml/registry/m1/<version>/model.json (a C-linear model from
    ml/m1/train/bt_linear.py) and scores each shelf candidate exp(r(s, b)), so the DM's p ~ score ** (1 / tau)
    becomes a softmax over the reward. The features are built by the same functions the training data used
    (ml/m1/packet.py, ml/m1/train/features.py).

    With no model in the registry, or one that cannot be loaded, it delegates to B and says so in `reason`
    (`[C=stub->B]`), as before."""

    id = "C"

    def __init__(self, inner: LLMOffsetScorer):
        self.inner = inner
        self._model: Any = None
        self._loaded_from: str | None = None
        self.load_error: str | None = None

    @property
    def delegates(self) -> bool:
        return self._load() is None

    def _load(self) -> Any:
        version = _m1_version()
        if version is None:
            return None
        path = M1_REGISTRY / version / "model.json"
        if self._loaded_from == str(path):
            return self._model
        try:
            from ml.m1.train.bt_linear import LinearReward  # the ml package sits next to engine in backend/

            self._model, self._loaded_from, self.load_error = LinearReward.load(path), str(path), None
            self._model.version = version
        except Exception as e:  # noqa: BLE001 - a broken or missing model falls back to B, visibly
            self._model, self._loaded_from, self.load_error = None, str(path), f"{e.__class__.__name__}: {e}"
        return self._model

    async def score(self, ctx: ScoringContext, cands: list[Candidate]) -> list[ScoreResult]:
        model = self._load()
        if model is None:
            res = await self.inner.score(ctx, cands)
            why = f" ({self.load_error})" if self.load_error else ""
            return [ScoreResult(r.candidate_id, r.score, f"[C=stub->B{why}] {r.reason}") for r in res]
        from ml.m1.packet import candidate_features, context_features

        tension = ctx.tension
        cfeat = context_features(ctx.state, tension, int(ctx.state.get("turn_count", 0)))
        scored: dict[str, ScoreResult] = {}
        for c in cands:
            if c.beat is None:
                continue
            # the decision log, and so the training data, keeps target_slope rounded to 2 places (dm/manager.py)
            logged = {"priority": c.priority, "tension_slope": c.tension_slope, "target_slope": round(c.target_slope, 2)}
            r = model.score(candidate_features(logged, c.beat), cfeat)
            scored[c.id] = ScoreResult(c.id, math.exp(max(-30.0, min(30.0, r))), f"C {model.version}: r={r:+.2f}")
        best = max((r.score for r in scored.values()), default=None)
        gen = ScoreResult(GENERATE_NEW_ID, 1.0 if best is None else C_GENERATE_NEW_SHARE * best,
                          "C: nothing on the shelf" if best is None else f"C: generate at {C_GENERATE_NEW_SHARE:g} x the best shelf beat")
        return [scored[c.id] if c.beat is not None else gen for c in cands]


def _mock_scorer(system: str, user: str) -> dict[str, Any]:
    """Deterministic offline scorer: favours spine beats whose slope matches their target, keeps GENERATE_NEW low."""
    offsets = []
    for line in user.splitlines():
        if not line.startswith("- id="):
            continue
        cid = line.split("id=")[1].split(" |")[0].strip()
        if cid == GENERATE_NEW_ID:
            offsets.append({"id": cid, "offset": -3, "reason": "shelf beats fit; no need to improvise"})
            continue
        target = float(line.split("target_slope=")[1].split()[0])
        slope = float(line.split("slope=", 2)[2].split(";")[0]) if line.count("slope=") >= 2 else 0.0
        off = (2 if "type=spine" in line else 0) + (1 if abs(slope - target) < 1 else -1)
        offsets.append({"id": cid, "offset": off, "reason": "mock: spine+slope heuristic"})
    return {"offsets": offsets}


def make_scorers(seed: int | None = None) -> dict[str, Any]:
    """{path: scorer} for the DM: rule=A, llm=B, trained=C, random."""
    b = LLMOffsetScorer()
    return {"rule": HandwrittenScorer(), "llm": b, "trained": LearnedScorer(b), "random": RandomScorer(seed)}
