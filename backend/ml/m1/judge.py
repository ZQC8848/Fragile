"""Stage 4: pairs -> judge labels (annotation.md §5, §7, §10).

    uv run python -m ml.m1.judge                         # offline mock: no network, no cost (default)
    uv run python -m ml.m1.judge --live --budget-usd 1   # the judge profile of selfplay/profiles.yaml

Every pair is judged twice, in its shown order (`ab`) and swapped (`ba`): the two answers measure the judge's
position bias for free (annotation.md §6) and dataset.py keeps a pair only when both agree.

Labels are appended to $M1_DATA/judge_labels.jsonl as they come in, so a run can stop at any point; the next
run skips every `annotation_id` already there. An annotation id depends on the pair, the order, the judge
(model), the prompt version and the packet version, so changing any of them labels again instead of reusing.

The mock judge prefers the candidate whose tension slope is closer to its target slope (scorer A's fit). It
exists to test the pipeline end to end; its labels are marked `judge:mock` and are never training data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

from engine.llm import USAGE, LLMOutputError, load_prompt
from engine.llm.client import LLMClient, LLMConfig
from selfplay.profiles import Profiles

from .common import (
    PACKET_VERSION,
    PROTOCOL_VERSION,
    STAGE_FILES,
    data_dir,
    dumps,
    iter_jsonl,
    read_jsonl,
    stable_id,
)

SCHEMA = json.loads((Path(__file__).resolve().parent / "judge_v2.schema.json").read_text(encoding="utf-8"))
MIN_PROMPT_VERSION = 2
#: output tokens for the judge. The engine's default for the role (6000, engine/llm/client.py ROLE_MAX_TOKENS) is
#: too small for a reasoning model: in the first live run 3 of 20 replies came back empty after the reasoning
#: used the whole budget (billed, then retried). Set here so the engine's setting stays as it is.
JUDGE_MAX_TOKENS = 16000
LABEL_OF = {"A": "a", "B": "b", "tie": "tie", "both_bad": "both_bad"}


def user_message(packet: dict[str, Any], text_a: str, text_b: str) -> str:
    return (f"Compare the two candidates for the next scene. Return only the json object.\n\n{packet['text']}\n\n"
            f"[CANDIDATE A]\n{text_a}\n\n[CANDIDATE B]\n{text_b}")


def mock_answer(packet: dict[str, Any], first: str, second: str) -> dict[str, Any]:
    fa, fb = packet["cand_features"][first]["fit"], packet["cand_features"][second]["fit"]
    if abs(fa - fb) <= 0.05:
        return {"label": "tie", "confidence": 1, "reasons": ["pacing"], "comment": "mock: both as close to the target slope"}
    return {"label": "A" if fa > fb else "B", "confidence": 2, "reasons": ["pacing"], "comment": "mock: closer to the target slope"}


def stratified(pairs: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """n pairs spread over (round, split): each stratum in a fixed random order (by pair_id), then taken in turn,
    so a small trial sees every round and split instead of the first rows of the file."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in pairs:
        groups.setdefault((p["round"], p["split"]), []).append(p)
    queues = [sorted(g, key=lambda p: stable_id("order", p["pair_id"])) for _, g in sorted(groups.items())]
    out: list[dict[str, Any]] = []
    while len(out) < n and any(queues):
        for q in queues:
            if q and len(out) < n:
                out.append(q.pop(0))
    return out


def jobs_for(pair: dict[str, Any]) -> list[tuple[str, list[str]]]:
    shown = list(pair["shown_order"])
    return [("ab", shown), ("ba", shown[::-1])]


class Judge:
    def __init__(self, live: bool, profiles: Profiles | None = None):
        self.live = live
        self.prompt = load_prompt("judge")
        if self.prompt.version < MIN_PROMPT_VERSION:
            raise RuntimeError(f"judge prompt v{self.prompt.version}: the M1 protocol needs backend/prompts/judge_v{MIN_PROMPT_VERSION}.md")
        if live:
            prof = profiles or Profiles()
            self.profile = prof[prof.engine_roles["judge"]]
            if not self.profile.key() and not self.profile.is_cli:
                raise RuntimeError(f"judge profile {self.profile.name}: no API key ({' or '.join(self.profile.key_env)}) in backend/.env")
            config = self.profile.config("judge", 0.0, cache=True)
            config.max_tokens = JUDGE_MAX_TOKENS
            self.client = LLMClient(config)
            self.name = f"judge:{self.profile.model or self.profile.name}"
        else:
            self.profile = None
            self.name = "judge:mock"

    def annotation_id(self, pair: dict[str, Any], order: str) -> str:
        return stable_id(pair["pair_id"], order, self.name, self.prompt.version, PACKET_VERSION)

    async def ask(self, packet: dict[str, Any], shown: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        user = user_message(packet, packet["cands"][shown[0]], packet["cands"][shown[1]])
        client = self.client if self.live else LLMClient(
            LLMConfig(role="judge", provider="mock", model="mock", temperature=0.0),
            mock_handler=lambda _s, _u: mock_answer(packet, shown[0], shown[1]))
        res = await client.call_json(self.prompt.text, user, schema=SCHEMA, prompt_version=self.prompt.version)
        return res.data, res.meta()

    def cost(self, usage: list[dict[str, Any]]) -> float:
        if not self.profile:
            return 0.0
        return sum(self.profile.cost(int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))) for u in usage)


def label_row(judge: Judge, pair: dict[str, Any], packet: dict[str, Any], order: str, shown: list[str],
              ans: dict[str, Any], meta: dict[str, Any], seconds: float) -> dict[str, Any]:
    return {
        "annotation_id": judge.annotation_id(pair, order), "protocol_version": PROTOCOL_VERSION,
        "packet_version": PACKET_VERSION, "prompt_version": judge.prompt.version, "split": pair["split"],
        "stratum": pair["stratum"], "session_id": pair["session"], "decision_idx": pair["decision_idx"], "turn": pair["turn"],
        "pair_id": pair["pair_id"], "dp_id": pair["dp_id"], "round": pair["round"], "pool": pair["pool"],
        "engine_era": pair["engine_era"], "data_version": packet["data_version"],
        "candidates": [pair["a"], pair["b"]], "shown_order": shown, "order": order, "annotator": judge.name,
        "label": LABEL_OF[ans["label"]], "confidence": ans["confidence"], "reasons": ans["reasons"],
        "comment": ans.get("comment"), "seconds": round(seconds, 2), "expanded_full": False, "overlap_of": None,
        "llm_meta": meta,
    }


async def run_async(*, live: bool = False, budget_usd: float | None = None, limit: int | None = None,
                    splits: set[str] | None = None, concurrency: int = 4, out_dir: Path | None = None,
                    profiles: Profiles | None = None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    judge = Judge(live, profiles)
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}
    pairs = [p for p in iter_jsonl(out_dir / STAGE_FILES["pairs"]) if not splits or p["split"] in splits]
    path = out_dir / STAGE_FILES["judge"]
    done = {r["annotation_id"] for r in read_jsonl(path)}
    pending = [p for p in pairs if any(judge.annotation_id(p, o) not in done for o, _ in jobs_for(p))]
    if limit is not None:
        pending = stratified(pending, limit)  # `limit` counts pairs; each is asked in both orders
    todo = [(pair, order, shown) for pair in pending for order, shown in jobs_for(pair) if judge.annotation_id(pair, order) not in done]
    if live and budget_usd is None:
        raise RuntimeError("--live needs --budget-usd")
    usage: list[dict[str, Any]] = []
    token = USAGE.set(usage)
    sem = asyncio.Semaphore(concurrency)
    stats = {"asked": 0, "labelled": 0, "failed": 0, "already_labelled": len(done & {judge.annotation_id(p, o) for p in pairs for o, _ in jobs_for(p)}),
             "stopped_budget": 0}
    lock = asyncio.Lock()

    async def one(pair: dict[str, Any], order: str, shown: list[str]) -> None:
        async with sem:
            if budget_usd is not None and judge.cost(usage) >= budget_usd:
                stats["stopped_budget"] += 1
                return
            stats["asked"] += 1
            t0 = time.perf_counter()
            try:
                ans, meta = await judge.ask(packets[pair["dp_id"]], shown)
            except LLMOutputError:
                stats["failed"] += 1
                return
            row = label_row(judge, pair, packets[pair["dp_id"]], order, shown, ans, meta, time.perf_counter() - t0)
            async with lock:
                with path.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(dumps(row) + "\n")
                stats["labelled"] += 1

    try:
        await asyncio.gather(*(one(*j) for j in todo))
    finally:
        USAGE.reset(token)
    # the append order depends on timing; rewrite sorted so the file is the same for the same labels
    rows = sorted(read_jsonl(path), key=lambda r: r["annotation_id"])
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(dumps(r) + "\n")
    return {"judge": judge.name, "prompt_version": judge.prompt.version, **stats, "total_labels": len(rows),
            "cost_usd": round(judge.cost(usage), 4)}


def run(**kw: Any) -> dict[str, Any]:
    return asyncio.run(run_async(**kw))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="call the real judge (profiles.yaml engine_roles.judge); default is the offline mock")
    ap.add_argument("--budget-usd", type=float, help="stop asking once this much is spent (required with --live)")
    ap.add_argument("--limit", type=int, help="label at most this many pairs (two calls each)")
    ap.add_argument("--split", action="append", help="only pairs of this split (repeatable)")
    ap.add_argument("--concurrency", type=int, default=4)
    a = ap.parse_args()
    print(dumps(run(live=a.live, budget_usd=a.budget_usd, limit=a.limit, splits=set(a.split) if a.split else None,
                    concurrency=a.concurrency)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
