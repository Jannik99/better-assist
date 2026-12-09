"""Access requests: "Robin would like to read …" instead of guessing.

The model asks with the tool ``request_access`` (or the integration asks for it when a
read tool was refused). Chat cards then show a request card:

* Administrators: *Allow* (this conversation only; kept with the conversation's history
  and gone with it), *Always share* (only when a privacy label is the lock: sets the
  label of that level in the entity registry, for everyone; logged, undo for 24 hours)
  and *No* (a status line and a note for the model, no model run).
  After *Allow* / *Always share* the integration runs the read tool itself and sends
  the result to the model as a tool result: exactly one more model run, no user bubble.
* Other users: *Ask an administrator*. Administrators get a push with actions
  (*Allow (this time)*, *No*) on their phones, else a persistent notification. There is
  no *Always* for them: more rights only come from the roles in the options. The
  person's chat gets a status line; the assistant answers with their next message.

Websocket:
* better_assist/access/requests → open requests (administrators: all, others: own)
* better_assist/access/decide {request_id, decision: allow|always|deny, language?}
  (own request as administrator: returns the answer like chat/send)
* better_assist/access/ask {request_id} → notify the administrators
* better_assist/access/undo {undo_id} → undo an *Always share* (24 hours)
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import timedelta
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import Context, Event, HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .chat_history import GRANT_HOURS
from .const import LOGGER
from .policy import CONVERSATION_GRANTS, PRIVACY_ORDER, READABLE, Policy, Privacy

if TYPE_CHECKING:
    from .models import BetterAssistRuntime

# What can be asked for, and the read tool that answers it afterwards.
WHAT_STATE = "state"
WHAT_HISTORY = "history"
WHAT_CONFIG = "config"
WHATS = (WHAT_STATE, WHAT_HISTORY, WHAT_CONFIG)
CONFIG_DOMAINS = ("automation", "script", "scene")

DECISION_ALLOW = "allow"
DECISION_ALWAYS = "always"
DECISION_DENY = "deny"

STATUS_PENDING = "pending"
STATUS_ASKED = "asked"
STATUS_ALLOWED = "allowed"
STATUS_ALWAYS = "always"
STATUS_DENIED = "denied"

REQUEST_SECONDS = 24 * 3600
UNDO_SECONDS = 24 * 3600
PUSH_ALLOW = "BETTER_ASSIST_ALLOW_"
PUSH_DENY = "BETTER_ASSIST_DENY_"
MAX_REQUESTS = 100

# Set while an allowed request is answered: the request (the agent runs its tool).
RESUME: ContextVar[AccessRequest | None] = ContextVar("better_assist_resume", default=None)

_TEXTS = {
    "de": {
        "title": "{name} möchte lesen",
        "state": "den Zustand von {names}",
        "history": "den Verlauf von {names}",
        "config": "die Konfiguration von {names}",
        "allowed": "Erlaubt für dieses Gespräch · {name} liest nach",
        "allowed_by": "Freigegeben von {admin}: {what}",
        "always": "Dauerhaft geteilt · {name} liest nach",
        "denied": "Abgelehnt: {what}",
        "asked": "Admin gefragt: {what}",
        "push_title": "{name} möchte lesen",
        "push_message": "{user} fragt: {what}. Grund: {why}",
        "push_allow": "Erlauben (dieses Mal)",
        "push_deny": "Nein",
        "notification": (
            "{user} fragt: {what}. Grund: {why}\n\nErlauben oder ablehnen in einer Chatkarte "
            "(offene Anfragen) oder in der Home-Assistant-App."
        ),
        "decision": "Zugriff auf {what}",
        "marker": "[Zugriff erlaubt: {what}]",
    },
    "en": {
        "title": "{name} would like to read",
        "state": "the state of {names}",
        "history": "the history of {names}",
        "config": "the configuration of {names}",
        "allowed": "Allowed for this conversation · {name} is reading",
        "allowed_by": "Allowed by {admin}: {what}",
        "always": "Shared permanently · {name} is reading",
        "denied": "Declined: {what}",
        "asked": "Asked an administrator: {what}",
        "push_title": "{name} would like to read",
        "push_message": "{user} asks for {what}. Reason: {why}",
        "push_allow": "Allow (this time)",
        "push_deny": "No",
        "notification": (
            "{user} asks for {what}. Reason: {why}\n\nAllow or decline in a chat card (open "
            "requests) or in the Home Assistant app."
        ),
        "decision": "Access to {what}",
        "marker": "[Access allowed: {what}]",
    },
}


def texts(language: str | None) -> dict[str, str]:
    """Texts in German or English."""
    return _TEXTS["de" if (language or "").lower().startswith("de") else "en"]


@dataclass(slots=True)
class AccessRequest:
    """One question "may I read this?"."""

    id: str
    user_id: str | None
    conversation_id: str | None
    entity_ids: list[str]
    what: str
    why: str
    level: Privacy
    # Only a privacy label locks it (an administrator may share it for good).
    permanent: bool
    # The question that led to it (answered again after "allow").
    question: str
    language: str | None
    agent_id: str | None = None
    history_id: str | None = None
    status: str = STATUS_PENDING
    decided_by: str | None = None
    created: float = field(default_factory=time.monotonic)
    created_at: str = field(default_factory=lambda: dt_util.utcnow().isoformat())

    @property
    def tool(self) -> tuple[str, dict[str, Any]]:
        """The read tool and its arguments that answer the request."""
        if self.what == WHAT_CONFIG:
            return "get_config", {"entity_id": self.entity_ids[0]}
        if self.what == WHAT_HISTORY:
            return "analyze", {"entity_id": self.entity_ids, "hours": 24}
        return "get_state", {"entity_id": self.entity_ids}

    def describe(self, hass: HomeAssistant) -> str:
        """One line: what exactly (with names)."""
        names = ", ".join(_name(hass, entity_id) for entity_id in self.entity_ids[:4])
        return texts(self.language)[self.what].format(names=names)

    def card(self, hass: HomeAssistant, *, admin: bool, name: str) -> dict[str, Any]:
        """The chat card (show kind "access_request")."""
        return {
            "kind": "access_request",
            "request_id": self.id,
            "entity_ids": self.entity_ids,
            "title": texts(self.language)["title"].format(name=name),
            "what": self.describe(hass),
            "why": self.why,
            "level": self.level,
            "permanent": self.permanent and admin,
            "admin": admin,
            "status": self.status,
        }

    def public(self, hass: HomeAssistant) -> dict[str, Any]:
        """For the list of open requests."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "history_id": self.history_id,
            "entity_ids": self.entity_ids,
            "what": self.describe(hass),
            "why": self.why,
            "level": self.level,
            "permanent": self.permanent,
            "status": self.status,
            "created": self.created_at,
        }


def _name(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    if state is not None:
        return str(state.name)
    entry = er.async_get(hass).async_get(entity_id)
    return (entry.name or entry.original_name or entity_id) if entry else entity_id


def exists(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether the entity exists (refused reads of unknown IDs are no requests)."""
    return (
        hass.states.get(entity_id) is not None
        or er.async_get(hass).async_get(entity_id) is not None
    )


@callback
def needed_level(what: str) -> Privacy:
    """The privacy level a request needs (history needs "full")."""
    return "full"


@callback
def label_locked(hass: HomeAssistant, policy: Policy, entity_id: str, level: Privacy) -> bool:
    """Whether only a privacy label stands in the way (so it can be shared for good)."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or level not in Policy.allowed_levels(entity_id):
        return False
    return bool(policy.labels_for(level))


@callback
def locked_summary(hass: HomeAssistant, policy: Policy, *, admin: bool) -> dict[str, int]:
    """How many automations, scripts, scenes and other entities are locked."""
    counts: dict[str, int] = {}
    for entity_id, level in policy.all_levels(hass).items():
        if level in READABLE:
            continue
        domain = split_entity_id(entity_id)[0]
        key = domain if domain in CONFIG_DOMAINS else "other"
        counts[key] = counts.get(key, 0) + 1
    if not admin:
        counts["config_admin_only"] = 1
    return counts


class AccessRequests:
    """Open requests of one config entry (kept in memory for a day)."""

    def __init__(self, hass: HomeAssistant, runtime: BetterAssistRuntime) -> None:
        """Start empty."""
        self.hass = hass
        self.runtime = runtime
        self.requests: dict[str, AccessRequest] = {}
        # Undo of "always share": undo_id → (entity_id, labels before, until).
        self.undo: dict[str, tuple[str, set[str], float]] = {}
        # Cards the integration adds itself (refused reads), by context ID of the turn.
        self.turn_cards: dict[str, list[dict[str, Any]]] = {}
        # Releases of conversations that are not chat screens (in memory).
        # HA conversation ID → {"user": user_id, "until": monotonic time, "grants": {…}}.
        self.session_grants: dict[str, dict[str, Any]] = {}

    @callback
    def _prune(self) -> None:
        now = time.monotonic()
        for request_id, request in list(self.requests.items()):
            if now - request.created > REQUEST_SECONDS:
                del self.requests[request_id]
        while len(self.requests) > MAX_REQUESTS:
            self.requests.pop(next(iter(self.requests)))
        for undo_id, (_, _, until) in list(self.undo.items()):
            if until < now:
                del self.undo[undo_id]
        while len(self.turn_cards) > 50:
            self.turn_cards.pop(next(iter(self.turn_cards)))

    @callback
    def create(
        self,
        *,
        user_id: str | None,
        conversation_id: str | None,
        entity_ids: list[str],
        what: str,
        why: str,
        question: str,
        language: str | None,
        agent_id: str | None = None,
    ) -> AccessRequest:
        """A new request (or the open one for the same thing in this conversation)."""
        self._prune()
        for request in self.requests.values():
            if (
                request.status in (STATUS_PENDING, STATUS_ASKED)
                and request.conversation_id == conversation_id
                and request.user_id == user_id
                and request.what == what
                and request.entity_ids == entity_ids
            ):
                return request
        level = needed_level(what)
        policy = self.runtime.policy
        request = AccessRequest(
            id=ulid_now(),
            user_id=user_id,
            conversation_id=conversation_id,
            entity_ids=entity_ids,
            what=what,
            why=why.strip()[:200],
            level=level,
            permanent=all(
                label_locked(self.hass, policy, entity_id, level) for entity_id in entity_ids
            ),
            question=question,
            language=language,
            agent_id=agent_id,
        )
        self.requests[request.id] = request
        return request

    @callback
    def get(self, request_id: str) -> AccessRequest | None:
        """One request."""
        self._prune()
        return self.requests.get(request_id)

    @callback
    def grants_for(
        self, conversation_id: str | None, user_id: str | None
    ) -> dict[str, dict[str, Any]]:
        """Releases of a conversation kept in memory: only for the user they were made
        for, and only until they expire (GRANT_HOURS)."""
        entry = self.session_grants.get(conversation_id or "")
        if entry is None or entry["user"] != user_id:
            return {}
        if entry["until"] < time.monotonic():
            self.session_grants.pop(conversation_id or "", None)
            return {}
        return dict(entry["grants"])

    @callback
    def add_session_grant(self, request: AccessRequest) -> None:
        """Remember a release for the HA conversation (voice and other screens)."""
        if request.conversation_id:
            entry = self.session_grants.get(request.conversation_id)
            if entry is None or entry["user"] != request.user_id:
                entry = {"user": request.user_id, "grants": {}}
                self.session_grants[request.conversation_id] = entry
            entry["until"] = time.monotonic() + GRANT_HOURS * 3600
            entry["grants"].update(grant_entries(request))
            while len(self.session_grants) > 200:
                self.session_grants.pop(next(iter(self.session_grants)))

    @callback
    def clear_session_grants(self, user_id: str | None) -> None:
        """A new topic: the user's releases for the conversation end."""
        for conversation_id, entry in list(self.session_grants.items()):
            if entry["user"] == user_id:
                del self.session_grants[conversation_id]

    @callback
    def share_permanently(self, request: AccessRequest, context: Context | None) -> str | None:
        """Set the privacy label of the requested level ("always share"); return undo ID."""
        policy = self.runtime.policy
        registry = er.async_get(self.hass)
        target = policy.labels_for(request.level)
        if not request.permanent or not target:
            return None
        managed = set().union(*(policy.labels_for(other) for other in PRIVACY_ORDER))
        undo_id = ulid_now()
        before: dict[str, set[str]] = {}
        for entity_id in request.entity_ids:
            entry = registry.async_get(entity_id)
            if entry is None:
                continue
            before[entity_id] = set(entry.labels)
            registry.async_update_entity(
                entity_id, labels=(set(entry.labels) - managed) | {min(target)}
            )
            self.runtime.admin.add_log(
                "access",
                f"{entity_id}: {request.level} (permanent, request)",
                context,
                entity_id=entity_id,
                level=request.level,
                scope="permanent",
                undo_id=undo_id,
            )
        until = time.monotonic() + UNDO_SECONDS
        for entity_id, labels in before.items():
            self.undo[f"{undo_id}:{entity_id}"] = (entity_id, labels, until)
        return undo_id

    @callback
    def async_undo(self, undo_id: str, context: Context | None) -> list[str]:
        """Put the labels back (within 24 hours)."""
        self._prune()
        registry = er.async_get(self.hass)
        undone = []
        for key, (entity_id, labels, _) in list(self.undo.items()):
            if key.split(":", 1)[0] != undo_id:
                continue
            if registry.async_get(entity_id) is not None:
                registry.async_update_entity(entity_id, labels=labels)
                undone.append(entity_id)
                self.runtime.admin.add_log(
                    "access", f"{entity_id}: labels restored (undo)", context, entity_id=entity_id
                )
            del self.undo[key]
        return undone

    async def async_notify_admins(self, request: AccessRequest, user_name: str) -> bool:
        """Push to the administrators' phones (actions), else a persistent notification."""
        t = texts(request.language)
        name = assistant_name(self.hass, request.agent_id)
        what = request.describe(self.hass)
        why = request.why or "-"
        sent = False
        for service in await self._admin_push_services():
            try:
                await self.hass.services.async_call(
                    "notify",
                    service,
                    {
                        "title": t["push_title"].format(name=name),
                        "message": t["push_message"].format(user=user_name, what=what, why=why),
                        "data": {
                            "tag": f"better_assist_access_{request.id}",
                            "actions": [
                                {"action": f"{PUSH_ALLOW}{request.id}", "title": t["push_allow"]},
                                {"action": f"{PUSH_DENY}{request.id}", "title": t["push_deny"]},
                            ],
                        },
                    },
                    blocking=True,
                )
                sent = True
            except Exception as err:
                LOGGER.debug("Push to %s failed: %s", service, err)
        if not sent:
            from homeassistant.components import persistent_notification

            persistent_notification.async_create(
                self.hass,
                t["notification"].format(user=user_name, what=what, why=why),
                title=t["push_title"].format(name=name),
                notification_id=f"better_assist_access_{request.id}",
            )
        return sent

    async def _admin_push_services(self) -> list[str]:
        """notify services of mobile apps that belong to administrators."""
        from homeassistant.util import slugify

        services = []
        for entry in self.hass.config_entries.async_entries("mobile_app"):
            user_id = entry.data.get("user_id")
            user = await self.hass.auth.async_get_user(user_id) if user_id else None
            if user is None or not user.is_admin or not user.is_active:
                continue
            service = f"mobile_app_{slugify(entry.data.get('device_name') or '')}"
            if self.hass.services.has_service("notify", service):
                services.append(service)
        return services


def grant_entries(request: AccessRequest) -> dict[str, dict[str, Any]]:
    """The releases an allowed request gives its conversation."""
    return {
        entity_id: {"level": request.level, "config": request.what == WHAT_CONFIG}
        for entity_id in request.entity_ids
    }


def assistant_name(hass: HomeAssistant, agent_id: str | None) -> str:
    """The name of the assistant (the agent entity), e.g. "Robin"."""
    if agent_id:
        entry = er.async_get(hass).async_get(agent_id)
        if entry is not None and entry.name:
            return entry.name
        if (state := hass.states.get(agent_id)) is not None:
            return str(state.name)
    return "Assistant"


@callback
def current_grant(entity_id: str) -> dict[str, Any] | None:
    """The release of an entity in the running conversation, if any."""
    grants = CONVERSATION_GRANTS.get()
    return grants.get(entity_id) if grants else None


@callback
def push_listener(
    hass: HomeAssistant, decide: Callable[[str, str, Context], Any]
) -> Callable[[], None]:
    """Listen to the actions of the push (only administrators' taps count)."""

    async def _action(event: Event) -> None:
        action = str(event.data.get("action") or "")
        if action.startswith(PUSH_ALLOW):
            decision, request_id = DECISION_ALLOW, action[len(PUSH_ALLOW) :]
        elif action.startswith(PUSH_DENY):
            decision, request_id = DECISION_DENY, action[len(PUSH_DENY) :]
        else:
            return
        user_id = event.context.user_id
        user = await hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_admin:
            LOGGER.warning("Ignoring an access decision from a non-administrator")
            return
        await decide(request_id, decision, event.context)

    return hass.bus.async_listen("mobile_app_notification_action", _action)


def expires_text(seconds: float) -> str:
    """ISO time in `seconds`."""
    return (dt_util.utcnow() + timedelta(seconds=seconds)).isoformat()


def refused_read(
    hass: HomeAssistant, tool: str, args: dict[str, Any], data: dict[str, Any]
) -> tuple[str | None, list[str]]:
    """What a refused read tool wanted (only existing entities count)."""
    ids: list[str] = []
    what: str | None = None
    if tool == "get_state":
        what = WHAT_STATE
        ids = [
            str(item.get("entity_id"))
            for item in data.get("entities") or []
            if isinstance(item, dict) and item.get("error") == "not_released"
        ]
    elif tool == "analyze":
        what = WHAT_HISTORY
        if data.get("error") == "not_released" and data.get("entity_id"):
            ids.append(str(data["entity_id"]))
        ids += [
            str(item.get("entity_id"))
            for item in data.get("entities") or []
            if isinstance(item, dict) and item.get("error") == "not_released"
        ]
    elif tool == "get_config" and data.get("error") == "not_allowed" and data.get("entity_id"):
        what = WHAT_CONFIG
        entity_id = str(data["entity_id"])
        ids = [entity_id] if split_entity_id(entity_id)[0] in CONFIG_DOMAINS else []
    return what, [entity_id for entity_id in dict.fromkeys(ids) if exists(hass, entity_id)]
