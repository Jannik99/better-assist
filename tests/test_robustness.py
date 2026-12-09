"""Broken answers from the model: what the agent loop makes of them."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
import pytest

from .test_answer import send

ON = '{"tool": "control", "entity_id": "light.flur_decke", "action": "on"}'


@pytest.mark.parametrize(
    ("answer", "switched", "text"),
    [
        # Cut off after the arguments: the call is complete, so it runs.
        ('```aktionen\n{"aktionen": [' + ON[:-1], True, "Erledigt"),
        # Cut off inside an ID: nothing runs, no invented answer.
        (
            '```aktionen\n{"aktionen": [{"tool": "control", "entity_id": "light.flur_de',
            False,
            "keine Antwort",
        ),
        ("", False, "keine Antwort"),
        ("  \n ", False, "keine Antwort"),
        (
            '```aktionen\n{"aktionen": [{"tool": "turn_on", "entity_id": "light.flur_decke"}]}\n```\nAn.',
            False,
            "nicht verfügbar",
        ),
        # JSON without the fence, a plain tool line, a trailing comma.
        ('{"aktionen": [' + ON + "]}", True, "Erledigt"),
        (
            'control {"entity_id": "light.flur_decke", "action": "on"}\nIst an.',
            True,
            "Ist an",
        ),
        ('```aktionen\n{"aktionen": [' + ON[:-1] + ",}]}\n```\nAn.", True, "An."),
    ],
)
async def test_broken_answers(
    hass: HomeAssistant,
    setup_integration: Any,
    fake_model: Any,
    hass_ws_client: Any,
    service_calls: Any,
    answer: str,
    switched: bool,
    text: str,
) -> None:
    client = await hass_ws_client(hass)
    fake_model.answers = [answer, "Fertig.", "Fertig."]
    result = await send(client, "Mach das Licht im Flur an")
    assert bool(service_calls) is switched
    assert text in result["text"]
