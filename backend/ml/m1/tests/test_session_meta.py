"""Unit checks of the session metadata (engine, local edits), the split assignment and the CV groups. No packs."""

from __future__ import annotations

from collections import Counter

from ml.m1.common import content_edits, engine_meta, model_family
from ml.m1.extract import assign_splits
from ml.m1.train.splits import cv_groups

CODEX = dict.fromkeys(("guard", "narrator", "options", "proposer", "review", "scorer", "tension"), "codex_cli:default")
PATHS = ("backend/prompts/", "backend/data/", "backend/engine/", "schemas/")
ALLOWED = ("backend/engine/llm/client.py",)
RULE = {"seed": "t", "ratios": {"train": 0.7, "dev": 0.15, "test": 0.15}, "by": ["engine_family", "dm_policy"], "folds": 5}


def test_model_family():
    assert model_family("openai:deepseek-flash") == "deepseek"
    assert model_family("claude_cli:claude-haiku-5-5") == model_family("sonnet") == "claude"
    assert model_family("codex_cli:default") == "gpt"
    assert model_family(None) == "unknown"


def test_two_names_of_one_engine_setup_share_a_family():
    a = engine_meta({"engine": "codex", "engine_roles": CODEX})
    b = engine_meta({"engine": "all-gpt", "engine_roles": CODEX})
    assert a["engine_family"] == b["engine_family"] == "gpt" and a["engine_source"] == "logged"
    assert a["scorer_model"] == "codex_cli:default"


def test_older_records_infer_the_family_from_the_models_used():
    old = engine_meta({"usage": {"by_model": {"openai:deepseek-flash": {}, "openai:deepseek-v4-pro": {}}}})
    assert old["engine_family"] == "deepseek" and old["engine_source"] == "inferred" and old["narrator_model"] is None
    mixed = engine_meta({"usage": {"by_model": {"openai:deepseek-flash": {}, "claude_cli:sonnet": {}}}})
    assert mixed["engine_family"] == "unknown"


def test_content_edits():
    assert content_edits({"dirty": False}, PATHS, ALLOWED) == []
    assert content_edits({"dirty": True, "changed": [".claude/launch.json", "backend/selfplay/profiles.py"]}, PATHS, ALLOWED) == []
    assert content_edits({"dirty": True, "changed": ["backend/engine/llm/client.py"]}, PATHS, ALLOWED) == []
    assert content_edits({"dirty": True, "changed": ["backend/prompts/narrator_v2.md", "backend/engine/llm/client.py"]},
                         PATHS, ALLOWED) == ["backend/prompts/narrator_v2.md"]
    assert content_edits({"dirty": True}, PATHS, ALLOWED) is None  # dirty, but the record does not say what changed


def _metas(n: int) -> list[dict]:
    fams, pols = ("claude", "gpt", "deepseek"), ("A", "B", "explore_hot", "explore_random")
    return [{"session": f"s{i:04d}", "engine_family": fams[i % 3], "dm_policy": pols[(i // 3) % 4]} for i in range(n)]


def test_assignment_is_deterministic_balanced_and_stratified():
    metas = _metas(400)
    out = assign_splits(metas, RULE)
    assert out == assign_splits(list(reversed(metas)), RULE)  # the input order does not matter
    split = Counter(s for s, _ in out.values())
    assert split == {"train": 280, "dev": 60, "test": 60}
    for fam in ("claude", "gpt", "deepseek"):  # every group gets about its share
        group = [out[m["session"]][0] for m in metas if m["engine_family"] == fam]
        assert abs(group.count("test") / len(group) - 0.15) < 0.03
    folds = Counter(f for _, f in out.values())
    assert set(folds) == set(range(5)) and max(folds.values()) - min(folds.values()) <= 1
    assert assign_splits(metas, {**RULE, "seed": "other"}) != out  # the seed decides the draw


def test_cv_groups_never_split_a_session():
    rows = [{"session": f"s{i % 40}", "meta": {"fold": (i % 40) % 5, "engine_family": ("claude", "gpt")[i % 2]}} for i in range(200)]
    for by in ("fold", "session"):
        groups = cv_groups(rows, by)
        owner = {}
        for g, idx in groups.items():
            for i in idx:
                assert owner.setdefault(rows[i]["session"], g) == g
        assert sum(len(i) for i in groups.values()) == len(rows)
    assert set(cv_groups(rows, "engine")) == {"claude", "gpt"}
    no_fold = [{"session": r["session"], "meta": {}} for r in rows]  # older rows: a fold from the session hash
    assert len(cv_groups(no_fold, "fold")) <= 5
