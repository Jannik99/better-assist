"""Display-only level, access markers, releases from chat cards, lists and chat history."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import entity_registry as er, label_registry as lr, llm
import pytest

from custom_components.better_assist.const import LLM_API_ID

from .conftest import _entity
from .test_llm_api import ctx


@pytest.fixture
async def display(hass: HomeAssistant, entry: Any, setup_integration: Any) -> None:
    """A display label, a car location and a person with it."""
    lr.async_get(hass).async_create("share_display")
    await _entity(
        hass, "device_tracker.auto", "not_home", {"friendly_name": "Auto"}, {"share_display"}
    )
    await _entity(hass, "sensor.auto_akku", "80", {"friendly_name": "Auto Akku"}, {"share_display"})
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "labels_display": ["share_display"]}
    )
    await hass.async_block_till_done()


async def test_display_only(hass: HomeAssistant, display: None, hass_admin_user: Any) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    read = await api.async_call_tool(llm.ToolInput("get_state", {"entity_id": "sensor.auto_akku"}))
    assert read.data["entities"][0]["error"] == "not_released"  # never a value
    search = await api.async_call_tool(llm.ToolInput("get_state", {"search": "auto"}))
    assert search.data["entities"] == []
    assert {hit["entity_id"]: hit["level"] for hit in search.data["show_only"]} == {
        "device_tracker.auto": "display",
        "sensor.auto_akku": "display",
    }
    assert all("state" not in hit for hit in search.data["show_only"])
    shown = await api.async_call_tool(
        llm.ToolInput("show", {"kind": "map", "entity_ids": ["device_tracker.auto"], "hours": 6})
    )
    assert shown.data["show"] == [
        {"kind": "map", "entity_ids": ["device_tracker.auto"], "hours": 6}
    ]
    # A person with a "full" label stays locked: people need the display label itself.
    person = await api.async_call_tool(llm.ToolInput("show", {"entity_ids": ["person.alex"]}))
    assert person.data["error"] == "not_released" and person.data["skipped"] == ["person.alex"]


async def test_access_marker(hass: HomeAssistant, display: None, hass_admin_user: Any) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    search = await api.async_call_tool(llm.ToolInput("get_state", {"search": "tresor"}))
    assert search.data["no_access"] == 1  # a count only, never names or IDs
    marker = await api.async_call_tool(
        llm.ToolInput(
            "show", {"kind": "access", "entity_ids": ["switch.tresor", "light.flur_decke"]}
        )
    )
    assert marker.data["show"] == [
        {
            "kind": "access",
            "entity_ids": ["switch.tresor"],  # released ones are dropped
            "access": [{"entity_id": "switch.tresor", "level": "never", "needed": "full"}],
        }
    ]
    person = await api.async_call_tool(
        llm.ToolInput("show", {"kind": "access", "entity_ids": ["person.alex"], "level": "full"})
    )
    assert person.data["show"][0]["access"][0]["needed"] == "display"


async def test_release_from_card(
    hass: HomeAssistant,
    display: None,
    hass_ws_client: Any,
    hass_admin_user: Any,
    hass_read_only_access_token: str,
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "better_assist/access/get", "entity_id": "person.alex"})
    info = (await client.receive_json())["result"]
    assert info["level"] == "never" and info["levels"] == ["display", "never"]

    # Once: no label changes, readable for a few minutes.
    await client.send_json_auto_id(
        {
            "type": "better_assist/access/set",
            "entity_id": "light.ohne_label",
            "level": "full",
            "scope": "once",
        }
    )
    result = (await client.receive_json())["result"]
    assert result["level"] == "full" and "until" in result
    assert er.async_get(hass).async_get("light.ohne_label").labels == set()
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    read = await api.async_call_tool(llm.ToolInput("get_state", {"entity_id": "light.ohne_label"}))
    assert read.data["entities"][0]["state"] == "off"

    # Permanent: the label of the level replaces the other privacy labels.
    await client.send_json_auto_id(
        {
            "type": "better_assist/access/set",
            "entity_id": "switch.tresor",
            "level": "display",
            "scope": "permanent",
        }
    )
    result = (await client.receive_json())["result"]
    assert result["level"] == "display"
    assert er.async_get(hass).async_get("switch.tresor").labels == {"share_display"}

    # People never become readable.
    await client.send_json_auto_id(
        {
            "type": "better_assist/access/set",
            "entity_id": "person.alex",
            "level": "full",
            "scope": "permanent",
        }
    )
    assert (await client.receive_json())["error"]["code"] == "not_allowed"

    # Not for normal users.
    other = await hass_ws_client(hass, hass_read_only_access_token)
    await other.send_json_auto_id(
        {
            "type": "better_assist/access/set",
            "entity_id": "switch.tresor",
            "level": "full",
            "scope": "once",
        }
    )
    assert (await other.receive_json())["error"]["code"] == "unauthorized"


async def test_chat_history(
    hass: HomeAssistant,
    entry: Any,
    setup_integration: Any,
    hass_ws_client: Any,
    hass_read_only_access_token: str,
) -> None:
    hass.config_entries.async_update_entry(entry, options={**entry.options, "chat_messages": 10})
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "better_assist/history/save",
            "conversation": {
                "id": "c1",
                "messages": [
                    {"role": "user", "text": "Wie warm ist es?"},
                    {
                        "role": "assistant",
                        "text": "21 Grad.",
                        "cards": [
                            {
                                "kind": "history",
                                "entity_ids": ["sensor.flur_temperatur"],
                                "hours": 24,
                                "data": [1, 2, 3],
                            }
                        ],
                    },
                ],
            },
        }
    )
    saved = (await client.receive_json())["result"]
    assert saved["title"] == "Wie warm ist es?" and saved["count"] == 2
    for number in range(10):
        await client.send_json_auto_id(
            {
                "type": "better_assist/history/append",
                "conversation_id": "c2",
                "message": {"role": "user", "text": f"Frage {number}"},
            }
        )
        await client.receive_json()
    await client.send_json_auto_id({"type": "better_assist/history/list"})
    listed = (await client.receive_json())["result"]
    # One history per user (every ID maps to it); 12 messages, limit 10: oldest first.
    assert [conv["id"] for conv in listed["conversations"]] == ["verlauf"]
    await client.send_json_auto_id({"type": "better_assist/history/get", "conversation_id": "c2"})
    conv = (await client.receive_json())["result"]
    assert len(conv["messages"]) == 10

    other = await hass_ws_client(hass, hass_read_only_access_token)
    await other.send_json_auto_id({"type": "better_assist/history/list"})
    assert (await other.receive_json())["result"]["conversations"] == []


async def test_chat_history_keeps_card_references(
    hass: HomeAssistant, setup_integration: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "better_assist/history/append",
            "conversation_id": "c1",
            "message": {
                "role": "assistant",
                "text": "Hier",
                "cards": [{"kind": "state", "entity_ids": ["light.flur_decke"], "states": [1]}],
                "image": "data:image/jpeg;base64,AAAA",
            },
        }
    )
    await client.receive_json()
    await client.send_json_auto_id({"type": "better_assist/history/get", "conversation_id": "c1"})
    message = (await client.receive_json())["result"]["messages"][0]
    assert message["cards"] == [{"kind": "state", "entity_ids": ["light.flur_decke"]}]
    assert message["image"].startswith("data:image/jpeg")
    await client.send_json_auto_id(
        {
            "type": "better_assist/history/append",
            "conversation_id": "c1",
            "message": {"role": "user", "image": "https://example.com/x.jpg"},
        }
    )
    assert not (await client.receive_json())["success"]


async def test_lists(hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any) -> None:
    calls: list[ServiceCall] = []

    async def handler(call: ServiceCall) -> dict[str, Any] | None:
        calls.append(call)
        if call.service == "get_items":
            entity_id = call.data["entity_id"]
            entity_id = entity_id if isinstance(entity_id, str) else entity_id[0]
            return {entity_id: {"items": [{"summary": "Milch"}]}}
        return None

    for service in ("get_items", "add_item", "update_item", "remove_item"):
        hass.services.async_register(
            "todo",
            service,
            handler,
            supports_response=SupportsResponse.ONLY
            if service == "get_items"
            else SupportsResponse.NONE,
        )
    await _entity(hass, "todo.einkauf", "1", {"friendly_name": "Einkauf"}, {"share_full"})
    await _entity(hass, "todo.familie", "3", {"friendly_name": "Familie"}, {"share_coarse"})
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    assert "lists" in {tool.name for tool in api.tools}
    added = await api.async_call_tool(
        llm.ToolInput("lists", {"entity_id": "todo.familie", "action": "add", "item": ["Brot"]})
    )
    assert added.data["done"][0]["items"] == ["Brot"]
    items = await api.async_call_tool(
        llm.ToolInput("lists", {"entity_id": "todo.einkauf", "action": "items"})
    )
    assert items.data["items"] == ["Milch"]
    # The items are outside text: no more changes in this request (a new message may).
    stopped = await api.async_call_tool(
        llm.ToolInput("lists", {"entity_id": "todo.einkauf", "action": "add", "item": ["Eis"]})
    )
    assert stopped.error and stopped.data["error"] == "outside_text"
    secret = await api.async_call_tool(
        llm.ToolInput("lists", {"entity_id": "todo.familie", "action": "items"})
    )
    assert secret.error and secret.data["error"] == "coarse"
    hidden = await api.async_call_tool(
        llm.ToolInput("lists", {"entity_id": "todo.later", "action": "items"})
    )
    assert hidden.error and hidden.data["error"] == "not_released"
    assert [call.service for call in calls] == ["add_item", "get_items"]
