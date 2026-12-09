"""Chat history, kept in Home Assistant per user: ONE thread on every device and way.

Chat cards, the Assist dialog and voice with a known user all write to the same thread
(``THREAD``). "New topic" adds a separator; the model sees the messages after the last
separator (a few, from the last hours, see ``async_recent``). Conversation IDs a client
sends are only labels now: every one maps to the thread. Releases allowed in a chat
("this time") belong to the thread until the next separator or ``GRANT_HOURS``.

Cards are kept as references only (kind, entities, period, options), never with
measured values: reopened, they show the current state. Pictures only as small
thumbnails. Limits (options): days, conversations and messages per user; the oldest
go first.

Websocket commands (any logged-in user, only their own history):
* better_assist/history/list → {"conversations": [{id, title, preview, updated, count}],
  "limits"}
* better_assist/history/get {"conversation_id"} → the conversation
* better_assist/history/save {"conversation": {id, title?, messages: [...]}} replaces it
* better_assist/history/append {"conversation_id", "message", "title"?} adds one message
* better_assist/history/delete {"conversation_id"?} deletes one, or all without an ID
"""

from __future__ import annotations

from collections.abc import Container
from datetime import timedelta
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import probatio

from .const import (
    CONF_CHAT_CONVERSATIONS,
    CONF_CHAT_DAYS,
    CONF_CHAT_MESSAGES,
    DEFAULT_OPTIONS,
    DOMAIN,
)

STORAGE_VERSION = 1
SAVE_DELAY = 5
DATA_CHAT = f"{DOMAIN}_chat_history"
# The one conversation per user.
THREAD = "verlauf"
# A status line that starts a new topic (the model sees nothing before it).
KIND_TOPIC = "topic"
TOPIC_TEXT = {"de": "Neues Thema", "en": "New topic"}
# Releases "for this conversation" end with the topic, at the latest after these hours.
GRANT_HOURS = 12

# Keys of a card reference (what show returns); everything else is dropped.
CARD_KEYS = frozenset(
    {
        "kind",
        "entity_ids",
        "title",
        "hours",
        "units",
        "chart",
        "period",
        "stat_types",
        "forecast",
        "days",
        "card",
        "access",
        "level",
        # Access requests ("may I read this?").
        "request_id",
        "what",
        "why",
        "permanent",
        "admin",
        "status",
        # Answer options to tap ("offer_choices").
        "choice_id",
        "question",
        "options",
        "allow_free_text",
        "chosen",
        # A change proposal (approve / reject / undo in the card).
        "proposal_id",
        "proposal",
        # Built by Better Assist: standard HA card configurations, a short plain text,
        # the automation profile (rows, markdown) and an editor link.
        "configs",
        "speech",
        "rows",
        "markdown",
        "url",
    }
)
MAX_THUMBNAIL = 60_000

_MESSAGE = probatio.Schema(
    {
        # "event": a status line (a decision, a task for later), no speech bubble.
        probatio.Required("role"): probatio.In(["user", "assistant", "event"]),
        probatio.Optional("text", default=""): probatio.All(str, probatio.Length(max=8000)),
        probatio.Optional("time"): probatio.All(str, probatio.Length(max=40)),
        probatio.Optional("id"): probatio.All(str, probatio.Length(max=64)),
        probatio.Optional("cards"): probatio.All([dict], probatio.Length(max=16)),
        # The order of text and cards (see answer.py).
        probatio.Optional("parts"): probatio.All([dict], probatio.Length(max=32)),
        probatio.Optional("image"): probatio.All(
            str,
            probatio.Match(r"^data:image/(jpeg|png|webp);base64,"),
            probatio.Length(max=MAX_THUMBNAIL),
        ),
        # Small extras of the chat UI (e.g. which agent answered).
        probatio.Optional("extra"): dict,
    }
)
_CONVERSATION = probatio.Schema(
    {
        probatio.Required("id"): probatio.All(str, probatio.Length(min=1, max=64)),
        probatio.Optional("title"): probatio.All(str, probatio.Length(max=120)),
        probatio.Optional("messages", default=[]): probatio.All(
            [_MESSAGE], probatio.Length(max=5000)
        ),
    }
)


def _clean_message(message: dict[str, Any]) -> dict[str, Any]:
    result = dict(message)
    result.setdefault("time", dt_util.utcnow().isoformat())
    if cards := result.get("cards"):
        result["cards"] = [
            {key: value for key, value in card.items() if key in CARD_KEYS} for card in cards
        ]
    if extra := result.get("extra"):
        small = {
            key: value
            for key, value in extra.items()
            if isinstance(value, (str, int, float, bool)) and len(str(value)) <= 300
        }
        result["extra"] = dict(list(small.items())[:10])
    return result


class ChatHistory:
    """All users' chat histories in one store."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the store (loaded on first use)."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.chat_history", private=True
        )
        self._data: dict[str, dict[str, dict[str, Any]]] | None = None

    async def async_users(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Return {user_id: {conversation_id: conversation}}, loading once."""
        if self._data is None:
            stored = await self._store.async_load() or {}
            self._data = stored.get("users", {})
            if any(_merge_into_thread(convs) for convs in self._data.values()):
                self._save()
        return self._data

    @callback
    def limits(self) -> dict[str, int]:
        """Return the limits from the options of the loaded entry."""
        options: dict[str, Any] = dict(DEFAULT_OPTIONS)
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                options.update(entry.options)
                break
        return {
            "days": int(options[CONF_CHAT_DAYS]),
            "conversations": int(options[CONF_CHAT_CONVERSATIONS]),
            "messages": int(options[CONF_CHAT_MESSAGES]),
        }

    async def async_user(self, user_id: str) -> dict[str, dict[str, Any]]:
        """Return one user's conversations (pruned)."""
        users = await self.async_users()
        conversations = users.setdefault(user_id, {})
        if self._prune(conversations):
            self._save()
        return conversations

    @callback
    def _prune(self, conversations: dict[str, dict[str, Any]]) -> bool:
        """Apply the limits; oldest first. Return whether something was removed."""
        limits = self.limits()
        changed = False
        oldest = (dt_util.utcnow() - timedelta(days=limits["days"])).isoformat()
        for conv_id, conv in list(conversations.items()):
            kept = [m for m in conv["messages"] if m.get("time", "") >= oldest]
            if len(kept) != len(conv["messages"]):
                conv["messages"] = kept
                changed = True
            if not kept:
                del conversations[conv_id]
                changed = True
        order = sorted(conversations.values(), key=lambda conv: conv["updated"])
        while len(order) > limits["conversations"]:
            del conversations[order.pop(0)["id"]]
            changed = True
        total = sum(len(conv["messages"]) for conv in order)
        while total > limits["messages"] and order:
            conv = order[0]
            drop = min(total - limits["messages"], len(conv["messages"]))
            conv["messages"] = conv["messages"][drop:]
            total -= drop
            changed = True
            if not conv["messages"]:
                del conversations[conv["id"]]
                order.pop(0)
        return changed

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"users": self._data or {}}, SAVE_DELAY)

    async def async_save(self, user_id: str, conversation: dict[str, Any]) -> dict[str, Any]:
        """Replace the thread (its own ID), or add the newer messages of another ID."""
        conversations = await self.async_user(user_id)
        messages = [_clean_message(message) for message in conversation["messages"]]
        if conversation["id"] != THREAD:
            # A client's own conversation ID: never replace the thread, only add.
            thread = conversations.get(THREAD) or {"messages": []}
            last = max((m.get("time", "") for m in thread["messages"]), default="")
            for message in messages:
                if message.get("time", "") > last:
                    await self.async_append(user_id, THREAD, message, None)
            return _summary(
                conversations.get(THREAD) or {"id": THREAD, "title": "", "messages": []}
            )
        conv = {
            "id": conversation["id"],
            "title": conversation.get("title") or _title(messages),
            "updated": dt_util.utcnow().isoformat(),
            "messages": messages,
        }
        if grants := conversations.get(conv["id"], {}).get("grants"):
            conv["grants"] = grants
        conversations[conv["id"]] = conv
        self._prune(conversations)
        self._save()
        return _summary(conversations.get(conv["id"], conv))

    async def async_append(
        self, user_id: str, conversation_id: str, message: dict[str, Any], title: str | None
    ) -> dict[str, Any]:
        """Add one message to the user's thread (any conversation ID maps to it)."""
        conversation_id = THREAD
        conversations = await self.async_user(user_id)
        conv = conversations.setdefault(
            conversation_id, {"id": conversation_id, "title": "", "messages": []}
        )
        conv["messages"].append(_clean_message(message))
        conv["title"] = title or conv["title"] or _title(conv["messages"])
        conv["updated"] = dt_util.utcnow().isoformat()
        self._prune(conversations)
        self._save()
        return _summary(conversations.get(conversation_id, conv))

    async def async_update_card(
        self,
        user_id: str | None,
        conversation_id: str | None,
        key: str,
        value: str,
        changes: dict[str, Any],
    ) -> bool:
        """Change the newest card with ``card[key] == value`` (e.g. a choice's status)."""
        if not user_id or not conversation_id:
            return False
        conv = (await self.async_user(user_id)).get(THREAD)
        for message in reversed(conv["messages"] if conv else []):
            for card in message.get("cards") or []:
                if card.get(key) == value:
                    card.update({k: v for k, v in changes.items() if k in CARD_KEYS})
                    self._save()
                    return True
        return False

    async def async_grants(
        self, user_id: str | None, conversation_id: str | None
    ) -> dict[str, dict[str, Any]]:
        """Releases allowed in the thread (until the next topic or GRANT_HOURS)."""
        if not user_id or not conversation_id:
            return {}
        conv = (await self.async_user(user_id)).get(THREAD)
        now = dt_util.utcnow().isoformat()
        return {
            entity_id: grant
            for entity_id, grant in ((conv or {}).get("grants") or {}).items()
            if grant.get("until", now) >= now
        }

    async def async_add_grants(
        self, user_id: str, conversation_id: str, grants: dict[str, dict[str, Any]]
    ) -> None:
        """Allow reading entities in the thread (until the next topic or GRANT_HOURS)."""
        conversation_id = THREAD
        until = (dt_util.utcnow() + timedelta(hours=GRANT_HOURS)).isoformat()
        grants = {entity_id: {**grant, "until": until} for entity_id, grant in grants.items()}
        conversations = await self.async_user(user_id)
        conv = conversations.setdefault(
            conversation_id,
            {
                "id": conversation_id,
                "title": "",
                "messages": [],
                "updated": dt_util.utcnow().isoformat(),
            },
        )
        conv["grants"] = {**(conv.get("grants") or {}), **grants}
        self._save()

    async def async_topic(self, user_id: str, language: str | None) -> bool:
        """Start a new topic: a separator, and releases of the old topic end."""
        conv = (await self.async_user(user_id)).get(THREAD)
        if conv is None or not conv["messages"]:
            return False
        conv.pop("grants", None)
        if (conv["messages"][-1].get("extra") or {}).get("kind") == KIND_TOPIC:
            self._save()
            return False
        lang = "de" if (language or "").startswith("de") else "en"
        await self.async_append(
            user_id,
            THREAD,
            {"role": "event", "text": TOPIC_TEXT[lang], "extra": {"kind": KIND_TOPIC}},
            None,
        )
        return True

    async def async_recent(
        self, user_id: str, limit: int, hours: float, grants: Container[str] = ()
    ) -> list[dict[str, str]]:
        """What the model sees: user and assistant texts after the last topic, from the
        last ``hours``, at most ``limit``. Answers that needed a release which has ended
        (``extra.granted``) are left out, with the question before them."""
        if limit <= 0:
            return []
        conv = (await self.async_user(user_id)).get(THREAD)
        messages = (conv or {}).get("messages") or []
        start = 0
        for index, message in enumerate(messages):
            if (message.get("extra") or {}).get("kind") == KIND_TOPIC:
                start = index + 1
        oldest = (dt_util.utcnow() - timedelta(hours=hours)).isoformat()
        items: list[dict[str, str]] = []
        for message in messages[start:]:
            if message.get("time", "") < oldest or message["role"] not in ("user", "assistant"):
                continue
            granted = str((message.get("extra") or {}).get("granted") or "").split(",")
            granted = [entity_id for entity_id in granted if entity_id]
            if granted and not all(entity_id in grants for entity_id in granted):
                if items and items[-1]["role"] == "user":
                    items.pop()
                continue
            if not (text := message.get("text")):
                continue
            if items and items[-1]["role"] == message["role"]:
                items[-1]["content"] += f"\n{text}"
            else:
                items.append({"role": message["role"], "content": text})
        return items[-limit:]

    async def async_delete(self, user_id: str, conversation_id: str | None) -> int:
        """Delete one conversation or all of a user; return how many."""
        conversations = await self.async_user(user_id)
        if conversation_id is None:
            count = len(conversations)
            conversations.clear()
        else:
            count = 1 if conversations.pop(THREAD, None) else 0  # any ID: the history
        self._save()
        return count


def _merge_into_thread(conversations: dict[str, dict[str, Any]]) -> bool:
    """Older stores kept several conversations: one thread, a topic line between them."""
    others = [conv for conv_id, conv in conversations.items() if conv_id != THREAD]
    if not others:
        return False
    parts = sorted(
        [*others, *([conversations[THREAD]] if THREAD in conversations else [])],
        key=lambda conv: min((m.get("time", "") for m in conv["messages"]), default=""),
    )
    messages: list[dict[str, Any]] = []
    for conv in parts:
        if messages and conv["messages"]:
            first = conv["messages"][0].get("time", "")
            messages.append(
                {
                    "role": "event",
                    "text": TOPIC_TEXT["de"],
                    "time": first,
                    "extra": {"kind": KIND_TOPIC},
                }
            )
        messages.extend(conv["messages"])
    conversations.clear()
    conversations[THREAD] = {
        "id": THREAD,
        "title": "",
        "updated": max((conv.get("updated") or "" for conv in parts), default=""),
        "messages": messages,
    }
    return True


def _title(messages: list[dict[str, Any]]) -> str:
    first = next((m["text"] for m in messages if m["role"] == "user" and m.get("text")), "")
    return first[:60]


def _summary(conv: dict[str, Any]) -> dict[str, Any]:
    preview = next(
        (m["text"] for m in conv["messages"] if m["role"] == "user" and m.get("text")), ""
    )
    return {
        "id": conv["id"],
        "title": conv["title"],
        "preview": preview[:80],
        "updated": conv.get("updated"),
        "count": len(conv["messages"]),
    }


@callback
def get_chat_history(hass: HomeAssistant) -> ChatHistory:
    """The shared chat history."""
    return _history(hass)


@callback
def _history(hass: HomeAssistant) -> ChatHistory:
    if DATA_CHAT not in hass.data:
        hass.data[DATA_CHAT] = ChatHistory(hass)
    return hass.data[DATA_CHAT]


@websocket_api.websocket_command({probatio.Required("type"): f"{DOMAIN}/history/list"})
@websocket_api.async_response
async def ws_history_list(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The user's conversations, newest first."""
    history = _history(hass)
    conversations = await history.async_user(connection.user.id)
    connection.send_result(
        msg["id"],
        {
            "conversations": [
                _summary(conv)
                for conv in sorted(
                    conversations.values(), key=lambda conv: conv["updated"], reverse=True
                )
            ],
            "limits": history.limits(),
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/history/get",
        probatio.Required("conversation_id"): str,
    }
)
@websocket_api.async_response
async def ws_history_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """One conversation with all messages."""
    conversations = await _history(hass).async_user(connection.user.id)
    # Old links and clients keep their own IDs: they all show the one history.
    if (conv := conversations.get(THREAD)) is None:
        connection.send_error(msg["id"], "not_found", "unknown conversation")
        return
    connection.send_result(msg["id"], conv)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/history/save",
        probatio.Required("conversation"): _CONVERSATION,
    }
)
@websocket_api.async_response
async def ws_history_save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Replace one conversation."""
    result = await _history(hass).async_save(connection.user.id, msg["conversation"])
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/history/append",
        probatio.Required("conversation_id"): probatio.All(str, probatio.Length(min=1, max=64)),
        probatio.Required("message"): _MESSAGE,
        probatio.Optional("title"): probatio.All(str, probatio.Length(max=120)),
    }
)
@websocket_api.async_response
async def ws_history_append(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add one message to a conversation."""
    result = await _history(hass).async_append(
        connection.user.id, msg["conversation_id"], msg["message"], msg.get("title")
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/history/delete",
        probatio.Optional("conversation_id"): str,
    }
)
@websocket_api.async_response
async def ws_history_delete(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete one conversation, or all of the user's."""
    count = await _history(hass).async_delete(connection.user.id, msg.get("conversation_id"))
    connection.send_result(msg["id"], {"deleted": count})
