"""The self-play runner (selfplay.md §7, §7.1, §9): manifest balance, shards, offline sessions with a mock
player, resume, the budget, refusals, pack and check, the report, and the command-line providers."""

from __future__ import annotations

import asyncio
import json
import os
from collections import Counter

import pytest
import yaml

import selfplay.run as run_mod
from engine.llm import USAGE, LLMConfig
from engine.llm.cache import ResponseCache
from engine.llm.client import (
    LLMClient,
    _codex_usage,
    _parse_claude_cli,
    _prune_nulls,
    _strict_schema,
    _strictable,
)
from selfplay import manifest
from selfplay.pack import check_round, pack_shard, read_pack
from selfplay.profiles import PROFILES_FILE, Profiles
from selfplay.run import Spend, run_shard
from tools.selfplay_report import build as build_report

GIT = {"commit": "c0ffee" * 6 + "abcd", "dirty": False}


ENGINE_ROLES = ("review", "narrator", "guard", "tension", "scorer", "options", "proposer")


def mock_profiles(engines: tuple[str, ...] = ("mock",)) -> Profiles:
    """The real profiles file with every engine replaced by offline ones, each played by the mock player."""
    data = yaml.safe_load(PROFILES_FILE.read_text(encoding="utf-8"))
    data["engines"] = {e: {"roles": dict.fromkeys(ENGINE_ROLES, "mock"), "narrator_fallback": []} for e in engines}
    data["plan"] = {"engines": {e: {"share": 1.0, "players": {"mock": 1.0}} for e in engines}}
    data["judge"] = None
    return Profiles(data)


def record_of(m: dict, entry: dict) -> dict:
    """What selfplay.json says about a session played as its manifest entry asks."""
    return {"prompt_versions": m["prompt_versions"], "generator_version": m["generator_version"], "engine": entry["engine"],
            "engine_roles": m["engines"][entry["engine"]], "player_profile": entry["player_profile"],
            "player_provider_model": m["players"][entry["player_profile"]]}


@pytest.fixture
def clean_git(monkeypatch):
    monkeypatch.setattr(run_mod, "git_info", lambda: dict(GIT))


# --------------------------------------------------------------------------- manifest
def test_manifest_deals_engines_and_players_as_planned_and_assigns_no_split():
    prof = Profiles()
    m = manifest.build("rtest", 120, profiles=prof)
    s = manifest.summary(m)
    assert s["sessions"] == 120
    assert s["engine"] == manifest.quotas(120, prof.engine_shares())
    for engine, n in s["engine"].items():
        players = Counter(x["player_profile"] for x in m["sessions"] if x["engine"] == engine)
        assert players == manifest.quotas(n, prof.player_shares(engine)), engine
    # the round leaves the train / dev / test split to whoever trains on it
    assert {x["split"] for x in m["sessions"]} == {manifest.UNASSIGNED}
    # every engine shows up in both the tail and the population strata
    for engine, n in s["engine"].items():
        if n >= 6:
            assert {manifest.stratum(x["persona"])[0] for x in m["sessions"] if x["engine"] == engine} == {"tail", "population"}, engine
    # DM policies spread within an engine
    for engine in ("claude", "codex"):
        dm = Counter(x["dm"]["policy"] for x in m["sessions"] if x["engine"] == engine)
        assert dm["B"] > dm["A"] > 0
    # the header pins what every role and player runs on, by provider and model
    assert set(m["engines"]) == set(s["engine"]) and m["engines"]["claude"]["narrator"] == "claude_cli:claude-haiku-5-5"
    assert m["players"]["deepseek-flash"] == "openai:deepseek-flash"
    assert m["schema_version"] == 2 and m["prompt_versions"]["selfplay"] == 2


def test_no_claude_model_is_named_by_an_alias():
    """Six machines must run the same model: an alias (sonnet, haiku) resolves to whatever is current there."""
    prof = Profiles()
    for p in prof.profiles.values():
        if p.provider == "claude_cli":
            assert p.model.startswith("claude-") and p.model[-1].isdigit(), p.name


def test_manifest_is_deterministic_per_round_and_rounds_differ():
    a, b, c = (manifest.build(r, 12, profiles=Profiles()) for r in ("r1", "r1", "r2"))
    assert a["sessions"] == b["sessions"]
    assert {x["persona"]["hexaco"]["H"] for x in a["sessions"]} != {x["persona"]["hexaco"]["H"] for x in c["sessions"]}
    assert len({x["seed"] for x in a["sessions"]}) == 12


def test_shards_partition_the_round_evenly(tmp_path):
    m = manifest.build("rshard", 420, profiles=Profiles())
    parts = manifest.shard(m, 6)
    ids = [x["id"] for p in parts for x in p["sessions"]]
    assert sorted(ids) == sorted(x["id"] for x in m["sessions"]) and len(set(ids)) == len(ids)
    assert [len(p["sessions"]) for p in parts] == [70] * 6
    for engine in {x["engine"] for x in m["sessions"]}:
        per = [sum(x["engine"] == engine for x in p["sessions"]) for p in parts]
        assert max(per) - min(per) <= 1, (engine, per)
    for key in {(x["engine"], x["player_profile"]) for x in m["sessions"]}:
        per = [sum((x["engine"], x["player_profile"]) == key for x in p["sessions"]) for p in parts]
        assert max(per) - min(per) <= 2, (key, per)
    paths = manifest.write(m, 6, tmp_path)
    assert [p.name for p in paths] == ["manifest.json", *(f"shard-{i:02d}.json" for i in range(1, 7))]
    with pytest.raises(FileExistsError):
        manifest.write(m, 6, tmp_path)


def test_an_engine_setup_configures_every_role_and_its_own_fallback(monkeypatch):
    prof = Profiles()
    assert sum(prof.engine_shares().values()) == pytest.approx(1.0) and sum(prof.player_shares("claude").values()) == pytest.approx(1.0)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k-deepseek")
    monkeypatch.setenv("LLM_TIMEOUT_NARRATOR", "5")  # a stray setting of backend/.env must not leak into a run
    prof.apply_engine_roles("deepseek")
    assert os.environ["LLM_MODEL_NARRATOR"] == "deepseek-flash" and os.environ["LLM_API_KEY_NARRATOR"] == "k-deepseek"
    assert os.environ["LLM_FALLBACK_NARRATOR"] == "review:deepseek-flash,review:deepseek-flash"
    assert "LLM_TIMEOUT_NARRATOR" not in os.environ and "NARRATOR_TURN_BUDGET_S" not in os.environ
    assert "narrator" in os.environ["LLM_LIVE_ROLES"] and os.environ["LLM_CACHE"] == "1"

    prof.apply_engine_roles("claude")
    assert os.environ["LLM_PROVIDER_NARRATOR"] == "claude_cli" and os.environ["LLM_MODEL_NARRATOR"] == "claude-haiku-5-5"
    assert os.environ["LLM_MODEL_PROPOSER"] == "claude-sonnet-5-5"
    # the fallback stays in the family, and a command-line setup gets a longer narration budget
    assert os.environ["LLM_FALLBACK_NARRATOR"] == "review:claude-haiku-5-5,review:claude-haiku-5-5"
    assert float(os.environ["NARRATOR_TURN_BUDGET_S"]) > 150
    # the offline judge keeps its own model whatever engine is applied
    assert os.environ["LLM_MODEL_JUDGE"] == "deepseek-v4-pro" and prof.engine_roles["judge"] == "deepseek-v4-pro"

    data = json.loads(json.dumps(prof.data))
    data["engines"]["deepseek"]["narrator_fallback"] = ["deepseek-v4-pro", "deepseek-flash"]
    assert Profiles(data)._fallback_items("deepseek") == ["proposer:deepseek-v4-pro", "review:deepseek-flash"]
    data["engines"]["claude"]["env"] = {"LLM_API_KEY_REVIEW": "x"}
    with pytest.raises(ValueError, match="may not set"):
        Profiles(data)
    with pytest.raises(KeyError, match="no engine"):
        prof.apply_engine_roles("kimi")


# --------------------------------------------------------------------------- offline sessions
async def test_three_offline_sessions_play_resume_pack_and_check(tmp_path, clean_git):
    prof = mock_profiles()
    m = manifest.build("roff", 3, profiles=prof)
    mdir = tmp_path / "manifests"
    manifest.write(m, 1, mdir)
    part = manifest.load(mdir / "roff" / "shard-01.json")
    raw, packs = tmp_path / "raw", tmp_path / "packs"

    res = await run_shard(part, raw_dir=raw, profiles=prof, progress=lambda _: None)
    assert res["played"] == 3 and set(res["statuses"]) <= {"ended", "max_turns"}
    d = raw / "roff" / "shard-01" / part["sessions"][0]["id"]
    for name in ("persona.json", "selfplay.json", "player.jsonl", "turns.jsonl", "decisions.jsonl"):
        assert (d / name).exists(), name
    info = json.loads((d / "selfplay.json").read_text())
    assert info["player"]["calls"] >= info["turns"] and info["prompt_versions"]["selfplay"] == 2
    first = json.loads((d / "player.jsonl").read_text().splitlines()[0])
    assert first["outcome"] == "played" and first["llm"]["prompt_version"] == 2

    again = await run_shard(part, raw_dir=raw, profiles=prof, progress=lambda _: None)
    assert again["played"] == 0 and again["skipped_done"] == 3

    out = pack_shard(part, raw_dir=raw, packs_dir=packs)
    assert out["packed"] == 3
    archive = packs / "roff" / "shard-01" / f"{part['sessions'][0]['id']}.tar.gz"
    before = archive.read_bytes()
    pack_shard(part, raw_dir=raw, packs_dir=packs)
    assert archive.read_bytes() == before  # reproducible: repacking changes nothing
    assert set(read_pack(archive)) >= {"persona.json", "selfplay.json", "turns.jsonl", "player.jsonl"}

    assert info["engine"] == "mock" and info["engine_roles"] == m["engines"]["mock"] and info["split"] == manifest.UNASSIGNED

    ok = check_round("roff", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], complete=True)
    assert ok["ok"], ok["problems"]
    # played at another commit than the tag: accepted with a warning, an error only when asked to be strict
    off = check_round("roff", manifests_dir=mdir, packs_dir=packs, commit="f" * 40)
    assert off["ok"] and any("not at the round's tag" in w for w in off["warnings"])
    bad = check_round("roff", manifests_dir=mdir, packs_dir=packs, commit="f" * 40, strict=True)
    assert not bad["ok"] and all("tag is" in p for p in bad["problems"])

    report = build_report([read_pack(p) for p in sorted((packs / "roff").glob("*/*.tar.gz"))])
    assert report["run"]["sessions"] == 3 and report["coverage"]["endings"] and "mock" in report["collapse"]


def test_check_finds_missing_misplaced_and_unexpected_sessions(tmp_path):
    prof = mock_profiles()
    m = manifest.build("rchk", 4, profiles=prof)
    mdir, packs = tmp_path / "manifests", tmp_path / "packs"
    manifest.write(m, 2, mdir)
    s1 = manifest.load(mdir / "rchk" / "shard-01.json")["sessions"]
    s2 = manifest.load(mdir / "rchk" / "shard-02.json")["sessions"]

    def fake(sid: str, shard: str, **info):
        src = tmp_path / "src" / sid
        src.mkdir(parents=True, exist_ok=True)
        (src / "selfplay.json").write_text(json.dumps({"status": "ended", "git": GIT, **record_of(m, m["sessions"][0]), **info}))
        from selfplay.pack import pack_session

        pack_session(src, packs / "rchk" / shard / f"{sid}.tar.gz")

    fake(s1[0]["id"], "shard-01")
    fake(s2[0]["id"], "shard-01")  # wrong shard
    fake(s1[1]["id"], "shard-01", prompt_versions={**m["prompt_versions"], "narrator": 99})
    fake("rchk-9999", "shard-02")  # not in the manifest
    r = check_round("rchk", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], complete=True)
    text = "\n".join(r["problems"])
    assert "belongs to shard-02" in text and "prompt versions" in text and "not in the rchk manifest" in text
    assert r["missing"] == [s2[1]["id"]] and "1 sessions missing" in text


def test_check_accepts_whatever_models_a_session_was_played_on_and_reports_the_mix(tmp_path):
    from selfplay.pack import pack_session

    prof = mock_profiles(("one", "two"))
    m = manifest.build("reng", 4, profiles=prof)
    mdir, packs = tmp_path / "manifests", tmp_path / "packs"
    manifest.write(m, 1, mdir)
    by_engine = {e: next(x for x in m["sessions"] if x["engine"] == e) for e in ("one", "two")}
    a, b = by_engine["one"], by_engine["two"]
    c, d = (x for x in m["sessions"] if x["id"] not in (a["id"], b["id"]))

    def fake(entry: dict, **info):
        src = tmp_path / "src" / entry["id"]
        src.mkdir(parents=True, exist_ok=True)
        (src / "selfplay.json").write_text(json.dumps({"status": "ended", "git": GIT, **record_of(m, entry), **info}))
        pack_session(src, packs / "reng" / "shard-01" / f"{entry['id']}.tar.gz")

    fake(a)
    fake(b, engine="one")  # the runner chose the other setup
    fake(c, engine="all-qwen", engine_roles=dict.fromkeys(ENGINE_ROLES, "openai:qwen-max"))  # a model nobody planned
    fake(d, player_profile="gpt")
    r = check_round("reng", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], complete=True)
    # the runner's models are never a reason to reject a session; the mix that was played is reported
    assert r["ok"], r["problems"]
    assert r["off_plan"] == 3 and sum(r["played"].values()) == 4 and r["played"]["all-qwen / mock"] == 1
    # one setup name that stood for two models on two machines is pointed out
    fake(d, engine_roles={**m["engines"][d["engine"]], "narrator": "openai:another"})
    r = check_round("reng", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"])
    assert r["ok"] and any("is not one model across the round" in w for w in r["warnings"])


def test_check_accepts_the_commits_a_round_lists_besides_its_tag(tmp_path):
    from selfplay.pack import pack_session

    mdir, packs = tmp_path / "manifests", tmp_path / "packs"
    m = manifest.build("racc", 1, profiles=mock_profiles())
    manifest.write(m, 1, mdir)
    src = tmp_path / "src" / m["sessions"][0]["id"]
    src.mkdir(parents=True)
    (src / "selfplay.json").write_text(json.dumps({"status": "ended", "git": {"commit": "a" * 40, "dirty": False}, **record_of(m, m["sessions"][0])}))
    pack_session(src, packs / "racc" / "shard-01" / f"{src.name}.tar.gz")
    assert not check_round("racc", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], strict=True)["ok"]
    (mdir / "racc" / "manifest.json").write_text(json.dumps({**m, "accepted_commits": ["a" * 40]}))
    r = check_round("racc", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], strict=True)
    assert r["ok"] and not r["warnings"]


def test_check_warns_when_the_command_line_answered_with_another_model():
    from selfplay.pack import _unexpected_models

    def info(reported):
        return {"usage": {"by_model": {"claude_cli:claude-haiku-5-5": {"reported_models": reported}, "codex_cli:default": {}}}}

    assert _unexpected_models(info(["claude-haiku-5-5-20261001"])) == []
    assert _unexpected_models(info(["claude-sonnet-5-5"])) == ["claude_cli:claude-haiku-5-5 -> claude-sonnet-5-5"]


def test_check_only_warns_about_a_dirty_tree_in_a_round_declared_nonstandard(tmp_path):
    from selfplay.pack import pack_session

    mdir, packs = tmp_path / "manifests", tmp_path / "packs"
    manifest.write(manifest.build("rns", 2, profiles=mock_profiles()), 1, mdir)
    m = manifest.load(mdir / "rns" / "manifest.json")
    sid = m["sessions"][0]["id"]
    src = tmp_path / "src" / sid
    src.mkdir(parents=True)
    (src / "selfplay.json").write_text(json.dumps({"status": "ended", "git": {**GIT, "dirty": True}, **record_of(m, m["sessions"][0])}))
    pack_session(src, packs / "rns" / "shard-01" / f"{sid}.tar.gz")
    # a changed tree is accepted and pointed out; the warning singles out changes that alter the data
    r = check_round("rns", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"])
    assert r["ok"] and "1 of them with changes to prompts" in r["warnings"][0]
    info = json.loads((src / "selfplay.json").read_text())
    info["git"]["changed"] = [".claude/launch.json"]
    (src / "selfplay.json").write_text(json.dumps(info))
    pack_session(src, packs / "rns" / "shard-01" / f"{sid}.tar.gz")
    r = check_round("rns", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"])
    assert r["ok"] and r["warnings"] == ["1 sessions played on a working tree with uncommitted changes"]
    r = check_round("rns", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], strict=True)
    assert not r["ok"] and "uncommitted" in r["problems"][0]
    (mdir / "rns" / "manifest.json").write_text(json.dumps({**m, "nonstandard": "all roles on another model"}))
    r = check_round("rns", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"])
    assert r["ok"] and any("non-standard" in w for w in r["warnings"]) and any("uncommitted" in w for w in r["warnings"])


async def test_a_shard_is_played_one_engine_at_a_time_on_that_engines_models(tmp_path, clean_git, monkeypatch):
    prof = mock_profiles(("one", "two"))
    part = manifest.shard(manifest.build("rgrp", 4, profiles=prof), 1)[0]
    applied = []
    real = Profiles.apply_engine_roles
    monkeypatch.setattr(Profiles, "apply_engine_roles", lambda self, engine=None, **kw: (applied.append(engine), real(self, engine, **kw))[1])
    lines = []
    res = await run_shard(part, raw_dir=tmp_path / "raw", profiles=prof, max_turns=3, progress=lines.append)
    assert res["played"] == 4 and sorted(applied) == ["one", "two"]
    for entry in part["sessions"]:
        info = json.loads((tmp_path / "raw" / "rgrp" / "shard-01" / entry["id"] / "selfplay.json").read_text())
        assert info["engine"] == entry["engine"]


async def test_the_runner_may_play_a_shard_on_models_of_their_own_choice(tmp_path, clean_git):
    prof = mock_profiles(("one", "two"))
    prof.profiles["mine"] = prof["mock"].__class__("mine", "mock", "my-model")  # as profiles.local.yaml would add it
    part = manifest.shard(manifest.build("rown", 4, profiles=prof), 1)[0]
    packs = tmp_path / "packs"

    def info_of(raw, entry):
        return json.loads((raw / "rown" / "shard-01" / entry["id"] / "selfplay.json").read_text())

    # --engine: every session of this run on one setup, whatever the manifest planned
    res = await run_shard(part, raw_dir=tmp_path / "a", profiles=prof, max_turns=3, use_engine="two", progress=lambda _: None)
    assert res["played"] == 4
    for entry in part["sessions"]:
        info = info_of(tmp_path / "a", entry)
        assert info["engine"] == "two" and info["planned"] == {"engine": entry["engine"], "player_profile": "mock"}

    # --engine-model and --player: any profile, a local one included; the record names the real models
    res = await run_shard(part, raw_dir=tmp_path / "b", profiles=prof, max_turns=3, use_engine_model="mine", use_player="mine",
                          progress=lambda _: None)
    assert res["played"] == 4
    info = info_of(tmp_path / "b", part["sessions"][0])
    assert info["engine"] == "all-mine" and set(info["engine_roles"].values()) == {"mock:my-model"}
    assert info["player_profile"] == "mine" and info["player_provider_model"] == "mock:my-model"
    persona = json.loads((tmp_path / "b" / "rown" / "shard-01" / part["sessions"][0]["id"] / "persona.json").read_text())
    assert persona["engine"] == "all-mine" and persona["planned"]["engine"] == part["sessions"][0]["engine"]

    # and the round accepts them
    pack_shard(part, raw_dir=tmp_path / "b", packs_dir=packs)
    mdir = tmp_path / "manifests"
    manifest.write({**{k: v for k, v in part.items() if k not in ("shard", "shards")}}, 1, mdir)
    r = check_round("rown", manifests_dir=mdir, packs_dir=packs, commit=GIT["commit"], complete=True)
    assert r["ok"], r["problems"]
    assert r["played"] == {"all-mine / mine": 4} and r["off_plan"] == 4

    with pytest.raises(KeyError, match="no engine"):
        await run_shard(part, raw_dir=tmp_path / "c", profiles=prof, use_engine="nope", progress=lambda _: None)
    with pytest.raises(KeyError, match="no profile"):
        await run_shard(part, raw_dir=tmp_path / "c", profiles=prof, use_player="nope", progress=lambda _: None)


def test_local_profiles_are_added_without_touching_the_committed_file(tmp_path, monkeypatch):
    import selfplay.profiles as profiles_mod

    local = tmp_path / "profiles.local.yaml"
    local.write_text(yaml.safe_dump({"profiles": {"mine": {"provider": "openai", "base_url": "https://x/v1", "model": "m1", "key_env": ["MY_KEY"]}}}))
    monkeypatch.setattr(profiles_mod, "LOCAL_FILE", local)
    prof = Profiles()
    assert prof["mine"].model == "m1" and prof.local == ["profiles.mine"]
    assert prof.hash == Profiles(path=PROFILES_FILE).hash  # the committed file's hash does not move
    name = prof.add_uniform_engine("mine")
    assert prof.models_of(name)["narrator"] == "openai:m1" and prof.env_of(name) == {} and prof.concurrency_of(name) == 6
    # a setup with a command-line role gets the longer narration budget and fewer sessions at once
    assert prof.env_of("claude")["NARRATOR_TURN_BUDGET_S"] > 150 and prof.concurrency_of("claude") == 3
    # the example file is itself a valid local file
    monkeypatch.setattr(profiles_mod, "LOCAL_FILE", PROFILES_FILE.parent / "profiles.local.example.yaml")
    assert "my-model" in Profiles().profiles


async def test_a_usage_limit_pauses_the_shard_and_the_next_run_resumes_it(tmp_path, clean_git):
    from engine.llm import LLMQuotaError

    prof = mock_profiles()
    part = manifest.shard(manifest.build("rlim", 3, profiles=prof), 1)[0]
    calls = {"n": 0}

    def limited_player(system: str, user: str):
        calls["n"] += 1
        if calls["n"] > 2:
            raise LLMQuotaError("mock", "You have hit your usage limit; it resets at 3pm")
        return run_mod.mock_player(system, user)

    raw = tmp_path / "raw"
    res = await run_shard(part, raw_dir=raw, profiles=prof, concurrency=1, max_turns=4, mock_handler=limited_player, progress=lambda _: None)
    # the session that met the limit is paused, not an error; the others are not started at all
    assert res["played"] == 0 and res["usage_limit_reached"] == ["mock"] and len(res["paused_usage_limit"]) == 3
    first = json.loads((raw / "rlim" / "shard-01" / part["sessions"][0]["id"] / "selfplay.json").read_text())
    assert first["status"] == "paused" and first["quota_provider"] == "mock" and "usage limit" in first["error"]
    assert not (raw / "rlim" / "shard-01" / part["sessions"][1]["id"]).exists()
    assert pack_shard(part, raw_dir=raw, packs_dir=tmp_path / "packs")["packed"] == 0  # a paused session is never packed

    again = await run_shard(part, raw_dir=raw, profiles=prof, concurrency=1, max_turns=4, progress=lambda _: None)
    assert again["played"] == 3 and not again["usage_limit_reached"] and set(again["statuses"]) <= {"ended", "max_turns"}


def test_a_usage_limit_is_told_apart_from_other_command_line_errors():
    from engine.llm import LLMQuotaError
    from engine.llm.client import LLMError, _cli_failure

    limit = json.dumps({"is_error": True, "result": "Claude usage limit reached. Your limit will reset at 5pm."})
    with pytest.raises(LLMQuotaError) as e:
        _parse_claude_cli(limit)
    assert e.value.provider == "claude_cli"
    with pytest.raises(LLMError) as e:
        _parse_claude_cli(json.dumps({"is_error": True, "result": "Invalid model name"}))
    assert not isinstance(e.value, LLMQuotaError)
    assert isinstance(_cli_failure("codex_cli", "exited with 1: You've hit your usage limit. Try again in 2 hours."), LLMQuotaError)
    assert not isinstance(_cli_failure("codex_cli", "exited with 1: stream disconnected"), LLMQuotaError)


async def test_the_budget_stops_new_sessions(tmp_path, clean_git):
    prof = mock_profiles()
    part = manifest.shard(manifest.build("rbud", 2, profiles=prof), 1)[0]
    ledger = tmp_path / "raw" / "rbud" / "shard-01" / "_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"session": "earlier", "status": "ended", "cost_usd": 5.0, "tokens": 10}) + "\n")
    res = await run_shard(part, raw_dir=tmp_path / "raw", profiles=prof, budget_usd=5.0, progress=lambda _: None)
    assert res["played"] == 0 and len(res["not_started_budget"]) == 2
    assert Spend(ledger, 6.0).total() == (5.0, 10)


async def test_a_refused_turn_is_written_again_with_the_reason(tmp_path, clean_git):
    calls: list[dict] = []

    def handler(system, user):
        seen = json.loads(user)
        calls.append(seen)
        if len(calls) == 1:  # the first player turn: an NPC's action in the action channel is refused
            return {"mode": "channels", "channels": {"speech": "", "action": "Julian pours me a glass.", "expression": "",
                                                     "addressee": None}, "deliberate_violation": "npc_action"}
        return run_mod.mock_player(system, user)

    prof = mock_profiles()
    prof.run["accept_rewrite"] = 0.0  # always write the turn again, never take the suggested rewrite
    part = manifest.shard(manifest.build("rref", 1, profiles=prof), 1)[0]
    res = await run_shard(part, raw_dir=tmp_path / "raw", profiles=prof, max_turns=3, mock_handler=handler,
                          progress=lambda _: None)
    assert res["played"] == 1
    lines = [json.loads(x) for x in (tmp_path / "raw" / "rref" / "shard-01" / part["sessions"][0]["id"] / "player.jsonl").read_text().splitlines()]
    turn1 = [x for x in lines if x["turn"] == 1]
    assert turn1[0]["outcome"] == "rejected" and turn1[0]["review"]["category"] == "npc_action"
    assert turn1[1]["refused"]["category"] == "npc_action" and calls[1]["refused"]["category"] == "npc_action"
    assert turn1[1]["outcome"] == "played"


def test_the_player_sees_the_stance_only_after_the_truth_is_out():
    prof = mock_profiles()
    entry = manifest.build("rview", 1, profiles=prof)["sessions"][0]
    from selfplay.persona import PersonaGenerator

    p = run_mod.Player(entry, prof["mock"], PersonaGenerator(), prof.run, log_path=None)

    class S:
        name, card, passages, phone = "Sam", {"identity": "old friend", "knows": ["x"]}, [{"text": "p"}] * 9, []
        state = {"player_room": "hall", "revealed": []}

        class world:
            @staticmethod
            def present(st):
                return ["mia"]

    before = p.view(S, None, None)
    S.state = {"player_room": "hall", "revealed": ["leo_dead"]}
    after = p.view(S, None, None)
    assert len(before["passages"]) == prof.run["passages"]
    assert after["card"][: len(before["card"])] == before["card"] and after["card"][-1].startswith("Now that you know")


# --------------------------------------------------------------------------- client: usage and the command lines
class Fake(LLMClient):
    async def _provider_complete(self, provider, system, user, temp, json_mode, schema=None):
        return '{"ok": true}', {"input_tokens": 11, "output_tokens": 3}


async def test_usage_is_collected_for_provider_calls_but_not_cache_hits(tmp_path):
    cache = ResponseCache(tmp_path / "c.sqlite3")
    client = Fake(LLMConfig(role="narrator", provider="openai", model="m", live=True), cache=cache)
    usage: list[dict] = []
    token = USAGE.set(usage)
    try:
        first = await client.call_json("sys", "user json")
        second = await client.call_json("sys", "user json")
    finally:
        USAGE.reset(token)
    assert usage == [{"role": "narrator", "provider": "openai", "model": "m", "input_tokens": 11, "output_tokens": 3}]
    assert first.meta()["usage"] == {"input_tokens": 11, "output_tokens": 3} and second.cached and "usage" not in second.meta()


def test_command_line_outputs_parse():
    text, usage = _parse_claude_cli(json.dumps({"result": "x", "structured_output": {"mode": "single", "text": "hi"}, "is_error": False,
                                                "usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 9}}))
    assert json.loads(text) == {"mode": "single", "text": "hi"} and usage == {"input_tokens": 105, "output_tokens": 9}
    _, usage = _parse_claude_cli(json.dumps({"result": "x", "usage": {"input_tokens": 1, "output_tokens": 1},
                                             "modelUsage": {"claude-haiku-5-5-20261001": {"inputTokens": 1}}}))
    assert usage["models"] == ["claude-haiku-5-5-20261001"]  # the model that answered goes into the session's record
    events = '{"type":"turn.started"}\nnot json\n{"type":"turn.completed","usage":{"input_tokens":12735,"output_tokens":270}}'
    assert _codex_usage(events) == {"input_tokens": 12735, "output_tokens": 270}


def test_codex_gets_a_strict_schema_and_the_nulls_are_pruned():
    strict = _strict_schema(run_mod.SCHEMA)
    assert strict["required"] == list(run_mod.SCHEMA["properties"]) and strict["additionalProperties"] is False
    ch = strict["properties"]["channels"]["anyOf"][0]
    assert ch["required"] == ["speech", "action", "expression", "addressee"]
    reply = {"mode": "single", "text": "I wave.", "channels": None, "deliberate_violation": None}
    assert _prune_nulls(reply, run_mod.SCHEMA) == {"mode": "single", "text": "I wave.", "deliberate_violation": None}
    # every role's schema is either accepted by strict mode or sent without one: strict mode refuses
    # `uniqueItems` (review, narrator) and cannot express a free-form object (a proposed beat)
    from engine.paths import REPO_ROOT

    sendable = {}
    for f in sorted((REPO_ROOT / "schemas" / "llm").glob("*.json")):
        schema = json.loads(f.read_text(encoding="utf-8"))
        sendable[f.stem] = _strictable(schema)
        assert "uniqueItems" not in json.dumps(_strict_schema(schema)), f.stem
    assert [k for k, ok in sendable.items() if not ok] == ["proposer"]
    # objects inside an array too: the narrator's segments carry an optional speaker
    nested = {"type": "object", "properties": {"segments": {"type": "array", "items": {
        "type": "object", "properties": {"text": {"type": "string"}, "speaker": {"enum": ["mia"]}}, "required": ["text"]}}}}
    assert _prune_nulls({"segments": [{"text": "a", "speaker": None}, {"text": "b", "speaker": "mia"}]}, nested) == {
        "segments": [{"text": "a"}, {"text": "b", "speaker": "mia"}]}


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
async def test_command_line_calls_run_isolated(monkeypatch, provider):
    """Empty temp dir, minimal environment (no API key that could switch the CLI to API billing), no tools."""
    seen: dict = {}

    class Proc:
        returncode = 0

        async def communicate(self, data):
            seen["stdin"] = data.decode()
            if provider == "codex_cli":
                out = seen["cmd"][seen["cmd"].index("-o") + 1]
                open(out, "w").write('{"ok": true}')
                return b'{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}', b""
            return json.dumps({"result": '{"ok": true}', "usage": {}}).encode(), b""

    async def fake_exec(*cmd, cwd, env, **kw):
        seen.update(cmd=list(cmd), cwd=cwd, env=env, files=os.listdir(cwd))
        return Proc()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("LLM_API_KEY_NARRATOR", "sk-nor-this")
    monkeypatch.setattr("engine.llm.client.shutil.which", lambda exe: f"/usr/bin/{exe}")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    client = LLMClient(LLMConfig(role="selfplay", provider=provider, model="sonnet", live=True))
    res = await client.call_json("SYSTEM", "the user turn", schema={"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object", "properties": {"ok": {"type": "boolean"}}})
    assert res.data == {"ok": True}
    assert "ANTHROPIC_API_KEY" not in seen["env"] and not any(k.startswith("LLM_") for k in seen["env"])
    assert seen["files"] == [] and "fragile-llm-" in str(seen["cwd"])
    if provider == "claude_cli":
        assert seen["cmd"][seen["cmd"].index("--tools") + 1] == "" and "--json-schema" in seen["cmd"]
        assert "$schema" not in json.loads(seen["cmd"][seen["cmd"].index("--json-schema") + 1])
        assert seen["cmd"][seen["cmd"].index("--system-prompt") + 1] == "SYSTEM"
    else:
        assert "read-only" in seen["cmd"] and "--output-schema" in seen["cmd"] and seen["stdin"].startswith("SYSTEM")


async def test_a_player_that_cannot_write_makes_the_session_an_error_not_a_silent_game(tmp_path, clean_git):
    def broken(system, user):
        raise RuntimeError("429 account suspended")

    prof = mock_profiles()
    part = manifest.shard(manifest.build("rdown", 1, profiles=prof), 1)[0]
    res = await run_shard(part, raw_dir=tmp_path / "raw", profiles=prof, mock_handler=broken, progress=lambda _: None)
    assert res["statuses"] == {"error": 1}
    info = json.loads((tmp_path / "raw" / "rdown" / "shard-01" / part["sessions"][0]["id"] / "selfplay.json").read_text())
    assert info["turns"] == run_mod.MAX_SILENT_STREAK and "429 account suspended" in info["error"]


async def test_a_session_becomes_a_readable_transcript_in_english_and_chinese(tmp_path, clean_git, monkeypatch):
    from tools import selfplay_transcript as tr

    prof = mock_profiles()
    part = manifest.shard(manifest.build("rtr", 1, profiles=prof), 1)[0]
    raw = tmp_path / "raw"
    await run_shard(part, raw_dir=raw, profiles=prof, max_turns=4, progress=lambda _: None)
    sid = part["sessions"][0]["id"]
    monkeypatch.setattr(tr, "RAW_DIR", raw)
    s = tr.load_session(sid, "rtr")
    blocks = tr.build(s)
    en = tr.to_markdown(blocks)
    assert f"# {sid}" in en and "## Persona card" in en and "## Opening" in en and "## Turn 4" in en and "**Player:**" in en
    strings = tr.strings_to_translate(blocks)
    assert strings and all(not x.startswith("Player:") for x in strings)
    zh = tr.to_markdown(blocks, {x: f"【{x[:6]}】" for x in strings})
    assert "## 开场" in zh and "## 回合 4" in zh and "**玩家：**" in zh and "玩家：" in zh.split("\n", 3)[2]
    assert [p.name for p in tr.write(sid, "rtr", out_dir=tmp_path / "out")] == ["transcript.md"]


def test_a_key_kept_in_a_role_variable_survives_an_engine_switch(monkeypatch):
    """A DeepSeek key that only exists as LLM_API_KEY_REVIEW must still be there after a CLI engine, whose
    setup blanks that variable, has been applied (shard-01 lost its DeepSeek sessions to this)."""
    from selfplay.profiles import Profiles
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("LLM_API_KEY_REVIEW", "k-legacy")
    monkeypatch.setenv("LLM_API_KEY_GUARD", "k-legacy")
    monkeypatch.setenv("LLM_API_KEY_PROPOSER", "k-legacy")
    profiles = Profiles()
    profiles.apply_engine_roles("claude")
    assert profiles["deepseek-flash"].key() == "k-legacy"
    profiles.apply_engine_roles("deepseek")
    import os
    assert os.environ["LLM_API_KEY_NARRATOR"] == "k-legacy"
