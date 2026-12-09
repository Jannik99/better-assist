"""Answer options to tap (offer_choices)."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant


def block(*actions: dict[str, Any], more: bool = False) -> str:
    return "```aktionen\n" + json.dumps({"aktionen": list(actions), "weiter": more}) + "\n```\n"


async def ws(client: Any, **cmd: Any) -> dict[str, Any]:
    await client.send_json_auto_id(cmd)
    return await client.receive_json()


async def send(client: Any, text: str, history_id: str = "chat-1") -> dict[str, Any]:
    msg = await ws(
        client,
        type="better_assist/chat/send",
        text=text,
        conversation_id=history_id,
        history_id=history_id,
        language="de",
    )
    assert msg["success"], msg
    return msg["result"]


def offer(*options: dict[str, Any], question: str = "Welches Licht?") -> str:
    return block({"tool": "offer_choices", "question": question, "options": list(options)})


def choices_card(result: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in result["cards"] if card["kind"] == "choices")


async def history(client: Any, history_id: str = "chat-1") -> list[dict[str, Any]]:
    msg = await ws(client, type="better_assist/history/get", conversation_id=history_id)
    return msg["result"]["messages"]


async def test_options_are_checked_and_downgraded(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        offer(
            {
                "label": "Flur an",
                "kind": "action",
                "tool": "control",
                "args": {"entity_id": "light.flur_decke", "action": "on"},
            },
            # locked lamp: becomes a reply
            {
                "label": "Lampe ohne Label",
                "kind": "action",
                "tool": "control",
                "args": {"entity_id": "light.ohne_label", "action": "on"},
            },
            # tool that a tap may not run (no model): reply
            {"label": "Status lesen", "kind": "action", "tool": "get_state", "args": {}},
            {"label": "x" * 80, "kind": "reply"},
            {"label": "zu viel", "kind": "reply"},
        ),
        "Was soll ich tun?",
    ]
    result = await send(client, "Licht")
    card = choices_card(result)
    assert card["question"] == "Welches Licht?" and card["status"] == "open"
    assert card["allow_free_text"] is True
    assert [o["kind"] for o in card["options"]] == ["action", "reply", "reply", "reply"]
    assert len(card["options"][3]["label"]) == 40
    # the card only carries id, label, kind (never the arguments)
    assert set(card["options"][0]) == {"id", "label", "kind"}
    # no text besides the options: the question is the answer
    assert result["text"] == "Welches Licht?"
    stored = await history(client)
    assert stored[-1]["cards"][0]["choice_id"] == card["choice_id"]


async def test_invalid_options_leave_text(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [offer({"label": "nur eine", "kind": "reply"}, {"kind": "reply"}) + "Ok."]
    result = await send(client, "Hallo")
    assert not [card for card in result["cards"] if card["kind"] == "choices"]
    assert result["text"] == "Ok."
    assert "nicht" not in result["text"]


async def test_tap_action_runs_without_model(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    service_calls: list[Any],
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        offer(
            {
                "label": "Flur an",
                "kind": "action",
                "tool": "control",
                "args": {"entity_id": "light.flur_decke", "action": "on"},
            },
            {"label": "Lieber nicht", "kind": "reply"},
        ),
        "Soll ich?",
    ]
    card = choices_card(await send(client, "Flur?"))
    fake_model.requests.clear()
    msg = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][0]["id"],
    )
    assert msg["success"], msg
    result = msg["result"]
    assert result["kind"] == "action" and result["text"] == "Gewählt: Flur an"
    assert [d["entity_id"] for d in result["done"]] == ["light.flur_decke"]
    assert hass.states.get("light.flur_decke").state == "on"
    assert fake_model.requests == []
    messages = await history(client)
    assert messages[-1]["role"] == "event" and messages[-1]["text"] == "Gewählt: Flur an"
    stored = messages[-2]["cards"][0]
    assert stored["status"] == "chosen" and stored["chosen"] == card["options"][0]["id"]
    # tapped once only
    again = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][1]["id"],
    )
    assert not again["success"] and again["error"]["code"] == "not_open"
    # the next message knows the decision
    fake_model.answers = ["Gern."]
    await send(client, "Danke")
    prompt = json.dumps(fake_model.requests[0]["messages"], ensure_ascii=False)
    assert "Gewählt: Flur an" in prompt


async def test_tap_reply_is_a_normal_turn_and_others_expire(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        offer({"label": "Morgens", "kind": "reply"}, {"label": "Abends", "kind": "reply"}),
        "Wann?",
    ]
    card = choices_card(await send(client, "Erinnere mich"))
    fake_model.answers = ["Gut, abends."]
    msg = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][1]["id"],
    )
    assert msg["success"], msg
    assert msg["result"]["kind"] == "reply"
    assert msg["result"]["answer"]["text"] == "Gut, abends."
    messages = await history(client)
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[2]["text"] == "Abends" and messages[2]["extra"]["kind"] == "choice"
    assert messages[1]["cards"][0]["status"] == "chosen"

    # options nobody tapped expire with the next message
    fake_model.answers = [
        offer({"label": "Ja", "kind": "reply"}, {"label": "Nein", "kind": "reply"}),
        "Noch etwas?",
    ]
    second = choices_card(await send(client, "Und?"))
    fake_model.answers = ["Ok."]
    await send(client, "Etwas anderes")
    messages = await history(client)
    old = next(
        m
        for m in messages
        if m.get("cards") and m["cards"][0].get("choice_id") == second["choice_id"]
    )
    assert old["cards"][0]["status"] == "expired"
    late = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=second["choice_id"],
        option_id=second["options"][0]["id"],
    )
    assert not late["success"]


async def test_proposal_only_for_admins_in_admin_mode(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    hass_read_only_access_token: str,
) -> None:
    client = await hass_ws_client(hass)
    variant = {
        "label": "Um 22 Uhr",
        "kind": "proposal",
        "proposal": {
            "kind": "automation",
            "config": {
                "alias": "Flur aus",
                "triggers": [{"trigger": "time", "at": "22:00:00"}],
                "actions": [
                    {"action": "light.turn_off", "target": {"entity_id": "light.flur_decke"}}
                ],
            },
            "reason": "Flur abends aus",
        },
    }
    # without propose_change (no administrator) the proposal becomes a reply
    other = await hass_ws_client(hass, hass_read_only_access_token)
    fake_model.answers = [offer(variant, {"label": "Gar nicht", "kind": "reply"}), "Wann?"]
    card = choices_card(await send(other, "Flur abends aus"))
    assert card["options"][0]["kind"] == "reply"

    fake_model.answers = [offer(variant, {"label": "Gar nicht", "kind": "reply"}), "Wann?"]
    card = choices_card(await send(client, "Flur abends aus", history_id="chat-2"))
    assert card["options"][0]["kind"] == "proposal"
    runtime = setup_integration.runtime_data
    assert not runtime.admin.pending()  # nothing proposed before the tap
    fake_model.requests.clear()
    msg = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][0]["id"],
    )
    assert msg["success"], msg
    proposal = msg["result"]["proposal"]
    assert proposal and proposal["status"] == "pending"
    assert fake_model.requests == []
    assert len(runtime.admin.pending()) == 1
    messages = await history(client, "chat-2")
    assert messages[-1]["extra"]["proposal_id"] == proposal["id"]


async def test_choose_only_own_choices(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    hass_read_only_access_token: str,
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        offer({"label": "A", "kind": "reply"}, {"label": "B", "kind": "reply"}),
        "Welches?",
    ]
    card = choices_card(await send(client, "Frage"))
    other = await hass_ws_client(hass, hass_read_only_access_token)
    msg = await ws(
        other,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][0]["id"],
    )
    assert not msg["success"] and msg["error"]["code"] == "not_found"


async def test_tap_after_outside_text_asks_first(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    service_calls: list[Any],
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        offer(
            {
                "label": "Flur an",
                "kind": "action",
                "tool": "control",
                "args": {"entity_id": "light.flur_decke", "action": "on"},
            },
            {"label": "Nein", "kind": "reply"},
        )
    ]
    card = choices_card(await send(client, "Flur?"))
    # as if the offering turn had read text from outside (web, notifications)
    setup_integration.runtime_data.choices.get(card["choice_id"]).tainted = True
    msg = await ws(
        client,
        type="better_assist/choices/choose",
        choice_id=card["choice_id"],
        option_id=card["options"][0]["id"],
    )
    assert msg["success"], msg
    assert msg["result"]["confirm"] and not msg["result"]["done"]
    assert hass.states.get("light.flur_decke").state == "off"
    messages = await history(client)
    assert messages[-1]["extra"]["confirm_id"] == msg["result"]["confirm"]["id"]
