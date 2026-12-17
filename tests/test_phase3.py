"""Questions before acting, undo, preferences, activity, outside text and watches
(proposed automations)."""

from __future__ import annotations

from typing import Any

from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import llm
import pytest

from custom_components.better_assist.const import LLM_API_ID
from custom_components.better_assist.session import PlannedCall, is_no, is_undo, is_yes

from .test_conversation import ask, block
from .test_llm_api import ctx


def test_local_words() -> None:
    assert is_yes("Ja") and is_yes("ja, bitte") and is_yes("yes")
    assert is_no("Nein.") and is_no("abbrechen") and not is_no("nein, mach das Licht an")
    assert is_undo("Mach das rückgängig") and is_undo("undo that")
    assert not is_yes("ja mach das licht an im flur und im bad")


async def test_confirm_yes_then_undo_without_model(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 26})
        + "Ich heize auf 26 Grad."
    ]
    first = await ask(hass, "Heiz das Bad auf 26 Grad", hass_admin_user.id)
    speech = first.response.speech["plain"]["speech"]
    assert "Ja oder Nein" in speech and "26 Grad" not in speech  # the model text is replaced
    assert not [c for c in service_calls if c.domain == "climate"]

    second = await ask(hass, "Ja", hass_admin_user.id, first.conversation_id)
    assert second.response.speech["plain"]["speech"].startswith("Erledigt")
    calls = [c for c in service_calls if c.domain == "climate"]
    assert calls and calls[-1].data["temperature"] == 26
    assert len(fake_model.requests) == 1  # "yes" never reaches the model

    third = await ask(hass, "Mach das rückgängig", hass_admin_user.id, first.conversation_id)
    assert third.response.speech["plain"]["speech"].startswith("Rückgängig")
    assert service_calls[-1].data["temperature"] == 21
    assert len(fake_model.requests) == 1

    client_activity = setup_integration.runtime_data
    assert client_activity.sessions.sessions[first.conversation_id].undo == []


async def test_reject_is_remembered_for_the_model(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 28}),
        "Gut.",
    ]
    first = await ask(hass, "Heiz das Bad auf 28 Grad", hass_admin_user.id)
    second = await ask(hass, "Nein", hass_admin_user.id, first.conversation_id)
    assert second.response.speech["plain"]["speech"] == "Okay, ich lasse es."
    assert not [c for c in service_calls if c.domain == "climate"]
    await ask(hass, "Wie warm ist es im Flur?", hass_admin_user.id, first.conversation_id)
    prompt = fake_model.requests[-1]["messages"][-1]["content"]
    assert "<decisions>" in prompt and "Bad Heizung" in prompt


async def test_yes_without_question_goes_to_model(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Womit soll ich weitermachen?"]
    result = await ask(hass, "ja", hass_admin_user.id)
    assert result.response.speech["plain"]["speech"] == "Womit soll ich weitermachen?"
    assert len(fake_model.requests) == 1


async def test_outside_text_taints_control(
    hass: HomeAssistant,
    setup_integration: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    runtime = setup_integration.runtime_data
    llm_context = ctx(hass_admin_user.id)
    turn = runtime.sessions.start_turn(llm_context.context, "c1")
    api = await llm.async_get_api(hass, LLM_API_ID, llm_context)
    turn.tainted = True  # e.g. a to-do item was read
    result = await api.async_call_tool(
        llm.ToolInput("control", {"entity_id": "light.flur_decke", "action": "on"})
    )
    assert result.data["confirm"]["reasons"] == ["outside_text"]
    assert not service_calls
    # The card answers with a tap (service call); only the asking user may.
    await hass.services.async_call(
        "better_assist",
        "confirm",
        {"confirmation_id": result.data["confirm"]["id"], "approve": True},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert [(c.domain, c.service) for c in service_calls] == [("light", "turn_on")]


async def test_question_rules(hass: HomeAssistant, setup_integration: Any) -> None:
    sessions = setup_integration.runtime_data.sessions
    turn = sessions.start_turn(Context(user_id="u"), "c")
    lock = PlannedCall("lock.door", "Door", "lock", "unlock", {})
    light = PlannedCall("light.flur_decke", "Flur", "light", "turn_on", {})
    # No domain by default (locks are never operated anyway); a chosen domain asks.
    assert sessions.reasons([lock], turn, {}) == []
    assert sessions.reasons([lock], turn, {"confirm_domains": ["lock"]}) == ["domain:lock"]
    assert sessions.reasons([light], turn, {}) == []
    assert sessions.reasons([light] * 10, turn, {}) == ["many"]
    hass.states.async_set("cover.garage", "closed", {"device_class": "garage"})
    garage = PlannedCall("cover.garage", "Garage", "cover", "open_cover", {})
    assert sessions.reasons([garage], turn, {}) == ["garage"]
    assert sessions.reasons([garage], turn, {"confirm_garage": False}) == []


async def test_preferences_and_activity(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "better_assist/preferences/add", "text": "Ich mag es\x07 warm."}
    )
    msg = await client.receive_json()
    assert msg["success"]
    await client.send_json_auto_id({"type": "better_assist/preferences/list"})
    msg = await client.receive_json()
    assert [item["text"] for item in msg["result"]["preferences"]] == ["Ich mag es warm."]

    fake_model.answers = ["Gern."]
    result = await ask(hass, "Hallo", hass_admin_user.id)
    prompt = fake_model.requests[0]["messages"][-1]["content"]
    assert "<preferences>" in prompt and "Ich mag es warm." in prompt
    await hass.async_block_till_done()

    await client.send_json_auto_id(
        {"type": "better_assist/activity", "conversation_id": result.conversation_id}
    )
    msg = await client.receive_json()
    record = msg["result"]["records"][-1]
    assert record["version"] == 1
    kinds = [step["kind"] for step in record["steps"]]
    assert kinds[:2] == ["context", "request"]
    assert record["cost"]["requests"] == 1


async def test_watch_becomes_a_proposed_automation(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    result = await api.async_call_tool(
        llm.ToolInput(
            "watch",
            {
                "entity_id": "sensor.flur_temperatur",
                "title": "Flur warm",
                "above": 25,
                "notify": "Im Flur ist es warm.",
                "hours": 24,  # old argument, ignored
            },
        )
    )
    assert not result.error, result.data
    proposal = result.data["proposal"]
    assert proposal["status"] == "pending" and proposal["kind"] == "automation"
    admin = setup_integration.runtime_data.admin
    config = admin.get(proposal["id"]).after
    assert config["triggers"] == [
        {"entity_id": "sensor.flur_temperatur", "trigger": "numeric_state", "above": 25.0}
    ]
    assert config["actions"][0]["data"]["message"] == "Im Flur ist es warm."
    assert config["actions"][-1]["action"] == "automation.turn_off"  # runs once
    # switching: the action of control, only for released devices this role may control
    switch = await api.async_call_tool(
        llm.ToolInput(
            "watch",
            {
                "entity_id": "sensor.flur_temperatur",
                "title": "Licht bei Kälte",
                "below": 15,
                "control": {"entity_id": "light.flur_decke", "action": "on"},
            },
        )
    )
    actions = admin.get(switch.data["proposal"]["id"]).after["actions"]
    assert actions[0] == {"action": "light.turn_on", "target": {"entity_id": "light.flur_decke"}}
    denied = await api.async_call_tool(
        llm.ToolInput(
            "watch",
            {"entity_id": "switch.tresor", "title": "x", "state": "on", "notify": "x"},
        )
    )
    assert denied.error
    listed = await api.async_call_tool(
        llm.ToolInput(
            "watch",
            {"entity_id": "light.flur_decke", "title": "x", "state": "on", "notify": ["a", "b"]},
        )
    )
    assert admin.get(listed.data["proposal"]["id"]).after["actions"][0]["data"]["message"] == "a b"


async def test_confirm_asked_in_the_claim_correction(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    """Seen with qwen: "Ich habe das Bad geheizt." without a call, the correction round
    calls control and needs a yes; that yes must confirm, not reach the model again."""
    fake_model.answers = [
        "Ich habe das Bad auf 26 Grad eingestellt.",
        block({"tool": "control", "entity_id": "climate.bad", "action": "set", "temperature": 26})
        + "Ich habe mich geirrt, jetzt aber.",
    ]
    first = await ask(hass, "Heiz das Bad auf 26 Grad", hass_admin_user.id)
    speech = first.response.speech["plain"]["speech"]
    assert "Ja oder Nein" in speech, speech
    second = await ask(hass, "Ja", hass_admin_user.id, first.conversation_id)
    assert second.response.speech["plain"]["speech"].startswith("Erledigt"), second.response.speech
    assert [c for c in service_calls if c.domain == "climate"]
    assert len(fake_model.requests) == 2


@pytest.mark.parametrize(
    ("text", "switched"),
    [
        ("Schalte das Licht ohne Label ein", False),  # a look-alike in its place
        ("Schalte das Licht ohne Label und die Flur Decke ein", True),  # named too
        ("Mach das Licht im Flur an", True),  # no locked device named
    ],
)
async def test_named_locked_device_is_not_replaced(
    hass: HomeAssistant,
    setup_integration: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
    text: str,
    switched: bool,
) -> None:
    runtime = setup_integration.runtime_data
    llm_context = ctx(hass_admin_user.id)
    runtime.sessions.start_turn(llm_context.context, "c1", text=text)
    api = await llm.async_get_api(hass, LLM_API_ID, llm_context)
    result = await api.async_call_tool(
        llm.ToolInput("control", {"entity_id": "light.flur_decke", "action": "on"})
    )
    assert bool(service_calls) is switched
    if not switched:
        assert result.data["denied"][0]["reason"] == "locked_named"
        assert "Ohne Label" not in str(result.data)


async def test_named_locked_note_hides_the_look_alike(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    service_calls: list[ServiceCall],
    hass_admin_user: Any,
) -> None:
    fake_model.answers = [
        block({"tool": "control", "entity_id": "light.flur_decke", "action": "on"})
    ]
    result = await ask(hass, "Schalte das Licht ohne Label ein", hass_admin_user.id)
    speech = result.response.speech["plain"]["speech"]
    assert "gesperrt" in speech and "Flur Decke" not in speech
    assert not service_calls
