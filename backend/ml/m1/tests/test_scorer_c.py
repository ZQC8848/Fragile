"""The trained scorer C inside the engine (engine/models/scorer.py LearnedScorer).

- parity: for every paired decision, the engine's C scores each candidate exp(r) with r computed from features
  it builds itself at runtime, and r equals the model applied to the features stored in packets.jsonl for that
  decision (the training data). Same inputs, same functions, same number.
- the real drama manager decides with scorer C and logs C scores, not the B stand-in.
- without a model, C still falls back to B, visibly.
"""

from __future__ import annotations

import asyncio
import math

import pytest

from engine.clock import StoryClock
from engine.dm import DramaManager, TensionArc
from engine.models import scorer as scorer_mod
from engine.models.scorer import Candidate, LearnedScorer, LLMOffsetScorer, ScoringContext
from ml.m1.beats_at import pool_at
from ml.m1.common import read_jsonl
from ml.m1.train.bt_linear import fit


@pytest.fixture
def registry(built, tmp_path, monkeypatch):
    model = fit(read_jsonl(built["dir"] / "bt_train.jsonl"), epochs=300)
    model.save(tmp_path / "vtest" / "model.json")
    monkeypatch.setattr(scorer_mod, "M1_REGISTRY", tmp_path)
    monkeypatch.setenv("MODEL_SCORER", "trained@vtest")
    return model


def _candidates(dp):
    at = pool_at(dp["commit"])
    out = []
    for c in dp["candidates"]:
        beat = None if c["beat_id"] == "GENERATE_NEW" else at.get(c["beat_id"])
        if c["beat_id"] != "GENERATE_NEW" and beat is None:
            continue  # a generated beat whose content is not logged
        entry = next((e for e in beat.entries if e["id"] == c["entry"]), None) if beat else None
        out.append(Candidate(beat=beat, priority=c["priority"], entry=entry, target_slope=c["target_slope"]))
    return out


def test_engine_scores_equal_the_model_on_the_training_features(built, registry):
    packets = {p["dp_id"]: p for p in built["packets"]}
    paired = {p["dp_id"] for p in built["pairs"]}
    c = LearnedScorer(LLMOffsetScorer())
    checked = 0
    for dp in built["dps"]:
        if dp["dp_id"] not in paired:
            continue
        pk = packets[dp["dp_id"]]
        ctx = ScoringContext(dp["state"], "", dp["decision_idx"], dp["tension_measured"])
        res = {r.candidate_id: r for r in asyncio.run(c.score(ctx, _candidates(dp)))}
        for bid in pk["cands"]:
            want = registry.score(pk["cand_features"][bid], pk["context_features"])
            assert math.isclose(math.log(res[bid].score), want, rel_tol=1e-9, abs_tol=1e-9), (dp["dp_id"], bid)
            assert res[bid].reason.startswith("C vtest")
            checked += 1
        if "GENERATE_NEW" in res:  # the same odds as under A, whatever the reward's shift
            best = max(r.score for k, r in res.items() if k != "GENERATE_NEW")
            assert math.isclose(res["GENERATE_NEW"].score, scorer_mod.C_GENERATE_NEW_SHARE * best)
    assert checked == len({(p["dp_id"], x) for p in built["pairs"] for x in (p["a"], p["b"])})


def test_the_drama_manager_decides_with_c(built, registry):
    dp = next(d for d in built["dps"] if d["dp_id"] in {p["dp_id"] for p in built["pairs"]})
    dm = DramaManager(pool_at(dp["commit"]).pool, TensionArc.from_file(), StoryClock.from_file(), scorer="trained", tau=1.0, seed=0)
    d = asyncio.run(dm.decide(dp["state"], dp["turn_ns"], decision_idx=dp["decision_idx"], state_text="", tension=dp["tension_measured"]))
    assert d.kind in ("scored", "generate") and d.scorer_used == "C"
    shelf = [c for c in d.candidates if c["beat_id"] != "GENERATE_NEW"]
    assert shelf and all("C" in c["scores"] and c["reasons"]["C"].startswith("C vtest") for c in shelf)


def test_without_a_model_c_still_delegates_to_b(tmp_path, monkeypatch):
    monkeypatch.setattr(scorer_mod, "M1_REGISTRY", tmp_path / "empty")
    monkeypatch.delenv("MODEL_SCORER", raising=False)
    c = LearnedScorer(LLMOffsetScorer())
    assert c.delegates
    ctx = ScoringContext({"story_min": 0}, "", 0, 1.0)
    res = asyncio.run(c.score(ctx, [Candidate(beat=None)]))
    assert res[0].reason.startswith("[C=stub->B")
