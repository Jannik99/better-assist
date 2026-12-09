"""Tests for the config flow, options flow and agent subentries."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
import pytest

from custom_components.better_assist.client import ModelAuthError, ModelError
from custom_components.better_assist.const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_GUEST_USERS,
    CONF_MODE,
    CONF_MODEL,
    CONF_REMEMBER_LIST,
    CONF_ROLE_USER,
    DOMAIN,
    LEVEL_READ,
    MODE_TOOLS,
    SUBENTRY_CONVERSATION,
)


@pytest.fixture(autouse=True)
async def deps(hass: HomeAssistant) -> None:
    """Set up the core integrations the config flow depends on."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})


async def test_user_flow(
    hass: HomeAssistant, fake_model: Any, home: None, hass_owner_user: Any
) -> None:
    guest = await hass.auth.async_create_user("Gast", group_ids=["system-users"])
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: "http://llm.test/v1/", CONF_API_KEY: "k"}
    )
    assert result["step_id"] == "agent"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_MODEL: ""})
    assert result["errors"] == {"base": "no_model"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL: "other", "prompt": "Du bist Robin."}
    )
    assert result["step_id"] == "privacy"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"create_labels": False}
    )
    assert result["errors"] == {"base": "no_labels"}
    with patch("custom_components.better_assist.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"create_labels": True, "labels_never": ["stay_home"]},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data == {CONF_BASE_URL: "http://llm.test/v1", CONF_API_KEY: "k"}
    assert entry.options["labels_full"] == ["assistant_full_access"]
    assert entry.options["labels_coarse"] == ["assistant_coarse_only"]
    assert entry.options["labels_never"] == ["assistant_never", "stay_home"]
    assert CONF_REMEMBER_LIST not in entry.options  # nothing home-specific by default
    assert entry.options[CONF_GUEST_USERS] == [guest.id]
    subentry = next(iter(entry.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_CONVERSATION
    assert subentry.data[CONF_MODEL] == "other"
    assert subentry.data["prompt"] == "Du bist Robin."


async def test_user_flow_errors(hass: HomeAssistant, fake_model: Any) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    for error, key in (
        (ModelError("x"), "cannot_connect"),
        (ModelAuthError("x"), "invalid_auth"),
        (RuntimeError("x"), "unknown"),
    ):
        with patch(
            "custom_components.better_assist.client.ModelClient.async_list_models",
            side_effect=error,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_BASE_URL: "http://x/v1"}
            )
        assert result["errors"] == {"base": key}


async def test_endpoint_without_models(hass: HomeAssistant) -> None:
    err = ModelError(
        translation_domain=DOMAIN,
        translation_key="model_error",
        translation_placeholders={"status": "404", "error": ""},
    )
    with (
        patch(
            "custom_components.better_assist.client.ModelClient.async_list_models", side_effect=err
        ),
        patch("custom_components.better_assist.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_BASE_URL: "http://x/v1"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_MODEL: "my-model"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"create_labels": True}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure(hass: HomeAssistant, setup_integration: Any) -> None:
    entry = setup_integration
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: "http://neu.test/v1", CONF_API_KEY: "neu"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] == "http://neu.test/v1"


async def test_options_flow(hass: HomeAssistant, setup_integration: Any) -> None:
    entry = setup_integration
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    bad = {**entry.options, "labels_full": [], "labels_coarse": []}
    result = await hass.config_entries.options.async_configure(result["flow_id"], bad)
    assert result["errors"] == {"base": "no_labels"}
    new = {**entry.options, CONF_ROLE_USER: LEVEL_READ, "tools": ["get_state", "control"]}
    result = await hass.config_entries.options.async_configure(result["flow_id"], new)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.policy.role_user == LEVEL_READ
    assert entry.runtime_data.policy.tools("admin") == (
        "get_state",
        "control",
        "show",
        "card_help",
        "request_access",
        "offer_choices",
    )


async def test_subentry_add_and_reconfigure(hass: HomeAssistant, setup_integration: Any) -> None:
    entry = setup_integration
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_CONVERSATION), context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    schema_keys = {str(key) for key in result["data_schema"].schema}
    assert {"name", "model", "prompt", "mode", "max_rounds"} <= schema_keys
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Robin schnell",
            CONF_MODEL: "other",
            "prompt": "Du bist Robin.",
            CONF_MODE: MODE_TOOLS,
            "room_context": True,
            "max_rounds": 2,
            "history_messages": 4,
            "history_hours": 12,
            "stream": True,
            "thinking": True,
            "timeout": 30,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert len(entry.subentries) == 2
    assert hass.states.get("conversation.robin_schnell") is not None

    subentry = next(s for s in entry.subentries.values() if s.title == "Robin schnell")
    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "model-a",
            "prompt": "Du bist Robin.",
            CONF_MODE: MODE_TOOLS,
            "room_context": False,
            "max_rounds": 1,
            "history_messages": 0,
            "history_hours": 6,
            "stream": False,
            "thinking": False,
            "thorough_agent": "conversation.better_assist",
            "timeout": 30,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    data = entry.subentries[subentry.subentry_id].data
    assert data[CONF_MODEL] == "model-a"
    assert data["thinking"] is False
    assert data["thorough_agent"] == "conversation.better_assist"

    # An emptied field removes the thorough agent again.
    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**{k: v for k, v in data.items() if k != "thorough_agent"}}
    )
    assert result["type"] is FlowResultType.ABORT
    assert "thorough_agent" not in entry.subentries[subentry.subentry_id].data


async def test_options_create_missing_labels(hass: HomeAssistant, setup_integration: Any) -> None:
    """Only levels without a label get a new recommended label."""
    from custom_components.better_assist.const import CONF_LABELS_DISPLAY, CONF_LABELS_FULL

    entry = setup_integration
    full = list(entry.options[CONF_LABELS_FULL])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**entry.options, CONF_LABELS_DISPLAY: [], "create_labels": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_LABELS_FULL] == full
    assert entry.options[CONF_LABELS_DISPLAY]


async def test_subentry_without_models_and_unloaded(
    hass: HomeAssistant, setup_integration: Any
) -> None:
    entry = setup_integration
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_MODEL: "my-model"}
    )
    await hass.async_block_till_done()
    with patch(
        "custom_components.better_assist.client.ModelClient.async_list_models",
        side_effect=ModelError("down"),
    ):
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    assert result["type"] is FlowResultType.FORM
    # The current model stays selectable although the server lists none.
    model_field = next(k for k in result["data_schema"].schema if str(k) == CONF_MODEL)
    options = result["data_schema"].schema[model_field].config["options"]
    assert options == ["my-model"]

    await hass.config_entries.async_unload(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_CONVERSATION), context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
