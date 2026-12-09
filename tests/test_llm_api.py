"""Tests for the registered LLM API (toolbox for other agents)."""

from __future__ import annotations

from typing import Any

from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import llm

from custom_components.better_assist.const import LLM_API_ID


def ctx(user_id: str | None) -> llm.LLMContext:
    return llm.LLMContext(
        platform="test",
        context=Context(user_id=user_id),
        language="de",
        assistant="conversation",
        device_id=None,
    )


async def test_api_registered_and_safe(
    hass: HomeAssistant,
    setup_integration: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
    hass_read_only_user: Any,
) -> None:
    assert LLM_API_ID in {api.id for api in llm.async_get_apis(hass)}
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    # No recorder, no lists and no searching player in this test: those tools are left out.
    names = [tool.name for tool in api.tools]
    assert names[:6] == ["get_state", "control", "weather", "watch", "remember_for_later", "show"]
    # administrators have the admin tools by default
    assert {"get_config", "propose_change", "diagnose"} <= set(names)
    assert all(tool.integration == "better_assist" for tool in api.tools)

    overview = await api.async_call_tool(llm.ToolInput("get_state", {}))
    text = overview.data["overview"]
    assert "light.flur_decke" in text and "switch.tresor" not in text and "person.alex" not in text

    found = await api.async_call_tool(
        llm.ToolInput(
            "get_state",
            {"entity_id": ["sensor.bad_co2", "light.ohne_label", "sensor.flur_temperatur"]},
        )
    )
    entities = found.data["entities"]
    assert entities[0] == {
        "entity_id": "sensor.bad_co2",
        "name": "Bad CO2",
        "state": "812",
        "area": "Badezimmer",
        "note": "coarse: state only",
    }
    assert entities[1] == {"entity_id": "light.ohne_label", "error": "not_released"}
    assert entities[2]["attributes"]["unit_of_measurement"] == "°C"

    search = await api.async_call_tool(llm.ToolInput("get_state", {"search": "bad"}))
    assert {e["entity_id"] for e in search.data["entities"]} >= {"light.bad_spiegel", "climate.bad"}

    denied = await api.async_call_tool(
        llm.ToolInput("control", {"entity_id": "switch.tresor", "action": "on"})
    )
    assert denied.error and denied.data["denied"][0]["reason"] == "not_released"
    bad_args = await api.async_call_tool(
        llm.ToolInput("control", {"entity_id": "light.flur_decke", "action": "explode"})
    )
    assert bad_args.error and bad_args.data["error"] == "invalid_arguments"

    guest = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_read_only_user.id))
    assert [tool.name for tool in guest.tools] == [
        "get_state",
        "control",
        "weather",
        "show",
        "card_help",
        "request_access",
        "offer_choices",
    ]
    result = await guest.async_call_tool(
        llm.ToolInput("control", {"entity_id": "climate.bad", "action": "set", "temperature": 25})
    )
    assert result.error and result.data["denied"][0]["reason"] == "role"
    ok = await guest.async_call_tool(
        llm.ToolInput("control", {"entity_id": "light.flur_decke", "action": "on"})
    )
    assert not ok.error and ok.data["done"][0]["state"] == "on"
    assert [(c.domain, c.service) for c in service_calls] == [("light", "turn_on")]


async def test_weather_and_history(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    weather = await api.async_call_tool(llm.ToolInput("weather", {"kind": "hourly"}))
    assert weather.data["hourly"][0]["condition"] == "cloudy"
    assert weather.data["hourly"][0]["precipitation_probability"] == 20
    summary = await api.async_call_tool(llm.ToolInput("weather", {}))
    assert "hourly" in summary.data or "daily" in summary.data
    # No recorder in this test: analyze is not offered at all.
    assert "analyze" not in {tool.name for tool in api.tools}


def test_summarize_history() -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from custom_components.better_assist.tools import summarize_history

    start = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
    end = start + timedelta(hours=10)
    numbers = [
        SimpleNamespace(last_changed=start + timedelta(hours=h), state=str(v))
        for h, v in ((0, 20), (2, 16), (5, 22), (9, "unavailable"))
    ]
    result = summarize_history(numbers, start, end, with_day=False)
    assert result["min"]["value"] == 16 and result["max"]["value"] == 22
    assert result["mean"] == round((20 * 2 + 16 * 3 + 22 * 5) / 10, 2)
    switches = [
        SimpleNamespace(last_changed=start + timedelta(hours=h), state=s)
        for h, s in ((0, "off"), (1, "on"), (4, "off"))
    ]
    result = summarize_history(switches, start, end, with_day=False)
    assert result["changes"] == 2
    assert result["time_in_state"] == {"off": "7h00m", "on": "3h00m"}
    assert summarize_history([], start, end, with_day=False) == {"note": "no data in this period"}


async def test_wrong_entity_id_gets_suggestions(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    """A guessed entity_id gets released look-alikes, never hidden ones."""
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    read = await api.async_call_tool(
        llm.ToolInput("get_state", {"entity_id": "light.bad_spiegel_badezimmer"})
    )
    entity = read.data["entities"][0]
    assert entity["error"] == "not_released"
    assert entity["did_you_mean"][0] == "light.bad_spiegel"

    control = await api.async_call_tool(
        llm.ToolInput("control", {"entity_id": "switch.tresor_tuer", "action": "on"})
    )
    assert "did_you_mean" not in control.data["denied"][0]  # tresor is not released


async def test_show_only_released(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    """show passes released entities to the chat UI and drops the rest."""
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    result = await api.async_call_tool(
        llm.ToolInput("show", {"entity_ids": ["sensor.bad_co2", "switch.tresor"]})
    )
    assert result.data == {
        "show": [{"entity_ids": ["sensor.bad_co2"], "kind": "state"}],
        "skipped": ["switch.tresor"],
    }
    history = await api.async_call_tool(
        llm.ToolInput("show", {"entity_ids": "sensor.flur_temperatur", "kind": "history"})
    )
    assert history.data["show"] == [
        {"entity_ids": ["sensor.flur_temperatur"], "kind": "history", "hours": 24}
    ]
