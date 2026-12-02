"""M4 data pipeline: frozen session splits and window extraction from packed self-play sessions."""

from __future__ import annotations

import json

import pytest

from ml.data import extract_windows as ex
from ml.data import splits
from selfplay.pack import pack_session


def write_manifest(root, round_name, sessions):
    d = root / round_name
    d.mkdir(parents=True)
    (d / "shard-01.json").write_text(json.dumps({"sessions": [
        {"id": sid, "split": sp, "dm": {"policy": "B"}, "player_profile": "p"} for sid, sp in sessions]}), encoding="utf-8")


def test_freeze_refuses_split_changes(tmp_path):
    mdir, path = tmp_path / "manifests", tmp_path / "splits.json"
    write_manifest(mdir, "r1", [("r1-0", "train"), ("r1-1", "test")])
    frozen = splits.freeze(splits.manifest_sessions(manifests_dir=mdir), path, today="2026-11-21")
    assert frozen["sessions"]["r1-1"]["split"] == "test"
    with pytest.raises(splits.SplitConflict):
        splits.freeze({"r1-1": {"split": "train", "round": "r1"}}, path)
    # adding new sessions is fine and keeps the old ones untouched
    splits.freeze({"r2-0": {"split": "dev", "round": "r2"}}, path)
    assert set(splits.load(path)["sessions"]) == {"r1-0", "r1-1", "r2-0"}
    with pytest.raises(splits.SplitConflict):
        splits.assert_not_test(["r1-0", "r1-1"], splits.load(path), purpose="prompt tuning")


def test_readiness_counts_sessions_against_targets():
    frozen = {"sessions": {f"s{i}": {"split": "test"} for i in range(14)} | {"d0": {"split": "dev"}}}
    r = splits.readiness(frozen)
    assert r["targets"]["test"]["ready"] is True and r["targets"]["pilot"]["ready"] is False
    assert r["targets"]["test"]["ratings"] == 120


def fake_session(root, sid, split="dev", policy="explore_hot"):
    d = root / sid
    d.mkdir(parents=True)
    turns = []
    for t in range(3):
        turns.append({"turn": t, "input": {"channels": {"speech": f"line {t}", "action": "", "expression": "", "addressee": "mia"}} if t else None,
                      "narrator": {"segments": [{"kind": "narration", "text": f"Passage {t}!"}]},
                      "state": {"turn_count": t, "tension": 1 + t, "story_min": 3.0 * t, "story_phase": "early", "revealed": []}})
    (d / "turns.jsonl").write_text("\n".join(json.dumps(x) for x in turns), encoding="utf-8")
    (d / "player.jsonl").write_text(json.dumps({"turn": 2, "violate": "npc_speech", "outcome": "played"}), encoding="utf-8")
    (d / "selfplay.json").write_text(json.dumps({"session": sid, "round": "r9", "split": split, "status": "ended",
                                                 "dm": {"policy": policy}, "player_model": "m"}), encoding="utf-8")
    (d / "session.json").write_text(json.dumps({"tension_trace": [{"turn": 2, "tension": 3.0, "estimate": {"active": "llm"}}]}), encoding="utf-8")
    return d


def test_extract_windows_keeps_hidden_fields_apart(tmp_path):
    packs = tmp_path / "packs"
    pack_session(fake_session(tmp_path / "raw", "r9-0"), packs / "r9" / "shard-01" / "r9-0.tar.gz")
    summary = ex.extract("r9", n=2, packs_dir=packs, out_dir=tmp_path / "out")
    assert summary["windows"] == 3 and summary["by_split"] == {"dev": 3}
    rows = [json.loads(x) for x in (tmp_path / "out" / "windows-r9.jsonl").read_text(encoding="utf-8").splitlines()]
    last = rows[-1]
    assert last["id"] == "r9-0:t002:n2" and last["is_last_turn"]
    assert [t["turn"] for t in last["packet"]["turns"]] == [1, 2]
    assert last["hidden"]["declared_tension"] == 3 and last["hidden"]["runtime_estimate_v1"]["tension"] == 3.0
    assert last["stress"] == {"dm_policy": "explore_hot", "stress_policy": True, "forced_violation_in_window": True}
    assert last["features"]["exclamations"] == 2
    # the rendered text a rater sees carries none of the hidden fields
    assert "story_min" not in last["text"] and "tension" not in last["text"].lower()


def test_unassigned_sessions_get_a_fixed_dev_test_split(tmp_path):
    found = {f"rx-{i:04d}": {"split": "unassigned", "round": "rx"} for i in range(20)}
    found["old-0000"] = {"split": "train", "round": "old"}
    a = splits.assign_unassigned(found)
    assert a == splits.assign_unassigned(found)                       # deterministic
    assert a["old-0000"]["split"] == "train"                           # manifest splits untouched
    rx = [v["split"] for k, v in a.items() if k.startswith("rx-")]
    assert sorted(set(rx)) == ["dev", "test"] and rx.count("dev") == 10
    path = tmp_path / "splits.json"
    frozen = splits.freeze(a, path=path, today="2026-12-01")
    # re-freezing from the manifest (still "unassigned") keeps the frozen split, and raises no conflict
    again = splits.freeze(found, path=path, today="2026-12-02")
    assert {k: v["split"] for k, v in again["sessions"].items()} == {k: v["split"] for k, v in frozen["sessions"].items()}
