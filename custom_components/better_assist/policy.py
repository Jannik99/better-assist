"""Who may do what: roles (HA users) and privacy levels (labels).

Two independent checks decide every read and every action:

* The **role** of the HA user behind the request (admin, normal user, guest, or no user
  at all, e.g. a voice satellite) maps to a permission level. The level decides which
  tools exist and which domains may be controlled.
* The **privacy level** of the entity comes from its labels: "full" (state and
  attributes), "coarse" (state only, no attributes, no history), "display" (the model
  knows name, kind and area, never a value; chat cards show it, rendered locally) or
  "never". Entities without one of the configured labels count as "never". The
  strictest label wins.

Some domains are never readable, whatever their labels say; a few of them (people,
locations) may still be released for display. An administrator can release an entity
once from a chat card; such a grant lasts a few minutes and changes no label.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
import time
from typing import Any, Literal

from homeassistant.components.homeassistant.exposed_entities import (
    async_should_expose,
)
from homeassistant.core import (
    Context,
    HomeAssistant,
    callback,
    split_entity_id,
    valid_entity_id,
)
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_CARD_TYPES,
    CONF_GUEST_USERS,
    CONF_LABELS_COARSE,
    CONF_LABELS_DISPLAY,
    CONF_LABELS_FULL,
    CONF_LABELS_NEVER,
    CONF_REMEMBER_LIST,
    CONF_REQUIRE_EXPOSED,
    CONF_ROLE_ADMIN,
    CONF_ROLE_GUEST,
    CONF_ROLE_NO_USER,
    CONF_ROLE_USER,
    CONF_SHOW_HIDDEN,
    CONF_TOOLS,
    DEFAULT_OPTIONS,
    LEVEL_ADMIN,
    LEVEL_EVERYDAY,
    LEVEL_GUEST,
    LEVEL_NONE,
    LEVEL_READ,
)

type Privacy = Literal["full", "coarse", "display", "never"]

# Releases for the conversation of the running turn (access requests allowed "for this
# conversation"): entity_id → {"level": Privacy, "config": bool}. Set by the agent and
# chat/send; asyncio tasks of the turn (tool calls) inherit it.
CONVERSATION_GRANTS: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar(
    "better_assist_conversation_grants", default=None
)

# From most to least open; the strictest wins.
PRIVACY_ORDER: tuple[Privacy, ...] = ("full", "coarse", "display", "never")
READABLE: frozenset[str] = frozenset({"full", "coarse"})

# Never read or touched, whatever the labels say (people, places, private data, security).
# To-do lists are readable with a label (full: read and edit, coarse: add only).
NEVER_DOMAINS: frozenset[str] = frozenset(
    {
        "person",
        "device_tracker",
        "zone",
        "calendar",
        "notify",
        "tts",
        "stt",
        "conversation",
        "ai_task",
        "assist_satellite",
        "camera",
        "image",
        "lock",
        "alarm_control_panel",
        "update",
        "event",
        "wake_word",
    }
)

# A releasing label (full or coarse) still means "display" here: harmless to show, but
# never read by the model (people, places, calendars and locks need the display label).
DISPLAY_WHEN_RELEASED: frozenset[str] = frozenset({"update"})

# Never shown either (no values to show, or pictures).
NEVER_DISPLAY_DOMAINS: frozenset[str] = frozenset(
    {
        "notify",
        "tts",
        "stt",
        "conversation",
        "ai_task",
        "assist_satellite",
        "camera",
        "image",
        "wake_word",
    }
)

# Domains each permission level may control (switch or set). Reading is allowed for
# every level except "none"; the privacy level of the entity still applies.
_GUEST_CONTROL = frozenset({"light", "cover", "media_player", "fan", "scene"})
_EVERYDAY_CONTROL = _GUEST_CONTROL | frozenset(
    {"switch", "climate", "vacuum", "humidifier", "valve", "water_heater"}
)
_ADMIN_CONTROL = _EVERYDAY_CONTROL | frozenset(
    {
        "script",
        "automation",
        "input_boolean",
        "input_number",
        "input_select",
        "input_button",
        "button",
        "timer",
        "number",
        "select",
    }
)
CONTROL_DOMAINS: dict[str, frozenset[str]] = {
    LEVEL_ADMIN: _ADMIN_CONTROL,
    LEVEL_EVERYDAY: _EVERYDAY_CONTROL,
    LEVEL_GUEST: _GUEST_CONTROL,
    LEVEL_READ: frozenset(),
    LEVEL_NONE: frozenset(),
}

TOOL_GET_STATE = "get_state"
TOOL_CONTROL = "control"
# Old name of "analyze" (still accepted in the options).
TOOL_HISTORY = "history"
TOOL_ANALYZE = "analyze"
TOOL_WEATHER = "weather"
TOOL_LISTS = "lists"
TOOL_MEDIA = "media"
TOOL_WATCH = "watch"
TOOL_REMEMBER = "remember_for_later"
# Not switchable: shows cards in chat UIs and costs nothing.
TOOL_SHOW = "show"
# Not switchable either: asks for access instead of guessing (a card in chat UIs).
TOOL_REQUEST = "request_access"
# Answer options to tap (a card in chat UIs).
TOOL_CHOICES = "offer_choices"
# A short example for one card type.
TOOL_CARD_HELP = "card_help"
# Only for administrators (not in the tools selector). Reading (configuration, traces,
# logs) is always allowed for an administrator with a user; proposing changes needs
# admin mode when the option "admin_switch" is on.
TOOL_GET_CONFIG = "get_config"
TOOL_PROPOSE = "propose_change"
TOOL_DIAGNOSE = "diagnose"
ADMIN_READ_TOOLS = (TOOL_GET_CONFIG, TOOL_DIAGNOSE)
ADMIN_TOOLS = (TOOL_GET_CONFIG, TOOL_PROPOSE, TOOL_DIAGNOSE)

ALL_TOOLS = (
    TOOL_GET_STATE,
    TOOL_CONTROL,
    TOOL_ANALYZE,
    TOOL_WEATHER,
    TOOL_LISTS,
    TOOL_MEDIA,
    TOOL_WATCH,
    TOOL_REMEMBER,
)

TOOLS_BY_LEVEL: dict[str, tuple[str, ...]] = {
    LEVEL_ADMIN: ALL_TOOLS,
    LEVEL_EVERYDAY: (
        TOOL_GET_STATE,
        TOOL_CONTROL,
        TOOL_ANALYZE,
        TOOL_WEATHER,
        TOOL_LISTS,
        TOOL_MEDIA,
        TOOL_WATCH,
    ),
    LEVEL_GUEST: (TOOL_GET_STATE, TOOL_CONTROL, TOOL_WEATHER, TOOL_MEDIA),
    LEVEL_READ: (TOOL_GET_STATE, TOOL_WEATHER),
    LEVEL_NONE: (),
}


@dataclass(frozen=True, slots=True)
class Policy:
    """Home-wide policy built from the config entry options."""

    labels_full: frozenset[str]
    labels_coarse: frozenset[str]
    labels_never: frozenset[str]
    role_admin: str
    role_user: str
    role_guest: str
    role_no_user: str
    guest_users: frozenset[str]
    require_exposed: bool
    remember_list: str | None
    tools_enabled: frozenset[str]
    # Cards may name entities the model cannot read (it only learns name and ID).
    show_hidden: bool = False
    card_types: tuple[str, ...] = ()
    labels_display: frozenset[str] = frozenset()
    # One-time releases from a chat card: entity_id → (level, expires as monotonic time).
    grants: dict[str, tuple[Privacy, float]] = field(default_factory=dict, compare=False)

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> Policy:
        """Create the policy from config entry options (defaults filled in)."""
        opts = {**DEFAULT_OPTIONS, **options}
        return cls(
            labels_full=frozenset(opts[CONF_LABELS_FULL]),
            labels_coarse=frozenset(opts[CONF_LABELS_COARSE]),
            labels_never=frozenset(opts[CONF_LABELS_NEVER]),
            role_admin=opts[CONF_ROLE_ADMIN],
            role_user=opts[CONF_ROLE_USER],
            role_guest=opts[CONF_ROLE_GUEST],
            role_no_user=opts[CONF_ROLE_NO_USER],
            guest_users=frozenset(opts[CONF_GUEST_USERS]),
            require_exposed=bool(opts[CONF_REQUIRE_EXPOSED]),
            remember_list=opts.get(CONF_REMEMBER_LIST) or None,
            tools_enabled=frozenset(opts[CONF_TOOLS]),
            show_hidden=bool(opts[CONF_SHOW_HIDDEN]),
            card_types=tuple(opts[CONF_CARD_TYPES]),
            labels_display=frozenset(opts[CONF_LABELS_DISPLAY]),
        )

    async def async_level(self, hass: HomeAssistant, context: Context | None) -> str:
        """Return the permission level for the user behind a request."""
        user_id = context.user_id if context else None
        if not user_id:
            # Voice satellites and automations are never administrators.
            return LEVEL_EVERYDAY if self.role_no_user == LEVEL_ADMIN else self.role_no_user
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active:
            return LEVEL_NONE
        if user.id in self.guest_users:
            return self.role_guest
        if user.is_admin:
            return self.role_admin
        if any(group.id == "system-read-only" for group in user.groups):
            return self.role_guest
        return self.role_user

    def label_level(self, labels: set[str] | frozenset[str]) -> Privacy:
        """Return the privacy level that a set of labels gives (strictest wins)."""
        if labels & self.labels_never:
            return "never"
        if labels & self.labels_display:
            return "display"
        if labels & self.labels_coarse:
            return "coarse"
        if labels & self.labels_full:
            return "full"
        return "never"

    def labels_for(self, level: Privacy) -> frozenset[str]:
        """Return the configured labels of one privacy level."""
        return {
            "full": self.labels_full,
            "coarse": self.labels_coarse,
            "display": self.labels_display,
            "never": self.labels_never,
        }[level]

    @staticmethod
    def allowed_levels(entity_id: str) -> tuple[Privacy, ...]:
        """Return the levels an entity can have at all (people never become readable)."""
        if not valid_entity_id(entity_id):
            # Not an entity at all (a model wrote "homeassistant"): nothing to show.
            return ("never",)
        domain = split_entity_id(entity_id)[0]
        if domain in NEVER_DISPLAY_DOMAINS:
            return ("never",)
        if domain in NEVER_DOMAINS:
            return ("display", "never")
        return PRIVACY_ORDER

    @callback
    def grant(self, entity_id: str, level: Privacy, seconds: float) -> float:
        """Release an entity once (for a few minutes); return when it expires."""
        until = time.monotonic() + seconds
        self.grants[entity_id] = (level, until)
        return until

    @callback
    def _granted(self, entity_id: str) -> Privacy | None:
        if (conversation := CONVERSATION_GRANTS.get()) and entity_id in conversation:
            return conversation[entity_id]["level"]
        if (grant := self.grants.get(entity_id)) is None:
            return None
        if grant[1] < time.monotonic():
            del self.grants[entity_id]
            return None
        return grant[0]

    @callback
    def privacy(
        self, hass: HomeAssistant, entity_id: str, entry: er.RegistryEntry | None
    ) -> Privacy:
        """Return the privacy level of one entity."""
        allowed = self.allowed_levels(entity_id)
        if len(allowed) == 1 or entry is None:
            return "never"
        if (conversation := CONVERSATION_GRANTS.get()) and entity_id in conversation:
            # Allowed for this conversation by an administrator (an access request).
            granted = conversation[entity_id]["level"]
            return granted if granted in allowed else "never"
        level = self._granted(entity_id) or self.label_level(entry.labels)
        if level in READABLE and split_entity_id(entity_id)[0] in DISPLAY_WHEN_RELEASED:
            level = "display"
        if level not in allowed:
            # People and locations need the display label itself (or a display grant).
            return "never"
        if (
            level in READABLE
            and self.require_exposed
            and not async_should_expose(hass, "conversation", entity_id)
        ):
            return "never"
        return level

    @callback
    def state_only_ids(self, hass: HomeAssistant, entity_ids: Iterable[str]) -> set[str]:
        """Display-only entities a releasing label demoted: the model may know the state.

        Only the meaning of the state ("update available"), never versions or texts.
        """
        registry = er.async_get(hass)
        found: set[str] = set()
        for entity_id in entity_ids:
            if split_entity_id(entity_id)[0] not in DISPLAY_WHEN_RELEASED:
                continue
            entry = registry.async_get(entity_id)
            if entry and (self._granted(entity_id) or self.label_level(entry.labels)) in READABLE:
                found.add(entity_id)
        return found

    @callback
    def all_levels(self, hass: HomeAssistant) -> dict[str, Privacy]:
        """Return the privacy level of every enabled registry entity (never ones too)."""
        return {
            entry.entity_id: self.privacy(hass, entry.entity_id, entry)
            for entry in er.async_get(hass).entities.values()
            if entry.disabled_by is None
        }

    @callback
    def privacy_map(self, hass: HomeAssistant) -> dict[str, Privacy]:
        """Return the privacy level of every readable entity (full or coarse only)."""
        return {
            entity_id: level
            for entity_id, level in self.all_levels(hass).items()
            if level in READABLE
        }

    @callback
    def display_ids(self, hass: HomeAssistant) -> set[str]:
        """Return the entities released for display only."""
        return {
            entity_id for entity_id, level in self.all_levels(hass).items() if level == "display"
        }

    @staticmethod
    def may_control(level: str, entity_id: str) -> bool:
        """Return whether a permission level may control this entity's domain."""
        return split_entity_id(entity_id)[0] in CONTROL_DOMAINS.get(level, frozenset())

    def tools(
        self,
        level: str,
        admin_mode: bool = False,
        available: frozenset[str] | None = None,
        *,
        admin_read: bool = False,
    ) -> tuple[str, ...]:
        """Return the enabled tool names available to a permission level.

        ``available`` limits tools that need something in the home (a released weather
        entity, a to-do list, a player that can search); None means "all". ``admin_read``
        gives an administrator the reading admin tools (configuration, traces, logs)
        without admin mode; ``admin_mode`` adds proposing changes.
        """
        enabled = set(self.tools_enabled)
        if TOOL_HISTORY in enabled:
            enabled.add(TOOL_ANALYZE)
        names = tuple(
            name
            for name in TOOLS_BY_LEVEL.get(level, ())
            if name in enabled
            and (name != TOOL_REMEMBER or self.remember_list)
            and (available is None or name in available)
        )
        if not names:
            return ()
        if level != LEVEL_ADMIN:
            admin: tuple[str, ...] = ()
        elif admin_mode:
            admin = ADMIN_TOOLS
        elif admin_read:
            admin = ADMIN_READ_TOOLS
        else:
            admin = ()
        return (*names, TOOL_SHOW, TOOL_CARD_HELP, TOOL_REQUEST, TOOL_CHOICES, *admin)
