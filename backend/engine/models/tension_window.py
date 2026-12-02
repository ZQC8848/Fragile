"""The M4 tension packet: what a tension rater sees (Task 5 brief §1; backend-design.md §4.4).

One builder, three readers: the runtime llm path, the human annotation export and the trained models all read
the packet built here, so "judge vs human" and "model vs human" compare judgements on the same information.

The construct is the dramatic tension PERCEIVED AT THE END of the window, from what the PLAYER can know so far.
The packet therefore holds:

  premise  what the player knows before the evening starts (data/knowledge/player.yaml, `knows: true`)
  recap    what the player has learned or done BEFORE the window, deterministic from the state (no LLM summary)
  turns    the last N turns, speaker-labelled: the player's own words and actions, narration, NPC lines

and never holds: the declared `tension`, the target curve, story minutes or phase, composure / unity / side,
beat ids or titles, NPC knowledge, or anything after the endpoint. `FORBIDDEN_STATE_KEYS` lists the state
fields a test checks never reach the rendered text.

`WINDOW_VERSION` goes up whenever what the packet contains or how it is rendered changes; labels made on
different versions are reported separately.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import yaml

from engine.narrator import ledger
from engine.paths import DATA_DIR

WINDOW_VERSION = 1
#: turns per window (backend-design.md §4.4 makes N an ablation; 4 matches the runtime's previous window)
DEFAULT_TURNS = 4

#: what a revealed fact means to the player, in the player's own terms (fact ids: schemas/state_v2.json)
REVEALED_TEXT = {
    "car_downstairs": "Leo's yellow car is parked downstairs.",
    "missed_call": "I know what Leo said in his voicemail.",
    "leo_was_here": "Leo was here at the flat this afternoon.",
    "embezzlement": "Money is missing from Julian and Leo's studio.",
    "mia_called_leo": "Mia called Leo and asked him to come over.",
    "leo_wanted_money": "Leo was coming for his money.",
    "leo_dead": "Leo is dead.",
    "body_in_crate": "Leo's body is in the crate.",
    "who_struck": "I know who struck Leo.",
    "nora_pushed_leo": "Nora pushed Leo to go and confront Julian.",
}

#: state fields that must never reach a rater: the DM's numbers and the authored tension
FORBIDDEN_STATE_KEYS = (
    "tension", "story_min", "story_phase", "julian_composure", "mia_composure", "side", "couple_unity",
    "player_suspicion", "topic_tier", "nora_pressure", "current_beat", "beats_played", "beat_history", "ending",
)

#: the only state fields the recap reads (ledger.history plus `revealed`); runtime keeps just these per passage
RECAP_KEYS = (
    "player_phone", "heard_by", "nora_call", "leo_phone", "nora_told", "threatened_julian", "police_blocks",
    "police_called", "crate", "claims", "revealed",
)

ADDRESSEE = {"julian": "Julian", "mia": "Mia", "nora": "Nora", "both": "Julian and Mia", "all": "everyone"}


@lru_cache(maxsize=1)
def premise() -> tuple[str, ...]:
    """The facts the player knows before the evening (player knowledge card, `knows: true`)."""
    card = yaml.safe_load((DATA_DIR / "knowledge" / "player.yaml").read_text(encoding="utf-8")) or {}
    return tuple(f["text"] for f in card.get("facts") or [] if f.get("knows") is True)


def recap_state(state: dict[str, Any] | None) -> dict[str, Any]:
    """The part of a state the recap reads; small enough to keep one per passage at runtime."""
    return {k: state[k] for k in RECAP_KEYS if state and k in state}


def recap(state: dict[str, Any] | None) -> list[str]:
    """What the player has learned or done before the window, as plain first-person sentences.

    Built from ledger.history (which the narrator already trusts) minus the line that lists played scene ids,
    plus the facts the player has been shown (`revealed`)."""
    if not state:
        return []
    lines = [line for line in ledger.history(state) if not line.startswith("Scenes already played")]
    for fact in state.get("revealed") or []:
        text = REVEALED_TEXT.get(fact)
        if text and text not in lines:
            lines.append(text)
    return lines


def _to(addressee: str | None) -> str:
    return f" (to {ADDRESSEE.get(addressee, addressee.capitalize())})" if addressee and addressee != "none" else ""


def label_turn(segments: list[dict[str, Any]], player: dict[str, Any] | None = None) -> list[str]:
    """One turn as speaker-labelled lines. `player` is the player's channels ({speech, action, expression,
    addressee}); the narrated `me` / `me_speech` segments already carry them, so channels are only used when a
    turn has no such segments (and for the addressee)."""
    addressee = (player or {}).get("addressee")
    lines: list[str] = []
    has_me = any(s.get("kind") in ("me", "me_speech") for s in segments)
    if player and not has_me:
        if player.get("action"):
            lines.append(f"PLAYER (does): {player['action']}")
        if player.get("expression"):
            lines.append(f"PLAYER (looks): {player['expression']}")
        if player.get("speech"):
            lines.append(f"PLAYER{_to(addressee)}: \"{player['speech']}\"")
    for s in segments:
        kind, text = s.get("kind"), (s.get("text") or "").strip()
        if not text:
            continue
        if kind == "me":
            lines.append(f"PLAYER (does): {text}")
        elif kind == "me_speech":
            lines.append(f"PLAYER{_to(addressee)}: \"{text}\"")
        elif kind == "speech":
            lines.append(f"{(s.get('speaker') or 'someone').upper()}: \"{text}\"")
        else:
            lines.append(f"NARRATION: {text}")
    return lines


def build(turns: list[dict[str, Any]], before: dict[str, Any] | None, n: int = DEFAULT_TURNS) -> dict[str, Any]:
    """The packet for a window ending at the last of `turns`.

    turns   chronological [{"turn": int, "segments": [...], "player": channels | None}, ...]; only the last
            `n` are used
    before  the state just before the first windowed turn (None at the start of the evening)
    """
    window = turns[-n:]
    return {
        "window_version": WINDOW_VERSION,
        "n_turns": n,
        "truncated": len(window) < n,
        "endpoint_turn": window[-1]["turn"] if window else None,
        "premise": list(premise()),
        "recap": recap(before),
        "turns": [{"turn": t["turn"], "lines": label_turn(t.get("segments") or [], t.get("player"))} for t in window],
    }


def from_texts(texts: list[str]) -> dict[str, Any]:
    """A packet from bare passage texts (the hand-written eval set in prompts/evals/tension.jsonl): no speaker
    labels, no recap."""
    return {
        "window_version": WINDOW_VERSION, "n_turns": len(texts), "truncated": False, "endpoint_turn": None,
        "premise": list(premise()), "recap": [],
        "turns": [{"turn": i, "lines": [f"PASSAGE: {t}"]} for i, t in enumerate(texts)],
    }


def from_turn_records(records: list[dict[str, Any]], end: int, n: int = DEFAULT_TURNS) -> dict[str, Any]:
    """The packet ending at records[end], from a session log's turns.jsonl (each record has `input.channels`,
    `narrator.segments` and the post-turn `state`)."""
    start = max(0, end - n + 1)
    turns = [{"turn": r["turn"], "segments": (r.get("narrator") or {}).get("segments") or [],
              "player": (r.get("input") or {}).get("channels")} for r in records[start:end + 1]]
    before = records[start - 1].get("state") if start > 0 else None
    return build(turns, before, n)


def render(packet: dict[str, Any]) -> str:
    """The packet as the text a rater reads (LLM judge, annotator and text models alike)."""
    out = ["# What the player knew before the evening"]
    out += [f"- {p}" for p in packet["premise"]]
    out.append("")
    out.append("# What the player has learned or done so far (before this window)")
    out += [f"- {r}" for r in packet["recap"]] or ["- (nothing yet: the evening has just started)"]
    out.append("")
    out.append("# The window (oldest first; rate the moment at the END of the last turn)")
    for i, t in enumerate(packet["turns"], 1):
        out.append(f"## Turn {i} of {len(packet['turns'])}")
        out += t["lines"]
    return "\n".join(out)
