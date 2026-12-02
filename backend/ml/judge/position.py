"""Position bias of the pairwise judge (Task 5 brief §3: "evaluate both A/B and B/A; report reversal rates
and ties rather than silently choosing one order"). This is the judge that labels M1's preference pairs.

Pairs come from logged self-play decisions: a `scored` decision with at least two authored candidates gives
one pair (the candidate the DM ranked highest plus a random other, as in annotation.md §3). The judge sees the
same pair twice, A/B and B/A, with the judge_v1 input (STATE, RECENT, TARGET, candidates by content only).

    uv run python -m ml.judge.position --run pos-dev --split dev train --n 60 --judges judge tension --live

Measures per judge:
  consistent      the same beat wins in both orders (or tie both times)
  reversal        the winner flips with the order: a pure position effect
  first_wins      share of non-tie answers that pick whichever candidate was shown first (0.5 = no bias)
  tie_rate
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engine.beats import BeatPool
from engine.llm import LLMOutputError
from engine.models.prompts import system_prompt
from engine.models.tension_window import label_turn
from engine.paths import DATA_DIR, SCHEMAS_DIR
from engine.state import StateSchema
from ml.data import splits as splits_mod
from ml.judge.clients import make_client, provenance, short_hash
from ml.judge.score import RUNS_DIR
from selfplay.pack import PACKS_DIR, read_pack

JUDGE_SCHEMA = json.loads((SCHEMAS_DIR / "llm" / "judge.json").read_text(encoding="utf-8"))
GENERATE_NEW = "GENERATE_NEW"


def mock_judge(system: str, user: str) -> dict[str, Any]:
    """Offline stand-in with a built-in position bias (always 'A'), so the tests can see a reversal."""
    return {"preference": "A", "reason": "mock: always the first", "confidence": 0.5}


def candidate_text(pool: BeatPool, cand: dict[str, Any]) -> str | None:
    beat = pool.by_id.get(cand["beat_id"])
    if beat is None:
        return None
    entry = next((e for e in beat.entries if e.get("id") == cand.get("entry")), None)
    return beat.text_for_scorer() + (f" opening: {entry['opening']}" if entry and entry.get("opening") else "")


def recent_lines(turns: list[dict[str, Any]], upto: int, n: int = 2) -> list[str]:
    before = [t for t in turns if t["turn"] <= upto and (t.get("narrator") or {}).get("segments")][-n:]
    out: list[str] = []
    for t in before:
        out += label_turn(t["narrator"]["segments"], (t.get("input") or {}).get("channels"))
    return out


def pairs_from_pack(pack: dict[str, Any], pool: BeatPool, rng: random.Random, per_session: int) -> list[dict[str, Any]]:
    turns = sorted(pack.get("turns.jsonl") or [], key=lambda r: r["turn"])
    out = []
    for d in pack.get("decisions.jsonl") or []:
        if d.get("kind") != "scored":
            continue
        cands = [c for c in d["candidates"] if c["beat_id"] != GENERATE_NEW and candidate_text(pool, c)]
        if len(cands) < 2:
            continue
        top = max(cands, key=lambda c: c.get("probability") or 0)
        other = rng.choice([c for c in cands if c is not top])
        out.append({
            "pair_id": f"{d['session']}:d{d['decision_idx']}", "session": d["session"], "turn": d["turn"],
            "state_text": d.get("state_text", ""), "recent": recent_lines(turns, d["turn"]),
            "target_slope": top.get("target_slope", 0.0),
            "x": {"beat_id": top["beat_id"], "text": candidate_text(pool, top)},
            "y": {"beat_id": other["beat_id"], "text": candidate_text(pool, other)},
        })
    rng.shuffle(out)
    return out[:per_session]


def user_message(pair: dict[str, Any], first: dict[str, Any], second: dict[str, Any]) -> str:
    return (
        f"STATE: {pair['state_text']}\n"
        "RECENT:\n" + ("\n".join(pair["recent"]) or "(none)") + "\n"
        f"TARGET: desired tension change {pair['target_slope']:+.1f} (slope units) for the next beat\n\n"
        f"A: {first['text']}\n\nB: {second['text']}\n\nWhich is the better next beat? Return only the JSON object."
    )


async def judge_pairs(pairs: list[dict[str, Any]], judges: list[str], live: bool, temperature: float, run: str,
                      concurrency: int) -> list[dict[str, Any]]:
    prompt = system_prompt("judge")
    clients = {j: make_client(j, "judge", temperature, live, mock_judge, cache=False) for j in judges}
    sem = asyncio.Semaphore(concurrency)
    out: list[dict[str, Any]] = []

    async def one(j: str, pair: dict[str, Any], order: str) -> None:
        first, second = (pair["x"], pair["y"]) if order == "xy" else (pair["y"], pair["x"])
        user = user_message(pair, first, second)
        rec = {"run": run, "pair_id": pair["pair_id"], "session": pair["session"], "order": order,
               "shown": [first["beat_id"], second["beat_id"]], **provenance(clients[j], j, prompt.text, prompt.version, temperature),
               "input_hash": short_hash(user), "created": datetime.now(UTC).isoformat(timespec="seconds")}
        async with sem:
            try:
                res = await clients[j].call_json(prompt.text, user, schema=JUDGE_SCHEMA, prompt_version=prompt.version, temperature=temperature)
            except (LLMOutputError, Exception) as e:  # noqa: BLE001 - recorded, not fatal
                out.append({**rec, "ok": False, "error": f"{type(e).__name__}: {e}"})
                return
        pref = res.data["preference"]
        winner = None if pref == "tie" else (first if pref == "A" else second)["beat_id"]
        out.append({**rec, "ok": True, "preference": pref, "winner": winner, "picked_first": pref == "A",
                    "confidence": res.data.get("confidence"), "reason": res.data.get("reason"), "raw": res.text, "meta": res.meta()})

    await asyncio.gather(*(one(j, p, o) for j in judges for p in pairs for o in ("xy", "yx")))
    return out


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in records:
        if r.get("ok"):
            by[(r["judge"], r["pair_id"])][r["order"]] = r
    out: dict[str, Any] = {}
    for judge in sorted({j for j, _ in by}):
        both = [v for (j, _), v in by.items() if j == judge and {"xy", "yx"} <= set(v)]
        answers = [r for v in both for r in v.values()]
        non_tie = [r for r in answers if r["preference"] != "tie"]
        consistent = sum(v["xy"]["winner"] == v["yx"]["winner"] for v in both)
        reversal = sum(v["xy"]["winner"] and v["yx"]["winner"] and v["xy"]["winner"] != v["yx"]["winner"] for v in both)
        out[judge] = {
            "pairs": len(both), "consistent": consistent / len(both) if both else None,
            "reversal": reversal / len(both) if both else None,
            "first_wins": sum(r["picked_first"] for r in non_tie) / len(non_tie) if non_tie else None,
            "tie_rate": (len(answers) - len(non_tie)) / len(answers) if answers else None,
            "mock": any(r["mock"] for r in answers),
        }
    return out


def main(argv: list[str] | None = None, runs_dir: Path = RUNS_DIR, packs_dir: Path = PACKS_DIR) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--split", nargs="+", default=["dev", "train"])
    ap.add_argument("--n", type=int, default=60, help="pairs")
    ap.add_argument("--per-session", type=int, default=2)
    ap.add_argument("--judges", nargs="+", default=["judge"])
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--seed", type=int, default=566)
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args(argv)
    if "test" in args.split:
        print("position audit uses dev/train decisions only", file=sys.stderr)
        return 1
    frozen = splits_mod.load()
    pool = BeatPool.from_dir(DATA_DIR / "beats", set(StateSchema().props))
    rng = random.Random(args.seed)
    pairs: list[dict[str, Any]] = []
    for path in sorted(Path(packs_dir).glob("*/*/*.tar.gz")):
        pack = read_pack(path)
        info = pack.get("selfplay.json") or {}
        if (frozen["sessions"].get(info.get("session")) or {}).get("split") in args.split and info.get("status") == "ended":
            pairs += pairs_from_pack(pack, pool, rng, args.per_session)
    rng.shuffle(pairs)
    pairs = pairs[: args.n]
    records = asyncio.run(judge_pairs(pairs, args.judges, args.live, args.temperature, args.run, args.concurrency))
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"position-{args.run}.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    print(json.dumps({"pairs": len(pairs), "calls": len(records), "out": str(path), "summary": summarize(records)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
