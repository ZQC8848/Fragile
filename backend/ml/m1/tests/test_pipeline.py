"""Acceptance checks A-F, H, I of the M1 data pipeline on every pack in the repository.

The exact numbers (A) are checked on the three rounds they were counted on independently, before the pipeline
existed; every other check runs on all rounds, so a new round is held to the same rules.
"""

from __future__ import annotations

import filecmp
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import jsonschema
import pytest

from ml.m1 import dataset, extract, packet, pairs
from ml.m1.beats_at import pool_at
from ml.m1.common import STAGE_FILES, read_jsonl
from ml.m1.packet import render_passage
from selfplay.pack import PACKS_DIR, read_pack

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "prompts" / "judge_v3.schema.json").read_text(encoding="utf-8"))
FIT_SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "prompts" / "judge_fit_v3.schema.json").read_text(encoding="utf-8"))


# -- A: counts ------------------------------------------------------------------------------------------
#: the rounds the exact numbers were counted on (independently, from the raw packs). Rounds added later are
#: checked by every other test below, not by these numbers.
KNOWN_ROUNDS = {"base20": 17, "carc-test20": 17, "r1-haosen": 20}


def test_counts_match_the_independent_count(built):
    rounds = {r["round"]: r for r in built["reports"]["extract"]["rounds"]}
    assert {k: rounds[k]["packs"] for k in KNOWN_ROUNDS} == KNOWN_ROUNDS
    kinds = defaultdict(int)
    for k in KNOWN_ROUNDS:
        for kind, v in rounds[k]["decisions_by_kind"].items():
            kinds[kind] += v
    assert dict(kinds) == {"ending": 43, "generate": 44, "must_follow": 253, "scored": 294}
    assert sum(rounds[k]["player_turns"] for k in KNOWN_ROUNDS) == 1479
    assert sum(rounds[k]["decision_points"] for k in KNOWN_ROUNDS) == 294 + 44
    pk = [p for p in built["packets"] if p["round"] in KNOWN_ROUNDS]
    assert sum(1 for p in pk if p["flags"]["turn0"]) == 54
    assert sum(1 for p in pk if not p["flags"]["turn0"] and "the_door" in p["dm"]) == 4
    pr = [p for p in built["pairs"] if p["round"] in KNOWN_ROUNDS]
    assert len(pr) == 82 and len({p["dp_id"] for p in pr}) == 72
    by = defaultdict(int)
    for p in pr:
        by[f"{p['pool']}/{p['split']}"] += 1
    # base20 and carc-test20 were train 42 / dev 8 / test 2 by their manifests; rounds.yaml now sends both to legacy
    assert dict(by) == {"standard/legacy": 52, "nonstandard/nonstandard_test": 30}


# -- B: the state the DM saw ------------------------------------------------------------------------------
def test_decision_state_reconstruction_matches_the_logged_state_text(built):
    assert built["reports"]["extract"]["state_check_failed"] == []
    assert all(dp["state_check"] for dp in built["dps"])


# -- C: candidate content -------------------------------------------------------------------------------
def test_every_recoverable_candidate_renders_from_its_sessions_commit(built):
    assert built["reports"]["packet"]["with_missing"] == []
    for dp, pk in zip(built["dps"], built["packets"], strict=True):
        assert dp["beats_source"] == "git"
        rec = {c["beat_id"] for c in dp["candidates"] if c["recoverable"]}
        assert set(pk["cands"]) == rec
        for c in dp["candidates"]:
            if c["origin"] == "generated" and c["beat_id"] != "GENERATE_NEW":
                assert not c["recoverable"]  # today's packs do not log generated beats' YAML


# -- D: nothing the model may not see ------------------------------------------------------------------------
def _beat_words(commits):
    """Beat ids and titles that cannot occur in prose by accident: ids with an underscore (`downstairs`,
    `confession` are ordinary words) and titles of two words or more."""
    ids, titles = set(), set()
    for c in commits:
        for b in pool_at(c).pool.beats:
            if "_" in b.id:
                ids.add(b.id)
            if " " in b.title:
                titles.add(b.title)
    return ids, titles


def test_no_ids_titles_or_numbers_in_candidate_texts_and_no_ids_in_packets(built):
    ids, titles = _beat_words({dp["commit"] for dp in built["dps"]})
    id_rx = re.compile(r"\b(" + "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True)) + r")\b")
    banned = re.compile(r"type=|slope=|probabilit|priority|base_weight|\{name\}")
    # the packet text quotes the story, where these are ordinary words ("the cheese is a priority", r1-0323):
    # there only the engine's own field syntax counts as a leak
    banned_fields = re.compile(r"type=|slope=|probability[=:]|priority[=:]|base_weight|\{name\}")
    for pk in built["packets"]:
        assert not id_rx.search(pk["text"]), pk["dp_id"]
        assert not banned_fields.search(pk["text"]), pk["dp_id"]
        for bid, text in pk["cands"].items():
            assert not id_rx.search(text), (pk["dp_id"], bid)
            assert not banned.search(text), (pk["dp_id"], bid)
            for t in titles:
                assert t not in text, (pk["dp_id"], bid, t)


def test_recent_layer_stops_before_the_decisions_own_passage(built):
    packs = {}
    for p in PACKS_DIR.glob("*/*/*.tar.gz"):
        packs[p.name.removesuffix(".tar.gz")] = p
    paired = {p["dp_id"] for p in built["pairs"]}
    checked = 0
    for pk in built["packets"]:
        if pk["dp_id"] not in paired:
            continue
        turns = {t["turn"]: t for t in read_pack(packs[pk["session"]])["turns.jsonl"]}
        own = render_passage(turns[pk["turn"]]["narrator"]["segments"])
        assert own and own not in pk["text"], pk["dp_id"]
        # the turn before is there (the window reaches up to the decision)
        prev = render_passage(turns[pk["turn"] - 1]["narrator"]["segments"])
        assert prev in pk["text"], pk["dp_id"]
        checked += 1
    assert checked == len(paired)


# -- E: splits -----------------------------------------------------------------------------------------
def test_splits_follow_the_manifest_and_sessions_never_straddle(built):
    split_of = {}
    for p in built["pairs"]:
        assert split_of.setdefault(p["session"], p["split"]) == p["split"]
        if p["pool"] == "nonstandard":
            assert p["split"] == "nonstandard_test"
        else:
            assert p["split"] in ("train", "dev", "test", "legacy", "excluded")
    for dp in built["dps"]:
        if dp["pool"] != "standard" or dp["content_edits"]:
            continue
        if dp["split_assigned"]:
            assert dp["manifest_split"] in (None, "", "unassigned") and dp["split"] in ("train", "dev", "test")
        elif dp["round"] in ("base20", "carc-test20"):
            assert dp["split"] == "legacy"
        else:
            assert dp["split"] == dp["manifest_split"]


def test_open_splits_are_assigned_balanced_and_every_session_has_a_fold(built):
    """r1 leaves the split open: every session gets train / dev / test (~70/15/15) and a fold 0-4, each engine
    family reaches the test split, and nothing is left unassigned."""
    r1 = {dp["session"]: dp for dp in built["dps"] if dp["round"] == "r1"}
    if not r1:
        pytest.skip("no r1 packs in this checkout")
    assert all(dp["split_assigned"] and dp["fold"] in range(5) for dp in r1.values())
    n = len(r1)
    split = Counter(dp["split"] for dp in r1.values())
    assert abs(split["train"] / n - 0.70) < 0.03 and abs(split["dev"] / n - 0.15) < 0.03 and abs(split["test"] / n - 0.15) < 0.03
    folds = Counter(dp["fold"] for dp in r1.values())
    # dealt over every session of the round; a session without a scored decision (only must-follow beats and the
    # ending) has no decision point, so a fold here can be short by those few
    no_dp = next(r["packs"] for r in built["reports"]["extract"]["rounds"] if r["round"] == "r1") - n
    assert max(folds.values()) - min(folds.values()) <= 1 + no_dp
    for fam in {dp["engine_family"] for dp in r1.values()}:
        assert any(dp["split"] == "test" and dp["engine_family"] == fam for dp in r1.values()), fam
    assert not any(p["split"] == "unassigned" for p in built["pairs"])
    for p in built["pairs"]:  # the session metadata reaches every pair
        assert p["engine_family"] in ("claude", "gpt", "deepseek") and p["player_profile"], p["pair_id"]


# -- F: reproducible ------------------------------------------------------------------------------------
def test_rendering_stages_are_byte_for_byte_reproducible(built, tmp_path):
    extract.run(out_dir=tmp_path)
    packet.run(out_dir=tmp_path)
    pairs.run(out_dir=tmp_path)
    for stage in ("extract", "packets", "pairs"):
        assert filecmp.cmp(built["dir"] / STAGE_FILES[stage], tmp_path / STAGE_FILES[stage], shallow=False), stage
    assert read_jsonl(tmp_path / STAGE_FILES["extract"])[0]["data_version"] == built["dps"][0]["data_version"]


# -- H: judge (mock) --------------------------------------------------------------------------------------
def test_judge_labels_both_orders_validates_and_resumes(built):
    labels = built["labels"]
    assert len(labels) == 2 * len(built["pairs"])
    by_pair = defaultdict(set)
    for lab in labels:
        by_pair[lab["pair_id"]].add(lab["order"])
        a, b = lab["shown_order"]
        yes = {True: "yes", False: "no"}
        jsonschema.validate({"label": {"a": "A", "b": "B"}.get(lab["label"], lab["label"]), "confidence": lab["confidence"],
                             "reasons": lab["reasons"], "fits": {"A": yes[lab["fits"][a]], "B": yes[lab["fits"][b]]},
                             "comment": lab["comment"]}, SCHEMA)
        assert lab["annotator"] == "judge:mock" and lab["prompt_version"] == 3
    assert all(v == {"ab", "ba"} for v in by_pair.values())
    fit_labels = read_jsonl(built["dir"] / STAGE_FILES["judge_fit"])
    singles = read_jsonl(built["dir"] / STAGE_FILES["singles"])
    assert singles and len(fit_labels) == len(singles) and {r["single_id"] for r in fit_labels} == {s["single_id"] for s in singles}
    for lab in fit_labels:
        jsonschema.validate({"fits": "yes" if lab["fits"] else "no", "confidence": lab["confidence"], "reasons": lab["reasons"],
                             "comment": lab["comment"]}, FIT_SCHEMA)
    from ml.m1 import judge
    again = judge.run(out_dir=built["dir"])
    assert again["asked"] == 0 and again["total_labels"] == 2 * len(built["pairs"]) and again["total_fit_labels"] == len(singles)


def test_a_single_is_a_decision_with_one_written_candidate(built):
    pk = {p["dp_id"]: p for p in built["packets"]}
    paired = {p["dp_id"] for p in built["pairs"]}
    for s in read_jsonl(built["dir"] / STAGE_FILES["singles"]):
        assert list(pk[s["dp_id"]]["cands"]) == [s["beat"]] and s["dp_id"] not in paired


def test_older_prompt_labels_are_kept_and_the_newest_complete_version_wins(built, tmp_path):
    """A pair labelled with v2 (the pre-r1 pairs) is not asked again; dataset.py uses the newest version that has
    both orders."""
    import shutil

    from ml.m1 import judge
    for f in (STAGE_FILES["packets"], STAGE_FILES["pairs"]):
        shutil.copy(built["dir"] / f, tmp_path / f)
    old = [{**lab, "prompt_version": 2, "annotation_id": lab["annotation_id"] + "-v2"} for lab in built["labels"][:4]]
    (tmp_path / STAGE_FILES["judge"]).write_text("".join(json.dumps(r) + chr(10) for r in old), encoding="utf-8")
    res = judge.run(out_dir=tmp_path, tasks=("pairs",))
    kept = {(r["pair_id"], r["order"]) for r in old}
    assert res["pairs"]["kept_older_prompt"] == len(kept)
    assert res["asked"] == 2 * len(built["pairs"]) - len(kept)
    v3 = {"order": "ab", "prompt_version": 3}
    assert dataset.newest([{"order": "ab", "prompt_version": 2}, {"order": "ba", "prompt_version": 2}, v3]) == [
        {"order": "ab", "prompt_version": 2}, {"order": "ba", "prompt_version": 2}]
    assert dataset.newest([{"order": "ab", "prompt_version": 2}, v3, {"order": "ba", "prompt_version": 3}])[0]["prompt_version"] == 3
    assert [dataset.pool_fits(v) for v in ([True, True], [False], [True, False], [])] == ["fits", "not_fits", "inconsistent", "pending"]


@pytest.mark.parametrize(
    ("ab", "ba", "verdict", "win"),
    [("a", "b", "preference", "x"), ("a", "a", "inconsistent", None), ("tie", "tie", "tie", None),
     ("both_bad", "both_bad", "both_bad", None), ("a", "tie", "inconsistent", None)],
)
def test_merging_the_two_orders(ab, ba, verdict, win):
    shown = ["x", "y"]
    labs = [{"order": "ab", "label": ab, "shown_order": shown}, {"order": "ba", "label": ba, "shown_order": shown[::-1]}]
    m = dataset.merge(labs)
    assert m["verdict"] == verdict and m["winner"] == win
    assert dataset.merge(labs[:1])["verdict"] == "pending"


# -- I: the training rows can be trained on ------------------------------------------------------------------
def test_bt_rows_are_complete_and_a_tiny_bt_model_learns_the_mock_rule(built):
    rows = read_jsonl(built["dir"] / "bt_train.jsonl") + read_jsonl(built["dir"] / "bt_dev.jsonl")
    assert rows
    pk = {p["dp_id"]: p for p in built["packets"]}
    keys = sorted(rows[0]["chosen_feat"])
    for r in rows:
        p = pk[r["meta"]["dp_id"]]
        assert r["prompt"] == p["text"]
        assert r["chosen_text"] == p["cands"][r["meta"]["chosen_beat"]]
        assert r["rejected_text"] == p["cands"][r["meta"]["rejected_beat"]]
        assert sorted(r["chosen_feat"]) == keys == sorted(r["rejected_feat"])
    # Bradley-Terry with a linear reward on the candidate features, plain gradient descent
    w = [0.0] * len(keys)
    diffs = [[r["chosen_feat"][k] - r["rejected_feat"][k] for k in keys] for r in rows]
    for _ in range(500):
        grad = [0.0] * len(keys)
        for d in diffs:
            z = sum(wi * di for wi, di in zip(w, d, strict=True))
            g = 1 / (1 + math.exp(z))  # d/dz of -log sigmoid(z) is -(1 - sigmoid(z))
            for i, di in enumerate(d):
                grad[i] -= g * di
        w = [wi - 0.1 * gi / len(diffs) for wi, gi in zip(w, grad, strict=True)]
    acc = sum(sum(wi * di for wi, di in zip(w, d, strict=True)) > 0 for d in diffs) / len(diffs)
    assert acc >= 0.95


def test_fits_rows_and_the_generate_score_learn_the_mock_rule(built):
    """The mock says a candidate fits when its fit >= 0.5: C-linear's generate score must find that line."""
    from ml.m1.train.bt_linear import fit, fits_margin
    gen = read_jsonl(built["dir"] / "bt_gen_train.jsonl") + read_jsonl(built["dir"] / "bt_gen_dev.jsonl")
    pairs_rows = read_jsonl(built["dir"] / "bt_train.jsonl")
    assert gen and {r["source"] for r in gen} == {"pair", "single"}
    assert any(r["fits"] for r in gen) and not all(r["fits"] for r in gen)
    for r in gen:
        assert r["fits"] == (r["cand_feat"]["fit"] >= 0.5) and r["meta"]["engine_family"]
    model = fit(pairs_rows, gen_rows=gen, epochs=400)
    acc = sum((fits_margin(model, r) > 0) == r["fits"] for r in gen) / len(gen)
    assert acc >= 0.9
    path = built["dir"] / "gen_model.json"
    model.save(path)
    from ml.m1.train.bt_linear import LinearReward
    again = LinearReward.load(path)
    assert again.gen_score(gen[0]["context_features"]) == model.gen_score(gen[0]["context_features"])


def test_judge_limit_spreads_over_rounds_and_splits(built):
    from ml.m1.judge import stratified
    pick = stratified(built["pairs"], 6)
    strata = {(p["round"], p["split"]) for p in built["pairs"]}
    assert len(pick) == 6 and len({p["pair_id"] for p in pick}) == 6
    assert len({(p["round"], p["split"]) for p in pick}) == min(6, len(strata))
    assert [p["pair_id"] for p in stratified(built["pairs"], 6)] == [p["pair_id"] for p in pick]  # deterministic


def test_long_inputs_drop_the_oldest_recent_turns_first(built):
    from ml.m1.train.text import RECENT, fit_prompt

    def words(t):
        return len(t.split())

    p = max(built["packets"], key=lambda x: len(x["text"]))
    cand = next(iter(p["cands"].values()))
    full = fit_prompt(p["text"], cand, words, 10**9)
    assert full.startswith(p["text"]) and full.endswith(cand)
    head, _, recent = p["text"].partition(RECENT)
    short = fit_prompt(p["text"], cand, words, words(full) // 2)
    assert short.startswith(head + RECENT) and short.endswith(cand)  # state card, ledger and candidate stay
    assert recent.split("\n")[-1] in short  # this turn's input stays
    assert words(short) < words(full)
