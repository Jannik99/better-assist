"""Update entities: a releasing label shows them, nothing reads them; empty show is an error."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .test_answer import block, send


async def test_released_updates_are_shown_not_read(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create("update", "test", "core", suggested_object_id="core")
    registry.async_update_entity("update.core", labels={"share_full"})
    hass.states.async_set("update.core", "on", {"friendly_name": "Core"})
    policy = setup_integration.runtime_data.policy
    assert policy.privacy(hass, "update.core", registry.async_get("update.core")) == "display"
    assert "update.core" not in policy.privacy_map(hass)
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block(show=[{"kind": "state", "entity_ids": ["update.core"]}]) + "Hier die Updates."
    ]
    result = await send(client, "Updates?")
    assert [card["kind"] for card in result["cards"]] == ["state"]


async def test_show_of_nothing_showable_is_an_error(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    nothing = block(show=[{"kind": "state", "entity_ids": ["light.ohne_label"]}])
    fake_model.answers = [nothing + "Hier die Liste.", nothing + "Hier die Liste."]
    result = await send(client, "Lampe?")
    assert not result["cards"]
    assert [event["extra"]["kind"] for event in result["events"]] == ["card_failed"]


async def test_announced_card_without_show_gets_a_note(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = ["Hier ist eine Karte zum Schalten des Flurlichts:"]
    result = await send(client, "Zeig mir das Flurlicht")
    assert result["text"].endswith("(Hinweis: Es wurde keine Karte angezeigt.)")
    fake_model.answers = [
        block(show=[{"kind": "state", "entity_ids": ["light.flur_decke"]}])
        + "Hier ist die Karte zum Flurlicht."
    ]
    result = await send(client, "Zeig mir das Flurlicht", history_id="chat-2")
    assert "keine Karte" not in result["text"]


async def test_show_entities_alias_and_missing_ids(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block(show=[{"kind": "entities", "entities": ["light.flur_decke"]}]) + "Hier die Lampe."
    ]
    result = await send(client, "Lampe?")
    assert [card["entity_ids"] for card in result["cards"]] == [["light.flur_decke"]]
    empty = block(show=[{"kind": "state"}])
    fake_model.answers = [empty + "x", empty + "x"]
    result = await send(client, "Lampe?", history_id="chat-2")
    assert "entity_ids" in result["events"][0]["text"]


async def test_tools_survive_ids_that_are_no_entities(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    """Seen in the bench: show with "homeassistant" as an ID ended the turn with an error."""
    client = await hass_ws_client(hass)
    for answer in (
        block(show=[{"kind": "state", "entity_ids": ["homeassistant"]}]),
        block({"tool": "control", "entity_id": "homeassistant", "action": "on"}),
        block({"tool": "get_state", "entity_id": "homeassistant"}),
        block(
            {"tool": "request_access", "entity_id": "homeassistant", "what": "state", "why": "x"}
        ),
        block({"tool": "analyze", "entity_id": "homeassistant", "hours": 24}),
    ):
        fake_model.answers = [answer + "Erledigt.", "Erledigt.", "Erledigt."]
        result = await send(client, "Zeig mir Home Assistant")
        assert "text" in result, answer
