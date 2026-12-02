"""P5: judge scoring with provenance, the audit report (with human ratings), position bias, the label gate,
and the one-time split move. Everything runs on the offline mocks."""

from __future__ import annotations

import argparse
import json

import pytest

from ml.annotate import tension_store as store
from ml.data import sample_tension as st
from ml.data import splits as splits_mod
from ml.judge import label, position, report, score

FROZEN = {"sessions": {"s1": {"split": "dev"}, "s2": {"split": "dev"}, "s3": {"split": "dev"}, "t1": {"split": "test"}}}


def window(session, turn, declared=2.0):
    turns = [{"turn": t, "lines": [f"NARRATION: {session} turn {t} " + "word " * (10 + t)]} for t in range(max(0, turn - 3), turn + 1)]
    return {"id": f"{session}:t{turn:03d}:n4", "session": session, "round": "r9", "status": "ended", "turn": turn, "is_last_turn": False,
            "packet": {"window_version": 1, "truncated": False, "premise": ["p"], "recap": [], "turns": turns}, "text": "",
            "features": {f: turn for f in report.FEATURES}, "hidden": {"declared_tension": declared, "story_phase": "mid"}}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    wdir, runs, annot = tmp_path / "w", tmp_path / "runs", tmp_path / "annot"
    wdir.mkdir()
    rows = [window(s, t) for s in ("s1", "s2", "s3", "t1") for t in range(4, 24, 4)]
    (wdir / "windows-r9.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(splits_mod, "load", lambda path=None: FROZEN)
    return wdir, runs, annot


def test_score_records_provenance_and_resumes(env):
    wdir, runs, annot = env
    assert score.main(["--run", "a", "--split", "dev", "--judges", "judge", "tension", "--repeats", "2"], runs, wdir, annot) == 0
    recs = [json.loads(x) for x in (runs / "a.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(recs) == 3 * 5 * 2 * 2
    r = recs[0]
    for k in ("judge", "provider", "model", "mock", "prompt_version", "prompt_hash", "packet_hash", "window_version", "repeat", "raw", "tension"):
        assert k in r
    assert r["mock"] is True and r["prompt_version"] >= 2
    # same run again: everything done, nothing new written
    assert score.main(["--run", "a", "--split", "dev", "--judges", "judge", "tension", "--repeats", "2"], runs, wdir, annot) == 0
    assert len((runs / "a.jsonl").read_text(encoding="utf-8").splitlines()) == 60


def test_score_refuses_test_without_final(env):
    wdir, runs, annot = env
    assert score.main(["--run", "t", "--split", "test"], runs, wdir, annot) == 1
    assert score.main(["--run", "t", "--split", "test", "--final"], runs, wdir, annot) == 0


def test_report_with_human_ratings(env, monkeypatch):
    wdir, runs, annot = env
    rows = [json.loads(x) for x in (wdir / "windows-r9.jsonl").read_text(encoding="utf-8").splitlines()]
    dev = [r for r in rows if r["session"] != "t1"]
    task = st.build_set("pilot", [{**r, "_cell": ("mid", "mid"), "_tags": set()} for r in dev], {"split": "dev"})
    st.write_set(task, annot)
    for k, it in enumerate(task["items"]):
        for rater, delta in (("a", 0), ("b", 0), ("c", 1)):
            store.add_rating("pilot", {"rater": rater, "item_id": it["item_id"], "score": min(5, k % 5 + delta), "confidence": 2}, annot)
    assert score.main(["--run", "p", "--set", "pilot", "--judges", "judge", "tension"], runs, wdir, annot) == 0
    monkeypatch.setattr(report, "AUDIT_DIR", runs / "audit")
    args = argparse.Namespace(name="t", runs=["p"], set="pilot", rewrites=None, position=None)
    rep = report.build(args, runs_dir=runs, windows_dir=wdir, annot_dir=annot)
    h = rep["humans"]
    assert h["ratings"] == 45 and h["items_with_3plus"] == 15 and h["alpha_ordinal"]["point"] > 0.8
    assert set(h["judges"]) == {"judge", "tension"} and h["judges"]["judge"]["vs_loo"]["n"] == 45
    assert rep["checks"]["human ratings (α and judge vs humans)"] and not rep["checks"]["all results from real judges (no mock)"]
    md = report.markdown(rep)
    assert "WARNING" in md and "Ordinal α" in md


def test_position_summary_detects_a_first_position_judge():
    recs = []
    for i in range(4):
        recs.append({"ok": True, "judge": "j", "mock": False, "pair_id": f"p{i}", "order": "xy", "preference": "A", "winner": "x", "picked_first": True})
        recs.append({"ok": True, "judge": "j", "mock": False, "pair_id": f"p{i}", "order": "yx", "preference": "A", "winner": "y", "picked_first": True})
    s = position.summarize(recs)["j"]
    assert s == {"pairs": 4, "consistent": 0.0, "reversal": 1.0, "first_wins": 1.0, "tie_rate": 0.0, "mock": False}


def test_label_gate_and_test_refusal(env, tmp_path):
    wdir, _, _ = env
    labels = tmp_path / "labels"
    assert label.main(["--run", "x", "--split", "dev"], labels, wdir) == 1  # no audit
    audit = tmp_path / "audit.json"
    audit.write_text(json.dumps({"checks": {c: True for c in label.GATE}}), encoding="utf-8")
    assert label.main(["--run", "x", "--split", "dev", "--audit", str(audit)], labels, wdir) == 0
    meta = json.loads((labels / "x.meta.json").read_text(encoding="utf-8"))
    assert meta["gate_problems"] == [] and meta["ok"] == 15
    assert label.main(["--run", "y", "--split", "test", "--override-gate", "no"], labels, wdir) == 1
    assert label.labelled_sessions(labels) == {"s1", "s2", "s3"}


def test_reassign_once_and_never_after_labels(tmp_path):
    path = tmp_path / "splits.json"
    splits_mod.freeze({"a": {"split": "train"}, "b": {"split": "train"}, "c": {"split": "train"}}, path, today="2026-11-25")
    frozen = splits_mod.reassign(["a"], "test", "minimum test plan", path, labelled=set(), today="2026-11-25")
    assert frozen["sessions"]["a"] == {"split": "test", "moved_from": "train", "reason": "minimum test plan", "moved": "2026-11-25", "frozen": "2026-11-25"}
    assert frozen["moves"][0]["sessions"] == ["a"]
    with pytest.raises(splits_mod.SplitConflict):
        splits_mod.reassign(["a"], "dev", "again", path)
    with pytest.raises(splits_mod.SplitConflict):
        splits_mod.reassign(["b"], "test", "x", path, labelled={"b"})
    # refreezing from the manifest (which still says train) is not a conflict for a moved session
    splits_mod.freeze({"a": {"split": "train"}}, path)
