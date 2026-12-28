import json
import subprocess
import sys
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).parent))
from cost_per_task import (  # noqa: E402
    Scanner,
    _build_app,
    find_store,
    load_beads,
    load_prices,
    message_cost,
    price,
    summarize,
)

PRICES = load_prices()
BEADS = {
    "app-1": {"title": "Epic", "type": "epic", "status": "open", "closed_at": ""},
    "app-1.2": {
        "title": "Fix login",
        "type": "task",
        "status": "closed",
        "closed_at": "2026-11-20T10:00:00Z",
    },
    "app-1.2.1": {"title": "Sub", "type": "task", "status": "open", "closed_at": ""},
    "app-9": {"title": "Other", "type": "bug", "status": "open", "closed_at": ""},
    "my-tool-3": {"title": "Tool", "type": "task", "status": "open", "closed_at": ""},
}
for b in BEADS.values():
    b["store"] = "app"

OPUS_IN_1M = {"input_tokens": 1_000_000}


def usage(**kw: int) -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, **kw}


def prompt(text: str, ts: str = "2026-11-20T01:00:00Z", **extra: Any) -> dict[str, Any]:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {"role": "user", "content": text},
        **extra,
    }


def tool_result(text: str, ts: str = "2026-11-20T01:00:01Z") -> dict[str, Any]:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "content": text}],
        },
    }


def assistant(
    mid: str,
    u: dict[str, int],
    content: Iterable[dict[str, Any]] = (),
    model: str = "claude-opus-5-5",
    ts: str = "2026-11-20T01:00:02Z",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"id": mid, "model": model, "usage": u, "content": list(content)},
        **extra,
    }


def tool_use(tid: str, name: str, inp: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def write(path: Path, records: Iterable[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    return path


def scan(
    tmp_path: Path,
    main: list[dict[str, Any]],
    subs: Iterable[tuple[dict[str, Any], list[dict[str, Any]]]] = (),
) -> Scanner:
    sc = Scanner(BEADS, PRICES)
    sc.scan_file(write(tmp_path / "s1.jsonl", main))
    for i, (meta, recs) in enumerate(subs):
        sc.scan_file(
            write(tmp_path / "s1" / "subagents" / f"agent-{i}.jsonl", recs), meta
        )
    sc.attribute()
    return sc


# --- pricing -----------------------------------------------------------------


def test_price_each_token_kind() -> None:
    u = {
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
        "cache_creation_input_tokens": 2_000_000,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        },
    }
    assert price("claude-opus-5-5", u, PRICES) == pytest.approx(4 + 20 + 0.2 + 5 + 8)


def test_cache_split_short_of_total_counts_rest_as_5m() -> None:
    u = {
        "cache_creation_input_tokens": 3_000_000,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        },
    }
    # 1M at 1h ($8) and the other 2M at 5m ($5 each)
    assert price("claude-opus-5-5", u, PRICES) == pytest.approx(8 + 10)


def test_haiku_long_prompt_tier() -> None:
    short = usage(input_tokens=100_000)
    long = usage(input_tokens=60_000, cache_read_input_tokens=60_000)
    assert price("claude-haiku-5-5", short, PRICES) == pytest.approx(0.01)
    assert price("claude-haiku-5-5", long, PRICES) == pytest.approx(0.03 + 0.003)


def test_model_suffixes_price_as_base() -> None:
    assert price("claude-opus-5-5[1m]", OPUS_IN_1M, PRICES) == pytest.approx(4)
    assert price("claude-opus-5-5-20261101", OPUS_IN_1M, PRICES) == pytest.approx(4)


@pytest.mark.parametrize(
    "model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5"]
)
def test_models_in_use_are_priced(model: str) -> None:
    assert message_cost({"model": model, "usage": OPUS_IN_1M}, PRICES)[1] == 0


def test_hide_help_shows_the_literal_hidden() -> None:
    # Typer's Rich help eats an unescaped [hidden] as a markup tag.
    result = CliRunner().invoke(_build_app(), ["--help"], terminal_width=200)
    assert "[hidden]" in result.output


def test_unknown_model_is_unpriced_not_free() -> None:
    assert price("gpt-unknown", OPUS_IN_1M, PRICES) is None
    dollars, unpriced = message_cost(
        {"model": "gpt-unknown", "usage": usage(input_tokens=5, output_tokens=7)},
        PRICES,
    )
    assert (dollars, unpriced) == (0.0, 12)


def test_advisor_iteration_priced_at_its_own_model() -> None:
    # The top-level usage holds only the executor's tokens; the advisor's
    # tokens appear only in iterations[].
    msg = {
        "model": "claude-opus-5-5",
        "usage": {
            **OPUS_IN_1M,
            "iterations": [
                {"type": "message", **OPUS_IN_1M},
                {"type": "advisor_message", "model": "claude-fable-5-2", **OPUS_IN_1M},
            ],
        },
    }
    assert message_cost(msg, PRICES) == (pytest.approx(4 + 8), 0)


# --- dedupe and attribution --------------------------------------------------


def test_message_split_across_lines_counts_once(tmp_path: Path) -> None:
    u = usage(**OPUS_IN_1M)
    sc = scan(
        tmp_path,
        [
            prompt("Task: app-9"),
            assistant("m1", u),
            assistant("m1", u),
            assistant("m1", u),
        ],
    )
    assert len(sc.seen_msgs) == 1
    assert sum(t.cost for t in sc.turns) == pytest.approx(4)


def test_task_line_beats_other_ids_and_ignores_trailing_dot(tmp_path: Path) -> None:
    sc = scan(
        tmp_path,
        [
            prompt("See app-9 first.\nTask: app-1.2.\nThen app-9."),
            assistant("m1", usage(**OPUS_IN_1M)),
        ],
    )
    assert (sc.turns[0].bead, sc.turns[0].tier) == ("app-1.2", "task")


def test_brief_skips_epic_and_narrows_to_deepest_child(tmp_path: Path) -> None:
    sc = scan(
        tmp_path,
        [
            prompt("Under app-1, work on app-1.2 then app-1.2.1"),
            assistant("m1", usage(**OPUS_IN_1M)),
        ],
    )
    assert (sc.turns[0].bead, sc.turns[0].tier) == ("app-1.2.1", "brief")


def test_unknown_ids_are_rejected(tmp_path: Path) -> None:
    # Looks like an id under a known prefix, but no store has it.
    sc = scan(
        tmp_path,
        [
            prompt("edit app-data/notes and app-404"),
            assistant("m1", usage(**OPUS_IN_1M)),
        ],
    )
    assert sc.turns[0].tier == "none"


def test_branch_tier(tmp_path: Path) -> None:
    sc = scan(
        tmp_path,
        [
            prompt("fix it"),
            assistant("m1", usage(**OPUS_IN_1M), gitBranch="feat/my-tool-3-faster"),
        ],
    )
    assert (sc.turns[0].bead, sc.turns[0].tier) == ("my-tool-3", "branch")


def test_turn_evidence_from_tool_calls(tmp_path: Path) -> None:
    sc = scan(
        tmp_path,
        [
            prompt("carry on"),
            assistant(
                "m1",
                usage(**OPUS_IN_1M),
                [tool_use("t1", "Bash", {"command": "bd close app-9"})],
            ),
        ],
    )
    assert (sc.turns[0].bead, sc.turns[0].tier) == ("app-9", "turn")


def test_nested_subagent_inherits_from_spawning_turn(tmp_path: Path) -> None:
    u = usage(**OPUS_IN_1M)
    main = [
        prompt("Task: app-9"),
        assistant("m1", u, [tool_use("toolA", "Agent", {"prompt": "look around"})]),
    ]
    child = [
        prompt("look around"),
        assistant("m2", u, [tool_use("toolB", "Agent", {"prompt": "dig"})]),
    ]
    grandchild = [prompt("dig"), assistant("m3", u)]
    sc = scan(
        tmp_path,
        main,
        [({"toolUseId": "toolA"}, child), ({"toolUseId": "toolB"}, grandchild)],
    )
    assert [(t.bead, t.tier) for t in sc.turns] == [
        ("app-9", "task"),
        ("app-9", "parent"),
        ("app-9", "parent"),
    ]


def test_new_prompt_starts_a_new_turn(tmp_path: Path) -> None:
    u = usage(**OPUS_IN_1M)
    sc = scan(
        tmp_path,
        [
            prompt("Task: app-9"),
            assistant("m1", u),
            prompt("Task: my-tool-3"),
            assistant("m2", u),
        ],
    )
    assert [t.bead for t in sc.turns] == ["app-9", "my-tool-3"]


def test_summarize_counts_closed_tasks_in_window(tmp_path: Path) -> None:
    u = usage(**OPUS_IN_1M)
    sc = scan(
        tmp_path,
        [
            # app-1.2 cost is from before the 7-day window; it still counts in full.
            prompt("Task: app-1.2", ts="2026-11-10T00:00:00Z"),
            assistant("m1", u, ts="2026-11-10T00:00:01Z"),
            prompt("Task: app-9"),
            assistant("m2", u),
            assistant("m3", u),
        ],
    )
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    rep = summarize(sc, now, days=7, min_cost=0.5)
    assert rep["closed"]["n"] == 1 and rep["closed"]["median"] == 4
    assert rep["open"]["n"] == 1 and rep["open"]["median"] == 8
    assert rep["sliding"] == [{"date": "2026-11-21", **rep["closed"]}]
    assert rep["by_tier"]["task"] == pytest.approx(8)  # window activity only


def test_sliding_row_does_not_depend_on_window_size(tmp_path: Path) -> None:
    u = usage(**OPUS_IN_1M)
    sc = scan(
        tmp_path,
        [
            prompt("Task: app-1.2", ts="2026-11-01T00:00:00Z"),
            assistant("m1", u, ts="2026-11-01T00:00:01Z"),
        ],
    )
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    short = summarize(sc, now, days=7, min_cost=0.5)["sliding"]
    long = summarize(sc, now, days=30, min_cost=0.5)["sliding"]
    assert short[-1] == long[-1] and short[-1]["n"] == 1


def test_system_reminder_ids_are_ignored(tmp_path: Path) -> None:
    text = "<system-reminder>see app-9</system-reminder>\nlook around"
    sc = scan(tmp_path, [prompt(text), assistant("m1", usage(**OPUS_IN_1M))])
    assert sc.turns[0].tier == "none"


# --- bd stores ---------------------------------------------------------------


def test_find_store_walks_up(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".beads").mkdir(parents=True)
    (tmp_path / "repo" / "a" / "b").mkdir(parents=True)
    assert find_store(str(tmp_path / "repo" / "a" / "b")) == tmp_path / "repo"
    assert find_store(str(tmp_path)) is None


def test_load_beads_skips_error_objects_and_keeps_first_store(tmp_path: Path) -> None:
    outputs = iter(
        [
            json.dumps(
                [{"id": "app-1", "title": "A", "issue_type": "epic", "status": "open"}]
            ),
            json.dumps({"error": "no database"}),
            json.dumps(
                [{"id": "app-1", "title": "A", "issue_type": "epic", "status": "open"}]
            ),
        ]
    )

    def fake_run(*a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(a, 0, stdout=next(outputs))

    stores = [tmp_path / "main", tmp_path / "broken", tmp_path / "worktree"]
    beads = load_beads(stores, run=fake_run)
    assert list(beads) == ["app-1"] and beads["app-1"]["store"] == "main"
