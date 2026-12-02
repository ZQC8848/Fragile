"""P4: the tension task sets, the sampler, the append-only ratings store and its REST API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.annotate as annotate_mod
from app.main import app
from ml.annotate import tension_store as store
from ml.data import sample_tension as st


def window(session, turn, declared=2.0, phase="mid", last=False, words=500, exclam=0, confront=0, round_="r9"):
    turns = [{"turn": t, "lines": [f"NARRATION: turn {t}"]} for t in range(max(0, turn - 3), turn + 1)]
    return {"id": f"{session}:t{turn:03d}:n4", "session": session, "round": round_, "status": "ended", "turn": turn,
            "is_last_turn": last, "packet": {"window_version": 1, "truncated": turn < 3, "premise": ["p"], "recap": [], "turns": turns},
            "text": f"text {session} {turn}", "features": {"words_window": words, "exclamations": exclam, "confront_terms": confront},
            "hidden": {"declared_tension": declared, "story_phase": phase}}


FROZEN = {"sessions": {"s1": {"split": "dev"}, "s2": {"split": "dev"}, "s3": {"split": "test"}, "h1": {"split": "dev"}}}


def pool():
    rows = []
    for s in ("s1", "s2"):
        for t in range(0, 24):
            rows.append(window(s, t, declared=[1, 2, 3, 4.5, 3][t % 5], phase=["early", "mid", "late"][t // 8], last=t == 23))
    rows.append(window("s3", 10))
    rows.append(window("h1", 10, round_="nonstd"))
    return rows


def test_sampler_respects_split_cap_overlap_and_rounds():
    elig = st.eligible(pool(), "dev", FROZEN, skip_rounds={"nonstd"})
    assert {r["session"] for r in elig} == {"s1", "s2"}
    chosen = st.sample(elig, n=10, per_session=4, seed=1)
    assert len(chosen) == 8  # capped at 4 per session
    for s in ("s1", "s2"):
        turns = [t for r in chosen if r["session"] == s for t in r["_turns"]]
        assert len(turns) == len(set(turns))  # no shared turns
    tags = set().union(*(r["_tags"] for r in chosen))
    assert {"ending", "drop"} <= tags


def test_sets_are_frozen(tmp_path):
    elig = st.eligible(pool(), "dev", FROZEN, set())
    task = st.build_set("pilot", st.sample(elig, 6, 3, 1), {"split": "dev"})
    assert "hidden" in task and all("declared_tension" not in i for i in task["items"])
    st.write_set(task, tmp_path)
    with pytest.raises(FileExistsError):
        st.write_set(task, tmp_path)
    st.write_set(task, tmp_path, force=True)  # unrated: may be replaced
    store.add_rating("pilot", {"rater": "a1", "item_id": task["items"][0]["item_id"], "score": 3, "confidence": 2}, tmp_path)
    with pytest.raises(FileExistsError):
        st.write_set(task, tmp_path, force=True)  # rated: frozen for good


@pytest.fixture()
def annot(tmp_path, monkeypatch):
    elig = st.eligible(pool(), "dev", FROZEN, set())
    task = st.build_set("pilot", st.sample(elig, 6, 3, 1), {"split": "dev"})
    st.write_set(task, tmp_path)
    monkeypatch.setitem(annotate_mod.ROOT, "dir", tmp_path)
    return task


def test_api_serves_only_the_packet_and_own_progress(annot, tmp_path):
    with TestClient(app) as c:
        sets = c.get("/api/annotate/tension/sets").json()
        assert sets["sets"][0]["set"] == "pilot" and sets["rubric"]["version"] == store.RUBRIC["version"]
        view = c.get("/api/annotate/tension/sets/pilot", params={"rater": "a1"}).json()
        item = view["items"][0]
        assert set(item) == {"item_id", "premise", "recap", "turns", "truncated", "rated"}
        assert "declared" not in str(view) and "hidden" not in view
        # each rater gets their own order
        other = c.get("/api/annotate/tension/sets/pilot", params={"rater": "b2"}).json()
        assert {i["item_id"] for i in other["items"]} == {i["item_id"] for i in view["items"]}

        body = {"rater": "a1", "item_id": item["item_id"], "score": 4, "confidence": 3, "insufficient_context": True, "seconds": 41.2}
        assert c.post("/api/annotate/tension/sets/pilot/ratings", json=body).status_code == 200
        dup = c.post("/api/annotate/tension/sets/pilot/ratings", json={**body, "score": 1})
        assert dup.status_code == 409
        assert c.post("/api/annotate/tension/sets/pilot/ratings", json={**body, "rater": "c3", "score": 6}).status_code == 400
        assert c.post("/api/annotate/tension/sets/pilot/ratings", json={**body, "rater": "Bad Name"}).status_code == 400
        assert c.get("/api/annotate/tension/sets/nope", params={"rater": "a1"}).status_code == 404
        after = c.get("/api/annotate/tension/sets/pilot", params={"rater": "a1"}).json()
        assert after["done"] == 1 and "score" not in str(after["items"])
    saved = store.read_ratings(tmp_path, "pilot")
    assert len(saved) == 1 and saved[0]["score"] == 4 and saved[0]["rubric_version"] == store.RUBRIC["version"]


def test_page_is_served_and_seen_before_is_stored(annot, tmp_path):
    with TestClient(app) as c:
        r = c.get("/annotate")
        assert r.status_code == 200 and "Tension rating" in r.text and "/api/annotate/tension" in r.text
        item = c.get("/api/annotate/tension/sets/pilot", params={"rater": "a1"}).json()["items"][0]
        body = {"rater": "a1", "item_id": item["item_id"], "score": 2, "confidence": 1, "seen_before": True}
        assert c.post("/api/annotate/tension/sets/pilot/ratings", json=body).status_code == 200
    assert store.read_ratings(tmp_path, "pilot")[0]["seen_before"] is True


def test_merge_adds_once_and_rejects_unknown_items(annot, tmp_path):
    from ml.annotate.merge import merge

    item = annot["items"][0]["item_id"]
    store.add_rating("pilot", {"rater": "a1", "item_id": item, "score": 3, "confidence": 2}, tmp_path)
    other = tmp_path / "laptop_b.jsonl"
    recs = [{"set": "pilot", "item_id": item, "rater": "a1", "score": 5},       # already here: skipped, not replaced
            {"set": "pilot", "item_id": item, "rater": "b2", "score": 4},       # new
            {"set": "pilot", "item_id": "pilot-999", "rater": "b2", "score": 1}]  # not in the set: rejected
    other.write_text("".join(__import__("json").dumps(r) + "\n" for r in recs), encoding="utf-8")
    assert merge([other], tmp_path) == {"added": 1, "skipped_existing": 1, "rejected_unknown_item": 1}
    assert merge([other], tmp_path)["added"] == 0
    scores = {(r["rater"], r["score"]) for r in store.read_ratings(tmp_path, "pilot")}
    assert scores == {("a1", 3), ("b2", 4)}
