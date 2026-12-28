import json
from datetime import datetime
from pathlib import Path

import call_retro


def talk(at: str, content: str) -> str:
    return json.dumps(
        {"subtype": "voice_call_talk", "content": content, "origin": {"saidAt": at}}
    )


def test_both_sides_of_this_call_in_order(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(
            [
                talk("2026-01-02T19:00:00Z", "[TALK] User (voice): An earlier call."),
                talk("2026-01-02T19:40:05Z", "[TALK] Claude (voice): The card."),
                talk("2026-01-02T19:40:00Z", "[TALK] User (voice): What is next?"),
            ]
        )
    )
    since = datetime.fromisoformat("2026-01-02T19:37:00Z").timestamp()
    assert [line[1:] for line in call_retro.lines(transcript, since)] == [
        ("User", "What is next?"),
        ("Claude", "The card."),
    ]


def test_friction_carries_what_the_voice_had_just_said() -> None:
    found = call_retro.retro(
        [
            (0, "Claude", "A message came in."),
            (2, "User", "Hold on. Stop that."),
            (5, "User", "Now open the page."),
        ]
    )["friction"]
    assert [(f["user"], f["voice_before"]) for f in found] == [
        ("Hold on. Stop that.", "A message came in.")
    ]


def test_a_filler_does_not_end_the_wait() -> None:
    found = call_retro.retro(
        [
            (0, "User", "Which train is it?"),
            (1, "Claude", "Let me check that."),
            (40, "Claude", "The ten past nine."),
        ]
    )
    assert found["longest_waits"][0]["seconds"] == 40
    assert found["only_filler"] == 1
