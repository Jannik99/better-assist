"""Access requests ("may I read this?") and web search sources."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm

from custom_components.better_assist.client import ModelClient, clean_sources
from custom_components.better_assist.const import LLM_API_ID


def block(*actions: dict[str, Any], more: bool = False) -> str:
    return "```aktionen\n" + json.dumps({"aktionen": list(actions), "weiter": more}) + "\n```\n"


async def send(
    client: Any, text: str, history_id: str = "chat-1", *, new_topic: bool = False
) -> dict[str, Any]:
    await client.send_json_auto_id(
        {
            "type": "better_assist/chat/send",
            "text": text,
            "conversation_id": history_id,
            "history_id": history_id,
            "language": "de",
            "new_topic": new_topic,
        }
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    return msg["result"]


async def ws(client: Any, **cmd: Any) -> dict[str, Any]:
    await client.send_json_auto_id(cmd)
    return await client.receive_json()


async def test_tool_asks_instead_of_guessing(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    api = await llm.async_get_api(
        hass,
        LLM_API_ID,
        llm.LLMContext("test", Context(user_id=hass_admin_user.id), "de", None, None),
    )
    assert "request_access" in [tool.name for tool in api.tools]
    result = await api.async_call_tool(
        llm.ToolInput(
            "request_access",
            {"entity_id": "light.ohne_label", "what": "state", "why": "Frage nach der Lampe"},
        )
    )
    card = result.data["show"][0]
    assert card["kind"] == "access_request" and card["entity_ids"] == ["light.ohne_label"]
    assert card["admin"] is True and card["permanent"] is True
    assert "Ohne Label" in card["what"]
    # unknown entities are no requests
    unknown = await api.async_call_tool(
        llm.ToolInput("request_access", {"entity_id": "light.gibt_es_nicht", "what": "state"})
    )
    assert unknown.error


async def test_refused_read_gets_a_card_then_allow_reads_once(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    # The model tries to read a locked lamp and then guesses: the card comes anyway.
    fake_model.answers = [
        block({"tool": "get_state", "entity_id": "light.ohne_label"}, more=True),
        "Die Lampe ist vermutlich aus.",
    ]
    first = await send(client, "Ist die Lampe ohne Label an?")
    cards = [card for card in first["cards"] if card["kind"] == "access_request"]
    assert len(cards) == 1 and cards[0]["entity_ids"] == ["light.ohne_label"]
    assert any(step["kind"] == "access" for step in first["activity"]["steps"])
    request_id = cards[0]["request_id"]

    # Context: only that locked things exist.
    prompt = next(
        m["content"] for m in fake_model.requests[0]["messages"] if "<home>" in str(m["content"])
    )
    assert "<locked>" in prompt and "request_access" in prompt
    assert "Ohne Label" not in prompt.split("<locked>")[1]

    fake_model.requests.clear()
    fake_model.answers = ["Die Lampe ohne Label ist aus."]
    msg = await ws(
        client, type="better_assist/access/decide", request_id=request_id, decision="allow"
    )
    assert msg["success"], msg
    answer = msg["result"]["answer"]
    assert answer["text"] == "Die Lampe ohne Label ist aus."
    # exactly one more model run; the result came as a system result, the question again
    assert len(fake_model.requests) == 1
    last = fake_model.requests[0]["messages"][-1]["content"]
    assert last.startswith("Results (from the system)") and "get_state" in last and "off" in last
    assert any(
        "Ist die Lampe ohne Label an?" in str(m["content"]) and "<home>" in str(m["content"])
        for m in fake_model.requests[0]["messages"]
    )
    assert [step["tool"] for step in answer["activity"]["steps"] if step["kind"] == "tool"] == [
        "get_state"
    ]
    # history: a status line, no user bubble, then the answer
    history = await ws(client, type="better_assist/history/get", conversation_id="chat-1")
    roles = [m["role"] for m in history["result"]["messages"]]
    assert roles == ["user", "assistant", "event", "assistant"]
    assert "Erlaubt für dieses Gespräch" in history["result"]["messages"][2]["text"]

    # allowed for this conversation: the next message may read it directly ...
    fake_model.answers = [
        block({"tool": "get_state", "entity_id": "light.ohne_label"}, more=True),
        "Immer noch aus.",
    ]
    again = await send(client, "Und jetzt?")
    assert not [c for c in again["cards"] if c["kind"] == "access_request"]
    # ... but not after a new topic (the release ended with the old one)
    fake_model.answers = [
        block({"tool": "get_state", "entity_id": "light.ohne_label"}, more=True),
        "Weiß ich nicht.",
    ]
    other = await send(client, "Ist die Lampe an?", history_id="chat-2", new_topic=True)
    assert [c for c in other["cards"] if c["kind"] == "access_request"]


async def test_deny_and_always_share_with_undo(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block(
            {"tool": "request_access", "entity_id": "light.ohne_label", "what": "state", "why": "x"}
        ),
        "Ich habe gefragt.",
    ]
    first = await send(client, "Lampe?")
    request_id = first["cards"][0]["request_id"]
    msg = await ws(
        client, type="better_assist/access/decide", request_id=request_id, decision="deny"
    )
    assert msg["result"]["status"] == "denied"
    # the decision reaches the model with the next message
    fake_model.answers = ["Okay."]
    await send(client, "Na gut.")
    assert "Abgelehnt" in fake_model.requests[-1]["messages"][-1]["content"]

    fake_model.answers = [
        block({"tool": "request_access", "entity_id": "light.ohne_label", "what": "history"}),
        "Ich habe gefragt.",
    ]
    second = await send(client, "Verlauf der Lampe?", history_id="chat-3")
    request_id = second["cards"][0]["request_id"]
    fake_model.answers = ["Gestern war sie aus."]
    msg = await ws(
        client, type="better_assist/access/decide", request_id=request_id, decision="always"
    )
    assert msg["success"], msg
    assert "share_full" in er.async_get(hass).async_get("light.ohne_label").labels
    msg = await ws(client, type="better_assist/access/undo", undo_id=msg["result"]["undo_id"])
    assert msg["result"]["undone"] == ["light.ohne_label"]
    assert not er.async_get(hass).async_get("light.ohne_label").labels


async def test_non_admin_asks_admin_by_push(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    hass_admin_user: Any,
) -> None:
    hass_user = await hass.auth.async_create_user("Mia", group_ids=["system-users"])
    from homeassistant.core import ServiceCall

    pushed: list[ServiceCall] = []
    hass.services.async_register("notify", "mobile_app_admin_phone", pushed.append)
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    MockConfigEntry(
        domain="mobile_app",
        data={"user_id": hass_admin_user.id, "device_name": "Admin Phone"},
    ).add_to_hass(hass)
    hass_admin_user.groups = hass_admin_user.groups  # stays admin
    user_token = await hass.auth.async_create_refresh_token(hass_user, "https://example.com/app")
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(user_token))
    fake_model.answers = [
        block({"tool": "request_access", "entity_id": "light.ohne_label", "what": "state"}),
        "Ich frage nach.",
    ]
    first = await send(client, "Lampe?")
    card = first["cards"][0]
    assert card["admin"] is False and card["permanent"] is False
    # allowing is for administrators only
    msg = await ws(
        client, type="better_assist/access/decide", request_id=card["request_id"], decision="allow"
    )
    assert not msg["success"]
    msg = await ws(client, type="better_assist/access/ask", request_id=card["request_id"])
    assert msg["result"] == {"status": "asked", "push": True}
    actions = pushed[0].data["data"]["actions"]
    assert [a["action"].split("_")[2] for a in actions] == ["ALLOW", "DENY"]

    # a tap by a non-administrator does nothing, by an administrator it allows
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": actions[0]["action"]},
        context=Context(user_id=hass_user.id),
    )
    await hass.async_block_till_done()
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": actions[0]["action"]},
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()
    history = await ws(client, type="better_assist/history/get", conversation_id="chat-1")
    texts = [m["text"] for m in history["result"]["messages"] if m["role"] == "event"]
    assert any("Admin gefragt" in text for text in texts)
    assert any("Freigegeben von" in text for text in texts)
    # no model run for the person until their next message, then it may read it
    fake_model.answers = [
        block({"tool": "get_state", "entity_id": "light.ohne_label"}, more=True),
        "Aus.",
    ]
    nxt = await send(client, "Und?")
    assert not [c for c in nxt["cards"] if c["kind"] == "access_request"]


def test_clean_sources() -> None:
    sources = clean_sources(
        [
            {"title": "DWD\nWarnungen", "url": "https://www.dwd.de/warnungen"},
            {"title": "", "url": "http://example.org/a"},
            {"title": "x", "url": "https://www.dwd.de/warnungen"},
            {"title": "bad", "url": "javascript:alert(1)"},
            "nonsense",
        ]
    )
    assert sources == [
        {"title": "DWD Warnungen", "url": "https://www.dwd.de/warnungen", "domain": "dwd.de"},
        {"title": "example.org", "url": "http://example.org/a", "domain": "example.org"},
    ]
    assert clean_sources(None) == []
    events = ModelClient._read_json(
        {
            "choices": [
                {
                    "message": {
                        "content": "Hi",
                        "lumo_sources": [{"title": "a", "url": "https://a.de"}],
                    }
                }
            ]
        }
    )
    assert events[1].sources == [{"title": "a", "url": "https://a.de", "domain": "a.de"}]


async def test_sources_in_activity(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        {
            "text": "Morgen regnet es laut DWD.",
            "sources": [{"title": "DWD", "url": "https://dwd.de/x", "domain": "dwd.de"}],
        }
    ]
    result = await send(client, "Regnet es morgen in Hamburg?")
    assert result["activity"]["sources"] == [
        {"title": "DWD", "url": "https://dwd.de/x", "domain": "dwd.de"}
    ]
    assert result["sources"] == result["activity"]["sources"]
