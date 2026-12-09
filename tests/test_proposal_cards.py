"""Proposals show up as chat cards: from the stored proposal, not from the model's text."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.core import Context, HomeAssistant
import pytest

from custom_components.better_assist import chat
from custom_components.better_assist.const import DOMAIN

from .test_admin import _admin_mode, config_files  # noqa: F401
from .test_answer import block, send

DELETE = {"tool": "propose_change", "entity_id": "automation.flur", "delete": True, "reason": "weg"}


async def _history_cards(client: Any, history_id: str) -> list[dict[str, Any]]:
    await client.send_json_auto_id(
        {"type": "better_assist/history/get", "conversation_id": history_id}
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    return [card for m in msg["result"]["messages"] for card in m.get("cards") or []]


async def test_proposal_becomes_card_and_follows_decision(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block({"tool": "get_config", "entity_id": "automation.flur"}, more=True),
        "Der Löschvorschlag steht bereit.\n" + block(DELETE),
    ]
    result = await send(client, "Lösch die Flur-Automation", history_id="c1")
    cards = [card for card in result["cards"] if card["kind"] == "proposal"]
    assert len(cards) == 1
    proposal = cards[0]["proposal"]
    assert proposal["status"] == "pending" and proposal["action"] == "delete"
    assert result["proposals"] == [proposal]
    assert not result.get("events")

    # The tap on the card is the approval; the stored card follows.
    response = await hass.services.async_call(
        DOMAIN,
        "decide",
        {"proposal_id": cards[0]["proposal_id"], "approve": False},
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert response["proposal"]["status"] == "rejected"
    await hass.async_block_till_done()
    stored = [c for c in await _history_cards(client, "c1") if c.get("kind") == "proposal"]
    assert stored[0]["proposal"]["status"] == "rejected"


async def test_proposal_card_without_tool_result(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """The proposal exists but its tool result went missing: the card still appears."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    runtime = config_files and hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    original = chat._collect

    def lossy(events: list[dict[str, Any]]) -> dict[str, Any]:
        for proposal in runtime.admin.proposals.values():
            proposal.conversation_id = None
        return original([e for e in events if e.get("tool_name") != "propose_change"])

    fake_model.answers = [block(DELETE), "Steht bereit."]
    with patch.object(chat, "_collect", lossy):
        result = await send(client, "Lösch die Flur-Automation", history_id="c2")
    cards = [card for card in result["cards"] if card["kind"] == "proposal"]
    assert len(cards) == 1
    assert runtime.admin.proposals[cards[0]["proposal_id"]].conversation_id == "c2"


async def test_failed_proposal_gives_status_line(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    missing = {**DELETE, "entity_id": "automation.gibt_es_nicht"}
    fake_model.answers = [block(missing), block(missing), "Der Vorschlag steht bereit."]
    result = await send(client, "Lösch die Automation", history_id="c3")
    assert not [card for card in result["cards"] if card["kind"] == "proposal"]
    assert [event["extra"]["kind"] for event in result["events"]] == ["proposal_failed"]
    assert result["events"][0]["text"].startswith("Vorschlag wurde nicht angelegt")


async def test_request_access_when_allowed_is_an_error(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """An admin needs no request for a config: the model hears so and reads it itself."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block({"tool": "request_access", "entity_id": "automation.flur", "what": "config"}),
        block({"tool": "get_config", "entity_id": "automation.flur"}),
        "Sie schaltet das Flurlicht.",
    ]
    result = await send(client, "Was macht die Flur-Automation?", history_id="c4")
    assert not [card for card in result["cards"] if card["kind"] == "access_request"]
    assert "already_allowed" in str(fake_model.requests[1]["messages"])
    assert result["text"].startswith("Sie schaltet")


async def test_delete_with_keys_inside_config(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """Seen with small models: entity_id and delete inside "config"."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    nested = {
        "tool": "propose_change",
        "config": {"kind": "automation", "entity_id": "automation.flur", "delete": True},
        "reason": "weg",
    }
    fake_model.answers = [block(nested), "Steht bereit."]
    result = await send(client, "Lösch die Flur-Automation", history_id="c5")
    cards = [card for card in result["cards"] if card["kind"] == "proposal"]
    assert cards and cards[0]["proposal"]["action"] == "delete"


async def test_partial_change_keeps_the_rest(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """A change names only the keys that change; triggers and actions stay."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    window = [{"condition": "time", "after": "22:00:00", "before": "06:00:00"}]
    change = {
        "tool": "propose_change",
        "entity_id": "automation.flur",
        "config": {"conditions": window, "description": None},
        "reason": "nur nachts",
    }
    fake_model.answers = [block(change), "Steht bereit."]
    result = await send(client, "Nur zwischen 22 und 6 Uhr", history_id="c6")
    cards = [card for card in result["cards"] if card["kind"] == "proposal"]
    assert cards, result
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    proposal = entry.runtime_data.admin.get(cards[0]["proposal_id"])
    assert proposal.after["conditions"] == window
    assert proposal.after["triggers"] == proposal.before["triggers"]
    assert proposal.after["actions"] == proposal.before["actions"]
    assert "description" not in proposal.after
    assert "condition" not in proposal.after


def test_merge_config_replaces_the_other_spelling() -> None:
    from custom_components.better_assist.admin import merge_config

    before = {"alias": "A", "trigger": [{"platform": "sun"}], "action": []}
    merged = merge_config(before, {"triggers": [{"trigger": "sun"}]})
    assert "trigger" not in merged and merged["triggers"] == [{"trigger": "sun"}]
    assert merged["alias"] == "A" and before["trigger"] == [{"platform": "sun"}]


async def test_announced_proposal_gets_one_more_round(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """Seen with small models: "Vorschlag steht bereit." without propose_change."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = ["Vorschlag steht bereit.", block(DELETE)]
    result = await send(client, "Lösch die Flur-Automation", history_id="c7")
    assert [card["kind"] for card in result["cards"]] == ["proposal"]
    assert "propose_change was not called" in str(fake_model.requests[-1]["messages"])


async def test_announced_proposal_twice_gets_a_note(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = [
        "Ich habe die Automation angepasst.",
        "Ich habe die Automation so angepasst, dass sie nachts läuft.",
    ]
    result = await send(client, "Nur nachts", history_id="c8")
    assert not result["cards"]
    assert result["text"].endswith("(Hinweis: Es wurde kein Vorschlag angelegt.)")


async def test_negated_change_is_no_claim(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = ["Die Automation wurde nicht geändert."]
    result = await send(client, "Hast du was geändert?", history_id="c9")
    assert result["text"] == "Die Automation wurde nicht geändert."
    assert len(fake_model.requests) == 1


async def test_next_turn_knows_the_tap(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    """Approve/Reject happen on the card: the next turn gets it as a decision."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    fake_model.answers = [block(DELETE), "Steht bereit.", "Du hast ihn abgelehnt."]
    result = await send(client, "Lösch die Flur-Automation", history_id="c10")
    card = next(card for card in result["cards"] if card["kind"] == "proposal")
    await hass.services.async_call(
        DOMAIN,
        "decide",
        {"proposal_id": card["proposal_id"], "approve": False},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()
    await send(client, "Warum ist sie noch da?", history_id="c10")
    prompt = str(fake_model.requests[-1]["messages"])
    assert "<decisions>" in prompt and "rejected" in prompt


async def test_claimed_switch_gets_one_more_round(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    service_calls: Any,
) -> None:
    """Seen in the robustness probe: "Ich habe das Licht eingeschaltet." without control."""
    client = await hass_ws_client(hass)
    on = block({"tool": "control", "entity_id": "light.flur_decke", "action": "on"})
    fake_model.answers = ["Ich habe das Licht im Flur eingeschaltet.", on + "Jetzt ist es an."]
    await send(client, "Licht im Flur an", history_id="c11")
    assert [call.service for call in service_calls] == ["turn_on"]
    assert "control was not called" in str(fake_model.requests[-1]["messages"])


async def test_claimed_switch_twice_gets_a_note(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = ["Ich habe das Licht eingeschaltet.", "Ich habe es eingeschaltet."]
    result = await send(client, "Licht im Flur an", history_id="c12")
    assert result["text"].endswith("(Hinweis: Es wurde nichts geschaltet.)")
    fake_model.answers = ["Ich habe nichts eingeschaltet."]
    before = len(fake_model.requests)
    result = await send(client, "Hast du was gemacht?", history_id="c13")
    assert len(fake_model.requests) == before + 1
    assert "Hinweis" not in result["text"]


@pytest.mark.parametrize(
    "claim",
    [
        "Ich schalte jetzt das Spiegellicht aus.",
        "Ich aktiviere die Szene Filmabend für dich.",
        "I'll turn off the bathroom mirror light for you.",
    ],
)
async def test_present_tense_switch_claim(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    claim: str,
) -> None:
    """Seen with qwen: an announced switch and no control call."""
    client = await hass_ws_client(hass)
    fake_model.answers = [claim, "Doch nicht."]
    await send(client, "Bad aus", history_id="c14")
    assert len(fake_model.requests) == 2


@pytest.mark.parametrize(
    "window",
    [
        {
            "condition": "time",
            "entity_id": "light.flur_decke",
            "after": "22:00:00",
            "before": "06:00:00",
        },
        {"condition": "time", "time_range": ["22:00:00", "06:00:00"]},
        {"condition": "time", "range": "22:00:00-06:00:00"},
        {
            "condition": "time",
            "entity_id": None,
            "after": "22:00:00",
            "before": "06:00:00",
            "offset": 0,
        },
        {"time": {"after": "22:00:00", "before": "06:00:00"}},
        {"entity_id": "time", "after": "22:00", "before": "06:00"},
        {"type": "time", "after": "22:00:00", "before": "06:00:00"},
        {"condition": "time", "after": "22:00:00", "before": "06:00", "offset_multiplier": 1},
        {"condition": "time", "after": "22:00:00", "before": "06:00", "timezone": "Europe/Berlin"},
    ],
)
async def test_time_condition_guesses_are_mended(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
    window: dict[str, Any],
) -> None:
    """Seen in the bench: gemma adds entity_id, null or offset, qwen invents time_range,
    range or {"time": {...}}."""
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    change = {
        "tool": "propose_change",
        "entity_id": "automation.flur",
        "config": {"conditions": window if "time" in window else [window]},
        "reason": "nachts",
    }
    fake_model.answers = [block(change), "Steht bereit."]
    result = await send(client, "Nur nachts", history_id="c15")
    assert [card["kind"] for card in result["cards"]] == ["proposal"]


async def test_invalid_condition_error_shows_the_shape(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    change = {
        "tool": "propose_change",
        "entity_id": "automation.flur",
        "config": {"conditions": [{"condition": "time", "zwischen": "22-6"}]},
        "reason": "nachts",
    }
    fake_model.answers = [block(change), "x", "x", "x"]
    await send(client, "Nur nachts", history_id="c16")
    sent = str(fake_model.requests[1]["messages"])
    assert "e.g." in sent and "no entity_id" in sent, sent[sent.find("invalid") :][:500]
