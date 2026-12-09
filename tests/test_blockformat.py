"""Tests for the action block format."""

from __future__ import annotations

import pytest

from custom_components.better_assist.blockformat import Block, BlockSplitter, parse_block


def run(text: str, size: int) -> list[tuple[str, object]]:
    splitter = BlockSplitter()
    events = []
    for index in range(0, len(text), size):
        events.extend(splitter.feed(text[index : index + size]))
    events.extend(splitter.finish())
    merged: list[tuple[str, object]] = []
    for kind, value in events:
        if kind == "text" and merged and merged[-1][0] == "text":
            merged[-1] = ("text", merged[-1][1] + value)
        else:
            merged.append((kind, value))
    return merged


BLOCK_FIRST = '```aktionen\n{"aktionen": [{"tool": "control", "entity_id": "light.flur", "action": "on"}], "weiter": false}\n```\nDas Licht ist an.'


@pytest.mark.parametrize("size", [1, 2, 3, 5, 13, 1000])
def test_block_first(size: int) -> None:
    events = run(BLOCK_FIRST, size)
    assert events[0][0] == "block"
    block = events[0][1]
    assert isinstance(block, Block)
    assert block.actions == [("control", {"entity_id": "light.flur", "action": "on"})]
    assert block.more is False
    assert events[1] == ("text", "Das Licht ist an.")


@pytest.mark.parametrize("size", [1, 4, 1000])
def test_text_then_block(size: int) -> None:
    text = 'Mache ich.\n```aktionen\n{"aktionen": [{"tool": "control", "entity_id": "light.x", "action": "off"}]}\n```'
    events = run(text, size)
    assert events[0] == ("text", "Mache ich.\n")
    assert events[1][0] == "block"


@pytest.mark.parametrize("size", [1, 1000])
def test_bare_json(size: int) -> None:
    events = run(
        '{"aktionen": [{"werkzeug": "weather", "kind": "daily"}], "weiter": true} Moment.', size
    )
    block = events[0][1]
    assert isinstance(block, Block)
    assert block.actions == [("weather", {"kind": "daily"})]
    assert block.more is True
    assert events[1] == ("text", "Moment.")


def test_plain_text_and_foreign_code() -> None:
    assert run("Hallo `Welt`!", 2) == [("text", "Hallo `Welt`!")]
    events = run("Code:\n```python\nprint(1)\n```\nFertig", 3)
    assert all(kind == "text" for kind, _ in events)
    assert "".join(value for _, value in events) == "Code:\n```python\nprint(1)\n```\nFertig"


def test_unterminated_block() -> None:
    events = run(
        '```aktionen\n{"aktionen": [{"tool": "control", "entity_id": "light.x", "action": "on"}]}',
        4,
    )
    assert events[0][0] == "block"


def test_parse_block_variants() -> None:
    assert parse_block("not json") is None
    assert parse_block('{"foo": 1}') is None
    block = parse_block('[{"tool": "get_state", "args": {"entity_id": "light.a"}}]')
    assert block is not None and block.actions == [("get_state", {"entity_id": "light.a"})]
    empty = parse_block('{"aktionen": [], "weiter": false}')
    assert empty is not None and empty.actions == []


@pytest.mark.parametrize("key", ["tool", "custom tool", "tool_name", "werkzeug", "name"])
def test_tool_name_spellings(key: str) -> None:
    """Some models write "custom tool" instead of "tool"."""
    block = parse_block(
        f'{{"aktionen": [{{"{key}": "weather", "kind": "daily"}}], "weiter": true}}'
    )
    assert block is not None
    assert block.actions == [("weather", {"kind": "daily"})]
    assert block.more is True


def test_top_level_show() -> None:
    block = parse_block(
        '{"show": ["sensor.a", {"entity_ids": ["sensor.b"], "kind": "history", "hours": 12}],'
        ' "weiter": false}'
    )
    assert block is not None
    assert block.actions == [
        ("show", {"entity_ids": ["sensor.a"]}),
        ("show", {"entity_ids": ["sensor.b"], "kind": "history", "hours": 12}),
    ]


def test_tool_name_as_key() -> None:
    block = parse_block(
        '{"aktionen": [{"propose_change": {"kind": "script", "reason": "x"}}], "weiter": false}'
    )
    assert block is not None
    assert block.actions == [("propose_change", {"kind": "script", "reason": "x"})]


def test_repairs_and_tool_lines() -> None:
    """Missing brackets, broken action fences and tool names written as plain text."""
    from custom_components.better_assist.blockformat import BlockSplitter

    def run(text: str) -> list:
        splitter = BlockSplitter()
        events = []
        for index in range(0, len(text), 5):
            events += splitter.feed(text[index : index + 5])
        return events + splitter.finish()

    broken = (
        '```aktionen\n{"aktionen": [{"tool": "get_state", "search": "Akku"}, "weiter": true}\n```'
    )
    assert run(broken) == [("block", Block(actions=[("get_state", {"search": "Akku"})], more=True))]
    assert run('get_state {"search": "Haustür"}') == [
        ("block", Block(actions=[("get_state", {"search": "Haustür"})]))
    ]
    # seen with Lumo: a namespace in front of the tool name
    for line in (
        'utilis:get_config {"entity_id": "automation.x"}',
        'functions.get_config {"entity_id": "automation.x"}',
    ):
        assert run(line) == [
            ("block", Block(actions=[("get_config", {"entity_id": "automation.x"})]))
        ]
    note = run("Hinweis: das ist so.")
    assert "".join(value for kind, value in note if kind == "text") == "Hinweis: das ist so."
    hidden = run("```aktionen\n{kaputt\n```\nHallo")
    assert "".join(value for kind, value in hidden if kind == "text").strip() == "Hallo"
    plain = run("getting there")
    assert "".join(value for kind, value in plain if kind == "text") == "getting there"


def test_stray_closing_bracket_in_json_fence() -> None:
    """Seen with small models: a json fence, "weiter" inside the list, one bracket too many."""
    from custom_components.better_assist.blockformat import BlockSplitter

    splitter = BlockSplitter()
    text = (
        '```json\n{"aktionen": [{"tool": "weather", "kind": "daily"}, "weiter": true}]\n```\n'
        "Ich hole die Vorhersage."
    )
    events = splitter.feed(text) + splitter.finish()
    assert events[0] == ("block", Block(actions=[("weather", {"kind": "daily"})], more=True))


def test_tool_written_next_to_the_list() -> None:
    """Seen with gemma: the call as a top-level key."""
    block = parse_block('{"aktionen": [], "get_config": {"entity_id": "automation.x"}}')
    assert block is not None
    assert block.actions == [("get_config", {"entity_id": "automation.x"})]


@pytest.mark.parametrize(
    "raw",
    [
        '{"aktionen": [{"tool": "control", "entity_id": "light.a", "action": "on",}]}',
        '{"aktionen": [{"tool": "control", "entity_id": "light.a", "action": "on"},],}',
        '{"aktionen": [{"tool": "control", "entity_id": "light.a", "action": "on"},',
    ],
)
def test_trailing_commas(raw: str) -> None:
    block = parse_block(raw)
    assert block is not None
    assert block.actions == [("control", {"entity_id": "light.a", "action": "on"})]


def test_comma_inside_a_string_stays() -> None:
    block = parse_block('{"aktionen": [{"tool": "remember_for_later", "text": "a,}"},]}')
    assert block is not None and block.actions[0][1]["text"] == "a,}"


@pytest.mark.parametrize(
    "tail",
    [
        '"reason": "r"}, "summary": {"when": "w"}}], "weiter": false}',
        '"reason": "r"}, "summary": {"when": "w"}], "weiter": false}',
        '"reason": "r"}, "summary": {"when": "w"}}]',
    ],
)
def test_action_closed_too_early(tail: str) -> None:
    """Seen with gemma: the action is closed before its "summary"."""
    raw = '{"aktionen": [{"tool": "propose_change", "entity_id": "automation.x", ' + tail
    block = parse_block(raw)
    assert block is not None
    assert block.actions == [
        (
            "propose_change",
            {"entity_id": "automation.x", "reason": "r", "summary": {"when": "w"}},
        )
    ]
