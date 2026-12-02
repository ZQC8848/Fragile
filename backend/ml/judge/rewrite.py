"""Length-shortcut probe: concise and expanded rewrites of the same window (Task 5 brief §3, "Length and style
shortcuts": test concise and expanded versions with equivalent events).

For each chosen dev window, an LLM rewrites only the NARRATION lines of the last turn twice: once at about half
the words, once at about 1.7x, keeping every event, speaker line and player line unchanged. The variants are
written as window rows (`variant_of`, `variant`) that `ml.judge.score --windows` can score.

A person must check each pair before it counts: open data/m4/judge/rewrites-<run>.review.json and set each
pair to true (same events, only length changed) or false. The report uses only pairs marked true.

    uv run python -m ml.judge.rewrite --run len20 --n 20 --live
    # review rewrites-len20.review.json, then:
    uv run python -m ml.judge.score --run audit-len20 --windows data/m4/judge/rewrites-len20.jsonl \
        --judges judge tension --repeats 3 --live
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import random
import sys
from pathlib import Path
from typing import Any

from engine.llm import LLMOutputError
from engine.models.tension_window import render
from ml.data import splits as splits_mod
from ml.data.extract_windows import OUT_DIR as WINDOWS_DIR
from ml.data.extract_windows import features
from ml.judge.clients import make_client, short_hash
from ml.judge.score import RUNS_DIR, load_windows

REWRITE_VERSION = 1
SYSTEM = """You edit narration for a length experiment. You are given the narration paragraphs of one passage of an interactive drama, in order.
Return two versions of EVERY paragraph:
- "concise": about half as many words.
- "expanded": about 1.7 times as many words, adding only sensory detail and description.
Both versions must keep exactly the same events, the same facts, the same order, and the same emotional temperature. Do not add or remove actions, dialogue, revelations, threats or questions. Do not make anything more or less alarming.
Reply with ONLY: {"concise": ["...", ...], "expanded": ["...", ...]} with one string per input paragraph, in order."""

SCHEMA = {
    "type": "object", "required": ["concise", "expanded"], "additionalProperties": False,
    "properties": {"concise": {"type": "array", "items": {"type": "string"}},
                   "expanded": {"type": "array", "items": {"type": "string"}}},
}


def mock_rewrite(system: str, user: str) -> dict[str, Any]:
    paras = json.loads(user.split("\n", 1)[1])
    return {"concise": [" ".join(p.split()[: max(1, len(p.split()) // 2)]) for p in paras],
            "expanded": [p + " " + " ".join(p.split()[: len(p.split()) * 7 // 10]) for p in paras]}


def narration_slots(packet: dict[str, Any]) -> list[int]:
    last = packet["turns"][-1]["lines"]
    return [i for i, ln in enumerate(last) if ln.startswith("NARRATION: ")]


def variant(w: dict[str, Any], name: str, texts: list[str], slots: list[int], run: str) -> dict[str, Any]:
    packet = copy.deepcopy(w["packet"])
    last = packet["turns"][-1]["lines"]
    for i, t in zip(slots, texts, strict=True):
        last[i] = f"NARRATION: {t.strip()}"
    return {"id": f"{w['id']}~{name}", "variant_of": w["id"], "variant": name, "rewrite_run": run,
            "rewrite_version": REWRITE_VERSION, "session": w["session"], "round": w.get("round"),
            "split": w.get("split"), "turn": w.get("turn"), "packet": packet, "text": render(packet),
            "features": features(packet), "hidden": w.get("hidden", {})}


async def rewrite_all(rows: list[dict[str, Any]], spec: str, live: bool, run: str, concurrency: int) -> tuple[list, list]:
    client = make_client(spec, "narrator", 0.3, live, mock_rewrite)
    sem = asyncio.Semaphore(concurrency)
    out: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    async def one(w: dict[str, Any]) -> None:
        slots = narration_slots(w["packet"])
        paras = [w["packet"]["turns"][-1]["lines"][i].removeprefix("NARRATION: ") for i in slots]
        user = "Rewrite these narration paragraphs. Return only the JSON object.\n" + json.dumps(paras, ensure_ascii=False)
        async with sem:
            try:
                res = await client.call_json(SYSTEM, user, schema=SCHEMA, prompt_version=REWRITE_VERSION)
            except (LLMOutputError, Exception) as e:  # noqa: BLE001 - every failure is recorded and skipped
                failed.append({"window_id": w["id"], "error": f"{type(e).__name__}: {e}"})
                return
        d = res.data
        if len(d["concise"]) != len(slots) or len(d["expanded"]) != len(slots):
            failed.append({"window_id": w["id"], "error": "paragraph count changed"})
            return
        out.append({**w, "variant_of": None, "variant": "original", "id": w["id"]})
        out.append(variant(w, "concise", d["concise"], slots, run))
        out.append(variant(w, "expanded", d["expanded"], slots, run))

    await asyncio.gather(*(one(w) for w in rows))
    return out, failed


def main(argv: list[str] | None = None, runs_dir: Path = RUNS_DIR, windows_dir: Path = WINDOWS_DIR) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--split", default="dev")
    ap.add_argument("--writer", default="tension", help="endpoint spec of the rewriting model (default deepseek)")
    ap.add_argument("--seed", type=int, default=566)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args(argv)
    if args.split == "test":
        print("rewrites are an audit tool: dev or train windows only", file=sys.stderr)
        return 1
    frozen = splits_mod.load()
    rows = [w for w in load_windows(sorted(windows_dir.glob("windows-*.jsonl")))
            if (frozen["sessions"].get(w["session"]) or {}).get("split") == args.split
            and len(narration_slots(w["packet"])) >= 1 and w["features"]["narration_words_last_turn"] >= 60]
    rows = random.Random(args.seed).sample(rows, min(args.n, len(rows)))
    out, failed = asyncio.run(rewrite_all(rows, args.writer, args.live, args.run, args.concurrency))
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"rewrites-{args.run}.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sorted(out, key=lambda r: r["id"])), encoding="utf-8")
    review = runs_dir / f"rewrites-{args.run}.review.json"
    if not review.exists():
        pairs = sorted({r["variant_of"] for r in out if r.get("variant_of")})
        review.write_text(json.dumps({"instructions": "Set each pair to true only if concise and expanded keep the same events and "
                                      "emotional temperature as the original; false otherwise.",
                                      "pairs": dict.fromkeys(pairs)}, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"windows": len(rows), "pairs": len(out) // 3, "failed": failed, "out": str(path),
                      "review": str(review), "live": args.live, "packet_hashes": [short_hash(r["text"]) for r in out][:3]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
