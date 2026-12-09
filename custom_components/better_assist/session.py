"""What one conversation needs between messages, without asking the model again.

* **Questions before acting.** Some actions wait for a "yes": rules from the options
  (domains, garage doors, a label, many devices at once, high temperatures) and, always,
  actions after the assistant read text from outside (lists, logs: "taint"). The chat
  card shows the question; a tap (service better_assist.confirm) or a spoken "yes"/"no"
  decides it locally. Questions expire after 60 seconds.
* **Undo.** Before switching, the previous state is kept; "undo that" (spoken, or the
  service better_assist.undo_last) restores it locally.
* **Decisions** (confirmed, rejected, expired) become one short line in the context of
  the next message, so the assistant does not propose the same again unasked.

Everything here is kept in memory; the chat history keeps the decisions for the user.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re
import time
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.const import ATTR_ENTITY_ID, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant, State, callback, split_entity_id
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONFIRM_CLIMATE,
    CONF_CONFIRM_COUNT,
    CONF_CONFIRM_DOMAINS,
    CONF_CONFIRM_GARAGE,
    CONF_CONFIRM_LABELS,
    CONFIRM_SECONDS,
    DEFAULT_OPTIONS,
    EVENT_CONFIRMATION,
    LOGGER,
)

if TYPE_CHECKING:
    from .models import BetterAssistRuntime

SESSION_SECONDS = 6 * 3600
MAX_DECISIONS = 5

STATUS_PENDING = "pending"
STATUS_CONFIRMED = "confirmed"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"

# Spoken answers to a question before acting (whole message, short).
_YES = re.compile(
    r"^\s*(ja|jawohl|jo|klar|genau|ok(ay)?|mach( das| es)?|bitte|ja,? bitte|yes|yeah|yep|sure|"
    r"do it|go ahead|confirm(ed)?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_NO = re.compile(
    r"^\s*(nein|ne|nee|nö|lieber nicht|abbrechen|stopp?|no|nope|cancel|don'?t|stop)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_UNDO = re.compile(
    r"^\s*((bitte )?(mach|mache) (das|es|alles) (wieder )?rückgängig|rückgängig( machen)?|"
    r"nimm das (wieder )?zurück|undo( that| it)?|revert( that| it)?)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def is_yes(text: str) -> bool:
    """A short spoken "yes"."""
    return bool(_YES.match(text))


def is_no(text: str) -> bool:
    """A short spoken "no"."""
    return bool(_NO.match(text))


def is_undo(text: str) -> bool:
    """A short "undo that"."""
    return bool(_UNDO.match(text))


@dataclass(slots=True)
class PlannedCall:
    """One service call for one entity, checked and ready to run."""

    entity_id: str
    name: str
    domain: str
    service: str
    data: dict[str, Any]

    def public(self) -> dict[str, Any]:
        """For chat cards: which device, which action (no values)."""
        return {
            "entity_id": self.entity_id,
            "name": self.name,
            "action": f"{self.domain}.{self.service}",
        }


@dataclass(slots=True)
class Confirmation:
    """Actions waiting for a "yes"."""

    id: str
    user_id: str | None
    conversation_id: str | None
    level: str
    calls: list[PlannedCall]
    reasons: list[str]
    expires: float
    created: str = field(default_factory=lambda: dt_util.utcnow().isoformat())
    status: str = STATUS_PENDING

    @property
    def title(self) -> str:
        """Short text: devices and actions."""
        return ", ".join(f"{call.name}: {call.service}" for call in self.calls[:4])

    def public(self) -> dict[str, Any]:
        """For chat cards."""
        return {
            "id": self.id,
            "status": self.status,
            "title": self.title,
            "actions": [call.public() for call in self.calls],
            "reasons": self.reasons,
            "created": self.created,
            "seconds": max(0, round(self.expires - time.monotonic())),
        }


@dataclass(slots=True)
class TurnState:
    """One message: who asks, in which conversation, and whether outside text was read."""

    conversation_id: str | None
    user_id: str | None
    tainted: bool = False
    controlled: int = 0
    # The question of this turn (for access requests) and who answers it.
    text: str = ""
    language: str | None = None
    agent_id: str | None = None


@dataclass(slots=True)
class Session:
    """One conversation."""

    user_id: str | None
    touched: float = field(default_factory=time.monotonic)
    decisions: list[str] = field(default_factory=list)
    undo: list[tuple[str, State]] = field(default_factory=list)
    undo_title: str = ""
    confirmation: str | None = None


class SessionManager:
    """Sessions, turns and questions before acting of one config entry."""

    def __init__(self, hass: HomeAssistant, runtime: BetterAssistRuntime) -> None:
        """Start empty."""
        self.hass = hass
        self.runtime = runtime
        self.sessions: dict[str, Session] = {}
        self.turns: dict[str, TurnState] = {}
        self.confirmations: dict[str, Confirmation] = {}
        # Called with (conversation_id, user_id, entry) for the chat history.
        self.on_decision: Callable[[str | None, str | None, dict[str, Any]], None] | None = None

    # --------------------------------------------------------------- turns

    @callback
    def start_turn(
        self,
        context: Context,
        conversation_id: str | None,
        *,
        text: str = "",
        language: str | None = None,
        agent_id: str | None = None,
    ) -> TurnState:
        """Begin one message (the agent calls this before the model)."""
        self._prune()
        turn = TurnState(
            conversation_id=conversation_id,
            user_id=context.user_id,
            text=text,
            language=language,
            agent_id=agent_id,
        )
        self.turns[context.id] = turn
        return turn

    @callback
    def turn(self, context: Context | None) -> TurnState:
        """The turn of a tool call (other agents get one per request context)."""
        if context is None:
            return TurnState(None, None)
        if context.id not in self.turns:
            self.turns[context.id] = TurnState(None, context.user_id)
        return self.turns[context.id]

    @callback
    def end_turn(self, context: Context) -> None:
        """Forget the turn."""
        self.turns.pop(context.id, None)

    @callback
    def session(self, conversation_id: str | None, user_id: str | None) -> Session | None:
        """The session of a conversation (created on first use)."""
        if conversation_id is None:
            return None
        session = self.sessions.get(conversation_id)
        if session is None or session.user_id != user_id:
            session = self.sessions[conversation_id] = Session(user_id=user_id)
        session.touched = time.monotonic()
        return session

    @callback
    def _prune(self) -> None:
        now = time.monotonic()
        for conv_id, session in list(self.sessions.items()):
            if now - session.touched > SESSION_SECONDS:
                del self.sessions[conv_id]
        for conf_id, conf in list(self.confirmations.items()):
            if conf.status == STATUS_PENDING and conf.expires < now:
                self._decide(conf, STATUS_EXPIRED, None)
            if conf.status != STATUS_PENDING and conf.expires + 600 < now:
                del self.confirmations[conf_id]
        if len(self.turns) > 200:
            for key in list(self.turns)[:-100]:
                del self.turns[key]

    # ------------------------------------------------------ question rules

    def reasons(
        self, calls: list[PlannedCall], turn: TurnState, options: dict[str, Any]
    ) -> list[str]:
        """Why these actions need a "yes" (empty: they may run right away)."""
        opts = {**DEFAULT_OPTIONS, **options}
        registry = er.async_get(self.hass)
        reasons: list[str] = []
        if turn.tainted:
            reasons.append("outside_text")
        domains = set(opts[CONF_CONFIRM_DOMAINS])
        labels = set(opts[CONF_CONFIRM_LABELS])
        for call in calls:
            if call.domain in domains:
                reasons.append(f"domain:{call.domain}")
            if opts[CONF_CONFIRM_GARAGE] and call.domain == "cover":
                state = self.hass.states.get(call.entity_id)
                if state and state.attributes.get("device_class") in ("garage", "gate"):
                    reasons.append("garage")
            if labels and (entry := registry.async_get(call.entity_id)) and entry.labels & labels:
                reasons.append("label")
            temperature = call.data.get("temperature")
            if (
                call.domain in ("climate", "water_heater")
                and temperature is not None
                and float(temperature) > float(opts[CONF_CONFIRM_CLIMATE])
            ):
                reasons.append("temperature")
        if turn.controlled + len(calls) >= int(opts[CONF_CONFIRM_COUNT]):
            reasons.append("many")
        return sorted(set(reasons))

    @callback
    def ask(
        self, calls: list[PlannedCall], reasons: list[str], turn: TurnState, level: str
    ) -> Confirmation:
        """Keep actions until the user says yes."""
        conf = Confirmation(
            id=uuid.uuid4().hex[:12],
            user_id=turn.user_id,
            conversation_id=turn.conversation_id,
            level=level,
            calls=calls,
            reasons=reasons,
            expires=time.monotonic() + CONFIRM_SECONDS,
        )
        self.confirmations[conf.id] = conf
        if session := self.session(turn.conversation_id, turn.user_id):
            session.confirmation = conf.id
        self.hass.bus.async_fire(
            EVENT_CONFIRMATION, {"confirmation_id": conf.id, "status": conf.status}
        )
        return conf

    @callback
    def pending_for(self, conversation_id: str | None, user_id: str | None) -> Confirmation | None:
        """The open question of a conversation, if any."""
        self._prune()
        session = self.sessions.get(conversation_id or "")
        if session is None or session.confirmation is None:
            return None
        conf = self.confirmations.get(session.confirmation)
        if conf is None or conf.status != STATUS_PENDING or conf.user_id != user_id:
            return None
        return conf

    async def async_decide(
        self, confirmation_id: str, approve: bool, context: Context
    ) -> tuple[Confirmation, dict[str, Any]]:
        """Run or drop the actions of a question (only the asking user)."""
        self._prune()
        conf = self.confirmations.get(confirmation_id)
        if conf is None:
            raise HomeAssistantError("unknown or expired question")
        if conf.status != STATUS_PENDING:
            raise HomeAssistantError(f"this question is {conf.status}")
        if conf.user_id != context.user_id:
            raise HomeAssistantError("only the person who asked can answer")
        result: dict[str, Any] = {}
        if approve:
            done, denied = await async_run_calls(
                self.hass, self.runtime, conf.level, conf.calls, context
            )
            self.remember_undo(conf.conversation_id, conf.user_id, done, conf.title)
            result = {"done": [call.public() for call, _ in done], "denied": denied}
            self._decide(conf, STATUS_CONFIRMED, context)
        else:
            self._decide(conf, STATUS_REJECTED, context)
        return conf, result

    @callback
    def _decide(self, conf: Confirmation, status: str, context: Context | None) -> None:
        conf.status = status
        session = self.sessions.get(conf.conversation_id or "")
        if session and session.confirmation == conf.id:
            session.confirmation = None
        self.add_decision(
            conf.conversation_id, conf.user_id, conf.title, status, kind="confirmation"
        )
        self.runtime.admin.add_log(
            "confirmation", f"{conf.title}: {status}", context, confirmation_id=conf.id
        )
        self.hass.bus.async_fire(
            EVENT_CONFIRMATION, {"confirmation_id": conf.id, "status": status}, context=context
        )

    # ------------------------------------------------------------ decisions

    @callback
    def add_decision(
        self,
        conversation_id: str | None,
        user_id: str | None,
        title: str,
        status: str,
        *,
        kind: str,
        history: bool = True,
    ) -> None:
        """Remember a decision for the next message (and in the chat history)."""
        if session := self.session(conversation_id, user_id):
            session.decisions = [*session.decisions, f"{title}: {status}"][-MAX_DECISIONS:]
        if history and self.on_decision:
            self.on_decision(
                conversation_id,
                user_id,
                {
                    "kind": kind,
                    "title": title,
                    "status": status,
                    "time": dt_util.utcnow().isoformat(),
                },
            )

    @callback
    def decisions(self, conversation_id: str | None, user_id: str | None) -> list[str]:
        """Decisions of this conversation (for the context)."""
        session = self.sessions.get(conversation_id or "")
        if session is None or session.user_id != user_id:
            return []
        return list(session.decisions)

    # ----------------------------------------------------------------- undo

    @callback
    def remember_undo(
        self,
        conversation_id: str | None,
        user_id: str | None,
        done: list[tuple[PlannedCall, State]],
        title: str,
    ) -> None:
        """Keep the states before the last actions of a conversation."""
        if not done:
            return
        if session := self.session(conversation_id, user_id):
            session.undo = [(call.entity_id, before) for call, before in done]
            session.undo_title = title

    async def async_undo(
        self, conversation_id: str | None, context: Context, level: str
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        """Restore the states before the last actions; returns (title, done, denied)."""
        session = self.sessions.get(conversation_id or "")
        if session is None or session.user_id != context.user_id or not session.undo:
            raise HomeAssistantError("nothing to undo")
        calls: list[PlannedCall] = []
        for entity_id, before in session.undo:
            calls.extend(restore_calls(entity_id, before))
        done, denied = await async_run_calls(self.hass, self.runtime, level, calls, context)
        title = session.undo_title
        session.undo = []
        self.runtime.admin.add_log("undo", title, context)
        return title, [call.public() for call, _ in done], denied


def restore_calls(entity_id: str, before: State) -> list[PlannedCall]:
    """Service calls that bring an entity back to an earlier state."""
    domain = split_entity_id(entity_id)[0]
    attrs = before.attributes
    name = str(before.name)

    def call(
        service: str, data: dict[str, Any] | None = None, call_domain: str = domain
    ) -> PlannedCall:
        return PlannedCall(entity_id, name, call_domain, service, data or {})

    if before.state == STATE_UNAVAILABLE:
        return []
    if domain == "light":
        if before.state != STATE_ON:
            return [call("turn_off")]
        data: dict[str, Any] = {}
        if attrs.get("brightness") is not None:
            data["brightness"] = attrs["brightness"]
        if attrs.get("color_mode") == "color_temp" and attrs.get("color_temp_kelvin"):
            data["color_temp_kelvin"] = attrs["color_temp_kelvin"]
        elif attrs.get("hs_color"):
            data["hs_color"] = attrs["hs_color"]
        return [call("turn_on", data)]
    if domain == "cover":
        if attrs.get("current_position") is not None:
            return [call("set_cover_position", {"position": attrs["current_position"]})]
        return [call("open_cover" if before.state == "open" else "close_cover")]
    if domain == "climate":
        calls = [call("set_hvac_mode", {"hvac_mode": before.state})]
        if attrs.get("temperature") is not None and before.state != "off":
            calls.append(call("set_temperature", {"temperature": attrs["temperature"]}))
        return calls
    if domain == "media_player":
        calls = []
        if attrs.get("volume_level") is not None:
            calls.append(call("volume_set", {"volume_level": attrs["volume_level"]}))
        if before.state == "playing":
            calls.append(call("media_play"))
        elif before.state in ("paused", "idle", "on"):
            calls.append(call("media_pause"))
        elif before.state in ("off", "standby"):
            calls.append(call("turn_off"))
        return calls
    if domain == "fan":
        if before.state != STATE_ON:
            return [call("turn_off")]
        return [call("set_percentage", {"percentage": attrs.get("percentage") or 50})]
    if domain in ("input_number", "number"):
        return [call("set_value", {"value": before.state})]
    if domain in ("input_select", "select"):
        return [call("select_option", {"option": before.state})]
    if domain == "valve" and attrs.get("current_position") is not None:
        return [call("set_valve_position", {"position": attrs["current_position"]})]
    if domain in (
        "switch",
        "input_boolean",
        "humidifier",
        "automation",
        "water_heater",
        "valve",
        "vacuum",
    ) and before.state in ("on", "off", "open", "closed", "docked"):
        if domain == "vacuum":
            return [call("return_to_base")]
        if domain == "valve":
            return [call("open_valve" if before.state == "open" else "close_valve")]
        return [call("turn_on" if before.state == STATE_ON else "turn_off")]
    # Scenes, scripts, buttons, timers: nothing to restore.
    return []


async def async_run_calls(
    hass: HomeAssistant,
    runtime: BetterAssistRuntime,
    level: str,
    calls: list[PlannedCall],
    context: Context | None,
) -> tuple[list[tuple[PlannedCall, State]], list[dict[str, Any]]]:
    """Run checked calls (labels and role checked again right before)."""
    from .policy import Policy

    released = runtime.policy.privacy_map(hass)
    done: list[tuple[PlannedCall, State]] = []
    denied: list[dict[str, Any]] = []
    for call in calls:
        before = hass.states.get(call.entity_id)
        if call.entity_id not in released or before is None:
            denied.append({"entity_id": call.entity_id, "reason": "not_released"})
            continue
        if not Policy.may_control(level, call.entity_id):
            denied.append({"entity_id": call.entity_id, "reason": "role"})
            continue
        try:
            await hass.services.async_call(
                call.domain,
                call.service,
                {ATTR_ENTITY_ID: call.entity_id, **call.data},
                blocking=True,
                context=context,
            )
        except (HomeAssistantError, ServiceNotFound, ValueError) as err:
            LOGGER.debug(
                "Action %s.%s for %s failed: %s", call.domain, call.service, call.entity_id, err
            )
            denied.append(
                {"entity_id": call.entity_id, "reason": "failed", "detail": str(err)[:200]}
            )
            continue
        done.append((call, before))
        runtime.admin.add_log(
            "control",
            f"{call.name}: {call.domain}.{call.service}",
            context,
            entity_id=call.entity_id,
        )
    return done, denied
