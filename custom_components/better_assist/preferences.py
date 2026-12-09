"""Personal preferences per Home Assistant user ("I like it warm in the bathroom").

The assistant never saves anything itself: it may only suggest a "remember?" chip (show
kind "remember"); a tap in the chat card saves it. Preferences do not expire, stay apart
from the chat history and go into the context of every message, compactly.

Websocket commands (any logged-in user, only their own):
* better_assist/preferences/list → {"preferences": [{id, text, created}], "max", "max_chars"}
* better_assist/preferences/add {"text"} → the new entry
* better_assist/preferences/update {"preference_id", "text"}
* better_assist/preferences/delete {"preference_id"}
"""

from __future__ import annotations

import re
from typing import Any
import uuid

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import probatio

from .const import DOMAIN

MAX_PREFERENCES = 30
MAX_CHARS = 200
DATA_PREFERENCES = f"{DOMAIN}_preferences"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def clean_text(text: str, limit: int = MAX_CHARS) -> str:
    """One line without control characters, cut to a length."""
    return " ".join(_CONTROL.sub(" ", text).split())[:limit]


class Preferences:
    """All users' preferences in one store."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the store (loaded on first use)."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.preferences", private=True)
        self._data: dict[str, list[dict[str, Any]]] | None = None

    async def async_list(self, user_id: str) -> list[dict[str, Any]]:
        """One user's preferences, oldest first."""
        if self._data is None:
            self._data = (await self._store.async_load() or {}).get("users", {})
        return self._data.setdefault(user_id, [])

    @callback
    def texts(self, user_id: str | None) -> list[str]:
        """Texts for the context (only once loaded; loading happens at setup)."""
        if not user_id or self._data is None:
            return []
        return [item["text"] for item in self._data.get(user_id, [])]

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"users": self._data or {}}, 2)

    async def async_add(self, user_id: str, text: str) -> dict[str, Any]:
        """Add one preference (raises ValueError when full or empty)."""
        items = await self.async_list(user_id)
        text = clean_text(text)
        if not text:
            raise ValueError("empty")
        if any(item["text"].casefold() == text.casefold() for item in items):
            return next(item for item in items if item["text"].casefold() == text.casefold())
        if len(items) >= MAX_PREFERENCES:
            raise ValueError("full")
        item = {"id": uuid.uuid4().hex[:10], "text": text, "created": dt_util.utcnow().isoformat()}
        items.append(item)
        self._save()
        return item

    async def async_update(self, user_id: str, preference_id: str, text: str) -> dict[str, Any]:
        """Change the text of one preference."""
        for item in await self.async_list(user_id):
            if item["id"] == preference_id:
                if not (text := clean_text(text)):
                    raise ValueError("empty")
                item["text"] = text
                self._save()
                return item
        raise KeyError(preference_id)

    async def async_delete(self, user_id: str, preference_id: str) -> bool:
        """Delete one preference."""
        items = await self.async_list(user_id)
        kept = [item for item in items if item["id"] != preference_id]
        if len(kept) == len(items):
            return False
        items[:] = kept
        self._save()
        return True

    async def async_load(self) -> None:
        """Load once (so the context can be built synchronously)."""
        if self._data is None:
            self._data = (await self._store.async_load() or {}).get("users", {})


@callback
def get_preferences(hass: HomeAssistant) -> Preferences:
    """The shared preferences store."""
    if DATA_PREFERENCES not in hass.data:
        hass.data[DATA_PREFERENCES] = Preferences(hass)
    return hass.data[DATA_PREFERENCES]


@websocket_api.websocket_command({probatio.Required("type"): f"{DOMAIN}/preferences/list"})
@websocket_api.async_response
async def ws_preferences_list(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The user's preferences."""
    items = await get_preferences(hass).async_list(connection.user.id)
    connection.send_result(
        msg["id"], {"preferences": items, "max": MAX_PREFERENCES, "max_chars": MAX_CHARS}
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/preferences/add",
        probatio.Required("text"): probatio.All(str, probatio.Length(min=1, max=1000)),
    }
)
@websocket_api.async_response
async def ws_preferences_add(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save a preference (a deliberate tap in the chat card)."""
    try:
        item = await get_preferences(hass).async_add(connection.user.id, msg["text"])
    except ValueError as err:
        connection.send_error(msg["id"], str(err), f"preference not saved: {err}")
        return
    connection.send_result(msg["id"], item)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/preferences/update",
        probatio.Required("preference_id"): str,
        probatio.Required("text"): probatio.All(str, probatio.Length(min=1, max=1000)),
    }
)
@websocket_api.async_response
async def ws_preferences_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Change a preference."""
    try:
        item = await get_preferences(hass).async_update(
            connection.user.id, msg["preference_id"], msg["text"]
        )
    except KeyError:
        connection.send_error(msg["id"], "not_found", "unknown preference")
        return
    except ValueError:
        connection.send_error(msg["id"], "empty", "the text is empty")
        return
    connection.send_result(msg["id"], item)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/preferences/delete",
        probatio.Required("preference_id"): str,
    }
)
@websocket_api.async_response
async def ws_preferences_delete(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete a preference."""
    deleted = await get_preferences(hass).async_delete(connection.user.id, msg["preference_id"])
    connection.send_result(msg["id"], {"deleted": deleted})
