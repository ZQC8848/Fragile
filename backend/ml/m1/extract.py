"""Stage 1: self-play packs -> decision points (one row per scored or generate DM decision).

    uv run python -m ml.m1.extract [--allow-unchecked]

Reads every round under backend/data/selfplay/ (rounds.py), writes $M1_DATA/decision_points.jsonl and
$M1_DATA/extract_report.json. Read-only on the repository.

A decision point carries the raw material the packet renderer (packet.py) needs, so rendering never goes
back to the packs:

  state          the state AT the decision. The turn record's `state` is the one after the new beat was
                 staged and the passage counted; the decision saw `current_beat` (the beat that just ended),
                 `tells_used` and `consecutive_generated` as the previous turn left them. The reconstruction is
                 checked against the decision log's own `state_text` (`state_check`).
  window         the turns of the beat that just ended (from the previous decision's turn), at least 3, each
                 with the player's input and the passage shown. The decision's own passage is NOT included: it
                 is written after the decision and opens the chosen beat (that would leak the answer).
  trigger        this turn's player input (what the DM is answering)
  said           NPC lines already spoken before this turn (engine/narrator/ledger.py `said`)
  reveal_minutes the story minute each revealed fact first appeared
  tension        the measured tension the DM had (session.json tension_trace, turns before this one)
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from typing import Any

from engine.beats import GENERATE_NEW_ID
from engine.narrator import ledger
from engine.state import StateSchema
from selfplay.manifest import MANIFESTS_DIR
from selfplay.pack import PACKS_DIR, read_pack

from .beats_at import pool_at
from .common import PACKET_VERSION, STAGE_FILES, data_dir, dumps, engine_era, phase_of, stable_id, write_jsonl
from .rounds import RoundInfo, discover

#: decision kinds the scorer takes part in; must_follow / ending / forced have no choice to compare
SCORED_KINDS = ("scored", "generate")
WINDOW_MIN = 3


def _segments(record: dict[str, Any]) -> list[dict[str, Any]]:
    return ((record.get("narrator") or {}).get("segments")) or []


def _player(record: dict[str, Any]) -> dict[str, Any] | None:
    ch = ((record.get("input") or {}).get("channels")) or None
    return {k: ch.get(k) for k in ("speech", "action", "expression", "addressee")} if ch else None


def decision_state(record: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
    """The state the DM saw (see the module docstring)."""
    st = dict(record["state"])
    st["current_beat"] = prev["state"].get("current_beat") if prev else None
    st["beat_step"], st["beat_turns"] = 0, 0
    if prev:
        st["tells_used"] = list(prev["state"].get("tells_used") or [])
        st["consecutive_generated"] = prev["state"].get("consecutive_generated", 0)
    return st


def _generated_from_log(pack: dict[str, Any]) -> list[dict[str, Any]]:
    """Generated beats whose full YAML a future engine logs (turn record `generated.beats`, a list of beat
    dicts). Today's packs log only their ids, so this is empty and generated candidates stay unrecoverable."""
    out = []
    for t in pack.get("turns.jsonl") or []:
        for b in ((t.get("generated") or {}).get("beats")) or []:
            if isinstance(b, dict) and b.get("id"):
                out.append(b)
    return out


def session_points(pack: dict[str, Any], rnd: RoundInfo, schema: StateSchema) -> list[dict[str, Any]]:
    info = pack.get("selfplay.json") or {}
    persona = pack.get("persona.json") or {}
    sid = info.get("session") or persona.get("id")
    commit = (info.get("git") or {}).get("commit")
    at = pool_at(commit)
    authored = at.authored
    logged_generated = {b["id"] for b in _generated_from_log(pack)}
    turns = sorted(pack.get("turns.jsonl") or [], key=lambda t: t["turn"])
    by_turn = {t["turn"]: t for t in turns}
    decisions = sorted(pack.get("decisions.jsonl") or [], key=lambda d: d["decision_idx"])
    trace = sorted(((pack.get("session.json") or {}).get("tension_trace") or []), key=lambda p: p["turn"])
    split = rnd.split_override or persona.get("split") or info.get("split")
    name = ((persona.get("persona") or {}).get("identity") or {}).get("name") or ""

    # first story minute each fact was revealed, from the turn records
    reveal_at: dict[int, dict[str, float]] = {}
    seen: dict[str, float] = {}
    for t in turns:
        for f in t["state"].get("revealed") or []:
            seen.setdefault(f, float(t["state"].get("story_min", 0)))
        reveal_at[t["turn"]] = dict(seen)

    out = []
    prev_turn_of = {}
    last = 0
    for d in decisions:
        prev_turn_of[d["decision_idx"]] = last
        last = d["turn"]
    for d in decisions:
        if d["kind"] not in SCORED_KINDS:
            continue
        rec = by_turn.get(d["turn"])
        if rec is None or (rec.get("decision") or {}).get("decision_idx") != d["decision_idx"]:
            continue  # a decision without its turn record (not seen in the current packs)
        prev = by_turn.get(d["turn"] - 1)
        state = decision_state(rec, prev)
        state_check = schema.textualize(state) == d.get("state_text")

        start = prev_turn_of[d["decision_idx"]]
        lo = max(0, min(start, d["turn"] - WINDOW_MIN))
        window = [{"turn": t["turn"], "player": _player(t), "segments": _segments(t)}
                  for t in turns if lo <= t["turn"] < d["turn"]]
        earlier = [{"segments": _segments(t)} for t in turns if t["turn"] < d["turn"]]
        tension = next((p["tension"] for p in reversed(trace) if p["turn"] < d["turn"]), None)

        top = max((c["probability"] for c in d["candidates"]), default=0)
        cands = []
        for c in d["candidates"]:
            bid = c["beat_id"]
            if bid == GENERATE_NEW_ID:
                recoverable = False
            else:
                recoverable = bid in authored or bid in logged_generated
            cands.append({
                "beat_id": bid, "origin": c.get("origin"), "recoverable": recoverable, "entry": c.get("entry"),
                "priority": c.get("priority"), "tension_slope": c.get("tension_slope"),
                "target_slope": c.get("target_slope"), "scores": c.get("scores") or {},
                "probability": c.get("probability"), "chosen": bool(c.get("chosen")), "dm_top": c.get("probability") == top,
            })
        n_authored = sum(1 for c in cands if c["recoverable"])
        out.append({
            "dp_id": f"{sid}:{d['decision_idx']}",
            "round": rnd.name, "session": sid, "split": split, "manifest_split": persona.get("split"),
            "pool": rnd.pool, "engine_era": engine_era(commit), "commit": commit, "beats_source": at.source,
            "player_name": name, "player_model": info.get("player_model"), "dm_policy": (info.get("dm") or {}).get("policy"),
            "turn": d["turn"], "decision_idx": d["decision_idx"], "story_min": d.get("story_min"),
            "phase": phase_of(float(d.get("story_min") or 0)), "kind": d["kind"], "scorer": d.get("scorer"),
            "tau": d.get("tau"), "tier": d.get("tier"), "chosen": d.get("chosen"),
            "state": state, "state_check": state_check, "turn_ns": rec.get("turn_ns") or {},
            "tension_measured": float(tension) if tension is not None else float(schema.initial_state()["tension"]),
            "candidates": cands,
            "flags": {"turn0": d["turn"] == 0, "has_generate_new": any(c["beat_id"] == GENERATE_NEW_ID for c in cands),
                      "has_unrecoverable": any(not c["recoverable"] and c["beat_id"] != GENERATE_NEW_ID for c in cands),
                      "n_authored": n_authored},
            "window": window, "trigger": _player(rec), "said": ledger.said(earlier),
            "reveal_minutes": reveal_at.get(d["turn"], {}),
        })
    return out


def pack_digest(paths: list[Path]) -> str:
    h = hashlib.sha1()
    for p in sorted(paths, key=lambda p: p.as_posix()):
        h.update(f"{p.parent.parent.name}/{p.parent.name}/{p.name}".encode())
        h.update(hashlib.sha1(p.read_bytes()).digest())
    return h.hexdigest()


def run(*, packs_dir: Path = PACKS_DIR, manifests_dir: Path = MANIFESTS_DIR, out_dir: Path | None = None,
        allow_unchecked: bool = False) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    schema = StateSchema()
    rounds = discover(packs_dir, manifests_dir)
    rows: list[dict[str, Any]] = []
    used_packs: list[Path] = []
    report_rounds = []
    for rnd in rounds:
        entry = rnd.public()
        if not rnd.use:
            entry["skipped"] = "rounds.yaml: use false"
        elif not rnd.check_ok and not allow_unchecked:
            entry["skipped"] = "selfplay check failed (use --allow-unchecked to include it anyway)"
        else:
            n0 = len(rows)
            kinds: dict[str, int] = {}
            turns = 0
            for p in rnd.packs:
                pk = read_pack(p)
                for d in pk.get("decisions.jsonl") or []:
                    kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
                turns += int((pk.get("selfplay.json") or {}).get("turns") or 0)
                rows += session_points(pk, rnd, schema)
                used_packs.append(p)
            entry["decision_points"] = len(rows) - n0
            entry["decisions_by_kind"] = dict(sorted(kinds.items()))
            entry["player_turns"] = turns
            entry["unchecked"] = not rnd.check_ok
        report_rounds.append(entry)
    rows.sort(key=lambda r: (r["round"], r["session"], r["decision_idx"]))
    data_version = stable_id(pack_digest(used_packs), PACKET_VERSION, n=12)
    for r in rows:
        r["data_version"] = data_version
    n = write_jsonl(out_dir / STAGE_FILES["extract"], rows)
    report = {"data_version": data_version, "packet_version": PACKET_VERSION, "sessions": len(used_packs),
              "decision_points": n, "state_check_failed": [r["dp_id"] for r in rows if not r["state_check"]],
              "rounds": report_rounds}
    (out_dir / "extract_report.json").write_text(dumps(report), encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--allow-unchecked", action="store_true", help="include rounds that fail `selfplay check`")
    a = ap.parse_args()
    rep = run(allow_unchecked=a.allow_unchecked)
    print(dumps({k: v for k, v in rep.items() if k != "rounds"}))
    for r in rep["rounds"]:
        print(dumps(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
