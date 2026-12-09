"""Activity records: what the assistant did for one answer ("what did it look at").

One record per answer (format version 1), kept with the conversation:

    {
      "version": 1,
      "turn_id": "…",               # the context ID of the message
      "conversation_id": "…",
      "time": "2026-12-07T14:32:05+00:00",
      "agent": "conversation.better_assist",
      "duration_ms": 3412,
      "cost": {"requests": 1, "tokens_in": 5400, "tokens_out": 80, "estimated": false},
      "steps": [
        {"kind": "context", "title": "Home context", "entities": 42, "duration_ms": 3,
         "detail": {"areas": ["Kitchen"], "display_only": 1}},
        {"kind": "request", "title": "Model request", "duration_ms": 2900,
         "cost": {"requests": 1, "tokens_in": 5400, "tokens_out": 80}},
        {"kind": "tool", "tool": "control", "title": "control", "entities": ["light.x"],
         "duration_ms": 120, "error": false},
        {"kind": "local", "title": "…", "duration_ms": 40}
      ]
    }

Kinds: context, request, tool, local (answered without the model: a spoken "yes",
"undo that"), confirm (an action waits for a "yes"), check (the answer claimed a lookup
although no tool read anything; a note was added), access (an access request card was
added). "sources" lists web search sources [{title, url, domain}] when the server sends
them. Titles are short and in English
(cards translate by kind and tool). No reasoning is requested from the model.

The option "Record activity" switches this off: then nothing is stored.

Websocket (any user, own conversations only):
* better_assist/activity {"conversation_id", "limit"?} → {"records": [...]} oldest first
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import probatio

from .const import CONF_CHAT_DAYS, DEFAULT_OPTIONS, DOMAIN, EVENT_ACTIVITY

VERSION = 1
MAX_RECORDS_PER_CONVERSATION = 100
MAX_CONVERSATIONS = 200
DATA_ACTIVITY = f"{DOMAIN}_activity"


class ActivityLog:
    """Activity records of all users, per conversation."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the store (loaded on first use)."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.activity", private=True)
        self._data: dict[str, dict[str, Any]] | None = None

    async def async_load(self) -> dict[str, dict[str, Any]]:
        """{conversation_id: {"user_id", "updated", "records": [...]}}."""
        if self._data is None:
            self._data = (await self._store.async_load() or {}).get("conversations", {})
        return self._data

    @callback
    def _days(self) -> int:
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                return int({**DEFAULT_OPTIONS, **entry.options}[CONF_CHAT_DAYS])
        return int(DEFAULT_OPTIONS[CONF_CHAT_DAYS])

    async def async_add(self, user_id: str | None, record: dict[str, Any]) -> None:
        """Store one record."""
        data = await self.async_load()
        conv_id = record.get("conversation_id") or "-"
        conv = data.setdefault(conv_id, {"user_id": user_id, "records": []})
        if conv["user_id"] != user_id:
            return
        conv["records"] = [*conv["records"], record][-MAX_RECORDS_PER_CONVERSATION:]
        conv["updated"] = dt_util.utcnow().isoformat()
        self._prune(data)
        self._store.async_delay_save(lambda: {"conversations": self._data or {}}, 5)
        self.hass.bus.async_fire(
            EVENT_ACTIVITY, {"conversation_id": conv_id, "turn_id": record.get("turn_id")}
        )

    @callback
    def _prune(self, data: dict[str, dict[str, Any]]) -> None:
        oldest = (dt_util.utcnow() - timedelta(days=self._days())).isoformat()
        for conv_id in [cid for cid, conv in data.items() if conv.get("updated", "") < oldest]:
            del data[conv_id]
        if len(data) > MAX_CONVERSATIONS:
            for conv_id in sorted(data, key=lambda cid: data[cid].get("updated", ""))[
                : len(data) - MAX_CONVERSATIONS
            ]:
                del data[conv_id]

    async def async_get(self, user_id: str, conversation_id: str) -> list[dict[str, Any]]:
        """Records of one conversation of this user."""
        conv = (await self.async_load()).get(conversation_id)
        if conv is None or conv["user_id"] != user_id:
            return []
        return list(conv["records"])


@callback
def get_activity(hass: HomeAssistant) -> ActivityLog:
    """The shared activity log."""
    if DATA_ACTIVITY not in hass.data:
        hass.data[DATA_ACTIVITY] = ActivityLog(hass)
    return hass.data[DATA_ACTIVITY]


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/activity",
        probatio.Required("conversation_id"): str,
        probatio.Optional("limit", default=50): probatio.All(int, probatio.Range(1, 100)),
    }
)
@websocket_api.async_response
async def ws_activity(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Activity records of one conversation."""
    records = await get_activity(hass).async_get(connection.user.id, msg["conversation_id"])
    connection.send_result(msg["id"], {"version": VERSION, "records": records[-msg["limit"] :]})
