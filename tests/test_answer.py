"""How an answer looks: channel, Markdown, parts, automation profile."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant

from custom_components.better_assist.answer import (
    automation_rows,
    build_parts,
    card_configs,
    speakable,
    strip_markdown,
)
from custom_components.better_assist.policy import Policy


def block(*actions: dict[str, Any], more: bool = False, show: list[Any] | None = None) -> str:
    data: dict[str, Any] = {"aktionen": list(actions), "weiter": more}
    if show is not None:
        data["show"] = show
    return "```aktionen\n" + json.dumps(data) + "\n```\n"


async def send(client: Any, text: str, history_id: str = "chat-1") -> dict[str, Any]:
    await client.send_json_auto_id(
        {
            "type": "better_assist/chat/send",
            "text": text,
            "conversation_id": history_id,
            "history_id": history_id,
            "language": "de",
        }
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    return msg["result"]


def test_strip_markdown() -> None:
    text = (
        "Die **Lampe** ist an.\n\n- erstens\n- zweitens\n\n1. Schritt eins\n2. Schritt zwei\n\n"
        "| Raum | Wert |\n|---|---|\n| Bad | 21 °C |\n| Flur | 19 °C |\n\n## Titel\n`code` [Link](https://x.y)"
    )
    assert strip_markdown(text) == (
        "Die Lampe ist an. erstens. zweitens. Schritt eins. Schritt zwei. "
        "Raum: Bad, Wert: 21 °C. Raum: Flur, Wert: 19 °C. Titel code Link."
    )


async def test_speakable_stream() -> None:
    async def deltas() -> Any:
        for piece in ("Das ist *", "*wichtig**.\n- a", "\n- b", " und `c`"):
            yield {"content": piece}
        yield {"tool_calls": []}

    out = [delta async for delta in speakable(deltas())]
    assert "".join(d.get("content", "") for d in out) == "Das ist wichtig.  a  b und c"
    assert out[-1] == {"tool_calls": []}


def test_parts_with_marks_and_limits() -> None:
    cards = [
        {"kind": "state", "entity_ids": ["light.a"], "speech": "A: an"},
        {"kind": "history", "entity_ids": ["sensor.t"], "speech": "Verlauf: T"},
        {"kind": "choices", "choice_id": "c", "speech": "Optionen"},
        {"kind": "state", "entity_ids": ["light.b"], "speech": "B"},
        {"kind": "state", "entity_ids": ["light.c"], "speech": "C"},
    ]
    text, ordered, parts = build_parts(
        "Kurz: **gut**. [[2]] Und dazu [[9]] mehr.", cards, confirm={"id": "x"}, language="de"
    )
    assert text == "Kurz: **gut**.\n\nUnd dazu\n\nmehr."
    # interactions last
    assert [card.get("speech") for card in ordered] == ["A: an", "Verlauf: T", "B", "C", "Optionen"]
    assert [(p["type"], p.get("card")) for p in parts] == [
        ("text", None),
        ("card", 1),
        ("text", None),
        ("text", None),
        ("card", 0),
        ("card", 2),
        ("card", 3),
        ("interaction", 4),
        ("interaction", None),
    ]
    assert parts[0]["speech"] == "Kurz: gut."
    assert parts[-1]["confirm"] is True


def test_card_configs() -> None:
    assert card_configs({"kind": "overview", "entity_ids": ["a.b", "c.d"]}) == [
        {"type": "glance", "entities": ["a.b", "c.d"], "show_state": True}
    ]
    assert card_configs({"kind": "events", "entity_ids": ["a.b"], "hours": 6})[0] == {
        "type": "logbook",
        "target": {"entity_id": ["a.b"]},
        "hours_to_show": 6,
    }
    assert card_configs({"kind": "state", "entity_ids": ["a.b"]}) == [
        {"type": "tile", "entity": "a.b"}
    ]
    assert card_configs({"kind": "automation", "entity_ids": ["automation.x"]}) == []


def test_automation_rows() -> None:
    config = {
        "triggers": [
            {"trigger": "state", "entity_id": "binary_sensor.flur", "to": "on"},
            {"trigger": "time", "at": "22:00:00"},
        ],
        "conditions": [{"condition": "state", "entity_id": "sun.sun", "state": "below_horizon"}],
        "actions": [
            {"action": "light.turn_on", "target": {"entity_id": "light.flur"}},
            {"delay": "00:05:00"},
        ],
    }
    names = {"binary_sensor.flur": "Flur Bewegung", "light.flur": "Flur Licht"}
    rows = automation_rows(config, lambda e: names.get(e, "verborgen"), "de")
    assert rows == [
        {"label": "Wenn", "text": "Flur Bewegung wird an; um 22:00:00"},
        {"label": "Nur wenn", "text": "verborgen ist below_horizon"},
        {"label": "Dann", "text": "light.turn_on (Flur Licht); warten 00:05:00"},
    ]


async def test_chat_gets_parts_configs_and_speech(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [
        block(
            show=[
                "light.flur_decke",
                {"kind": "overview", "entity_ids": ["sensor.flur_temperatur"]},
            ]
        )
        + "Der **Flur** ist so: [[2]] Sonst alles ruhig."
    ]
    result = await send(client, "Wie ist es im Flur?")
    assert result["text"] == "Der **Flur** ist so:\n\nSonst alles ruhig."
    assert [p["type"] for p in result["parts"]] == ["text", "card", "text", "card"]
    overview = result["cards"][result["parts"][1]["card"]]
    assert overview["configs"][0]["type"] == "glance"
    assert "Flur Temperatur" in overview["speech"]
    assert result["speech"].startswith("Der Flur ist so:")
    # the chat prompt allows Markdown, the voice prompt does not
    system = fake_model.requests[0]["messages"][0]["content"]
    assert "**bold**" in system and "[[1]]" in system
    assert "Card catalog" in system and "· tile:" in system and "UI first" in system
    # parts are kept in the history
    await client.send_json_auto_id(
        {"type": "better_assist/history/get", "conversation_id": "chat-1"}
    )
    stored = (await client.receive_json())["result"]["messages"][-1]
    assert stored["parts"] == [{k: v for k, v in p.items()} for p in result["parts"]]
    assert stored["cards"][1]["configs"][0]["type"] == "glance"


async def test_voice_gets_plain_text(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any
) -> None:
    fake_model.answers = ["Die **Lampe** ist an.\n- Bad\n- Flur"]
    result = await conversation.async_converse(
        hass, "Was ist an?", None, Context(), language="de", agent_id="conversation.better_assist"
    )
    speech = result.response.speech["plain"]["speech"]
    assert "*" not in speech and "-" not in speech
    assert "Die Lampe ist an." in speech
    system = fake_model.requests[0]["messages"][0]["content"]
    assert "read aloud" in system and "**bold**" not in system
    assert "· tile:" not in system


async def test_automation_profile_for_admins_only(
    hass: HomeAssistant,
    setup_integration: Any,
    hass_admin_user: Any,
    hass_read_only_user: Any,
) -> None:
    from homeassistant.helpers import llm

    from custom_components.better_assist.const import LLM_API_ID

    hass.states.async_set("automation.flur_licht", "on", {"friendly_name": "Flur Licht"})
    config = {
        "id": "1",
        "triggers": [{"trigger": "state", "entity_id": "light.flur_decke", "to": "on"}],
        "actions": [{"action": "light.turn_off", "target": {"entity_id": "light.ohne_label"}}],
    }
    with (
        patch(
            "custom_components.better_assist.tools.resolve_entity",
            return_value=(_Kind(config), "1"),
        ),
        patch.object(
            Policy,
            "privacy_map",
            return_value={"automation.flur_licht": "full", "light.flur_decke": "full"},
        ),
    ):
        api = await llm.async_get_api(
            hass,
            LLM_API_ID,
            llm.LLMContext("t", Context(user_id=hass_admin_user.id), "de", None, None),
        )
        result = await api.async_call_tool(
            llm.ToolInput("show", {"kind": "automation", "entity_ids": ["automation.flur_licht"]})
        )
        card = result.data["show"][0]
        assert card["rows"][0] == {"label": "Wenn", "text": "Flur Decke wird an"}
        # entities that are not shared are not named
        assert "Ohne Label" not in card["markdown"] and "nicht freigegeben" in card["markdown"]
        guest = await llm.async_get_api(
            hass,
            LLM_API_ID,
            llm.LLMContext("t", Context(user_id=hass_read_only_user.id), "de", None, None),
        )
        if "show" in [tool.name for tool in guest.tools]:
            denied = await guest.async_call_tool(
                llm.ToolInput(
                    "show", {"kind": "automation", "entity_ids": ["automation.flur_licht"]}
                )
            )
            assert denied.error


class _Kind:
    domain = "automation"
    path = "automations.yaml"

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def read(self, hass: HomeAssistant) -> Any:
        return [self.config]

    def get(self, data: Any, key: str) -> Any:
        return data[0]


async def test_switch_and_card_in_one_turn(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    service_calls: list[Any],
) -> None:
    client = await hass_ws_client(hass)
    card = {
        "type": "grid",
        "columns": 2,
        "cards": [
            {"type": "tile", "entity": "light.flur_decke", "tap_action": {"action": "toggle"}},
            {"type": "tile", "entity": "light.bad_spiegel", "tap_action": {"action": "toggle"}},
        ],
    }
    fake_model.answers = [
        block(
            {"tool": "control", "entity_id": "light.flur_decke", "action": "on"},
            {"tool": "control", "entity_id": "light.bad_spiegel", "action": "on"},
            show=[{"kind": "card", "card": card}],
        )
        + "Ich schalte beide schon mal ein und gebe dir die Schalter dazu."
    ]
    result = await send(client, "Licht in Flur und Bad an")
    assert len(fake_model.requests) == 1
    assert {d["entity_id"] for d in result["done"]} == {"light.flur_decke", "light.bad_spiegel"}
    grid = result["cards"][0]
    assert grid["configs"] == [card]
    assert [p["type"] for p in result["parts"]] == ["text", "card"]
    # several entities in "state" become one grid of tiles
    fake_model.answers = [block(show=["light.flur_decke", "light.bad_spiegel"]) + "Hier."]
    again = await send(client, "Zeig beide")
    assert again["cards"][0]["configs"][0]["type"] == "grid"


async def test_sloppy_show_is_mended(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    from homeassistant.helpers import llm

    from custom_components.better_assist.const import LLM_API_ID

    api = await llm.async_get_api(
        hass, LLM_API_ID, llm.LLMContext("t", Context(user_id=hass_admin_user.id), "de", None, None)
    )
    result = await api.async_call_tool(
        llm.ToolInput(
            "show",
            {
                "entity_id": ["sensor.flur_temperatur", "sensor.bad_co2"],
                "type": "history-graph",
                "days": 7,
                "title": "x" * 120,
                "chart_type": "line",
                "period": "daily",
            },
        )
    )
    assert not result.error, result.data
    card = result.data["show"][0]
    assert card["kind"] == "history" and card["hours"] == 168
    assert card["entity_ids"] == ["sensor.flur_temperatur", "sensor.bad_co2"]
    assert len(card["title"]) == 80
    stats = await api.async_call_tool(
        llm.ToolInput(
            "show",
            {
                "entity_ids": ["sensor.flur_temperatur"],
                "kind": "statistics-graph",
                "hours": 500,
                "stat_types": ["avg"],
            },
        )
    )
    assert stats.data["show"][0]["kind"] == "statistics"
    assert stats.data["show"][0]["hours"] == 500
    assert stats.data["show"][0]["stat_types"] == ["mean"]


def test_statistics_one_chart_per_unit() -> None:
    temp, hum = "sensor.temp", "sensor.feuchte"
    item = {
        "kind": "statistics",
        "entity_ids": [temp, hum],
        "hours": 168,
        "units": {temp: "°C", hum: "%"},
        "title": "Schlafzimmer",
    }
    [card] = card_configs(item)
    assert card["type"] == "vertical-stack"
    first, second = card["cards"]
    assert first["entities"] == [temp] and second["entities"] == [hum]
    assert first["title"] == "Schlafzimmer" and "title" not in second
    for chart in (first, second):
        assert chart["type"] == "statistics-graph"
        assert chart["stat_types"] == ["mean"] and chart["chart_type"] == "line"
        assert chart["days_to_show"] == 7 and chart["period"] == "hour"
    # same unit: one chart; explicit choices of the model stay
    same = {**item, "units": {temp: "°C", hum: "°C"}, "period": "day", "days": 30}
    same["stat_types"] = ["min", "max"]
    [one] = card_configs(same)
    assert one["type"] == "statistics-graph" and one["entities"] == [temp, hum]
    assert one["period"] == "day" and one["days_to_show"] == 30
    assert one["stat_types"] == ["min", "max"]
    # no hours, no days: a week
    [week] = card_configs({"kind": "statistics", "entity_ids": [temp]})
    assert week["days_to_show"] == 7


async def test_show_statistics_knows_units(
    hass: HomeAssistant, setup_integration: Any, hass_admin_user: Any
) -> None:
    from homeassistant.helpers import llm

    from custom_components.better_assist.const import LLM_API_ID

    hass.states.async_set("sensor.flur_temperatur", "20", {"unit_of_measurement": "°C"})
    hass.states.async_set("sensor.bad_co2", "600", {"unit_of_measurement": "ppm"})
    api = await llm.async_get_api(
        hass,
        LLM_API_ID,
        llm.LLMContext(
            platform="test",
            context=Context(user_id=hass_admin_user.id),
            language="de",
            assistant=None,
            device_id=None,
        ),
    )
    result = await api.async_call_tool(
        llm.ToolInput(
            "show",
            {
                "entity_ids": ["sensor.flur_temperatur", "sensor.bad_co2"],
                "kind": "statistics",
                "days": 7,
            },
        )
    )
    item = result.data["show"][0]
    assert item["units"] == {"sensor.flur_temperatur": "°C", "sensor.bad_co2": "ppm"}
    assert card_configs(item)[0]["type"] == "vertical-stack"


async def test_refused_card_gets_one_correction(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    from homeassistant.helpers import llm

    from custom_components.better_assist.tools import AnalyzeTool

    async def fake_analyze(self: Any, hass: Any, args: Any, ctx: Any) -> Any:
        return llm.ToolResult(data={"entity_id": "sensor.flur_temperatur", "mean": 18.0})

    hass.config.components.add("recorder")
    patcher = patch.object(AnalyzeTool, "_async_run", fake_analyze)
    patcher.start()
    client = await hass_ws_client(hass)
    # Read, then the card is refused in the last round: one extra round to fix it.
    fake_model.answers = [
        block({"tool": "analyze", "entity_id": ["sensor.flur_temperatur"], "days": 7}, more=True),
        block(show=[{"kind": "card", "card": {"type": "iframe", "url": "x"}}])
        + "Hier der Verlauf der letzten 7 Tage.",
        block(show=[{"kind": "history", "entity_ids": ["sensor.flur_temperatur"], "hours": 168}]),
    ]
    result = await send(client, "Zeig mir den Verlauf der Temperatur im Flur als Diagramm.")
    patcher.stop()
    assert len(fake_model.requests) == 3
    assert "card_not_allowed" in fake_model.requests[2]["messages"][-1]["content"]
    cards = [c for c in result["cards"] if c["kind"] == "history"]
    assert cards and cards[0]["configs"][0]["type"] == "history-graph"
    assert not any(c.get("fallback") for c in result["cards"])
    assert result["events"] == []
    step = next(s for s in result["activity"]["steps"] if s.get("tool") == "show")
    assert step["error"] and step["detail"]["error"] == "card_not_allowed"


async def test_no_card_without_model(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    """The integration never builds a card the model did not choose."""
    client = await hass_ws_client(hass)
    fake_model.answers = ["Im Flur waren es im Schnitt 18 Grad."]
    result = await send(client, "Zeig mir den Verlauf der Temperatur im Flur als Diagramm.")
    assert result["cards"] == [] and result["events"] == []
    assert len(fake_model.requests) == 1


async def test_refused_card_twice_gives_status_line(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    client = await hass_ws_client(hass)
    bad = block(show=[{"kind": "card", "card": {"type": "iframe", "url": "x"}}])
    fake_model.answers = [bad + "Hier die Karte.", bad + "Hier die Karte."]
    result = await send(client, "Zeig mir was", history_id="chat-2")
    assert len(fake_model.requests) == 2  # exactly one correction
    assert "nicht angezeigt" not in result["text"]  # the model's text stays as it is
    assert len(result["events"]) == 1
    line = result["events"][0]
    assert line["role"] == "event" and line["extra"]["kind"] == "card_failed"
    assert line["text"].startswith("Karte konnte nicht angezeigt werden: ")
    await client.send_json_auto_id(
        {"type": "better_assist/history/get", "conversation_id": "chat-2"}
    )
    messages = (await client.receive_json())["result"]["messages"]
    assert messages[-1]["role"] == "event" and messages[-2]["role"] == "assistant"


async def test_refused_card_correction_native(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_ws_client: Any
) -> None:
    from custom_components.better_assist.const import CONF_MODE, MODE_TOOLS

    entry = setup_integration
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_MODE: MODE_TOOLS}
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)

    def show(call_id: str, card: dict[str, Any]) -> dict[str, Any]:
        args = json.dumps(card)
        return {"tool_calls": [{"id": call_id, "name": "show", "arguments": args}]}

    fake_model.answers = [
        show("c1", {"kind": "card", "card": {"type": "iframe", "url": "x"}}),
        show("c2", {"kind": "history", "entity_ids": ["sensor.flur_temperatur"], "hours": 24}),
    ]
    result = await send(client, "Verlauf Flur")
    assert len(fake_model.requests) == 2
    assert fake_model.requests[1]["messages"][-1]["role"] == "tool"
    assert any(c["kind"] == "history" for c in result["cards"])
    assert result["events"] == []
