"""The action block: text and actions from one model answer.

The model starts its answer with one block and then writes the text for the user:

    ```aktionen
    {"aktionen": [{"tool": "control", "entity_id": "light.flur", "action": "on"}], "weiter": false}
    ```
    Das Flurlicht ist an.

Putting the block first lets the actions run while the text still streams. A block at
the end (or a bare JSON object) is understood as well.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any

FENCE = "```"
_OPEN_FENCE = re.compile(r"```([A-Za-z_\-]*)[ \t]*\n?")
# Fences that only ever hold actions: never shown to the user, even if broken.
_ACTION_FENCES = frozenset({"aktionen", "actions", "aktion", "action"})
# Tool names a model sometimes writes as a plain line: get_state {"search": "…"}
TOOL_NAMES = (
    "get_state",
    "control",
    "analyze",
    "history",
    "weather",
    "lists",
    "media",
    "show",
    "remember_for_later",
    "get_config",
    "propose_change",
    "diagnose",
)
# Also with a namespace in front, as some models write it: utilis:get_config {…}
_PREFIX = re.compile(r"^[A-Za-z_]{1,20}[:.]")
_TOOL_LINE = re.compile(rf"^(?:[A-Za-z_]{{1,20}}[:.])?({'|'.join(TOOL_NAMES)})\s*(?=\{{)")


@dataclass(slots=True)
class Block:
    """Parsed action block."""

    actions: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    more: bool = False


_NAME_KEYS = ("tool", "werkzeug", "name", "function")


def _name_key(item: dict[str, Any]) -> str | None:
    """Find the key that names the tool.

    Models vary the spelling ("tool", "custom tool", "tool_name", "werkzeug").
    """
    for key in _NAME_KEYS:
        if isinstance(item.get(key), str) and item[key]:
            return key
    for key, value in item.items():
        lowered = key.lower()
        if isinstance(value, str) and value and ("tool" in lowered or "werkzeug" in lowered):
            return key
    return None


# Keys of the block itself (next to the action list), not of one action.
_BLOCK_KEYS = {"aktionen", "actions", "weiter", "more", "antwort", "show", *TOOL_NAMES}


def _repair(raw: str) -> str:
    """Close brackets a model forgot ({"aktionen": [{…}, "weiter": true}) and drop
    trailing commas."""
    out: list[str] = []
    stack: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(raw):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            out.append(char)
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            stack.append("]" if char == "[" else "}")
        elif char in "]}":
            if not stack:
                continue  # a stray closing bracket after the block ended: drop it
            _drop_trailing_comma(out)
            while stack and stack[-1] != char:
                out.append(stack.pop())
            if stack:
                stack.pop()
        elif char == "," and len(stack) >= 2 and stack[-1] == "]" and stack[-2] == "}":
            rest = raw[index + 1 :].lstrip()
            if key := re.match(r'"([^"]*)"\s*:', rest):
                last = len(out) - 1
                while last >= 0 and out[last].isspace():
                    last -= 1
                if key.group(1) in _BLOCK_KEYS or last < 0 or out[last] != "}":
                    # A key follows a list without its closing bracket: '[{…}, "weiter": true'
                    out.append(stack.pop())
                else:
                    # An action closed too early: '[{"tool": …, "reason": "…"}, "summary": …'
                    del out[last]
                    stack.append("}")
        out.append(char)
    if stack:
        _drop_trailing_comma(out)
    out.extend(reversed(stack))
    return "".join(out)


def _drop_trailing_comma(out: list[str]) -> None:
    """[1, 2,] and {"a": 1,} are no JSON: drop the comma before the closing bracket."""
    index = len(out) - 1
    while index >= 0 and out[index].isspace():
        index -= 1
    if index >= 0 and out[index] == ",":
        del out[index]


def _loads(raw: str) -> Any:
    try:
        return json.loads(raw.strip())
    except json.JSONDecodeError, ValueError:
        pass
    try:
        return json.loads(_repair(raw.strip()))
    except json.JSONDecodeError, ValueError:
        return None


def parse_block(raw: str) -> Block | None:
    """Parse the JSON of a block. Returns None if it is not an action block."""
    data = _loads(raw)
    if data is None:
        return None
    if isinstance(data, list):
        data = {"aktionen": data}
    if not isinstance(data, dict):
        return None
    keys = ("aktionen", "actions", "tools", "tool_calls")
    items = next((data[key] for key in keys if key in data), None)
    if items is None and not any(key in data for key in ("weiter", "more", "antwort", *TOOL_NAMES)):
        return None
    block = Block(more=bool(data.get("weiter", data.get("more", False)) is True))
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name_key = _name_key(item)
        if name_key is None:
            # {"tool_name": {…arguments…}}
            if len(item) == 1:
                ((name, value),) = item.items()
                if isinstance(value, dict):
                    block.actions.append((str(name), dict(value)))
            continue
        name = item[name_key]
        args = (
            item.get("args")
            if isinstance(item.get("args"), dict)
            else {key: value for key, value in item.items() if key != name_key}
        )
        block.actions.append((name, args))
    block.actions.extend(_show_actions(data.get("show")))
    for name in TOOL_NAMES:
        # {"aktionen": [], "show": {…}}: a tool written next to the list.
        if name != "show" and isinstance(data.get(name), dict):
            block.actions.append((name, dict(data[name])))
    return block


def _show_actions(value: Any) -> list[tuple[str, dict[str, Any]]]:
    """Turn a top-level "show" (IDs, or objects with entity_ids/kind/hours) into calls."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        return []
    ids = [item for item in value if isinstance(item, str)]
    actions: list[tuple[str, dict[str, Any]]] = [("show", {"entity_ids": ids})] if ids else []
    actions.extend(("show", dict(item)) for item in value if isinstance(item, dict))
    return actions


class BlockSplitter:
    """Split a streamed answer into visible text and action blocks.

    feed() returns events ("text", str) and ("block", Block) in order. Text is
    held back only while a fence might be starting.
    """

    def __init__(self) -> None:
        """Start before the first character."""
        self._buf = ""
        self._state = "start"

    def feed(self, chunk: str) -> list[tuple[str, Any]]:
        """Add streamed text."""
        self._buf += chunk
        events: list[tuple[str, Any]] = []
        while True:
            progressed = self._step(events, final=False)
            if not progressed:
                return events

    def finish(self) -> list[tuple[str, Any]]:
        """Flush everything at the end of the stream."""
        events: list[tuple[str, Any]] = []
        while self._step(events, final=True):
            pass
        if self._state == "start" and not self._buf.strip():
            self._buf = ""
        if self._buf:
            if self._state == "block":
                match = _OPEN_FENCE.match(self._buf)
                raw = self._buf[match.end() :] if match else self._buf
                hidden = bool(match) and match.group(1).lower() in _ACTION_FENCES
                self._close_block(raw.rstrip("`"), "" if hidden else self._buf, events)
            elif self._state == "bare":
                self._close_block(self._buf, self._buf, events)
            else:
                events.append(("text", self._buf))
            self._buf = ""
        return _merge(events)

    def _step(self, events: list[tuple[str, Any]], *, final: bool) -> bool:
        buf = self._buf
        if self._state == "start":
            stripped = buf.lstrip()
            if not stripped:
                return False
            if stripped.startswith(FENCE):
                self._buf = stripped
                self._state = "block"
                return True
            if stripped.startswith("{"):
                self._buf = stripped
                self._state = "bare"
                return True
            if match := _TOOL_LINE.match(stripped):
                self._buf = stripped
                self._state = "toolline"
                return True
            rest = _PREFIX.sub("", stripped)
            if (
                not final
                and (
                    any(name.startswith(rest) or rest.startswith(name) for name in TOOL_NAMES)
                    or re.fullmatch(r"[A-Za-z_]{1,20}[:.]?", stripped)
                )
                and "\n" not in stripped
                and len(stripped) < 40
            ):
                return False  # maybe a tool name as plain text
            if FENCE.startswith(stripped) and not final:
                return False  # one or two backticks so far
            self._buf = stripped
            self._state = "text"
            return True
        if self._state == "text":
            index = buf.find(FENCE)
            if index >= 0:
                if index:
                    events.append(("text", buf[:index]))
                self._buf = buf[index:]
                self._state = "block"
                return True
            keep = len(buf) - len(buf.rstrip("`")) if not final else 0
            if len(buf) > keep:
                events.append(("text", buf[: len(buf) - keep]))
                self._buf = buf[len(buf) - keep :]
            return False
        if self._state == "block":
            match = _OPEN_FENCE.match(buf)
            if not match or (match.end() == len(buf) and not final and "\n" not in buf):
                return False
            close = buf.find(FENCE, match.end())
            if close < 0:
                return False
            is_block = self._close_block(
                buf[match.end() : close],
                "" if match.group(1).lower() in _ACTION_FENCES else buf[: close + 3],
                events,
            )
            self._buf = buf[close + 3 :]
            self._state = "start" if is_block else "text"
            return True
        if self._state == "toolline":
            match = _TOOL_LINE.match(buf)
            assert match is not None
            end = _json_end(buf[match.end() :])
            if end is None:
                if not final:
                    return False
                end = len(buf) - match.end()
            args = _loads(buf[match.end() : match.end() + end])
            if isinstance(args, dict):
                events.append(("block", Block(actions=[(match.group(1), args)])))
                self._buf = buf[match.end() + end :]
                self._state = "start"
            else:
                self._state = "text"
            return True
        if self._state == "bare":
            end = _json_end(buf)
            if end is None:
                return False
            is_block = self._close_block(buf[:end], buf[:end], events)
            self._buf = buf[end:]
            self._state = "start" if is_block else "text"
            return True
        return False

    @staticmethod
    def _close_block(raw: str, original: str, events: list[tuple[str, Any]]) -> bool:
        block = parse_block(raw)
        if block is None:
            if original:
                events.append(("text", original))
            return False
        events.append(("block", block))
        return True


def _merge(events: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    merged: list[tuple[str, Any]] = []
    for kind, value in events:
        if kind == "text" and merged and merged[-1][0] == "text":
            merged[-1] = ("text", merged[-1][1] + value)
        elif kind != "text" or value:
            merged.append((kind, value))
    return merged


def _json_end(text: str) -> int | None:
    """Return the end index of the JSON object at the start of text, or None."""
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None
