"""End-to-end tests of the fast agent (mocked model)."""

from __future__ import annotations

from typing import Any

from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    intent,
    issue_registry as ir,
)
import pytest

from custom_components.better_assist.const import CONF_MAX_ROUNDS, CONF_MODE, MODE_TOOLS

AGENT = "conversation.better_assist"


def block(*actions: dict[str, Any], more: bool = False) -> str:
    import json

    return "```aktionen\n" + json.dumps({"aktionen": list(actions), "weiter": more}) + "\n```\n"


async def ask(
    hass: HomeAssistant, text: str, user_id: str | None, conversation_id: str | None = None
) -> conversation.ConversationResult:
    return await conversation.async_converse(
        hass, text, conversation_id, Context(user_id=user_id), language="de", agent_id=AGENT
    )


async def test_agent_registered(hass: HomeAssistant, setup_integration: Any) -> None:
    state = hass.states.get(AGENT)
    assert state is not None
    entity = er.async_get(hass).async_get(AGENT)
    assert entity is not None


async def test_switch_in_one_request(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "light.flur_decke", "action": "on", "brightness": 50}
        )
        + "Das Flurlicht ist an."
    ]
    result = await ask(hass, "Mach das Licht im Flur an", hass_admin_user.id)
    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Das Flurlicht ist an."
    assert len(fake_model.requests) == 1
    assert [(c.domain, c.service, c.data.get("brightness_pct")) for c in service_calls] == [
        ("light", "turn_on", 50)
    ]
    assert hass.states.get("light.flur_decke").state == "on"
    # Context: room filter, coarse without attributes, never-entities and people missing
    prompt = fake_model.requests[0]["messages"][-1]["content"]
    assert "light.flur_decke Decke = off" in prompt
    assert "Named area: Flur" in prompt
    assert "light.bad_spiegel" not in prompt
    assert "switch.tresor" not in prompt and "person.alex" not in prompt
    # The chat log has the tool call and its result (for chat_log_delta consumers)
    turns = setup_integration.runtime_data.turns
    assert turns[-1]["requests"] == 1 and turns[-1]["tools"] == ["control"]


async def test_context_coarse_and_full(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Im Bad sind es 812 ppm."]
    await ask(hass, "Wie ist die Luft im Bad?", hass_admin_user.id)
    prompt = fake_model.requests[0]["messages"][-1]["content"]
    # coarse: no unit, no attributes, marked so the model does not ask for history
    assert "sensor.bad_co2 Bad CO2 = 812 (coarse)\n" in prompt + "\n"
    assert "light.bad_spiegel Spiegel = on 50%" in prompt
    assert "climate.bad Bad Heizung = heat Soll 21 Ist 20.5" in prompt
    assert "light.ohne_label" not in prompt


async def test_denied_actions_are_reported(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "switch.tresor", "action": "on"},
            {"tool": "control", "entity_id": "light.ohne_label", "action": "on"},
        )
        + "Erledigt."
    ]
    result = await ask(hass, "Schalte Tresor und Ohne Label ein", hass_admin_user.id)
    assert service_calls == []
    speech = result.response.speech["plain"]["speech"]
    # Everything was refused: the model's "Erledigt." is not shown.
    assert speech.startswith("Nicht ausgeführt: switch.tresor (nicht freigegeben)")
    assert "light.ohne_label (nicht freigegeben)" in speech


async def test_normal_user_everyday_only(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_owner_user: Any,
) -> None:
    user = await hass.auth.async_create_user("Normal", group_ids=["system-users"])
    assert not user.is_admin
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "script.alles_aus", "action": "on"},
            {"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 22},
            {"tool": "remember_for_later", "title": "x"},
        )
        + "Okay."
    ]
    result = await ask(hass, "Starte alles aus und Bad auf 22 Grad", user.id)
    assert [(c.domain, c.service) for c in service_calls] == [("climate", "set_temperature")]
    speech = result.response.speech["plain"]["speech"]
    assert "Alles aus (für dich nicht erlaubt)" in speech
    assert "remember_for_later (nicht verfügbar)" in speech
    # The prompt only offers everyday tools
    system = fake_model.requests[0]["messages"][0]["content"]
    assert (
        "remember_for_later" not in system
        and "script" not in system.split("You may only control:")[1].split("\n")[0]
    )


async def test_guest_cannot_heat(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_read_only_user: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 25})
        + "Okay."
    ]
    await ask(hass, "Bad auf 25 Grad", hass_read_only_user.id)
    assert service_calls == []


async def test_admin_script_and_remember(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "script.alles_aus", "action": "on"},
            {"tool": "remember_for_later", "title": "Karte bauen", "details": "Details"},
        )
        + "Mache ich."
    ]
    await ask(hass, "Alles aus und merk dir die Karte", hass_admin_user.id)
    assert [(c.domain, c.service) for c in service_calls] == [
        ("script", "turn_on"),
        ("todo", "add_item"),
    ]
    assert service_calls[1].data["item"] == "Karte bauen"


async def test_second_round_only_for_data(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "weather", "kind": "hourly"}, more=True),
        "Um 16 Uhr sind es 4 Grad und bewölkt.",
    ]
    result = await ask(hass, "Wie wird das Wetter?", hass_admin_user.id)
    assert len(fake_model.requests) == 2
    followup = fake_model.requests[1]["messages"][-1]["content"]
    assert "weather" in followup and "cloudy" in followup
    assert "last lookup" in followup  # with 2 rounds the second one must answer
    assert result.response.speech["plain"]["speech"] == "Um 16 Uhr sind es 4 Grad und bewölkt."


async def test_max_rounds_one_never_asks_twice(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    entry = setup_integration
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_MAX_ROUNDS: 1}
    )
    await hass.async_block_till_done()
    fake_model.answers = [block({"tool": "get_state", "search": "temperatur"}, more=True)]
    result = await ask(hass, "Temperatur?", hass_admin_user.id)
    assert len(fake_model.requests) == 1
    assert result.response.speech["plain"]["speech"]


async def test_history_tool_needs_full(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    hass.config.components.add("recorder")
    fake_model.answers = [
        block({"tool": "analyze", "entity_id": "sensor.bad_co2"}, more=True),
        "Dazu habe ich keine Daten.",
    ]
    await ask(hass, "CO2 heute Nacht?", hass_admin_user.id)
    assert "not_released" in fake_model.requests[1]["messages"][-1]["content"]


async def test_conversation_history(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Hallo!", "Du hast Hallo gesagt."]
    first = await ask(hass, "Hallo", hass_admin_user.id)
    await ask(hass, "Was habe ich gesagt?", hass_admin_user.id, first.conversation_id)
    messages = fake_model.requests[1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "Hallo"  # earlier turns without the home context


async def test_model_error(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    from custom_components.better_assist.client import ModelError

    async def broken(**kwargs: Any):
        raise ModelError("boom")
        yield  # pragma: no cover

    fake_model.stream = broken
    result = await ask(hass, "Hallo", hass_admin_user.id)
    assert result.response.response_type == intent.IntentResponseType.ERROR
    issues = ir.async_get(hass)
    assert issues.async_get_issue("better_assist", "model_unreachable") is not None
    fake_model.stream = type(fake_model).stream.__get__(fake_model)
    fake_model.answers = ["Wieder da."]
    await ask(hass, "Hallo", hass_admin_user.id)
    assert issues.async_get_issue("better_assist", "model_unreachable") is None


async def test_english_prompt(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Fine."]
    await conversation.async_converse(
        hass,
        "Turn on the hallway light",
        None,
        Context(user_id=hass_admin_user.id),
        language="en",
        agent_id=AGENT,
    )
    system = fake_model.requests[0]["messages"][0]["content"]
    assert '"more": false' in system and "Werkzeuge" not in system
    assert "<home>" in fake_model.requests[0]["messages"][-1]["content"]


async def test_no_entities_issue(hass: HomeAssistant, entry: Any, fake_model: Any) -> None:
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue("better_assist", "no_entities_released")


async def test_no_user_level(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, service_calls: list[ServiceCall]
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "light.flur_decke", "action": "on"}) + "An."
    ]
    await ask(hass, "Licht Flur an", None)
    assert len(service_calls) == 1  # default: requests without a user get everyday control


async def test_native_tools_mode(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    entry = setup_integration
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_MODE: MODE_TOOLS}
    )
    await hass.async_block_till_done()
    fake_model.answers = [
        {
            "tool_calls": [
                {
                    "id": "call_1",
                    "name": "control",
                    "arguments": '{"entity_id": "light.flur_decke", "action": "on"}',
                }
            ]
        },
    ]
    result = await ask(hass, "Flurlicht an", hass_admin_user.id)
    assert len(fake_model.requests) == 1  # actions only: no second request
    assert fake_model.requests[0]["tools"]
    assert result.response.speech["plain"]["speech"] == "Erledigt: Flur Decke."
    assert len(service_calls) == 1

    fake_model.answers = [
        {
            "tool_calls": [
                {"id": "call_2", "name": "get_state", "arguments": '{"search": "temperatur"}'}
            ]
        },
        "Im Flur sind es 21,4 Grad.",
    ]
    result = await ask(hass, "Wie warm ist es?", hass_admin_user.id)
    assert len(fake_model.requests) == 3
    assert fake_model.requests[2]["messages"][-1]["role"] == "tool"
    assert result.response.speech["plain"]["speech"] == "Im Flur sind es 21,4 Grad."


@pytest.mark.parametrize("text", ["Mach im Bad das Licht aus", "Badezimmer Licht aus"])
async def test_area_alias_and_prefix(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any, text: str
) -> None:
    fake_model.answers = ["Okay."]
    await ask(hass, text, hass_admin_user.id)
    prompt = fake_model.requests[0]["messages"][-1]["content"]
    assert "Named area: Badezimmer" in prompt
    assert "light.flur_decke" not in prompt


async def test_follow_up_keeps_room(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    """A follow-up without a room keeps the room of the previous question."""
    fake_model.answers = ["Der Spiegel ist an.", "Halb hell."]
    first = await ask(hass, "Was ist im Bad an?", hass_admin_user.id)
    await ask(hass, "Und wie hell?", hass_admin_user.id, first.conversation_id)
    prompt = fake_model.requests[1]["messages"][-1]["content"]
    assert "Named area: Badezimmer" in prompt
    assert "light.flur_decke" not in prompt


async def test_short_words_do_not_name_rooms(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    """ "ein" must not pick the area with the alias "Eingang"."""
    areas = ar.async_get(hass)
    flur = areas.async_get_area_by_name("Flur")
    areas.async_update(flur.id, aliases={"Eingang"})
    fake_model.answers = ["Okay."]
    await ask(hass, "Schalte den Spiegel ein", hass_admin_user.id)
    prompt = fake_model.requests[0]["messages"][-1]["content"]
    assert "Named area" not in prompt
    assert "light.bad_spiegel" in prompt


async def test_partly_refused_keeps_text(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "light.flur_decke", "action": "on"},
            {"tool": "control", "entity_id": "switch.tresor", "action": "on"},
        )
        + "Flur ist an."
    ]
    result = await ask(hass, "Flur und Tresor an", hass_admin_user.id)
    assert len(service_calls) == 1
    speech = result.response.speech["plain"]["speech"]
    assert speech == "Flur ist an. Nicht ausgeführt: switch.tresor (nicht freigegeben)."


async def test_read_answer_with_show(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    """A snapshot answer with "show" needs one request and keeps the model text."""
    fake_model.answers = [
        '```aktionen\n{"show": ["sensor.flur_temperatur"], "weiter": false}\n```\n'
        "Im Flur sind es 21,4 Grad."
    ]
    result = await ask(hass, "Wie warm ist es im Flur?", hass_admin_user.id)
    assert len(fake_model.requests) == 1
    assert result.response.speech["plain"]["speech"] == "Im Flur sind es 21,4 Grad."


async def test_claimed_lookup_without_tool_gets_a_note(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Ich habe nachgeschlagen: Das ist der Klassiker."]
    result = await ask(hass, "Warum kommt die Warnung so oft?", hass_admin_user.id)
    speech = result.response.speech["plain"]["speech"]
    assert speech.startswith("Ich habe nachgeschlagen")
    assert "nichts nachgelesen" in speech and "Zuhause" in speech
    system = fake_model.requests[0]["messages"][0]["content"]
    assert "Never claim you looked" in system and "do both" in system


async def test_claimed_lookup_after_a_read_stays(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = [
        block({"tool": "weather", "kind": "hourly"}, more=True),
        "Ich habe nachgesehen: Um 16 Uhr sind es 4 Grad.",
    ]
    result = await ask(hass, "Wie wird das Wetter?", hass_admin_user.id)
    assert "nichts nachgelesen" not in result.response.speech["plain"]["speech"]
