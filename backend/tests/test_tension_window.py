"""M4 tension packet: player-visible only, speaker-labelled, no leaks (Task 5 brief §1, §3)."""

from __future__ import annotations

from engine.models import tension_window as tw
from engine.models.tension import LLMTensionPath


def rec(turn, segments, channels=None, **state):
    base = {"turn_count": turn, "tension": 4.5, "story_min": 13.25, "story_phase": "late", "julian_composure": 0.15,
            "mia_composure": 0.35, "side": -1.5, "couple_unity": 1, "current_beat": "the_admission",
            "beat_history": [{"beat_id": "two_afternoons", "completed": True}], "revealed": [], "claims": []}
    return {"turn": turn, "input": {"channels": channels} if channels else None, "narrator": {"segments": segments},
            "state": {**base, **state}}


RECORDS = [
    rec(0, [{"kind": "narration", "text": "The door opens."}, {"kind": "speech", "speaker": "mia", "text": "You came."}]),
    rec(1, [{"kind": "me_speech", "text": "Where is Leo?"}, {"kind": "speech", "speaker": "julian", "text": "Late."}],
        {"speech": "Where is Leo?", "action": "", "expression": "", "addressee": "both"},
        revealed=["car_downstairs"], player_phone="voicemail_heard"),
    rec(2, [{"kind": "me", "text": "I look at the crate."}, {"kind": "narration", "text": "Nobody moves."}],
        {"speech": "", "action": "I look at the crate.", "expression": "", "addressee": "none"}),
    rec(3, [{"kind": "speech", "speaker": "mia", "text": "He's here."}]),
]


def test_turns_are_speaker_labelled_and_windowed():
    p = tw.from_turn_records(RECORDS, end=3, n=2)
    assert [t["turn"] for t in p["turns"]] == [2, 3]
    assert p["turns"][0]["lines"] == ["PLAYER (does): I look at the crate.", "NARRATION: Nobody moves."]
    assert p["turns"][1]["lines"] == ['MIA: "He\'s here."']
    assert p["window_version"] == tw.WINDOW_VERSION and p["truncated"] is False


def test_player_addressee_and_channels_without_narrated_me():
    lines = tw.label_turn([{"kind": "narration", "text": "Silence."}],
                          {"speech": "Tell me.", "action": "I stand.", "expression": "", "addressee": "mia"})
    assert lines == ["PLAYER (does): I stand.", 'PLAYER (to Mia): "Tell me."', "NARRATION: Silence."]


def test_recap_uses_state_before_the_window_only():
    p = tw.from_turn_records(RECORDS, end=3, n=2)  # window = turns 2-3, recap from turn 1's state
    assert "Leo's yellow car is parked downstairs." in p["recap"]
    assert any("voicemail" in r for r in p["recap"])
    start = tw.from_turn_records(RECORDS, end=1, n=4)
    assert start["recap"] == [] and start["truncated"] is True


def test_nothing_hidden_reaches_the_rendered_packet():
    text = tw.render(tw.from_turn_records(RECORDS, end=3, n=2))
    for leak in ("4.5", "13.25", "the_admission", "two_afternoons", "two afternoons", "composure", "Scenes already played", "late"):
        assert leak not in text, leak
    packet = tw.from_turn_records(RECORDS, end=3, n=2)
    assert not set(tw.FORBIDDEN_STATE_KEYS) & set(packet)


def test_llm_user_message_is_the_packet_not_the_state():
    packet = tw.from_turn_records(RECORDS, end=3, n=2)
    msg = LLMTensionPath.user_message(packet, prompt_version=2)
    assert tw.render(packet) in msg and "4.5" not in msg
    legacy = LLMTensionPath.user_message(["A.", "B."], prompt_version=1)
    assert '"window"' in legacy and "PASSAGE" not in legacy
    assert "PASSAGE: A." in LLMTensionPath.user_message(["A.", "B."], prompt_version=2)


async def test_estimate_accepts_a_packet_offline():
    out = await LLMTensionPath().estimate(tw.from_turn_records(RECORDS, end=3), {"tension": 2.0})
    assert out["tension"] == 2.0 and out["meta"]["window_version"] == tw.WINDOW_VERSION
