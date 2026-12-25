import json
from datetime import datetime
from pathlib import Path

import call_audit


def talk(at: str, content: str) -> str:
    return json.dumps(
        {"subtype": "voice_call_talk", "content": content, "origin": {"saidAt": at}}
    )


def test_only_what_the_voice_said_on_this_call_counts(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(
            [
                talk("2026-12-25T19:00:00Z", "[TALK] Claude (voice): An earlier call."),
                talk("2026-12-25T19:40:00Z", "[TALK] User (voice): What is next?"),
                talk(
                    "2026-12-25T19:40:05Z",
                    "[TALK] Claude (voice): The card. Which one?",
                ),
                json.dumps({"type": "user", "text": 'about "voice_call_talk"'}),
            ]
        )
    )
    since = datetime.fromisoformat("2026-12-25T19:37:00Z").timestamp()
    said = call_audit.replies(transcript, since)
    assert [text for _, text in said] == ["The card. Which one?"]


def test_long_and_repeated_replies_are_found() -> None:
    long = (
        "The picture is published from this machine and loads from its public address. "
        * 2
    )
    result = call_audit.audit([(0.0, "On it."), (60.0, long), (120.0, "Also: " + long)])
    assert result["replies"] == 3
    assert result["over_limit"] == 2
    assert result["habits"]["bundles news"] == 1
    assert result["habits"]["says it's under way"] == 0
    assert len(result["repeated"]) == 1
    assert result["longest"][0]["words"] == 27


def test_a_call_where_nothing_was_said() -> None:
    assert call_audit.audit([])["average"] == 0
