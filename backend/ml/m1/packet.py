"""Stage 2: decision points -> annotation packets (annotation.md §4), the input humans, the judge and M1 share.

    uv run python -m ml.m1.packet

Layers 1-3 (layer 4, the full prefix, is for human annotators only and is not rendered here):

  1 [STATE]    state card: story minute and phase, room and who is present, revealed facts, side, composure,
               couple unity, Nora, measured tension. It shows things the player does not know (composure): the
               annotator judges as the DM, who knows them (annotation.md §4).
  2 [SO FAR]   deterministic ledger, no LLM summary: scenes played (title standing in for the `recap` field
               beats do not have yet, plus the outcome line; interrupted scenes marked), when each fact came
               out, key events and claims (engine/narrator/ledger.py `history`), the last NPC lines.
  3 [RECENT]   the turns of the beat that just ended (at least 3): the player's input and the passage shown,
               then this turn's input. Never this turn's passage: it opens the chosen beat.

Each candidate is content only: the entry opening that applies, the dramatic intent and the steps with their
conditional lines resolved at the decision's state (Beat.resolve). No id, title, type, slope, priority or
DM probability (annotation.md §4, backend-design.md §4.1). Numbers go into `cand_features` and
`context_features` (C-MLP), never into text.

The render functions are pure, so the trained scorer can build the same packet at runtime later.
"""

from __future__ import annotations

import argparse
import math
import re
from typing import Any

from engine.beats import rule_ctx
from engine.beats.loader import Beat
from engine.narrator import fill, ledger
from engine.world import WorldRules

from .beats_at import PoolAt, pool_at
from .common import PACKET_VERSION, SESSION_FIELDS, STAGE_FILES, data_dir, iter_jsonl, write_jsonl

FACT_TEXT = {
    **ledger.CLAIM_TEXT,
    "car_downstairs": "Leo's yellow car is parked downstairs",
    "missed_call": "Leo called the player twice this afternoon and left a voicemail",
    "leo_was_here": "Leo was here this afternoon",
    "embezzlement": "Julian took money from the studio",
    "mia_called_leo": "Mia called Leo over",
    "leo_wanted_money": "Leo came for his money",
    "leo_dead": "Leo is dead",
    "body_in_crate": "Leo's body is in the crate",
    "who_struck": "who struck the blow",
    "nora_pushed_leo": "Nora pushed Leo to go",
}
SIDE_TEXT = {-2: "strongly with Julian (-2)", -1: "leans Julian (-1)", 0: "neither (0)", 1: "leans Mia (+1)", 2: "strongly with Mia (+2)"}
SAID_SHOWN = 6
_WS = re.compile(r"\s+")


def _clean(text: str | None) -> str:
    return _WS.sub(" ", (text or "").strip())


def _unquote(text: str) -> str:
    """Speech the player already wrapped in quotes is quoted once, not twice."""
    t = text.strip()
    while len(t) >= 2 and t[0] in "\"“" and t[-1] in "\"”":
        t = t[1:-1].strip()
    return t


def _names(people: list[str]) -> str:
    return ", ".join(p.capitalize() for p in people) if people else "nobody"


# ----------------------------------------------------------------------------------------------- layer 1
def nora_line(state: dict[str, Any]) -> str:
    p = int(state.get("nora_pressure") or 0)
    where = {0: "has not been in touch", 1: "has texted asking about Leo", 2: "has phoned", 3: "is downstairs",
             4: "is in the flat"}.get(p, f"pressure {p}")
    call = state.get("nora_call")
    if p >= 2 and call in ("answered", "declined", "missed", "ringing"):
        where += f" (call {call})"
    told = {"none": "told nothing yet", "lie": "lied to", "truth": "told the truth"}.get(state.get("nora_told") or "none", state.get("nora_told"))
    return f"Nora: {where}; the player has {told}."


def render_card(state: dict[str, Any], tension: float) -> list[str]:
    room = ledger.ROOM_NAMES.get(state.get("player_room"), state.get("player_room"))
    revealed = state.get("revealed") or []
    return [
        f"Story time: minute {float(state.get('story_min') or 0):g} ({state.get('story_phase')})",
        f"You are in: {room}; present: {_names(WorldRules.present(state))}",
        "Revealed facts: " + ("; ".join(FACT_TEXT.get(f, f) for f in revealed) if revealed else "none"),
        f"Side: {SIDE_TEXT.get(int(state.get('side') or 0), state.get('side'))}",
        f"Composure: Julian {float(state.get('julian_composure') or 0):.2f}, Mia {float(state.get('mia_composure') or 0):.2f}",
        f"Couple unity: {state.get('couple_unity')} of 3",
        nora_line(state),
        f"Tension now: {tension:.1f} of 5",
    ]


# ----------------------------------------------------------------------------------------------- layer 2
def scene_line(h: dict[str, Any], at: PoolAt, name: str) -> str:
    beat = at.get(h["beat_id"])
    title = beat.title if beat is not None else "an improvised scene"
    line = f"- {title}"
    if not h.get("completed", True):
        line += " (interrupted)"
    if beat is not None and h.get("outcome"):
        out = next((o for o in beat.outcomes if o.get("id") == h["outcome"]), None)
        if out and out.get("text"):
            line += f": {_clean(fill(out['text'], name))}"
    return line


def render_ledger(dp: dict[str, Any], at: PoolAt) -> list[str]:
    state, name = dp["state"], dp["player_name"]
    out = ["Scenes so far:"]
    hist = state.get("beat_history") or []
    out += [scene_line(h, at, name) for h in hist] or ["- none yet"]
    rev = sorted((dp.get("reveal_minutes") or {}).items(), key=lambda kv: (kv[1], kv[0]))
    if rev:
        out.append("Came out: " + "; ".join(f"{FACT_TEXT.get(f, f)} (minute {m:g})" for f, m in rev))
    events = [e for e in ledger.history(state) if not e.startswith("Scenes already played")]
    if events:
        out.append("Events: " + " ".join(events))
    said = (dp.get("said") or [])[-SAID_SHOWN:]
    if said:
        out.append("Lines already spoken:")
        out += [f"  {_clean(s)}" for s in said]
    return out


# ----------------------------------------------------------------------------------------------- layer 3
def render_input(ch: dict[str, Any] | None) -> str:
    if not ch or not any((ch.get(k) or "").strip() for k in ("speech", "action", "expression")):
        return "You: (silence)"
    to = f" (to {ch['addressee'].capitalize()})" if ch.get("addressee") else ""
    parts = [_clean(ch.get("action"))] if ch.get("action") else []
    if ch.get("speech"):
        parts.append(f'"{_unquote(_clean(ch["speech"]))}"')
    if ch.get("expression"):
        parts.append(f"({_clean(ch['expression'])})")
    return f"You{to}: " + " ".join(parts)


def render_passage(segments: list[dict[str, Any]]) -> str:
    bits = []
    for s in segments:
        text = _clean(s.get("text"))
        if not text:
            continue
        if s.get("kind") == "speech":
            bits.append(f'{(s.get("speaker") or "?").capitalize()}: "{text}"')
        elif s.get("kind") == "me_speech":
            bits.append(f'Me: "{text}"')
        else:
            bits.append(text)
    return " ".join(bits)


def render_recent(dp: dict[str, Any]) -> list[str]:
    out = []
    for w in dp.get("window") or []:
        out.append(f"Turn {w['turn']}")
        if w["turn"] > 0:
            out.append(render_input(w.get("player")))
        out.append("Passage: " + render_passage(w.get("segments") or []))
    out.append(f"Turn {dp['turn']} (now, the scene has just ended)")
    if dp["turn"] > 0:
        out.append(render_input(dp.get("trigger")))
    return out


# ----------------------------------------------------------------------------------------------- candidates
def entry_of(beat: Beat, entry_id: str | None) -> dict[str, Any] | None:
    return next((e for e in beat.entries if e.get("id") == entry_id), None)


def candidate_text(beat: Beat, entry_id: str | None, state: dict[str, Any], turn_ns: dict[str, Any], name: str) -> str:
    entry = entry_of(beat, entry_id) or beat.entries[0]
    steps = beat.resolve(beat.steps, rule_ctx(state, turn_ns))
    lines = [f"Opening: {_clean(fill(entry.get('opening') or '', name))}", f"Intent: {_clean(fill(beat.intent, name))}", "Steps:"]
    lines += [f"{i}. {_clean(fill(s['do'], name))}" for i, s in enumerate(steps, 1)]
    return "\n".join(lines)


def candidate_features(c: dict[str, Any], beat: Beat) -> dict[str, float]:
    gap = abs(float(c.get("target_slope") or 0) - float(c.get("tension_slope") or 0))
    return {
        "priority": float(c.get("priority") or 0), "tension_slope": float(c.get("tension_slope") or 0),
        "target_slope": float(c.get("target_slope") or 0), "slope_gap": gap, "fit": math.exp(-gap),
        "weight": beat.weight, "minutes": float(beat.minutes) if beat.minutes is not None else -1.0,
        "n_steps": float(len(beat.steps)), "n_asks": float(sum(1 for s in beat.steps if s.get("asks"))),
        "max_turns": float(beat.max_turns), "n_reveals": float(len(beat.reveals())),
        "is_spine": 1.0 if beat.type == "spine" else 0.0,
    }


def context_features(state: dict[str, Any], tension: float, turn: int) -> dict[str, float]:
    phase = state.get("story_phase")
    revealed = set(state.get("revealed") or [])
    return {
        "story_min": float(state.get("story_min") or 0), "turn": float(turn), "tension_measured": float(tension),
        "phase_early": float(phase == "early"), "phase_mid": float(phase == "mid"), "phase_late": float(phase == "late"),
        "julian_composure": float(state.get("julian_composure") or 0), "mia_composure": float(state.get("mia_composure") or 0),
        "side": float(state.get("side") or 0), "couple_unity": float(state.get("couple_unity") or 0),
        "player_suspicion": float(state.get("player_suspicion") or 0), "nora_pressure": float(state.get("nora_pressure") or 0),
        "n_revealed": float(len(revealed)), "leo_dead_revealed": float("leo_dead" in revealed),
        "n_claims": float(len(state.get("claims") or [])), "n_scenes": float(len(state.get("beat_history") or [])),
        "crate_opened": float(state.get("crate") == "opened"),
    }


# ----------------------------------------------------------------------------------------------- the packet
def render(dp: dict[str, Any], at: PoolAt | None = None) -> dict[str, Any]:
    at = at or pool_at(dp["commit"])
    card = render_card(dp["state"], dp["tension_measured"])
    led = render_ledger(dp, at)
    recent = render_recent(dp)
    text = "[STATE]\n" + "\n".join(card) + "\n\n[SO FAR]\n" + "\n".join(led) + "\n\n[RECENT]\n" + "\n".join(recent)
    cands, feats, missing = {}, {}, []
    for c in dp["candidates"]:
        if not c["recoverable"]:
            continue
        beat = at.get(c["beat_id"])
        if beat is None:
            missing.append(c["beat_id"])
            continue
        if c.get("entry") and entry_of(beat, c["entry"]) is None:
            missing.append(f"{c['beat_id']}#{c['entry']}")
        cands[c["beat_id"]] = candidate_text(beat, c.get("entry"), dp["state"], dp["turn_ns"], dp["player_name"])
        feats[c["beat_id"]] = candidate_features(c, beat)
    keep = ("dp_id", "round", "session", "split", "pool", "engine_era", "commit", "data_version", "turn", "decision_idx",
            "story_min", "phase", "kind", "chosen", "flags", *SESSION_FIELDS)
    return {
        **{k: dp.get(k) for k in keep},
        "packet_version": PACKET_VERSION,
        "layers": {"card": card, "ledger": led, "recent": recent},
        "text": text,
        "cands": cands,
        "cand_features": feats,
        "context_features": context_features(dp["state"], dp["tension_measured"], dp["turn"]),
        "dm": {c["beat_id"]: {"probability": c["probability"], "dm_top": c["dm_top"], "scores": c["scores"]} for c in dp["candidates"]},
        "missing": missing,
    }


def run(out_dir=None) -> dict[str, Any]:
    out_dir = out_dir or data_dir()
    rows = [render(dp) for dp in iter_jsonl(out_dir / STAGE_FILES["extract"])]
    n = write_jsonl(out_dir / STAGE_FILES["packets"], rows)
    return {"packets": n, "with_missing": [r["dp_id"] for r in rows if r["missing"]],
            "candidate_texts": sum(len(r["cands"]) for r in rows)}


def main() -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    print(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
