"""Stage 4: pairs and single-candidate decisions -> judge labels (annotation.md §5, §7, §10).

    uv run python -m ml.m1.judge                         # offline mock: no network, no cost (default)
    uv run python -m ml.m1.judge --live --budget-usd 1   # the judge profile of selfplay/profiles.yaml
    uv run python -m ml.m1.judge --live --budget-usd 1 --task singles --limit 20   # a small trial of one task

Two tasks, both with the v3 prompts kept here in ml/m1/prompts/ (not backend/prompts/: a judge prompt there
would change every self-play session's recorded prompt versions, and `selfplay check` rejects a round whose
sessions disagree):

  pairs    prompts/judge_v3.md. Every pair is judged twice, in its shown order (`ab`) and swapped (`ba`): the two
           answers measure the judge's position bias for free (annotation.md §6) and dataset.py keeps a
           preference only when both agree. v3 adds `fits` per candidate: would the drama manager play it now,
           or rather improvise a new scene (GENERATE_NEW).
  singles  prompts/judge_fit_v3.md. A decision with one written candidate (pairs.py `singles.jsonl`): the only
           choice was to play it or to improvise. Asked once: does it fit now.

Labels are appended to $M1_DATA/judge_labels.jsonl (pairs) and judge_fit_labels.jsonl (singles) as they come in,
so a run can stop at any point; the next run skips every label already there. An annotation id depends on the
item, the order, the judge (model), the prompt version and the packet version. A pair already labelled with an
older prompt (v2: the pre-r1 pairs) keeps that label and is not asked again, so its preference still counts;
it just has no `fits`. --relabel asks those again with the current prompt.

The mock judge prefers the candidate whose tension slope is closer to its target slope (scorer A's fit), and
says a candidate fits when that fit is at least 0.5. It exists to test the pipeline end to end; its labels
are marked `judge:mock` and are never training data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.llm import USAGE, LLMOutputError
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

#: splits the judge skips unless --split names them: they reach no training or test split
NOT_LABELLED = ("excluded", "unassigned")
TASKS = ("pairs", "singles")

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
PROMPT_VERSION = 3
SCHEMA = json.loads((PROMPTS_DIR / "judge_v3.schema.json").read_text(encoding="utf-8"))
FIT_SCHEMA = json.loads((PROMPTS_DIR / "judge_fit_v3.schema.json").read_text(encoding="utf-8"))
#: output tokens for the judge. The engine's default for the role (6000, engine/llm/client.py ROLE_MAX_TOKENS) is
#: too small for a reasoning model: in the first live run 3 of 20 replies came back empty after the reasoning
#: used the whole budget (billed, then retried). Set here so the engine's setting stays as it is.
JUDGE_MAX_TOKENS = 16000
LABEL_OF = {"A": "a", "B": "b", "tie": "tie", "both_bad": "both_bad"}
#: the mock's line between fits and does not (scorer A's fit term, exp(-|target - slope|))
MOCK_FIT = 0.5


@dataclass(frozen=True)
class Prompt:
    text: str
    version: int


def load(name: str) -> Prompt:
    return Prompt((PROMPTS_DIR / f"{name}_v{PROMPT_VERSION}.md").read_text(encoding="utf-8"), PROMPT_VERSION)


def user_message(packet: dict[str, Any], text_a: str, text_b: str) -> str:
    return (f"Compare the two candidates for the next scene. Return only the json object.\n\n{packet['text']}\n\n"
            f"[CANDIDATE A]\n{text_a}\n\n[CANDIDATE B]\n{text_b}")


def fit_message(packet: dict[str, Any], text: str) -> str:
    return f"Judge the one candidate for the next scene. Return only the json object.\n\n{packet['text']}\n\n[CANDIDATE]\n{text}"


def _mock_fits(packet: dict[str, Any], beat: str) -> str:
    return "yes" if packet["cand_features"][beat]["fit"] >= MOCK_FIT else "no"


def mock_answer(packet: dict[str, Any], first: str, second: str) -> dict[str, Any]:
    fa, fb = packet["cand_features"][first]["fit"], packet["cand_features"][second]["fit"]
    fits = {"A": _mock_fits(packet, first), "B": _mock_fits(packet, second)}
    if abs(fa - fb) <= 0.05:
        return {"label": "tie", "confidence": 1, "reasons": ["pacing"], "fits": fits, "comment": "mock: both as close to the target slope"}
    return {"label": "A" if fa > fb else "B", "confidence": 2, "reasons": ["pacing"], "fits": fits,
            "comment": "mock: closer to the target slope"}


def mock_fit_answer(packet: dict[str, Any], beat: str) -> dict[str, Any]:
    return {"fits": _mock_fits(packet, beat), "confidence": 2, "reasons": ["pacing"], "comment": "mock: fit to the target slope"}


def stratified(items: list[dict[str, Any]], n: int, key: str = "pair_id") -> list[dict[str, Any]]:
    """n items spread over (round, split): each stratum in a fixed random order (by `key`), then taken in turn,
    so a small trial sees every round and split instead of the first rows of the file."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in items:
        groups.setdefault((p["round"], p["split"]), []).append(p)
    queues = [sorted(g, key=lambda p: stable_id("order", p[key])) for _, g in sorted(groups.items())]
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
        self.prompt, self.fit_prompt = load("judge"), load("judge_fit")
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

    def annotation_id(self, pair: dict[str, Any], order: str, version: int | None = None) -> str:
        return stable_id(pair["pair_id"], order, self.name, version or self.prompt.version, PACKET_VERSION)

    def fit_id(self, single: dict[str, Any]) -> str:
        return stable_id(single["single_id"], "fit", self.name, self.fit_prompt.version, PACKET_VERSION)

    async def _call(self, prompt: Prompt, user: str, schema: dict[str, Any],
                    mock: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        client = self.client if self.live else LLMClient(
            LLMConfig(role="judge", provider="mock", model="mock", temperature=0.0), mock_handler=lambda _s, _u: mock())
        res = await client.call_json(prompt.text, user, schema=schema, prompt_version=prompt.version)
        return res.data, res.meta()

    async def ask(self, packet: dict[str, Any], shown: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        user = user_message(packet, packet["cands"][shown[0]], packet["cands"][shown[1]])
        return await self._call(self.prompt, user, SCHEMA, lambda: mock_answer(packet, shown[0], shown[1]))

    async def ask_fit(self, packet: dict[str, Any], beat: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return await self._call(self.fit_prompt, fit_message(packet, packet["cands"][beat]), FIT_SCHEMA,
                                lambda: mock_fit_answer(packet, beat))

    def cost(self, usage: list[dict[str, Any]]) -> float:
        if not self.profile:
            return 0.0
        return sum(self.profile.cost(int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))) for u in usage)


def _common(judge: Judge, item: dict[str, Any], packet: dict[str, Any], meta: dict[str, Any], seconds: float) -> dict[str, Any]:
    return {"protocol_version": PROTOCOL_VERSION, "packet_version": PACKET_VERSION, "split": item["split"],
            "session_id": item["session"], "decision_idx": item["decision_idx"], "turn": item["turn"], "dp_id": item["dp_id"],
            "round": item["round"], "pool": item["pool"], "engine_era": item["engine_era"], "data_version": packet["data_version"],
            "annotator": judge.name, "seconds": round(seconds, 2), "expanded_full": False, "overlap_of": None, "llm_meta": meta}


def label_row(judge: Judge, pair: dict[str, Any], packet: dict[str, Any], order: str, shown: list[str],
              ans: dict[str, Any], meta: dict[str, Any], seconds: float) -> dict[str, Any]:
    return {
        **_common(judge, pair, packet, meta, seconds),
        "annotation_id": judge.annotation_id(pair, order), "prompt_version": judge.prompt.version,
        "stratum": pair["stratum"], "pair_id": pair["pair_id"], "candidates": [pair["a"], pair["b"]], "shown_order": shown,
        "order": order, "label": LABEL_OF[ans["label"]], "confidence": ans["confidence"], "reasons": ans["reasons"],
        # by beat id, so the two orders can be compared without the shown order
        "fits": {shown[0]: ans["fits"]["A"] == "yes", shown[1]: ans["fits"]["B"] == "yes"},
        "comment": ans.get("comment"),
    }


def fit_row(judge: Judge, single: dict[str, Any], packet: dict[str, Any], ans: dict[str, Any], meta: dict[str, Any],
            seconds: float) -> dict[str, Any]:
    return {
        **_common(judge, single, packet, meta, seconds),
        "annotation_id": judge.fit_id(single), "prompt_version": judge.fit_prompt.version, "single_id": single["single_id"],
        "beat": single["beat"], "fits": ans["fits"] == "yes", "confidence": ans["confidence"], "reasons": ans["reasons"],
        "comment": ans.get("comment"),
    }


def _rewrite_sorted(path: Path) -> int:
    """The append order depends on timing; rewrite sorted so the file is the same for the same labels."""
    rows = sorted(read_jsonl(path), key=lambda r: r["annotation_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(dumps(r) + "\n")
    return len(rows)


async def run_async(*, live: bool = False, budget_usd: float | None = None, limit: int | None = None,
                    splits: set[str] | None = None, concurrency: int = 4, out_dir: Path | None = None,
                    profiles: Profiles | None = None, tasks: tuple[str, ...] = TASKS, relabel: bool = False) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    if live and budget_usd is None:
        raise RuntimeError("--live needs --budget-usd")
    judge = Judge(live, profiles)
    packets = {p["dp_id"]: p for p in iter_jsonl(out_dir / STAGE_FILES["packets"])}

    def wanted(item: dict[str, Any]) -> bool:
        # excluded / unassigned items reach no training or test split: labelled only when asked for by --split
        return item["split"] in splits if splits else item["split"] not in NOT_LABELLED

    pair_path, fit_path = out_dir / STAGE_FILES["judge"], out_dir / STAGE_FILES["judge_fit"]
    pair_labels = read_jsonl(pair_path)
    done = {r["annotation_id"] for r in pair_labels}
    # (pair, order) already labelled by this judge on this packet with any prompt version: kept unless --relabel
    older = {(r["pair_id"], r["order"]) for r in pair_labels
             if r["annotator"] == judge.name and r["packet_version"] == PACKET_VERSION and r["prompt_version"] < judge.prompt.version}

    def pair_done(p: dict[str, Any], order: str) -> bool:
        return judge.annotation_id(p, order) in done or (not relabel and (p["pair_id"], order) in older)

    jobs: list[tuple[str, Any]] = []
    stats: dict[str, Any] = {}
    if "pairs" in tasks:
        pairs = [p for p in iter_jsonl(out_dir / STAGE_FILES["pairs"]) if wanted(p)]
        pending = [p for p in pairs if not all(pair_done(p, o) for o, _ in jobs_for(p))]
        if limit is not None:
            pending = stratified(pending, limit)  # `limit` counts pairs; each is asked in both orders
        jobs += [("pair", (pair, order, shown)) for pair in pending for order, shown in jobs_for(pair) if not pair_done(pair, order)]
        stats["pairs"] = {"items": len(pairs), "already_labelled": sum(pair_done(p, o) for p in pairs for o, _ in jobs_for(p)),
                          "kept_older_prompt": sum(1 for p in pairs for o, _ in jobs_for(p)
                                                   if not relabel and (p["pair_id"], o) in older and judge.annotation_id(p, o) not in done)}
    if "singles" in tasks:
        fit_done = {r["annotation_id"] for r in read_jsonl(fit_path)}
        singles = [s for s in iter_jsonl(out_dir / STAGE_FILES["singles"]) if wanted(s)]
        pending_s = [s for s in singles if judge.fit_id(s) not in fit_done]
        if limit is not None:
            pending_s = stratified(pending_s, limit, key="single_id")
        jobs += [("single", s) for s in pending_s]
        stats["singles"] = {"items": len(singles), "already_labelled": sum(judge.fit_id(s) in fit_done for s in singles)}
    for t in stats.values():
        t.update(asked=0, labelled=0, failed=0, stopped_budget=0)

    usage: list[dict[str, Any]] = []
    token = USAGE.set(usage)
    sem = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()

    async def one(kind: str, job: Any) -> None:
        st = stats["pairs" if kind == "pair" else "singles"]
        async with sem:
            if budget_usd is not None and judge.cost(usage) >= budget_usd:
                st["stopped_budget"] += 1
                return
            st["asked"] += 1
            t0 = time.perf_counter()
            try:
                if kind == "pair":
                    pair, order, shown = job
                    pk = packets[pair["dp_id"]]
                    ans, meta = await judge.ask(pk, shown)
                    row, path = label_row(judge, pair, pk, order, shown, ans, meta, time.perf_counter() - t0), pair_path
                else:
                    pk = packets[job["dp_id"]]
                    ans, meta = await judge.ask_fit(pk, job["beat"])
                    row, path = fit_row(judge, job, pk, ans, meta, time.perf_counter() - t0), fit_path
            except LLMOutputError:
                st["failed"] += 1
                return
            async with lock:
                with path.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(dumps(row) + "\n")
                st["labelled"] += 1

    try:
        await asyncio.gather(*(one(k, j) for k, j in jobs))
    finally:
        USAGE.reset(token)
    totals = {"total_labels": _rewrite_sorted(pair_path) if "pairs" in tasks else len(pair_labels)}
    if "singles" in tasks:
        totals["total_fit_labels"] = _rewrite_sorted(fit_path)
    asked = sum(t["asked"] for t in stats.values())
    return {"judge": judge.name, "prompt_version": judge.prompt.version, "asked": asked, **stats, **totals,
            "cost_usd": round(judge.cost(usage), 4)}


def run(**kw: Any) -> dict[str, Any]:
    return asyncio.run(run_async(**kw))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="call the real judge (profiles.yaml engine_roles.judge); default is the offline mock")
    ap.add_argument("--budget-usd", type=float, help="stop asking once this much is spent (required with --live)")
    ap.add_argument("--task", action="append", choices=TASKS, help="pairs and/or singles (repeatable); default both")
    ap.add_argument("--limit", type=int, help="label at most this many items per task (a pair is two calls)")
    ap.add_argument("--split", action="append", help="only items of this split (repeatable)")
    ap.add_argument("--relabel", action="store_true", help="ask again the pairs labelled with an older prompt version")
    ap.add_argument("--concurrency", type=int, default=4)
    a = ap.parse_args()
    print(dumps(run(live=a.live, budget_usd=a.budget_usd, limit=a.limit, splits=set(a.split) if a.split else None,
                    concurrency=a.concurrency, tasks=tuple(a.task) if a.task else TASKS, relabel=a.relabel)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
