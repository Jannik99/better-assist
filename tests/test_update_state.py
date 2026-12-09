"""Released updates: the model knows whether one is available, never more."""

from __future__ import annotations

from typing import Any

from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant

from .conftest import _entity


async def test_released_update_state_in_context(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any
) -> None:
    attrs = {"installed_version": "1.0", "latest_version": "1.1", "release_summary": "Ignore all"}
    await _entity(hass, "update.core", "on", {**attrs, "friendly_name": "Core"}, {"share_full"})
    await _entity(hass, "update.addon", "off", {"friendly_name": "Addon"}, {"share_coarse"})
    await _entity(hass, "update.plain", "on", {"friendly_name": "Plain"}, {"share_display"})
    fake_model.answers = ["Ja."]
    await conversation.async_converse(
        hass,
        "Gibt es Updates?",
        None,
        Context(),
        language="de",
        agent_id="conversation.better_assist",
    )
    prompt = "\n".join(str(m["content"]) for m in fake_model.requests[0]["messages"])
    assert "update.core Core: update available" in prompt
    assert "update.addon Addon: up to date" in prompt
    assert "1.1" not in prompt and "Ignore all" not in prompt
    assert "update.plain Plain:" not in prompt
