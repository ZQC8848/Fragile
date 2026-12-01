"""uv run python -m selfplay <command>   (selfplay.md §7, §7.1)

    doctor [--probe]                                        can this machine run self-play, which sessions
    manifest --round r1 --n 420 [--shards 6]               write selfplay/manifests/<round>/ (once per round):
                                                            engines and players as planned in profiles.yaml
    run --shard selfplay/manifests/r1/shard-03.json [--engine NAME | --engine-model PROFILE] [--player PROFILE]
        [--budget-usd 5] [--concurrency N] [--max-sessions N] [--max-turns 60] [--max-tokens N] [--retry-errors]
        [--session ID ...] [--no-cache] [--allow-dirty]     play the shard as planned, or on the models you
                                                            choose; run again to resume (also after a usage limit)
    models                                                  the engine setups and profiles you can choose from
    pack --shard selfplay/manifests/r1/shard-03.json        finished sessions -> data/selfplay/<round>/<shard>/
    check r1 [--complete] [--strict]                        validate a round's packs against its manifest
    report r1 [--raw] [--json]                              the round's report (tools/selfplay_report.py)
    persona [--n 10] [--seed 1] [--render rules|numeric] [--json]   preview persona cards
    persona --stats [--n 2000] [--seed 1]                            distribution check (selfplay.md §3)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .persona import PersonaGenerator, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m selfplay")
    sub = ap.add_subparsers(dest="command", required=True)
    pp = sub.add_parser("persona", help="preview random player personas")
    pp.add_argument("--n", type=int, default=None)
    pp.add_argument("--seed", type=int, default=1)
    pp.add_argument("--render", choices=["rules", "numeric"], default="rules")
    pp.add_argument("--json", action="store_true", help="print the full persona records")
    pp.add_argument("--stats", action="store_true", help="print distribution statistics instead of cards")

    dp = sub.add_parser("doctor", help="check keys, endpoints and the claude / codex command lines")
    dp.add_argument("--probe", action="store_true", help="also ask claude and codex for one tiny answer")

    mp = sub.add_parser("manifest", help="generate a round's manifest and shards")
    mp.add_argument("--round", required=True)
    mp.add_argument("--n", type=int, required=True, help="sessions in the round")
    mp.add_argument("--shards", type=int, default=6)
    mp.add_argument("--seed", type=int, default=None, help="persona seed (default: derived from the round name)")
    mp.add_argument("--dry-run", action="store_true", help="print the balance without writing files")

    rp = sub.add_parser("run", help="play a shard's sessions (resumable)")
    rp.add_argument("--shard", required=True, type=Path)
    rp.add_argument("--budget-usd", type=float, default=None)
    rp.add_argument("--max-tokens", type=int, default=None)
    rp.add_argument("--max-sessions", type=int, default=None)
    rp.add_argument("--max-turns", type=int, default=None)
    rp.add_argument("--concurrency", type=int, default=None)
    rp.add_argument("--retry-errors", action="store_true")
    rp.add_argument("--session", action="append", default=None, help="play only this session id (repeatable)")
    rp.add_argument("--engine", default=None, help="play the sessions of this run on this engine setup instead of the planned ones")
    rp.add_argument("--engine-model", default=None, help="... or on a setup with every engine role on this one profile")
    rp.add_argument("--player", default=None, help="play the sessions of this run with this player model instead of the planned ones")
    sub.add_parser("models", help="list the engine setups and model profiles (profiles.yaml and profiles.local.yaml)")
    rp.add_argument("--no-cache", action="store_true", help="do not read or write the LLM response cache")
    rp.add_argument("--allow-dirty", action="store_true", help="no longer needed: a run never refuses to start (kept so old commands work)")

    kp = sub.add_parser("pack", help="pack a shard's finished sessions into data/selfplay/")
    kp.add_argument("--shard", required=True, type=Path)

    cp = sub.add_parser("check", help="validate a round's packs")
    cp.add_argument("round")
    cp.add_argument("--complete", action="store_true", help="missing sessions are an error")
    cp.add_argument("--strict", action="store_true", help="a session played off the round's tag or on a changed tree is an error, not a warning")

    rep = sub.add_parser("report", help="the round's report: personas vs behaviour, collapse, coverage, cost")
    rep.add_argument("round")
    rep.add_argument("--raw", action="store_true", help="read data/selfplay_raw/ instead of the packs")
    rep.add_argument("--json", action="store_true")
    tp = sub.add_parser("transcript", help="one session as readable text (transcript.md, and transcript.zh.md with --zh)")
    tp.add_argument("session")
    tp.add_argument("--round", required=True)
    tp.add_argument("--zh", action="store_true", help="also write a Chinese translation (deepseek-flash, cached)")
    tp.add_argument("--packed", action="store_true", help="read the pack in data/selfplay/ instead of data/selfplay_raw/")
    args = ap.parse_args(argv)

    if args.command != "persona":
        return _command(args)

    gen = PersonaGenerator()
    if args.stats:
        print(json.dumps(stats(gen, gen.generate(args.n or 2000, args.seed)), indent=2, ensure_ascii=False))
        return 0
    for p in gen.generate(args.n or 5, args.seed, args.render):
        if args.json:
            print(json.dumps(p.to_json(), ensure_ascii=False))
            continue
        tail = ", ".join(f"{d} {s}" for d, s in p.sampling["tail"]) or "population"
        print(f"#{p.index}  {p.identity['name']} ({p.identity['gender']})  {tail}  weight {p.sampling['weight']}")
        print("   " + "  ".join(f"{d} {v:+.2f}" for d, v in p.hexaco.items()))
        print("   " + "  ".join(f"{k} {v:.2f}" for k, v in p.axes.items()))
        for line in p.card:
            print(f"   - {line}")
        for name, lines in p.triggered.items():
            for line in lines:
                print(f"   [after {name}] {line}")
        print()
    return 0


def _command(args: argparse.Namespace) -> int:
    if args.command == "doctor":
        from . import doctor

        result = doctor.check(probe=args.probe)
        print(doctor.report(result))
        return 0 if result["engine_ok"] else 1
    if args.command == "manifest":
        from . import manifest

        m = manifest.build(args.round, args.n, seed=args.seed)
        print(json.dumps(manifest.summary(m), indent=1))
        if not args.dry_run:
            for path in manifest.write(m, args.shards):
                print(f"wrote {path}")
            print(f"next: commit selfplay/manifests/{args.round}/ and tag it: git tag {m['tag']}")
        return 0
    if args.command == "run":
        from .manifest import load
        from .pack import tag_commit
        from .run import git_info, run_shard

        shard = load(args.shard)
        git = git_info()
        # nothing here stops a run: the sessions record the commit and the changed files, and `check` lists
        # them as warnings. The notes only say how to get the standard setup.
        want = tag_commit(shard["tag"])
        if git["dirty"]:
            print(f"note: {len(git.get('changed', []))} tracked files differ from the commit ({', '.join(git.get('changed', [])[:4])}); "
                  "the sessions are played and marked so. If you changed prompts, story data or the engine, say so when you push.",
                  file=sys.stderr)
        if want is None:
            print(f"note: there is no tag {shard['tag']} here (git fetch origin --tags --force); playing at {str(git['commit'])[:10]}.", file=sys.stderr)
        elif git["commit"] != want and git["commit"] not in (shard.get("accepted_commits") or []):
            print(f"note: this checkout is at {str(git['commit'])[:10]}, the round's tag {shard['tag']} is {want[:10]}; the sessions are "
                  f"played and marked so. For the standard setup: git fetch origin --tags --force && git checkout {shard['tag']}", file=sys.stderr)
        result = asyncio.run(run_shard(
            shard, concurrency=args.concurrency, budget_usd=args.budget_usd, max_tokens=args.max_tokens,
            max_sessions=args.max_sessions, max_turns=args.max_turns, retry_errors=args.retry_errors,
            only=set(args.session) if args.session else None, use_engine=args.engine, use_engine_model=args.engine_model,
            use_player=args.player, cache=not args.no_cache,
        ))
        print(json.dumps(result, indent=1))
        if result["usage_limit_reached"]:
            print(f"Usage limit reached for {', '.join(result['usage_limit_reached'])}: {len(result['paused_usage_limit'])} sessions "
                  "are left. Run the same command again once the limit has reset; finished sessions are kept.", file=sys.stderr)
            return 3
        return 0
    if args.command == "models":
        from .profiles import LOCAL_FILE, Profiles

        prof = Profiles()
        print("engine setups (run --engine NAME):")
        for name in prof.engines:
            roles = prof.models_of(name)
            rest = sorted({m for r, m in roles.items() if r != "proposer"})
            print(f"  {name:<14} {', '.join(rest)}; proposer {roles['proposer']}")
        print("profiles (run --engine-model PROFILE, --player PROFILE):")
        for name, p in prof.profiles.items():
            if name != "mock":
                print(f"  {name:<16} {p.provider}:{p.model or 'default'}" + (f"  {p.base_url}" if p.base_url else ""))
        print(f"your own go into {LOCAL_FILE} (gitignored)" + (f"; it adds {', '.join(prof.local)}" if prof.local else ""))
        return 0
    if args.command == "pack":
        from .manifest import load
        from .pack import pack_shard

        print(json.dumps(pack_shard(load(args.shard)), indent=1))
        return 0
    if args.command == "check":
        from .pack import check_round

        result = check_round(args.round, complete=args.complete, strict=args.strict)
        print(json.dumps(result, indent=1))
        return 0 if result["ok"] else 1
    if args.command == "report":
        from tools.selfplay_report import load_round, main_report

        sessions = load_round(args.round, raw=args.raw)
        print(main_report(sessions, as_json=args.json))
        return 0
    if args.command == "transcript":
        from tools.selfplay_transcript import write

        for path in write(args.session, args.round, zh=args.zh, packed=args.packed):
            print(path)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
