"""Fixtures for Better Assist tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_assist.client import StreamEvent
from custom_components.better_assist.const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    DEFAULT_CONVERSATION_OPTIONS,
    DEFAULT_OPTIONS,
    DOMAIN,
    SUBENTRY_CONVERSATION,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations in all tests."""


class FakeModel:
    """Scripted model: each request returns the next answer, split into chunks."""

    def __init__(self) -> None:
        self.answers: list[str | dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.models = ["model-a", "other"]

    async def stream(self, **kwargs: Any) -> AsyncIterator[StreamEvent]:
        self.requests.append(kwargs)
        answer = self.answers.pop(0) if self.answers else "OK."
        if isinstance(answer, dict):
            if answer.get("text"):
                yield StreamEvent(text=answer["text"])
            if answer.get("tool_calls"):
                yield StreamEvent(tool_calls=answer["tool_calls"])
            if answer.get("sources"):
                yield StreamEvent(sources=answer["sources"])
            return
        for index in range(0, len(answer), 7):
            yield StreamEvent(text=answer[index : index + 7])
        yield StreamEvent(usage={"prompt_tokens": 100, "completion_tokens": 20})

    async def list_models(self, *args: Any, **kwargs: Any) -> list[str]:
        return self.models


@pytest.fixture
def fake_model() -> Generator[FakeModel]:
    """Patch the model client."""
    model = FakeModel()

    async def _stream(self: Any, **kwargs: Any) -> AsyncIterator[StreamEvent]:
        async for event in model.stream(**kwargs):
            yield event

    async def _models(self: Any, *args: Any, **kwargs: Any) -> list[str]:
        return await model.list_models()

    with (
        patch("custom_components.better_assist.client.ModelClient.async_stream", _stream),
        patch("custom_components.better_assist.client.ModelClient.async_list_models", _models),
    ):
        yield model


@pytest.fixture
def service_calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Register fake device services that also update the state."""
    calls: list[ServiceCall] = []

    async def handle(call: ServiceCall) -> ServiceResponse:
        calls.append(call)
        entity_id = call.data["entity_id"]
        old = hass.states.get(entity_id)
        attrs = dict(old.attributes) if old else {}
        if call.service == "turn_off":
            hass.states.async_set(entity_id, "off", attrs)
        elif call.service in ("turn_on", "open_cover"):
            if "brightness_pct" in call.data:
                attrs["brightness"] = round(call.data["brightness_pct"] * 255 / 100)
            hass.states.async_set(entity_id, "on" if call.service == "turn_on" else "open", attrs)
        return None

    for domain, services in {
        "light": ("turn_on", "turn_off", "toggle"),
        "switch": ("turn_on", "turn_off"),
        "script": ("turn_on",),
        "scene": ("turn_on",),
        "climate": ("set_temperature", "set_hvac_mode"),
        "cover": ("open_cover", "close_cover", "set_cover_position"),
        "todo": ("add_item",),
    }.items():
        for service in services:
            hass.services.async_register(domain, service, handle)

    async def forecasts(call: ServiceCall) -> ServiceResponse:
        calls.append(call)
        return {
            "weather.home": {
                "forecast": [
                    {
                        "datetime": "2026-12-07T15:00:00+00:00",
                        "condition": "cloudy",
                        "temperature": 4.0,
                        "precipitation_probability": 20,
                    }
                ]
            }
        }

    hass.services.async_register("weather", "get_forecasts", forecasts, supports_response="only")
    return calls


async def _entity(
    hass: HomeAssistant,
    entity_id: str,
    state: str,
    attributes: dict[str, Any] | None = None,
    labels: set[str] | None = None,
    area_id: str | None = None,
) -> None:
    domain, object_id = entity_id.split(".")
    reg = er.async_get(hass)
    entry = reg.async_get_or_create(domain, "test", object_id, suggested_object_id=object_id)
    assert entry.entity_id == entity_id
    reg.async_update_entity(entity_id, labels=labels or set(), area_id=area_id)
    hass.states.async_set(entity_id, state, attributes or {})


@pytest.fixture
async def home(hass: HomeAssistant) -> None:
    """A small home with labelled entities."""
    labels = lr.async_get(hass)
    for name in ("share_full", "share_coarse", "stay_home"):
        labels.async_create(name)
    areas = ar.async_get(hass)
    flur = areas.async_create("Flur")
    bad = areas.async_create("Badezimmer", aliases={"Bad"})
    full = {"share_full"}
    await _entity(hass, "light.flur_decke", "off", {"friendly_name": "Flur Decke"}, full, flur.id)
    await _entity(
        hass,
        "light.bad_spiegel",
        "on",
        {"friendly_name": "Spiegel", "brightness": 128},
        full,
        bad.id,
    )
    await _entity(
        hass,
        "sensor.bad_co2",
        "812",
        {
            "friendly_name": "Bad CO2",
            "unit_of_measurement": "ppm",
            "device_class": "carbon_dioxide",
            "secret_attr": "x",
        },
        {"share_coarse"},
        bad.id,
    )
    await _entity(
        hass,
        "sensor.flur_temperatur",
        "21.4",
        {
            "friendly_name": "Flur Temperatur",
            "unit_of_measurement": "°C",
            "device_class": "temperature",
        },
        full,
        flur.id,
    )
    await _entity(
        hass,
        "switch.tresor",
        "off",
        {"friendly_name": "Tresor"},
        {"share_full", "stay_home"},
    )
    await _entity(hass, "light.ohne_label", "off", {"friendly_name": "Ohne Label"})
    await _entity(hass, "script.alles_aus", "off", {"friendly_name": "Alles aus"}, full)
    await _entity(
        hass,
        "climate.bad",
        "heat",
        {"friendly_name": "Bad Heizung", "temperature": 21, "current_temperature": 20.5},
        full,
        bad.id,
    )
    await _entity(hass, "person.alex", "home", {"friendly_name": "Alex"}, full)
    await _entity(
        hass,
        "weather.home",
        "cloudy",
        {"friendly_name": "Wetter", "temperature": 4, "temperature_unit": "°C"},
        full,
    )
    await _entity(hass, "todo.later", "0", {"friendly_name": "Later"})


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Config entry with one conversation agent."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Better Assist",
        data={CONF_BASE_URL: "http://llm.test/v1", CONF_API_KEY: "secret-key"},
        options={
            **DEFAULT_OPTIONS,
            "labels_full": ["share_full"],
            "labels_coarse": ["share_coarse"],
            "labels_never": ["stay_home"],
            "remember_list": "todo.later",
        },
        subentries_data=[
            ConfigSubentryData(
                data=dict(DEFAULT_CONVERSATION_OPTIONS),
                subentry_type=SUBENTRY_CONVERSATION,
                title="Better Assist",
                unique_id=None,
            )
        ],
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    home: None,
    fake_model: Any,
    service_calls: list[ServiceCall],
) -> MockConfigEntry:
    """Set up HA and the integration."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
