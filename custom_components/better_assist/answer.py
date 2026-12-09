"""How an answer looks: channel, Markdown, parts.

* Channel: chat screens (``better_assist/chat/send``) get a small Markdown subset (bold,
  lists, numbered lists, short tables) and cards. Every other caller (voice pipelines,
  HomePod, the Home Assistant dialog, unknown channels) gets plain text: the prompt asks
  for it, and Markdown that slips through is removed before it is spoken.
* Parts: an answer is an ordered list of parts, text and cards may alternate. The model
  marks the place of the n-th card with ``[[n]]`` in its text; cards without a mark
  follow the text. Interactions (answer options, questions before acting, access
  requests) come last. Every part has a short plain text (``speech``).
* Card configurations are built here from standard Home Assistant cards, so every chat
  screen can draw them (or swap them for its own).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextvars import ContextVar
import re
from typing import Any

from homeassistant.core import HomeAssistant

CHANNEL_CHAT = "chat"
CHANNEL_VOICE = "voice"
# The channel of the running turn; chat/send sets "chat".
CHANNEL: ContextVar[str] = ContextVar("better_assist_channel", default=CHANNEL_VOICE)
# Generous safety nets; the prompt asks for short answers.

MAX_TOKENS = {CHANNEL_CHAT: 3000, CHANNEL_VOICE: 1200}
# Cards with values per answer (interactions do not count; a grid counts once).
MAX_CARDS = 12
INTERACTIONS = frozenset({"choices", "access_request", "access", "remember", "proposal"})

_MARK = re.compile(r"\s*\[\[\s*(\d)\s*\]\]\s*")
_TEXTS = {
    "de": {
        "history": "Verlauf",
        "statistics": "Statistik",
        "forecast": "Wettervorhersage",
        "calendar": "Kalender",
        "map": "Karte",
        "events": "Ereignisse",
        "card": "Karte",
        "when": "Wenn",
        "only_if": "Nur wenn",
        "then": "Dann",
        "confirm": "Bitte bestätigen.",
        "choices": "Optionen",
        "proposal": "Vorschlag",
        "hidden": "ein nicht freigegebenes Gerät",
    },
    "en": {
        "history": "History",
        "statistics": "Statistics",
        "forecast": "Weather forecast",
        "calendar": "Calendar",
        "map": "Map",
        "events": "Events",
        "card": "Card",
        "when": "When",
        "only_if": "Only if",
        "then": "Then",
        "confirm": "Please confirm.",
        "choices": "Options",
        "proposal": "Proposal",
        "hidden": "a device that is not shared",
    },
}


def texts(language: str | None) -> dict[str, str]:
    """Texts in German or English."""
    return _TEXTS["de" if (language or "").lower().startswith("de") else "en"]


# ----------------------------------------------------------------- plain text


_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def strip_markdown(text: str) -> str:
    """Markdown to speakable text: bold to text, lists and tables to sentences."""
    sentences: list[str] = []
    paragraph: list[str] = []
    header: list[str] | None = None

    def flush() -> None:
        if paragraph:
            sentences.append(" ".join(paragraph))
            paragraph.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
            header = None
            continue
        if _TABLE_RULE.match(line):
            continue
        if line.startswith("|") or line.count("|") >= 2:
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if header is None:
                header = cells
                continue
            pairs = [
                f"{name}: {value}" if name else value
                for name, value in zip(header, cells, strict=False)
                if value
            ]
            flush()
            sentences.append(", ".join(pairs))
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        item = re.match(r"^(?:[-*•+]|\d{1,2}[.)])\s+(.*)$", line)
        if item:
            flush()
            sentences.append(item.group(1))
            continue
        paragraph.append(line)
    flush()
    result = []
    for sentence in sentences:
        sentence = _inline(sentence).strip()
        if sentence:
            result.append(sentence if sentence[-1] in ".!?:;…" else f"{sentence}.")
    return " ".join(result)


def _inline(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = _MARK.sub(" ", text)
    text = re.sub(r"<[^>]{1,40}>", "", text)
    text = re.sub(r"(\*\*|__|\*|`|~~)", "", text)
    return re.sub(r"\s{2,}", " ", text)


async def speakable(deltas: AsyncIterator[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
    """Remove Markdown from streamed text (for voice; the prompt asks for none)."""
    line_start = True
    async for delta in deltas:
        content = delta.get("content")
        if not isinstance(content, str) or not content:
            yield delta
            continue
        out: list[str] = []
        for char in content:
            if char in "*`#|":
                continue
            if line_start and char in "-•":
                continue
            if char == "\n":
                line_start = True
                out.append(" " if not out or out[-1] != " " else "")
                continue
            if not char.isspace():
                line_start = False
            out.append(char)
        yield {**delta, "content": "".join(out)}


# ----------------------------------------------------------------- cards


def _statistics_card(
    item: Mapping[str, Any], ids: list[str], title: dict[str, Any]
) -> dict[str, Any]:
    """statistics-graph; one chart per unit, so °C and % never share an axis."""
    days = item.get("days") or max(1, -(-int(item.get("hours") or 168) // 24))
    base = {
        "type": "statistics-graph",
        "period": item.get("period") or ("hour" if days <= 7 else "day"),
        "stat_types": item.get("stat_types") or ["mean"],
        "chart_type": "bar" if item.get("chart") == "bar" else "line",
        "days_to_show": days,
    }
    units = item.get("units") or {}
    groups: dict[str, list[str]] = {}
    for entity_id in ids:
        groups.setdefault(str(units.get(entity_id) or ""), []).append(entity_id)
    if len(groups) <= 1:
        return base | {"entities": ids} | title
    cards = [base | {"entities": group} for group in groups.values()]
    cards[0] |= title
    return {"type": "vertical-stack", "cards": cards}


def card_configs(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Standard Home Assistant cards for one ``show`` entry."""
    ids = list(item.get("entity_ids") or [])
    title = {"title": item["title"]} if item.get("title") else {}
    match item.get("kind"):
        case "card":
            return [item["card"]] if isinstance(item.get("card"), dict) else []
        case "history":
            return [
                {"type": "history-graph", "entities": ids, "hours_to_show": item.get("hours", 24)}
                | title
            ]
        case "statistics":
            return [_statistics_card(item, ids, title)]
        case "gauge":
            return [{"type": "gauge", "entity": entity_id} for entity_id in ids]
        case "list":
            return [{"type": "entities", "entities": ids} | title]
        case "overview":
            return [{"type": "glance", "entities": ids, "show_state": True} | title]
        case "events":
            return [
                {
                    "type": "logbook",
                    "target": {"entity_id": ids},
                    "hours_to_show": item.get("hours", 24),
                }
                | title
            ]
        case "forecast":
            return [
                {
                    "type": "weather-forecast",
                    "entity": entity_id,
                    "show_forecast": True,
                    "forecast_type": item.get("forecast", "daily"),
                }
                for entity_id in ids
            ]
        case "calendar":
            return [{"type": "calendar", "entities": ids, "initial_view": "list"} | title]
        case "map":
            return [{"type": "map", "entities": ids, "hours_to_show": item.get("hours", 0)} | title]
        case "automation":
            # A table, not a card: drawn from "markdown" (no templates, no HA card).
            return []
        case "state" | None:
            tiles = [{"type": "tile", "entity": entity_id} for entity_id in ids]
            if len(tiles) > 1:
                # Several entities: one grid of tiles (one part).
                return [{"type": "grid", "columns": 2, "square": False, "cards": tiles} | title]
            return tiles
    return []


def card_speech(
    hass: HomeAssistant,
    item: Mapping[str, Any],
    describe: Callable[[str], str | None],
    language: str | None,
) -> str:
    """A short plain text for a card (voice, plain dialogs).

    ``describe(entity_id)`` returns the state text if the assistant may read it, else
    None (display-only entities are named without a value).
    """
    t = texts(language)
    kind = item.get("kind") or "state"
    if kind == "automation":
        rows = item.get("rows") or []
        return " ".join(f"{row['label']}: {row['text']}." for row in rows)
    if kind == "proposal":
        return f"{t['proposal']}: {(item.get('proposal') or {}).get('title') or ''}".strip()
    if kind == "choices":
        options = ", ".join(str(option.get("label")) for option in item.get("options") or [])
        return f"{item.get('question') or t['choices']} ({options})"
    names: list[str] = []
    for entity_id in list(item.get("entity_ids") or [])[:4]:
        state = hass.states.get(entity_id)
        name = str(state.name) if state else entity_id
        value = describe(entity_id) if kind in ("state", "gauge", "list", "overview") else None
        names.append(f"{name}: {value}" if value else name)
    label = t.get(kind)
    if not names:
        return item.get("title") or label or ""
    return f"{label}: {', '.join(names)}" if label else ", ".join(names)


# ----------------------------------------------------------------- automation profile

_WORDS = {
    "de": {
        "on": "an",
        "off": "aus",
        "at": "um {}",
        "changes": "{} ändert sich",
        "becomes": "{} wird {}",
        "above": "{} über {}",
        "below": "{} unter {}",
        "is": "{} ist {}",
        "sunrise": "Sonnenaufgang",
        "sunset": "Sonnenuntergang",
        "start": "Home Assistant startet",
        "event": "Ereignis {}",
        "pattern": "regelmäßig",
        "template": "eine Vorlage passt",
        "after": "nach {}",
        "before": "vor {}",
        "wait": "warten {}",
        "choose": "je nach Lage verschieden",
        "if": "wenn-dann",
        "and": " und ",
        "or": "{} oder {}",
        "always": "immer",
        "nothing": "nichts",
        "more": "und {} weitere",
        "device": "ein Gerät meldet etwas",
        "zone": "{} betritt oder verlässt {}",
    },
    "en": {
        "on": "on",
        "off": "off",
        "at": "at {}",
        "changes": "{} changes",
        "becomes": "{} turns {}",
        "above": "{} above {}",
        "below": "{} below {}",
        "is": "{} is {}",
        "sunrise": "sunrise",
        "sunset": "sunset",
        "start": "Home Assistant starts",
        "event": "event {}",
        "pattern": "regularly",
        "template": "a template matches",
        "after": "after {}",
        "before": "before {}",
        "wait": "wait {}",
        "choose": "depending on the situation",
        "if": "if-then",
        "and": " and ",
        "or": "{} or {}",
        "always": "always",
        "nothing": "nothing",
        "more": "and {} more",
        "device": "a device reports something",
        "zone": "{} enters or leaves {}",
    },
}


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def automation_rows(
    config: Mapping[str, Any], name: Callable[[str], str], language: str | None
) -> list[dict[str, str]]:
    """When / Only if / Then from a real automation configuration.

    ``name(entity_id)`` returns a display name (or a neutral word for hidden entities).
    """
    lang = "de" if (language or "").lower().startswith("de") else "en"
    w, t = _WORDS[lang], texts(language)

    def names(value: Any) -> str:
        ids = [str(v) for v in _list(value)]
        return (
            w["or"].format(", ".join(name(i) for i in ids[:-1]), name(ids[-1]))
            if len(ids) > 1
            else (name(ids[0]) if ids else "?")
        )

    def word(value: Any) -> str:
        text = str(value)
        return w.get(text, text) if text in ("on", "off") else text

    def trigger(item: Any) -> str:
        if not isinstance(item, Mapping):
            return "?"
        kind = item.get("trigger") or item.get("platform")
        who = names(item.get("entity_id"))
        match kind:
            case "state":
                return (
                    w["becomes"].format(who, word(item["to"]))
                    if item.get("to") is not None
                    else w["changes"].format(who)
                )
            case "numeric_state":
                if item.get("above") is not None:
                    return w["above"].format(who, item["above"])
                return w["below"].format(who, item.get("below"))
            case "time":
                return w["at"].format(
                    ", ".join(
                        str(v) if "." not in str(v) else name(str(v)) for v in _list(item.get("at"))
                    )
                )
            case "sun":
                return w["sunrise" if item.get("event") == "sunrise" else "sunset"]
            case "homeassistant":
                return w["start"]
            case "event":
                return w["event"].format(item.get("event_type"))
            case "time_pattern":
                return w["pattern"]
            case "template":
                return w["template"]
            case "device":
                return w["device"]
            case "zone":
                return w["zone"].format(who, name(str(item.get("zone"))))
        return str(kind or "?")

    def condition(item: Any) -> str:
        if isinstance(item, str):
            return w["template"]
        if not isinstance(item, Mapping):
            return "?"
        kind = item.get("condition")
        who = names(item.get("entity_id"))
        match kind:
            case "state":
                return w["is"].format(who, ", ".join(word(v) for v in _list(item.get("state"))))
            case "numeric_state":
                if item.get("above") is not None:
                    return w["above"].format(who, item["above"])
                return w["below"].format(who, item.get("below"))
            case "time":
                parts = []
                if item.get("after"):
                    parts.append(w["after"].format(item["after"]))
                if item.get("before"):
                    parts.append(w["before"].format(item["before"]))
                return w["and"].join(parts) or "time"
            case "sun":
                return w["after" if item.get("after") else "before"].format(
                    w[
                        "sunset"
                        if (item.get("after") or item.get("before")) == "sunset"
                        else "sunrise"
                    ]
                )
            case "and":
                return w["and"].join(condition(c) for c in _list(item.get("conditions")))
            case "or":
                inner = [condition(c) for c in _list(item.get("conditions"))]
                return (
                    w["or"].format(", ".join(inner[:-1]), inner[-1])
                    if len(inner) > 1
                    else "".join(inner)
                )
            case "template":
                return w["template"]
        return str(kind or "?")

    def action(item: Any) -> str:
        if not isinstance(item, Mapping):
            return "?"
        service = item.get("action") or item.get("service")
        if service:
            target = item.get("target") or {}
            ids = target.get("entity_id") if isinstance(target, Mapping) else None
            ids = ids or item.get("entity_id") or (item.get("data") or {}).get("entity_id")
            return f"{service} ({names(ids)})" if ids else str(service)
        if "delay" in item:
            return w["wait"].format(item["delay"] if isinstance(item["delay"], str) else "")
        if "choose" in item:
            return w["choose"]
        if "if" in item:
            return w["if"]
        if "scene" in item:
            return name(str(item["scene"]))
        if "wait_for_trigger" in item or "wait_template" in item:
            return w["wait"].format("").strip()
        return next(iter(item), "?")

    def joined(items: list[str], limit: int = 3) -> str:
        shown = items[:limit]
        if len(items) > limit:
            shown.append(w["more"].format(len(items) - limit))
        return "; ".join(shown)

    triggers = [trigger(i) for i in _list(config.get("triggers") or config.get("trigger"))]
    conditions = [condition(i) for i in _list(config.get("conditions") or config.get("condition"))]
    actions = [action(i) for i in _list(config.get("actions") or config.get("action"))]
    rows = [{"label": t["when"], "text": joined(triggers) or w["always"]}]
    if conditions:
        rows.append({"label": t["only_if"], "text": joined(conditions)})
    rows.append({"label": t["then"], "text": joined(actions) or w["nothing"]})
    return rows


def rows_markdown(title: str, rows: list[dict[str, str]]) -> str:
    """A small two-column table."""
    clean = lambda text: str(text).replace("|", "/").replace("\n", " ")  # noqa: E731
    lines = [f"| {clean(title)} | |", "|---|---|"]
    lines += [f"| **{clean(row['label'])}** | {clean(row['text'])} |" for row in rows]
    return "\n".join(lines)


# ----------------------------------------------------------------- parts


def build_parts(
    text: str,
    cards: list[dict[str, Any]],
    *,
    confirm: dict[str, Any] | None = None,
    language: str | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Split an answer into parts.

    Returns the text without marks, the cards (at most MAX_CARDS with values, then
    interactions) and the parts: ``{"type": "text", "text", "speech"}``,
    ``{"type": "card", "card": index, "speech"}``, ``{"type": "interaction", "card":
    index | "confirm": true, "speech"}``. ``card`` is the index in the returned cards.
    """
    shown = [card for card in cards if card.get("kind") not in INTERACTIONS][:MAX_CARDS]
    interactions = [card for card in cards if card.get("kind") in INTERACTIONS]
    ordered = [*shown, *interactions]
    parts: list[dict[str, Any]] = []
    placed: set[int] = set()
    position = 0
    for match in _MARK.finditer(text):
        before = text[position : match.start()].strip()
        if before:
            parts.append(_text_part(before))
        index = int(match.group(1)) - 1
        if 0 <= index < len(shown) and index not in placed:
            placed.add(index)
            parts.append(_card_part("card", index, shown[index]))
        position = match.end()
    rest = text[position:].strip()
    if rest:
        parts.append(_text_part(rest))
    for index, card in enumerate(shown):
        if index not in placed:
            parts.append(_card_part("card", index, card))
    for offset, card in enumerate(interactions):
        parts.append(_card_part("interaction", len(shown) + offset, card))
    if confirm:
        parts.append({"type": "interaction", "confirm": True, "speech": texts(language)["confirm"]})
    clean = "\n\n".join(part["text"] for part in parts if part["type"] == "text")
    return clean, ordered, parts


def _text_part(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text, "speech": strip_markdown(text)}


def _card_part(kind: str, index: int, card: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": kind, "card": index, "speech": str(card.get("speech") or "")}


def speech_of(parts: list[dict[str, Any]]) -> str:
    """The whole answer as plain text (text parts and short card texts in order)."""
    return " ".join(part["speech"] for part in parts if part.get("speech")).strip()
