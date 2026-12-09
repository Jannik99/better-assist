"""Tests for card checks, the show tool with cards, and hidden entities."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
import pytest

from custom_components.better_assist.card_catalog import card_help, fill_template, load_templates
from custom_components.better_assist.cards import CardError, check_card
from custom_components.better_assist.const import DEFAULT_CARD_TYPES, LLM_API_ID

from .test_llm_api import ctx

ALLOWED = (*DEFAULT_CARD_TYPES, "custom:pebble-*")


def test_card_ok_with_nested_cards() -> None:
    card = {
        "type": "vertical-stack",
        "cards": [
            {"type": "custom:pebble-tile-card", "entity": "sensor.a"},
            {"type": "history-graph", "entities": ["sensor.a", {"entity": "sensor.b"}]},
        ],
    }
    assert check_card(card, ALLOWED, lambda e: True) == ["sensor.a", "sensor.b"]


@pytest.mark.parametrize(
    ("card", "reason"),
    [
        ({"type": "iframe", "url": "x"}, "card type not allowed"),
        ({"type": "webpage"}, "card type not allowed"),
        ({"type": "tile", "entity": "light.a", "tap_action": {}}, "action not allowed"),
        ({"type": "entities", "title": "{{ states('x') }}"}, "templates"),
        ({"type": "entities", "title": "javascript:alert(1)"}, "templates"),
        ({"type": "vertical-stack", "cards": [{"type": "picture"}]}, "not allowed"),
        ({"type": "tile", "entity": "lock.door"}, "entity not available"),
    ],
)
def test_card_refused(card: dict[str, Any], reason: str) -> None:
    with pytest.raises(CardError, match=reason):
        check_card(card, ALLOWED, lambda e: not e.startswith("lock."))


async def test_show_kinds_and_card(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    stats = await api.async_call_tool(
        llm.ToolInput(
            "show",
            {
                "entity_ids": ["sensor.flur_temperatur"],
                "kind": "statistics",
                "period": "day",
                "stat_types": ["min", "max"],
                "chart": "bar",
                "title": "Woche",
                "hours": 168,
            },
        )
    )
    assert stats.data["show"][0].pop("units")
    assert stats.data["show"] == [
        {
            "kind": "statistics",
            "entity_ids": ["sensor.flur_temperatur"],
            "hours": 168,
            "period": "day",
            "stat_types": ["min", "max"],
            "chart": "bar",
            "title": "Woche",
        }
    ]
    card = {"type": "history-graph", "entities": ["sensor.flur_temperatur"]}
    ok = await api.async_call_tool(llm.ToolInput("show", {"kind": "card", "card": card}))
    assert ok.data["show"][0]["card"] == card
    refused = await api.async_call_tool(
        llm.ToolInput("show", {"kind": "card", "card": {"type": "tile", "entity": "switch.tresor"}})
    )
    assert refused.error and refused.data["error"] == "card_not_allowed"


async def test_hidden_entities_option(
    hass: HomeAssistant, setup_integration: Any, entry: Any, hass_admin_user: Any
) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    search = await api.async_call_tool(llm.ToolInput("get_state", {"search": "tresor"}))
    assert "show_only" not in search.data
    assert search.data["no_access"] == [
        {"entity_id": "switch.tresor", "name": "Tresor", "level": "never"}
    ]
    hidden = await api.async_call_tool(llm.ToolInput("show", {"entity_ids": ["switch.tresor"]}))
    assert hidden.data["error"] == "not_released"

    hass.config_entries.async_update_entry(entry, options={**entry.options, "show_hidden": True})
    await hass.async_block_till_done()
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    search = await api.async_call_tool(llm.ToolInput("get_state", {"search": "tresor"}))
    assert search.data["show_only"] == [
        {"entity_id": "switch.tresor", "name": "Tresor", "level": "never"}
    ]
    assert search.data["entities"] == []  # never readable
    shown = await api.async_call_tool(llm.ToolInput("show", {"entity_ids": ["switch.tresor"]}))
    assert shown.data["show"] == [{"kind": "state", "entity_ids": ["switch.tresor"]}]


def _act(card: dict[str, Any], may_act: Any = lambda e: True) -> list[str]:
    return check_card(card, ALLOWED, lambda e: True, may_act)


def test_card_actions_allowed() -> None:
    grid = {
        "type": "grid",
        "columns": 2,
        "cards": [
            {
                "type": "tile",
                "entity": "light.a",
                "tap_action": {"action": "toggle"},
                "hold_action": {"action": "more-info"},
            },
            # a door lock by tap: the tap is the confirmation
            {"type": "button", "entity": "lock.door", "tap_action": {"action": "toggle"}},
            {
                "type": "button",
                "entity": "scene.abend",
                "tap_action": {
                    "action": "perform-action",
                    "perform_action": "scene.turn_on",
                    "target": {"entity_id": "scene.abend"},
                },
            },
            {
                "type": "button",
                "name": "Energie",
                "tap_action": {"action": "navigate", "navigation_path": "/energy"},
            },
        ],
    }
    assert _act(grid) == ["light.a", "lock.door", "scene.abend"]


@pytest.mark.parametrize(
    ("card", "reason"),
    [
        # hidden button: the target is not visible in the card
        (
            {
                "type": "button",
                "name": "Licht",
                "tap_action": {
                    "action": "perform-action",
                    "perform_action": "lock.unlock",
                    "target": {"entity_id": "lock.door"},
                },
            },
            "visible",
        ),
        (
            {
                "type": "button",
                "entity": "light.a",
                "tap_action": {
                    "action": "perform-action",
                    "perform_action": "lock.unlock",
                    "target": {"entity_id": "light.a"},
                },
            },
            "does not fit",
        ),
        (
            {
                "type": "button",
                "entity": "light.a",
                "tap_action": {"action": "navigate", "navigation_path": "https://x.y"},
            },
            "navigate only",
        ),
        (
            {
                "type": "button",
                "entity": "light.a",
                "tap_action": {"action": "url", "url_path": "/x"},
            },
            "action not allowed",
        ),
        (
            {"type": "button", "entity": "light.a", "tap_action": {"action": "fire-dom-event"}},
            "action not allowed",
        ),
        (
            {"type": "tile", "entity": "light.a", "tap_action": {"action": "toggle", "x": 1}},
            "not allowed in actions",
        ),
        (
            {"type": "grid", "cards": [{"type": "tile", "entity": "light.a"}] * 13},
            "at most 12",
        ),
        ({"type": "tile", "entity": "light.a", "card_mod": {"style": "x"}}, "card_mod"),
    ],
)
def test_card_actions_refused(card: dict[str, Any], reason: str) -> None:
    with pytest.raises(CardError, match=reason):
        _act(card)


def test_card_action_needs_control_rights() -> None:
    card = {"type": "tile", "entity": "switch.x", "tap_action": {"action": "toggle"}}
    with pytest.raises(CardError, match="may not control"):
        _act(card, lambda e: False)
    # without an action the card only shows
    assert _act({"type": "tile", "entity": "switch.x"}, lambda e: False) == ["switch.x"]


def test_templates_and_help() -> None:
    templates = load_templates(
        "- name: Raumschalter\n"
        "  description: Schalter eines Raums als Raster\n"
        "  card:\n"
        "    type: grid\n"
        "    cards:\n"
        "      - type: tile\n"
        "        entity: $entity\n"
        "        tap_action: {action: toggle}\n"
        "      - type: entities\n"
        "        entities: $entities\n"
    )
    assert templates[0]["name"] == "Raumschalter"
    filled = fill_template(templates[0]["card"], ["light.a", "light.b"])
    assert filled["cards"][0]["entity"] == "light.a"
    assert filled["cards"][1]["entities"] == ["light.a", "light.b"]
    assert templates[0]["card"]["cards"][0]["entity"] == "$entity"  # not changed
    assert load_templates("::: kein yaml") == []
    help_tile = card_help("tile", templates)
    assert help_tile["example"]["type"] == "tile" and "also" in help_tile
    assert card_help("custom:unknown-card", [])["note"]


async def test_template_and_card_help_tools(
    hass: HomeAssistant, setup_integration: Any, entry: Any, hass_admin_user: Any
) -> None:
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "card_templates": "- name: Licht\n  description: x\n  card:\n    type: tile\n"
            "    entity: $entity\n    tap_action: {action: toggle}\n",
        },
    )
    await hass.async_block_till_done()
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    shown = await api.async_call_tool(
        llm.ToolInput(
            "show", {"kind": "template", "template": "licht", "entity_ids": ["light.flur_decke"]}
        )
    )
    assert shown.data["show"][0]["card"]["entity"] == "light.flur_decke"
    assert shown.data["show"][0]["template"] == "Licht"
    unknown = await api.async_call_tool(
        llm.ToolInput("show", {"kind": "template", "template": "nix", "entity_ids": []})
    )
    assert unknown.error and unknown.data["templates"] == ["Licht"]
    helped = await api.async_call_tool(llm.ToolInput("card_help", {"type": "button"}))
    assert helped.data["example"]["tap_action"] == {"action": "toggle"}
    refused = await api.async_call_tool(llm.ToolInput("card_help", {"type": "iframe"}))
    assert refused.error


def test_card_type_as_its_only_key() -> None:
    """Seen with qwen in planning runs: {"tile": {"entity": …}}."""
    card = {"tile": {"entity": "light.flur"}}
    assert check_card(card, DEFAULT_CARD_TYPES, lambda _e: True) == ["light.flur"]
    assert card == {"type": "tile", "entity": "light.flur"}
