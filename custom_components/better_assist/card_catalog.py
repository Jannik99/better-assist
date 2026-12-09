"""Which card types the assistant may use, with short examples.

The catalog has one line per available type: Home Assistant's own cards plus the
community cards installed as dashboard resources (allowed by the option "card types").
``card_help`` returns a short example for one type. Card templates from the options
(name, one sentence, configuration with ``$entity`` placeholders) are filled by name.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import copy
import re
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util.yaml import parse_yaml

from .cards import FORBIDDEN_TYPES, type_allowed
from .const import LOGGER

# Home Assistant's own cards: a few words on what each is good for.
CORE_TYPES: dict[str, str] = {
    "tile": "one entity with state, icon and optional controls (features)",
    "button": "a big button; tap_action toggle or perform-action",
    "entities": "a list of entities with switches",
    "glance": "several values at a glance",
    "gauge": "one number on a dial",
    "sensor": "one sensor with a small graph",
    "history-graph": "history of one or more entities",
    "statistics-graph": "statistics (mean/min/max, consumption) over days or weeks",
    "statistic": "one statistic as a number",
    "logbook": "what happened lately",
    "thermostat": "set a climate entity",
    "humidifier": "set a humidifier",
    "light": "dim a light",
    "media-control": "control a media player",
    "weather-forecast": "weather with forecast",
    "calendar": "calendar entries",
    "map": "locations on a map",
    "area": "a room with its main values",
    "heading": "a heading with small badges",
    "markdown": "text (no templates, no links)",
    "alarm-panel": "an alarm panel",
    "grid": "several cards in columns (counts as one part)",
    "horizontal-stack": "cards side by side",
    "vertical-stack": "cards on top of each other",
    "conditional": "a card only under a condition",
}

_TOGGLE = {"action": "toggle"}
_MORE = {"action": "more-info"}
EXAMPLES: dict[str, dict[str, Any]] = {
    "tile": {
        "type": "tile",
        "entity": "$entity",
        "features": [{"type": "light-brightness"}],
        "tap_action": _TOGGLE,
        "hold_action": _MORE,
    },
    "button": {
        "type": "button",
        "entity": "$entity",
        "name": "Licht",
        "tap_action": _TOGGLE,
        "hold_action": _MORE,
    },
    "entities": {"type": "entities", "title": "Flur", "entities": ["$entity", "$entity2"]},
    "glance": {"type": "glance", "entities": ["$entity", "$entity2"], "show_state": True},
    "gauge": {"type": "gauge", "entity": "$entity", "min": 0, "max": 100},
    "sensor": {"type": "sensor", "entity": "$entity", "graph": "line", "hours_to_show": 24},
    "history-graph": {"type": "history-graph", "entities": ["$entity"], "hours_to_show": 24},
    "statistics-graph": {
        "type": "statistics-graph",
        "entities": ["$entity"],
        "period": "day",
        "stat_types": ["mean", "min", "max"],
        "days_to_show": 7,
    },
    "logbook": {"type": "logbook", "target": {"entity_id": ["$entity"]}, "hours_to_show": 24},
    "thermostat": {"type": "thermostat", "entity": "$entity"},
    "light": {"type": "light", "entity": "$entity"},
    "media-control": {"type": "media-control", "entity": "$entity"},
    "weather-forecast": {"type": "weather-forecast", "entity": "$entity", "forecast_type": "daily"},
    "heading": {
        "type": "heading",
        "heading": "Wohnzimmer",
        "badges": [{"type": "entity", "entity": "$entity"}],
    },
    "markdown": {"type": "markdown", "content": "**Hinweis:** kurzer Text"},
    "grid": {
        "type": "grid",
        "columns": 2,
        "square": False,
        "cards": [
            {"type": "tile", "entity": "$entity", "tap_action": _TOGGLE},
            {"type": "tile", "entity": "$entity2", "tap_action": _TOGGLE},
        ],
    },
    "horizontal-stack": {
        "type": "horizontal-stack",
        "cards": [
            {"type": "button", "entity": "$entity", "tap_action": _TOGGLE},
            {"type": "button", "entity": "$entity2", "tap_action": _TOGGLE},
        ],
    },
    "button-perform-action": {
        "type": "button",
        "entity": "$entity",
        "name": "Szene",
        "tap_action": {
            "action": "perform-action",
            "perform_action": "scene.turn_on",
            "target": {"entity_id": "$entity"},
        },
    },
    "custom:apexcharts-card": {
        "type": "custom:apexcharts-card",
        "graph_span": "24h",
        "header": {"show": True, "title": "Temperatur"},
        "series": [{"entity": "$entity", "type": "line"}],
    },
    "custom:mini-graph-card": {
        "type": "custom:mini-graph-card",
        "entities": ["$entity"],
        "hours_to_show": 24,
    },
    "custom:mushroom-entity-card": {
        "type": "custom:mushroom-entity-card",
        "entity": "$entity",
        "tap_action": _TOGGLE,
    },
    "custom:mushroom-light-card": {
        "type": "custom:mushroom-light-card",
        "entity": "$entity",
        "show_brightness_control": True,
    },
    "custom:button-card": {
        "type": "custom:button-card",
        "entity": "$entity",
        "tap_action": _TOGGLE,
    },
}
_CACHE_SECONDS = 600
_NAME = re.compile(r"([a-z0-9][a-z0-9_-]*?)(?:\.min)?\.(?:js|mjs)$")


class CardCatalog:
    """Available card types (cached for ten minutes) and card templates."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start empty."""
        self.hass = hass
        self._installed: list[str] = []
        self._loaded = 0.0

    async def async_installed(self) -> list[str]:
        """Community card types: dashboard resources and types used in dashboards."""
        if time.monotonic() - self._loaded < _CACHE_SECONDS:
            return self._installed
        found: set[str] = set()
        try:
            from homeassistant.components.lovelace.const import LOVELACE_DATA

            data = self.hass.data.get(LOVELACE_DATA)
            if data is not None:
                await data.resources.async_get_info()
                for item in data.resources.async_items() or []:
                    url = str(item.get("url", "")).split("?", 1)[0].rsplit("/", 1)[-1]
                    if match := _NAME.match(url.lower()):
                        found.add(f"custom:{match.group(1)}")
                for dashboard in list(data.dashboards.values())[:20]:
                    try:
                        config = await dashboard.async_load(False)
                    except Exception:
                        continue
                    _custom_types(config, found)
        except Exception as err:
            LOGGER.debug("Card catalog: %s", err)
        self._installed = sorted(found)[:40]
        self._loaded = time.monotonic()
        return self._installed

    async def async_lines(self, allowed: Iterable[str]) -> list[str]:
        """One line per type the assistant may use."""
        patterns = tuple(allowed)
        lines = [
            f"{card_type}: {text}"
            for card_type, text in CORE_TYPES.items()
            if type_allowed(card_type, patterns)
        ]
        lines += [
            f"{card_type}: installed community card"
            for card_type in await self.async_installed()
            if type_allowed(card_type, patterns) and card_type not in FORBIDDEN_TYPES
        ]
        return lines


def _custom_types(value: Any, found: set[str], depth: int = 0) -> None:
    if depth > 12 or len(found) > 60:
        return
    if isinstance(value, Mapping):
        card_type = value.get("type")
        if isinstance(card_type, str) and card_type.startswith("custom:"):
            found.add(card_type)
        for item in value.values():
            _custom_types(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _custom_types(item, found, depth + 1)


def card_help(card_type: str, templates: list[dict[str, Any]]) -> dict[str, Any]:
    """A short example for one type (and templates that use it)."""
    result: dict[str, Any] = {"type": card_type}
    if card_type in EXAMPLES:
        result["example"] = EXAMPLES[card_type]
    elif f"custom:{card_type}" in EXAMPLES:
        result["example"] = EXAMPLES[f"custom:{card_type}"]
    if card_type in ("button", "tile"):
        result["also"] = EXAMPLES["button-perform-action"]
    if card_type in CORE_TYPES:
        result["about"] = CORE_TYPES[card_type]
    using = [t["name"] for t in templates if card_type in str(t.get("card"))][:5]
    if using:
        result["templates"] = using
    result["rules"] = (
        "Replace $entity with real entity_ids. Actions (tap_action, hold_action, "
        "double_tap_action): toggle, more-info, perform-action (with target.entity_id of "
        "the same domain), navigate (paths like /lovelace/0). Their entities must appear "
        "in the card. No templates, links, iframe or card_mod."
    )
    if "example" not in result:
        result["note"] = "no example known: use the card's documented options"
    return result


def load_templates(raw: Any) -> list[dict[str, Any]]:
    """Card templates from the options: [{name, description, card}] (card as YAML or object)."""
    if isinstance(raw, str):
        try:
            raw = parse_yaml(raw) if raw.strip() else []
        except Exception:
            return []
    templates: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping) or not item.get("name"):
            continue
        card = item.get("card")
        if isinstance(card, str):
            try:
                card = parse_yaml(card)
            except Exception:
                continue
        if isinstance(card, Mapping):
            templates.append(
                {
                    "name": str(item["name"])[:60],
                    "description": str(item.get("description") or "")[:200],
                    "card": dict(card),
                }
            )
    return templates[:30]


def fill_template(card: Any, entity_ids: list[str]) -> Any:
    """Replace $entity, $entity2 … and $entities in a template."""
    values = {"$entity": entity_ids[0] if entity_ids else ""}
    for index, entity_id in enumerate(entity_ids, start=1):
        values[f"$entity{index}"] = entity_id

    def fill(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: fill(item) for key, item in value.items()}
        if isinstance(value, list):
            out: list[Any] = []
            for item in value:
                if item == "$entities":
                    out.extend(entity_ids)
                else:
                    out.append(fill(item))
            return out
        if isinstance(value, str):
            if value == "$entities":
                return list(entity_ids)
            return re.sub(
                r"\$entity\d*", lambda match: values.get(match.group(0), match.group(0)), value
            )
        return value

    return fill(copy.deepcopy(card))
