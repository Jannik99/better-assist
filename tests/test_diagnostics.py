"""Diagnostics test."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.better_assist.diagnostics import async_get_config_entry_diagnostics


async def test_diagnostics(hass: HomeAssistant, setup_integration: Any) -> None:
    data = await async_get_config_entry_diagnostics(hass, setup_integration)
    assert data["data"]["api_key"] == "**REDACTED**"
    assert data["released_entities"] == {"full": 6, "coarse": 1, "display": 0}
    assert data["subentries"][0]["type"] == "conversation"


async def test_unload(hass: HomeAssistant, setup_integration: Any) -> None:
    from homeassistant.helpers import llm

    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    assert "better_assist" not in {api.id for api in llm.async_get_apis(hass)}
