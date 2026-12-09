"""Chat interface for chat screens: chat/send and ui."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant, ServiceCall
import pytest

from custom_components.better_assist.chat import async_setup_frontend

from .test_conversation import block


async def test_chat_send_cards_history_activity(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_ws_client: Any,
) -> None:
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "light.flur_decke", "action": "on"},
            {"tool": "show", "entity_ids": ["light.flur_decke"]},
        )
        + "Das Flurlicht ist an."
    ]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "better_assist/chat/send", "text": "Flurlicht an", "language": "de"}
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    result = msg["result"]
    assert result["text"] == "Das Flurlicht ist an."
    assert result["agent_id"] == "conversation.better_assist"
    assert [item["entity_id"] for item in result["done"]] == ["light.flur_decke"]
    assert result["cards"] and result["cards"][0]["entity_ids"] == ["light.flur_decke"]
    assert result["confirm"] is None
    assert result["activity"]["version"] == 1

    await client.send_json_auto_id(
        {"type": "better_assist/history/get", "conversation_id": result["conversation_id"]}
    )
    msg = await client.receive_json()
    conv = msg["result"].get("conversation", msg["result"])
    roles = [message["role"] for message in conv["messages"]]
    assert roles == ["user", "assistant"]
    assert conv["messages"][1]["cards"][0]["entity_ids"] == ["light.flur_decke"]


async def test_chat_send_question(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_ws_client: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 27})
    ]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "better_assist/chat/send", "text": "Bad auf 27 Grad", "language": "de"}
    )
    result = (await client.receive_json())["result"]
    assert result["confirm"]["reasons"] == ["temperature"]
    assert not [c for c in service_calls if c.domain == "climate"]


async def test_ui_texts(hass: HomeAssistant, setup_integration: Any, hass_ws_client: Any) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "better_assist/ui", "language": "de"})
    result = (await client.receive_json())["result"]
    assert result["view"] == "builtin"
    assert result["agents"][0]["agent_id"] == "conversation.better_assist"
    assert result["texts"]["run"] == "Ausführen"
    await client.send_json_auto_id({"type": "better_assist/ui", "language": "fr"})
    assert (await client.receive_json())["result"]["texts"]["run"] == "Run"


async def test_frontend_registration(hass: HomeAssistant, setup_integration: Any) -> None:
    hass.config.components.add("frontend")
    with (
        patch(
            "custom_components.better_assist.chat.frontend.async_register_built_in_panel"
        ) as panel,
        patch("custom_components.better_assist.chat.frontend.add_extra_js_url") as extra,
    ):
        await async_setup_frontend(hass, {})
        assert panel.call_args.kwargs["frontend_url_path"] == "better-assist"
        assert panel.call_args.kwargs["require_admin"] is False
        assert "better-assist-bar.js" in extra.call_args.args[1]
        panel.reset_mock()
        extra.reset_mock()
        await async_setup_frontend(hass, {"chat_view": "off", "dashboard_cards": False})
        assert not panel.called and not extra.called


async def test_chat_send_keeps_history_id(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    """An expired conversation gets a new ID from HA; the history stays the user's one."""
    from homeassistant.util.ulid import ulid_now

    old = ulid_now()  # a ULID HA does not know (any more)
    fake_model.answers = ["Hallo."]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "better_assist/chat/send", "text": "Hallo", "conversation_id": old}
    )
    result = (await client.receive_json())["result"]
    assert result["conversation_id"] != old
    assert result["history_id"] == "verlauf"
    await client.send_json_auto_id({"type": "better_assist/history/list"})
    ids = [conv["id"] for conv in (await client.receive_json())["result"]["conversations"]]
    assert ids == ["verlauf"]
    await client.send_json_auto_id({"type": "better_assist/activity", "conversation_id": "verlauf"})
    assert (await client.receive_json())["result"]["records"]


@pytest.mark.parametrize(
    ("old", "view"),
    [
        ({"sidebar": False}, "off"),
        ({"sidebar": True, "chat_view": "card"}, "card"),
        ({}, "builtin"),
    ],
)
async def test_migrate_sidebar_switch(hass: HomeAssistant, old: dict[str, Any], view: str) -> None:
    """The old sidebar switch becomes the chat page choice."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.better_assist.const import CONF_BASE_URL, DEFAULT_OPTIONS, DOMAIN

    options = {key: value for key, value in DEFAULT_OPTIONS.items() if key != "chat_view"}
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_BASE_URL: "http://llm.test/v1"}, options={**options, **old}
    )
    entry.add_to_hass(hass)
    from custom_components.better_assist import async_migrate_entry

    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 5
    assert "sidebar" not in entry.options
    assert {**DEFAULT_OPTIONS, **entry.options}["chat_view"] == view


@pytest.mark.parametrize(
    ("old", "expected"),
    [
        # old defaults plus an own addition: new defaults added, the addition stays
        (["*old*", "custom:pebble-*"], {"button", "custom:pebble-*", "tile"}),
        # a narrowed list stays as it is
        (["tile"], {"tile"}),
    ],
)
async def test_migrate_card_types(hass: HomeAssistant, old: list[str], expected: set[str]) -> None:
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.better_assist import async_migrate_entry
    from custom_components.better_assist.const import (
        CONF_BASE_URL,
        DOMAIN,
        OLD_DEFAULT_CARD_TYPES,
    )

    types = [*OLD_DEFAULT_CARD_TYPES, *old[1:]] if old[0] == "*old*" else old
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_BASE_URL: "http://llm.test/v1"},
        options={"card_types": types},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert expected <= set(entry.options["card_types"])
    if old == ["tile"]:
        assert entry.options["card_types"] == ["tile"]


async def test_migrate_removes_sections_and_watches(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """1.4: planned sections and tasks for later leave no options and no stores."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.better_assist import async_migrate_entry
    from custom_components.better_assist.const import CONF_BASE_URL, DEFAULT_OPTIONS, DOMAIN

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_BASE_URL: "http://llm.test/v1"},
        options={**DEFAULT_OPTIONS, "plan_sections": True, "plan_user": "u1"},
        minor_version=3,
    )
    entry.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.sections"] = {"version": 1, "key": "x", "data": {"plans": {}}}
    hass_storage[f"{DOMAIN}.{entry.entry_id}.watches"] = {
        "version": 1,
        "key": "x",
        "data": {"watches": [{"title": "Wäsche fertig"}]},
    }
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 5
    assert "plan_sections" not in entry.options and "plan_user" not in entry.options
    assert f"{DOMAIN}.sections" not in hass_storage
    assert f"{DOMAIN}.{entry.entry_id}.watches" not in hass_storage
    assert "Wäsche fertig" in caplog.text


async def test_migrate_history_defaults(hass: HomeAssistant) -> None:
    """1.5: 10 earlier messages from 12 hours, 1000 kept; own values stay."""
    from homeassistant.config_entries import ConfigSubentryData
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.better_assist import async_migrate_entry
    from custom_components.better_assist.const import (
        CONF_BASE_URL,
        DEFAULT_OPTIONS,
        DOMAIN,
        SUBENTRY_CONVERSATION,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_BASE_URL: "http://llm.test/v1"},
        options={**DEFAULT_OPTIONS, "chat_messages": 300},
        minor_version=4,
        subentries_data=[
            ConfigSubentryData(
                data={"history_messages": 6},
                subentry_type=SUBENTRY_CONVERSATION,
                title="Robin",
                unique_id=None,
            ),
            ConfigSubentryData(
                data={"history_messages": 4, "history_hours": 3},
                subentry_type=SUBENTRY_CONVERSATION,
                title="Eigen",
                unique_id=None,
            ),
        ],
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 5
    assert entry.options["chat_messages"] == 1000
    data = {sub.title: dict(sub.data) for sub in entry.subentries.values()}
    assert data["Robin"] == {"history_messages": 10, "history_hours": 12}
    assert data["Eigen"] == {"history_messages": 4, "history_hours": 3}
