"""Score tension windows with one or more LLM judges, with full provenance (Task 5 brief §3).

One command serves the audit (dev windows, several judges, repeats) and the teacher labels (train windows,
one judge, one pass; see ml/judge/label.py). Every output line records: judge spec, provider, model, prompt
version and hash, packet hash, window version, requested and actually-used temperature, repeat index, the
raw reply, and the parsed score.

    # audit: deepseek-v4-pro (judge) vs deepseek-flash (tension) on the pilot set, 5 repeats each, response cache off
    uv run python -m ml.judge.score --run audit-pilot --set pilot --judges judge tension --repeats 5 --live

    # a random 30 dev windows
    uv run python -m ml.judge.score --run audit-dev30 --split dev --sample 30 --judges judge tension --repeats 5 --live

Without --live every judge answers from a deterministic mock (marked `mock: true`), which is how the tests
run. Test windows are refused unless --final is given: judging test windows is allowed only as the final
benchmark of the teacher against humans, never for prompt or threshold choices.

Re-running the same --run resumes: (window, judge, repeat) triples already in the file are skipped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engine.llm import LLMOutputError
from engine.llm.prompts import Prompt, load_prompt
from engine.models.tension import TENSION_SCHEMA, LLMTensionPath
from engine.models.tension_window import render
from engine.paths import DATA_DIR
from ml.annotate.tension_store import ANNOT_DIR, load_set
from ml.data import splits as splits_mod
from ml.data.extract_windows import OUT_DIR as WINDOWS_DIR
from ml.judge.clients import make_client, provenance, short_hash

RUNS_DIR = DATA_DIR / "m4" / "judge"
#: the judge's tension rubrics (tension_v2.md, tension_v3.md). They live here, not in backend/prompts/, so the
#: game's own tension prompt (the highest version there) is unchanged by the judge study.
JUDGE_PROMPTS_DIR = Path(__file__).parent / "prompts"


def tension_prompt() -> Prompt:
    """The highest tension_v<N>.md in JUDGE_PROMPTS_DIR, or the one PROMPT_VERSION_TENSION pins."""
    return load_prompt("tension", JUDGE_PROMPTS_DIR)


def mock_tension(system: str, user: str) -> dict[str, Any]:
    """Deterministic offline stand-in: an integer from the packet's hash. Not a judgement."""
    h = int(short_hash(user), 16)
    return {"tension": h % 6, "insufficient_context": h % 17 == 0, "reason": "mock: hash of the packet"}


def load_windows(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        rows += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return rows


def select(args: argparse.Namespace, frozen: dict[str, Any]) -> list[dict[str, Any]]:
    """The windows to score: a task set's items, or windows filtered by split (and optionally sampled)."""
    if args.set:
        task = load_set(args.set, args.annot_dir)
        by_id = {w["id"]: w for w in load_windows(sorted(args.windows_dir.glob("windows-*.jsonl")))}
        out = []
        for it in task["items"]:
            w = by_id.get(it["window_id"]) or {"id": it["window_id"], "session": it["session"], "packet": it["packet"]}
            out.append({**w, "packet": it["packet"]})
        return out
    paths = args.windows or sorted(args.windows_dir.glob("windows-*.jsonl"))
    rows = load_windows(paths)
    if args.split:
        rows = [w for w in rows if (frozen["sessions"].get(w["session"]) or {}).get("split", w.get("split")) in args.split]
    if args.rounds:
        rows = [w for w in rows if w.get("round") in args.rounds]
    if args.sample and len(rows) > args.sample:
        rows = random.Random(args.seed).sample(rows, args.sample)
    return sorted(rows, key=lambda w: w["id"])


def guard_test(rows: list[dict[str, Any]], frozen: dict[str, Any], final: bool) -> None:
    sessions = [w["session"] for w in rows]
    if not final:
        splits_mod.assert_not_test(sessions, frozen, purpose="judge runs without --final")


def done_keys(path: Path) -> set[tuple[str, str, int]]:
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if r.get("ok"):
                out.add((r["window_id"], r["judge"], r["repeat"]))
    return out


async def score_one(client, spec: str, prompt, w: dict[str, Any], repeat: int, temperature: float, run: str,
                    frozen: dict[str, Any]) -> dict[str, Any]:
    user = LLMTensionPath.user_message(w["packet"], prompt.version)
    base = {
        "run": run, "window_id": w["id"], "session": w["session"],
        "split": (frozen["sessions"].get(w["session"]) or {}).get("split", w.get("split")), "round": w.get("round"),
        "variant_of": w.get("variant_of"), "variant": w.get("variant"),
        **provenance(client, spec, prompt.text, prompt.version, temperature),
        "packet_hash": short_hash(render(w["packet"])), "window_version": w["packet"].get("window_version"),
        "repeat": repeat, "created": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    t0 = time.perf_counter()
    try:
        res = await client.call_json(prompt.text, user, schema=TENSION_SCHEMA, prompt_version=prompt.version, temperature=temperature)
    except LLMOutputError as e:
        return {**base, "ok": False, "error": str(e), "raw": e.result.text, "meta": e.result.meta()}
    except Exception as e:  # provider down, rate limit: recorded, resumable
        return {**base, "ok": False, "error": f"{type(e).__name__}: {e}", "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
    d = res.data
    return {**base, "ok": True, "tension": float(d["tension"]), "insufficient_context": bool(d.get("insufficient_context", False)),
            "reason": d.get("reason"), "raw": res.text, "meta": res.meta(),
            "temperature_used": None if client._no_temperature else temperature}


async def run_scoring(rows: list[dict[str, Any]], judges: list[str], repeats: int, temperature: float, live: bool,
                      out: Path, run: str, concurrency: int, frozen: dict[str, Any]) -> dict[str, Any]:
    prompt = tension_prompt()
    # repeats must reach the provider: the response cache would return the first answer every time
    clients = {j: make_client(j, "tension", temperature, live, mock_tension, cache=False) for j in judges}
    skip = done_keys(out)
    jobs = [(j, w, r) for j in judges for w in rows for r in range(repeats) if (w["id"], j, r) not in skip]
    sem = asyncio.Semaphore(concurrency)
    out.parent.mkdir(parents=True, exist_ok=True)
    stats = {"jobs": len(jobs), "skipped_done": len(skip), "ok": 0, "failed": 0}
    with out.open("a", encoding="utf-8", newline="\n") as f:

        async def one(j: str, w: dict[str, Any], r: int) -> None:
            async with sem:
                rec = await score_one(clients[j], j, prompt, w, r, temperature, run, frozen)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            stats["ok" if rec["ok"] else "failed"] += 1

        await asyncio.gather(*(one(j, w, r) for j, w, r in jobs))
    stats["prompt_version"] = prompt.version
    stats["out"] = str(out)
    return stats


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", required=True, help="run name; output data/m4/judge/<run>.jsonl")
    src = ap.add_argument_group("windows")
    src.add_argument("--set", help="score a task set's items (e.g. pilot)")
    src.add_argument("--split", nargs="*", help="train / dev / test (frozen split)")
    src.add_argument("--rounds", nargs="*")
    src.add_argument("--windows", nargs="*", type=Path, help="window files (default data/m4/windows-*.jsonl)")
    src.add_argument("--sample", type=int, help="random sample of this many windows")
    src.add_argument("--seed", type=int, default=566)
    src.add_argument("--limit", type=int, help="keep only the first N selected windows (sorted by id), e.g. a stability subset")
    ap.add_argument("--judges", nargs="+", default=["judge"], help="endpoint specs: judge (deepseek-v4-pro), tension (deepseek-flash), judge:<model>")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--temperature", type=float, default=0.0, help="requested; a model that rejects it is recorded as temperature_used=None")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--live", action="store_true", help="call the real providers (costs money); default is the mock")
    ap.add_argument("--final", action="store_true", help="allow test windows: final benchmark only")
    ap.add_argument("--max-windows", type=int, default=600, help="safety cap; raise it deliberately for labelling")
    ap.add_argument("--dry-run", action="store_true")
    return ap


def main(argv: list[str] | None = None, runs_dir: Path = RUNS_DIR, windows_dir: Path = WINDOWS_DIR, annot_dir: Path = ANNOT_DIR) -> int:
    args = parser().parse_args(argv)
    args.windows_dir, args.annot_dir = windows_dir, annot_dir
    frozen = splits_mod.load()
    rows = select(args, frozen)
    if args.limit:
        rows = sorted(rows, key=lambda w: w["id"])[: args.limit]
    if not rows:
        print("no windows selected", file=sys.stderr)
        return 1
    try:
        guard_test(rows, frozen, args.final)
    except splits_mod.SplitConflict as e:
        print(e, file=sys.stderr)
        return 1
    if len(rows) > args.max_windows:
        print(f"{len(rows)} windows exceeds --max-windows {args.max_windows}", file=sys.stderr)
        return 1
    calls = len(rows) * len(args.judges) * args.repeats
    print(json.dumps({"windows": len(rows), "judges": args.judges, "repeats": args.repeats, "calls": calls,
                      "live": args.live, "approx_input_tokens": calls * 1700}, indent=1))
    if args.dry_run:
        return 0
    stats = asyncio.run(run_scoring(rows, args.judges, args.repeats, args.temperature, args.live,
                                    runs_dir / f"{args.run}.jsonl", args.run, args.concurrency, frozen))
    print(json.dumps(stats, indent=1))
    return 0 if stats["failed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
