"""Compact, label-safe home context that goes into the single model request.

The model gets one line per useful entity, grouped by area:

    [Schlafzimmer]
    light.schlafzimmer_decke Decke = on 40%
    sensor.schlafzimmer_co2 CO2 = 812 ppm

"coarse" entities show the bare state only. When the request names a room (or the
voice satellite stands in one), only that room plus entities without a room are listed,
which keeps the prompt small; everything else stays reachable through get_state.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Sequence
from dataclasses import dataclass
import re
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util

from .policy import Privacy

# Domains listed in the context. Everything else readable is found with get_state.
LISTED_DOMAINS: frozenset[str] = frozenset(
    {
        "light",
        "switch",
        "fan",
        "cover",
        "climate",
        "media_player",
        "scene",
        "script",
        "automation",
        "input_boolean",
        "input_number",
        "input_select",
        "input_button",
        "vacuum",
        "humidifier",
        "valve",
        "water_heater",
        "timer",
        "weather",
    }
)
LISTED_SENSOR_CLASSES: frozenset[str] = frozenset(
    {
        "temperature",
        "humidity",
        "carbon_dioxide",
        "pm25",
        "volatile_organic_compounds_parts",
        "illuminance",
        "door",
        "window",
        "motion",
        "occupancy",
        "moisture",
        "power",
    }
)
MAX_CONTEXT_LINES = 300


@dataclass(slots=True)
class EntityInfo:
    """Readable entity with its resolved name and area."""

    entity_id: str
    name: str
    area_id: str | None
    area_name: str | None
    privacy: Privacy
    state: State


@callback
def format_time(value: Any, *, with_day: bool = False) -> str:
    """Format a datetime in local time, short."""
    local = dt_util.as_local(value)
    if with_day:
        return f"{local:%a %d.%m. %H:%M}"
    return f"{local:%H:%M}"


def _num(value: Any) -> str:
    """Round numbers for the prompt."""
    try:
        number = float(value)
    except TypeError, ValueError:
        return str(value)
    return str(round(number)) if abs(number) >= 100 else f"{number:g}"


def describe_state(state: State, privacy: Privacy) -> str:
    """Return a compact description of a state (no attributes for coarse)."""
    value = state.state
    if state.domain == "scene" and value != STATE_UNAVAILABLE:
        # A scene has no on/off: its state is the last activation or "unknown", which
        # small models read as "already active" and then switch nothing.
        return "activatable"
    if state.domain == "update" and value in ("on", "off"):
        # "off" reads like "something is off": say what it means (versions only if full).
        meaning = "up to date" if value == "off" else "update available"
        if privacy != "full":
            return meaning
        installed = state.attributes.get("installed_version")
        if value == "off":
            return f"{meaning} ({installed})" if installed else meaning
        latest = state.attributes.get("latest_version")
        return f"{meaning} {installed} → {latest}" if latest else meaning
    if privacy == "coarse" or value in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return value
    attrs = state.attributes
    domain = state.domain
    parts = [value]
    if domain == "light" and value == "on" and attrs.get("brightness") is not None:
        parts.append(f"{round(attrs['brightness'] * 100 / 255)}%")
    elif domain == "climate":
        if attrs.get("temperature") is not None:
            parts.append(f"Soll {_num(attrs['temperature'])}")
        if attrs.get("current_temperature") is not None:
            parts.append(f"Ist {_num(attrs['current_temperature'])}")
    elif domain == "cover" and attrs.get("current_position") is not None:
        parts.append(f"{attrs['current_position']}%")
    elif domain == "fan" and value == "on" and attrs.get("percentage") is not None:
        parts.append(f"{attrs['percentage']}%")
    elif domain == "media_player" and value not in ("off", "standby"):
        # No title or artist here: anyone who can play something could write them.
        # get_state shows them, marked as text from outside.
        source = attrs.get("app_name") or attrs.get("source")
        if source:
            parts.append(f"({source})")
        if attrs.get("volume_level") is not None:
            parts.append(f"Vol {round(attrs['volume_level'] * 100)}%")
    elif domain == "weather" and attrs.get("temperature") is not None:
        parts.append(f"{_num(attrs['temperature'])}{attrs.get('temperature_unit', '')}")
    elif domain == "vacuum" and attrs.get("battery_level") is not None:
        parts.append(f"Akku {attrs['battery_level']}%")
    elif unit := attrs.get(ATTR_UNIT_OF_MEASUREMENT):
        parts = [f"{_num(value)} {unit}"]
    return " ".join(parts)


_CONTROL = re.compile(r"[\x00-\x1f\x7f<>`]+")


def sanitize(text: str, limit: int = 80) -> str:
    """Names and other text from outside: one line, no control characters, no tags."""
    return _CONTROL.sub(" ", str(text)).strip()[:limit]


def short_name(name: str, area_name: str | None) -> str:
    """Drop the area name from the front of an entity name ("Flur Licht" -> "Licht")."""
    if area_name and name.casefold().startswith(area_name.casefold() + " "):
        rest = name[len(area_name) + 1 :].strip()
        if rest:
            return rest
    return name


@callback
def collect(hass: HomeAssistant, privacy_map: dict[str, Privacy]) -> list[EntityInfo]:
    """Resolve name and area of every readable entity that has a state."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    result: list[EntityInfo] = []
    for entity_id, privacy in privacy_map.items():
        if (state := hass.states.get(entity_id)) is None:
            continue
        area_id: str | None = None
        if entry := ent_reg.async_get(entity_id):
            area_id = entry.area_id
            if (
                area_id is None
                and entry.device_id
                and (device := dev_reg.async_get(entry.device_id))
            ):
                area_id = device.area_id
        area = area_reg.async_get_area(area_id) if area_id else None
        result.append(
            EntityInfo(
                entity_id=entity_id,
                name=str(state.name),
                area_id=area.id if area else None,
                area_name=area.name if area else None,
                privacy=privacy,
                state=state,
            )
        )
    return result


def is_listed(info: EntityInfo) -> bool:
    """Return whether an entity belongs into the context listing."""
    domain = info.state.domain
    if domain in LISTED_DOMAINS:
        return True
    if domain in ("sensor", "binary_sensor"):
        device_class = info.state.attributes.get("device_class")
        return device_class in LISTED_SENSOR_CLASSES and info.state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        )
    return False


@callback
def find_areas(hass: HomeAssistant, text: str) -> list[ar.AreaEntry]:
    """Return the areas named in a text (name, alias, or a word that starts a name).

    Word starts need four letters, so "ein" (on) does not mean "Eingang".
    """
    folded = text.casefold()
    words = set(re.findall(r"\w{4,}", folded))
    found: list[ar.AreaEntry] = []
    for area in ar.async_get(hass).async_list_areas():
        names = [area.name.casefold(), *(alias.casefold() for alias in area.aliases)]
        if any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", folded) for name in names) or any(
            name.startswith(word) for name in names for word in words
        ):
            found.append(area)
    return found


@callback
def device_area(hass: HomeAssistant, device_id: str | None) -> ar.AreaEntry | None:
    """Return the area of the device (voice satellite) that made the request."""
    if not device_id or (device := dr.async_get(hass).async_get(device_id)) is None:
        return None
    return ar.async_get(hass).async_get_area(device.area_id) if device.area_id else None


_LABELS = {
    "now": "Now",
    "no_area": "No area",
    "coarse": "(coarse)",
    "device_area": "The speaker's device is in the area",
    "named": "Named area",
    "others": "Other areas (not listed, reachable with get_state)",
    "more": "… more entities with get_state and search",
    "none": "(no released entities)",
    "display": (
        "Display only: you do not know their values. Show them with show (locations with "
        "kind map) so the user sees them. This is not missing access. Never invent their "
        "values"
    ),
}


def format_lines(
    infos: Iterable[EntityInfo], no_area: str = "No area", coarse: str = "(coarse)"
) -> list[str]:
    """Format entities grouped by area."""
    groups: dict[str, list[EntityInfo]] = {}
    for info in infos:
        groups.setdefault(info.area_name or "", []).append(info)
    lines: list[str] = []
    for area_name in sorted(groups, key=lambda name: (name == "", name.casefold())):
        lines.append(f"[{area_name or no_area}]")
        lines.extend(
            f"{info.entity_id} {sanitize(short_name(info.name, info.area_name))} = "
            f"{describe_state(info.state, info.privacy)}"
            + (f" {coarse}" if info.privacy == "coarse" else "")
            for info in sorted(groups[area_name], key=lambda i: i.entity_id)
        )
    return lines


@dataclass(slots=True)
class HomeContext:
    """The context text plus what went into it (for diagnostics)."""

    text: str
    listed: int
    areas: list[str]


@callback
def build_context(
    hass: HomeAssistant,
    infos: list[EntityInfo],
    *,
    text: str,
    device_id: str | None,
    room_filter: bool,
    language: str | None = None,
    previous: Sequence[str] = (),
    display: Sequence[EntityInfo] = (),
    display_state: Container[str] = (),
) -> HomeContext:
    """Build the compact context for one request."""
    t = _LABELS
    now = dt_util.now()
    header = [f"{t['now']}: {now:%a %Y-%m-%d %H:%M}"]
    here = device_area(hass, device_id)
    if here:
        header.append(f"{t['device_area']}: {here.name}")
    listed = [info for info in infos if is_listed(info)]
    named: list[ar.AreaEntry] = []
    if room_filter:
        # A follow-up without a room ("and how bright is it?") stays in the last room.
        for candidate in (text, *previous):
            if named := find_areas(hass, candidate):
                break
    area_names: list[str] = []
    if named:
        area_ids = {area.id for area in named}
        area_names = [area.name for area in named]
        others = sorted(
            {info.area_name for info in listed if info.area_name and info.area_id not in area_ids}
        )
        listed = [
            info
            for info in listed
            if info.area_id in area_ids
            or info.area_id is None
            or info.state.domain in ("weather", "scene")
        ]
        header.append(f"{t['named']}: {', '.join(area_names)}")
        if others:
            header.append(f"{t['others']}: {', '.join(others)}")
    lines = format_lines(listed, t["no_area"], t["coarse"])
    if len(lines) > MAX_CONTEXT_LINES:
        lines = [
            *lines[:MAX_CONTEXT_LINES],
            t["more"],
        ]
    body = "\n".join(lines) if lines else t["none"]
    if display:
        body += f"\n[{t['display']}]\n" + "\n".join(
            f"{info.entity_id} {sanitize(info.name)}"
            + (f" ({sanitize(info.area_name)})" if info.area_name else "")
            + (
                f": {describe_state(info.state, 'coarse')}"
                if info.entity_id in display_state
                else ""
            )
            for info in sorted(display, key=lambda i: i.entity_id)[:30]
        )
    return HomeContext(text="\n".join([*header, body]), listed=len(listed), areas=area_names)


def similar(infos: list[EntityInfo], entity_id: str, limit: int = 3) -> list[str]:
    """Suggest released entities for an entity_id the model got slightly wrong."""
    domain, _, object_id = entity_id.partition(".")
    words = [word for word in object_id.casefold().split("_") if len(word) >= 3]
    if not words:
        return []
    scored: list[tuple[int, bool, str]] = []
    for info in infos:
        haystack = f"{info.entity_id} {info.name}".casefold()
        score = sum(word in haystack for word in words)
        if score:
            scored.append((-score, info.state.domain != domain, info.entity_id))
    return [entity for *_, entity in sorted(scored)[:limit]]


# Words people use for a kind of device, so "Einkaufsliste" finds a list called "Zuhause".
DOMAIN_WORDS: dict[str, str] = {
    "todo": "liste listen einkaufsliste einkauf to-do todo list shopping",
    "device_tracker": "standort ort wo location tracker",
    "person": "person standort wo",
    "lock": "schloss abgeschlossen tür türschloss lock",
    "media_player": "musik lautsprecher player music speaker",
    "weather": "wetter weather",
    "calendar": "kalender termin calendar",
    "vacuum": "sauger saugroboter staubsauger vacuum",
    "climate": "heizung thermostat klima heating",
    "cover": "rollo rollladen jalousie cover blind",
}


def haystack(entity_id: str, name: str, area_name: str | None) -> str:
    """Text a search matches against: ID, name, area and words for the device kind."""
    words = DOMAIN_WORDS.get(entity_id.split(".", 1)[0], "")
    return f"{entity_id} {name} {area_name or ''} {words}".casefold()


def search(infos: list[EntityInfo], query: str, limit: int = 25) -> list[EntityInfo]:
    """Find readable entities by entity_id, name or area (all words must match)."""
    words = [word for word in query.casefold().split() if word]
    hits: list[EntityInfo] = []
    for info in infos:
        haystack_text = haystack(info.entity_id, info.name, info.area_name)
        if all(word in haystack_text for word in words):
            hits.append(info)
    hits.sort(key=lambda i: (not is_listed(i), i.entity_id))
    return hits[:limit]


# Attributes anyone may fill with free text (a stream title, a notification).
FREE_TEXT_ATTRIBUTES = frozenset(
    {"media_title", "media_artist", "media_album_name", "media_series_title", "message", "body"}
)
MAX_ATTRIBUTE_CHARS = 300


def has_free_text(details: dict[str, Any]) -> bool:
    """Whether a get_state result carries text from outside (free text, not a value)."""
    state = str(details.get("state") or "")
    if len(state) > 40 or "\n" in state:
        return True
    for key, value in (details.get("attributes") or {}).items():
        if isinstance(value, str) and (
            key in FREE_TEXT_ATTRIBUTES or len(value) > 40 or "\n" in value
        ):
            return True
    return False


def state_details(info: EntityInfo) -> dict[str, Any]:
    """Return a tool-friendly description of one entity."""
    result: dict[str, Any] = {
        "entity_id": info.entity_id,
        "name": info.name,
        "state": info.state.state,
    }
    if info.area_name:
        result["area"] = info.area_name
    if info.privacy == "full":
        result["summary"] = describe_state(info.state, "full")
        attrs = {
            key: value[:MAX_ATTRIBUTE_CHARS] if isinstance(value, str) else value
            for key, value in info.state.attributes.items()
            if key not in _HIDDEN_ATTRIBUTES and isinstance(value, (str, int, float, bool))
        }
        if attrs:
            result["attributes"] = attrs
        result["last_changed"] = format_time(info.state.last_changed, with_day=True)
    else:
        result["note"] = "coarse: state only"
    return result


_HIDDEN_ATTRIBUTES = frozenset(
    {
        "friendly_name",
        "icon",
        "entity_picture",
        "supported_features",
        "supported_color_modes",
        "color_mode",
        "attribution",
        "access_token",
        "entity_picture_local",
        "assumed_state",
        "editable",
        "id",
        "restored",
        "latitude",
        "longitude",
        "gps_accuracy",
        "ip",
        "ip_address",
        "mac",
        "host",
        "user_id",
        "email",
    }
)
