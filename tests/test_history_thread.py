"""One history per user: topics, the time window, releases, old stores, voice turns."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.better_assist.chat_history import (
    KIND_TOPIC,
    THREAD,
    _merge_into_thread,
    get_chat_history,
)

from .test_conversation import ask


def _ago(**kwargs: float) -> str:
    return (dt_util.utcnow() - timedelta(**kwargs)).isoformat()


async def test_recent_topic_window_limit(hass: HomeAssistant, setup_integration: Any) -> None:
    history = get_chat_history(hass)
    user = "u1"
    for role, text, time in [
        ("user", "alt", _ago(hours=20)),
        ("assistant", "alte Antwort", _ago(hours=20)),
        ("user", "vor dem Thema", _ago(hours=2)),
        ("assistant", "Antwort davor", _ago(hours=2)),
    ]:
        await history.async_append(user, "egal", {"role": role, "text": text, "time": time}, None)
    assert await history.async_topic(user, "de")
    # A second topic right after adds no second line.
    assert not await history.async_topic(user, "de")
    for index in range(8):
        role = "user" if index % 2 == 0 else "assistant"
        await history.async_append(
            user,
            THREAD,
            {"role": role, "text": f"m{index}", "time": _ago(minutes=30 - index)},
            None,
        )

    recent = await history.async_recent(user, limit=10, hours=12)
    assert [item["content"] for item in recent] == [f"m{index}" for index in range(8)]
    assert (await history.async_recent(user, limit=3, hours=12))[0]["content"] == "m5"
    assert await history.async_recent(user, limit=0, hours=12) == []

    conv = (await history.async_user(user))[THREAD]
    topics = [m for m in conv["messages"] if (m.get("extra") or {}).get("kind") == KIND_TOPIC]
    assert [m["text"] for m in topics] == ["Neues Thema"]


async def test_recent_window_without_topic(hass: HomeAssistant, setup_integration: Any) -> None:
    history = get_chat_history(hass)
    await history.async_append(
        "u2", THREAD, {"role": "user", "text": "gestern", "time": _ago(hours=13)}, None
    )
    await history.async_append(
        "u2", THREAD, {"role": "user", "text": "heute", "time": _ago(hours=1)}, None
    )
    assert [i["content"] for i in await history.async_recent("u2", 10, 12)] == ["heute"]


async def test_recent_drops_answers_of_ended_releases(
    hass: HomeAssistant, setup_integration: Any
) -> None:
    history = get_chat_history(hass)
    user = "u3"
    for message in [
        {"role": "user", "text": "Wie warm ist es im Bad?"},
        {"role": "assistant", "text": "21 Grad.", "extra": {"granted": "sensor.bad"}},
        {"role": "user", "text": "Und das Licht?"},
        {"role": "assistant", "text": "Aus."},
    ]:
        await history.async_append(user, THREAD, message, None)

    with_grant = await history.async_recent(user, 10, 12, grants={"sensor.bad"})
    assert "21 Grad." in [item["content"] for item in with_grant]

    without = await history.async_recent(user, 10, 12)
    assert [item["content"] for item in without] == ["Und das Licht?", "Aus."]


async def test_grants_end_with_topic(hass: HomeAssistant, setup_integration: Any) -> None:
    history = get_chat_history(hass)
    await history.async_append("u4", THREAD, {"role": "user", "text": "x"}, None)
    await history.async_add_grants("u4", "andere-id", {"sensor.bad": {"level": "read"}})
    grants = await history.async_grants("u4", "noch-eine-id")
    assert set(grants) == {"sensor.bad"}
    assert grants["sensor.bad"]["until"] > dt_util.utcnow().isoformat()
    await history.async_topic("u4", "de")
    assert await history.async_grants("u4", THREAD) == {}


async def test_save_with_other_id_only_appends(hass: HomeAssistant, setup_integration: Any) -> None:
    history = get_chat_history(hass)
    await history.async_append(
        "u5", THREAD, {"role": "user", "text": "neu", "time": _ago(minutes=5)}, None
    )
    await history.async_save(
        "u5",
        {
            "id": "pebble-123",
            "messages": [
                {"role": "user", "text": "älter", "time": _ago(minutes=10)},
                {"role": "assistant", "text": "neuer", "time": _ago(minutes=1)},
            ],
        },
    )
    convs = await history.async_user("u5")
    assert list(convs) == [THREAD]
    assert [m["text"] for m in convs[THREAD]["messages"]] == ["neu", "neuer"]


def test_merge_old_conversations() -> None:
    conversations = {
        "b": {
            "id": "b",
            "updated": "2026-12-02",
            "messages": [
                {"role": "user", "text": "zwei", "time": "2026-12-02T10:00:00"},
            ],
        },
        "a": {
            "id": "a",
            "updated": "2026-12-01",
            "grants": {"sensor.x": {}},
            "messages": [
                {"role": "user", "text": "eins", "time": "2026-12-01T10:00:00"},
            ],
        },
    }
    assert _merge_into_thread(conversations)
    assert list(conversations) == [THREAD]
    thread = conversations[THREAD]
    assert [m["text"] for m in thread["messages"]] == ["eins", "Neues Thema", "zwei"]
    assert thread["messages"][1]["extra"] == {"kind": KIND_TOPIC}
    assert "grants" not in thread
    assert thread["updated"] == "2026-12-02"
    assert not _merge_into_thread(conversations)


async def test_voice_turn_kept_for_the_user(
    hass: HomeAssistant, setup_integration: Any, fake_model: Any, hass_admin_user: Any
) -> None:
    fake_model.answers = ["Es sind 21 Grad.", "Gern."]
    await ask(hass, "Wie warm ist es?", hass_admin_user.id)
    # A new HA conversation (the old one ran out): the model still sees the turn.
    await ask(hass, "Danke", hass_admin_user.id)
    contents = [str(m.get("content")) for m in fake_model.requests[-1]["messages"]]
    assert any("Wie warm ist es?" in c for c in contents)
    assert any("Es sind 21 Grad." in c for c in contents)

    conv = (await get_chat_history(hass).async_user(hass_admin_user.id))[THREAD]
    voice = [m for m in conv["messages"] if (m.get("extra") or {}).get("via") == "voice"]
    assert [m["role"] for m in voice] == ["user", "assistant", "user", "assistant"]
