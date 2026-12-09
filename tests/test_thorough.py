"""Thinking agents and the chat's "Thorough" button."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.better_assist.client import ModelClient
from custom_components.better_assist.const import DOMAIN

from .test_conversation import ask

ANSWER = {"choices": [{"message": {"role": "assistant", "content": "Hallo."}}]}


async def _body(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, **kwargs: Any) -> dict:
    aioclient_mock.clear_requests()
    aioclient_mock.post("http://llm.test/v1/chat/completions", json=ANSWER)
    client = ModelClient(hass, "http://llm.test/v1", None)
    texts = [
        event.text
        async for event in client.async_stream(
            model="lumo-max", messages=[{"role": "user", "content": "Hi"}], stream=False, **kwargs
        )
        if event.text
    ]
    assert texts == ["Hallo."]
    return aioclient_mock.mock_calls[-1][2]


async def test_reasoning_effort_only_when_thinking(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    assert (await _body(hass, aioclient_mock, thinking=True))["reasoning_effort"] == "high"
    # Without thinking nothing extra is sent: any OpenAI-compatible server keeps its default.
    assert "reasoning_effort" not in await _body(hass, aioclient_mock)


def _subentry(hass: HomeAssistant) -> tuple[Any, Any]:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    return entry, next(iter(entry.subentries.values()))


async def test_agent_option_thinking(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any
) -> None:
    await ask(hass, "Hallo", None)
    assert fake_model.requests[-1]["thinking"] is False
    entry, subentry = _subentry(hass)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, "thinking": True}
    )
    await hass.async_block_till_done()
    await ask(hass, "Hallo", None)
    assert fake_model.requests[-1]["thinking"] is True


async def test_ui_names_thorough_agent(
    hass: HomeAssistant, setup_integration: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "better_assist/ui"})
    agent = (await client.receive_json())["result"]["agents"][0]
    assert agent["thinking"] is False and agent["thorough_agent"] is None

    entry, subentry = _subentry(hass)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, "thorough_agent": "conversation.toni_grundlich"}
    )
    await hass.async_block_till_done()
    await client.send_json_auto_id({"type": "better_assist/ui"})
    agent = (await client.receive_json())["result"]["agents"][0]
    assert agent["thorough_agent"] == "conversation.toni_grundlich"
