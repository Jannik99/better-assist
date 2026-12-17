"""Label-safe tools, shared by the fast agent and the LLM API for other agents.

Every tool checks the permission level of the requesting user and the privacy level of
every entity on each call. Results are compact summaries, never raw history.
"""

from __future__ import annotations

from collections.abc import Callable, Container
from datetime import datetime, timedelta
from functools import partial
import json
import re
import time
from typing import TYPE_CHECKING, Any, override

from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    llm,
)
from homeassistant.util import dt as dt_util
import probatio

from .access_requests import (
    CONFIG_DOMAINS,
    WHAT_CONFIG,
    WHATS,
    assistant_name,
    current_grant,
    exists,
)
from .admin import (
    ACTION_CREATE,
    ACTION_DELETE,
    ACTION_RESTART,
    ACTION_UPDATE,
    KINDS,
    AdminError,
    ConfigKind,
    mask,
    mend_conditions,
    resolve_entity,
    unknown_placeholders,
    unmask,
)
from .answer import automation_rows, rows_markdown, texts as answer_texts
from .card_catalog import card_help, fill_template, load_templates
from .cards import (
    CHARTS,
    FORBIDDEN_TYPES,
    PERIODS,
    SHOW_KINDS,
    STAT_TYPES,
    CardError,
    check_card,
    type_allowed,
)
from .choices import Choice, build_options, new_choice_id
from .const import CONF_CARD_TEMPLATES, DOMAIN, LEVEL_ADMIN, LOGGER
from .context import (
    EntityInfo,
    build_context,
    collect,
    describe_state,
    format_time,
    has_free_text,
    haystack,
    search,
    similar,
    state_details,
)
from .policy import (
    CONTROL_DOMAINS,
    CONVERSATION_GRANTS,
    PRIVACY_ORDER,
    TOOL_ANALYZE,
    TOOL_CARD_HELP,
    TOOL_CHOICES,
    TOOL_CONTROL,
    TOOL_DIAGNOSE,
    TOOL_GET_CONFIG,
    TOOL_GET_STATE,
    TOOL_LISTS,
    TOOL_MEDIA,
    TOOL_PROPOSE,
    TOOL_REMEMBER,
    TOOL_REQUEST,
    TOOL_SHOW,
    TOOL_WATCH,
    TOOL_WEATHER,
    Policy,
    Privacy,
)
from .preferences import clean_text
from .session import PlannedCall, async_run_calls

if TYPE_CHECKING:
    from .models import BetterAssistRuntime

ACTIONS = (
    "on",
    "off",
    "toggle",
    "set",
    "open",
    "close",
    "stop",
    "play",
    "pause",
    "next",
    "previous",
    "start",
    "dock",
    "locate",
    "press",
    "trigger",
)
MAX_TARGETS = 10
READ_TOOLS = frozenset(
    {
        TOOL_GET_STATE,
        TOOL_ANALYZE,
        TOOL_WEATHER,
        TOOL_LISTS,
        TOOL_GET_CONFIG,
        TOOL_DIAGNOSE,
        TOOL_CARD_HELP,
    }
)
# A failed proposal or card goes back to the model so it can fix it.
RETRY_TOOLS = frozenset({TOOL_PROPOSE, TOOL_SHOW, TOOL_REQUEST})
# Neither a read that needs a second round nor an action that can fail.
DISPLAY_TOOLS = frozenset({TOOL_SHOW, TOOL_CHOICES})
# Cards that get one correction round when the check refuses them.
CARD_TOOLS = frozenset({TOOL_SHOW})
MAX_SHOW = 12
MAP_DOMAINS = frozenset({"device_tracker", "person", "zone"})
# Chat charts show at most four lines.
MAX_CHART_LINES = 4

_ENTITY_IDS = probatio.Any(str, [str])
_PERCENT = probatio.All(probatio.Coerce(float), probatio.Range(min=0, max=100))


def _as_list(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    items = [value] if isinstance(value, str) else list(value)
    return [item.strip().lower() for item in items if item and item.strip()]


def _unknown(infos: list[EntityInfo], entity_id: str, key: str) -> dict[str, Any]:
    """Not released or not existing (indistinguishable), plus released look-alikes."""
    result: dict[str, Any] = {"entity_id": entity_id, key: "not_released"}
    if suggestions := similar(infos, entity_id):
        result["did_you_mean"] = suggestions
    return result


_WORD = re.compile(r"\w+")
# Device words alone ("Licht", "Lampe") do not name one device.
_GENERIC = frozenset(
    [
        "licht",
        "lampe",
        "leuchte",
        "light",
        "lamp",
        "schalter",
        "switch",
        "steckdose",
        "plug",
        "ventilator",
        "fan",
        "heizung",
        "rollo",
        "cover",
        "szene",
        "scene",
        "skript",
        "script",
    ]
)


def _words(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.casefold()) if len(word) >= 3}


def _phrase(text: str) -> str:
    return " " + " ".join(_WORD.findall(text.casefold())) + " "


def named_locked_words(
    hass: HomeAssistant, readable: Container[str], text: str, domains: Container[str]
) -> set[str]:
    """Name words of locked devices the user named (the whole name, in order).

    Empty if the request names no locked device. Only the words are returned, never
    the names: the caller needs them to tell a named target from a substitute.
    """
    said = _phrase(text)
    if not said.strip():
        return set()
    found: set[str] = set()
    for state in hass.states.async_all():
        if state.entity_id in readable or state.domain not in domains:
            continue
        words = _words(str(state.name))
        if not words - _GENERIC:
            continue
        if state.entity_id.casefold() in text.casefold() or _phrase(str(state.name)) in said:
            found |= words
    return found


def is_named(entity_id: str, name: str, text: str, locked_words: set[str]) -> bool:
    """Whether the request names this target itself (not only the locked device)."""
    if entity_id.casefold() in text.casefold():
        return True
    return bool((_words(name) - locked_words) & _words(text))


def _error(code: str, text: str, **extra: Any) -> llm.ToolResult:
    return llm.ToolResult(data={"error": code, "error_text": text, **extra}, error=True)


# Common slips of models that are unambiguous to repair (the rest stays an error).
_ONE_ID_KEYS = ("entity_id",)

# What to do instead, appended to an argument error of the tool.
_ARG_HINTS: dict[str, str] = {
    "get_state": (
        "get_state reads current values only; for a history or chart use show with "
        '{"kind": "history", "entity_ids": [...], "hours": 24}'
    ),
    "get_config": 'pass one entity_id as a string, e.g. {"entity_id": "automation.x"}',
    "propose_change": (
        'change: {"entity_id", "config", "reason"}; new: {"kind", "config", "reason"}; '
        'delete: {"entity_id", "delete": true, "reason"}'
    ),
}


def _lenient(args: dict[str, Any]) -> dict[str, Any]:
    """A one-element list where one ID is expected becomes the ID."""
    fixed = dict(args)
    for key in _ONE_ID_KEYS:
        value = fixed.get(key)
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            fixed[key] = value[0]
    return fixed


class BetterAssistTool(llm.Tool):
    """Base class: argument validation and access to the policy."""

    integration = DOMAIN

    def __init__(self, runtime: BetterAssistRuntime, level: str) -> None:
        """Bind the tool to the runtime data and the caller's permission level."""
        self.runtime = runtime
        self.level = level

    @property
    def policy(self) -> Policy:
        """Return the current policy."""
        return self.runtime.policy

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        """Validate the arguments, then run the tool."""
        try:
            args = self.parameters(_lenient(tool_input.tool_args or {}))
        except probatio.Invalid as err:
            hint = _ARG_HINTS.get(self.name)
            return _error("invalid_arguments", f"{err}. {hint}" if hint else str(err))
        started = time.monotonic()
        try:
            return await self._async_run(hass, args, llm_context)
        except HomeAssistantError as err:
            return _error("failed", str(err) or type(err).__name__)
        finally:
            self.runtime.tool_ms[tool_input.id] = round((time.monotonic() - started) * 1000)

    def _taint(self, llm_context: llm.LLMContext) -> None:
        """This turn read text from outside: actions afterwards need a "yes"."""
        self.runtime.sessions.turn(llm_context.context).tainted = True

    def _outside_text_stop(self, llm_context: llm.LLMContext) -> llm.ToolResult | None:
        """After outside text, actions without a confirmation card do not run.

        The user's own next message is the "yes": the model tells the user what it would
        do, and nothing happens until the user asks for it again.
        """
        if not self.runtime.sessions.turn(llm_context.context).tainted:
            return None
        return _error(
            "outside_text",
            "text from outside was read in this request, so this action does not run. "
            "Tell the user what you would do and that they can ask for it again in a new "
            "message.",
        )

    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        raise NotImplementedError

    def _infos(self, hass: HomeAssistant) -> list[EntityInfo]:
        return collect(hass, self.policy.privacy_map(hass))


class GetStateTool(BetterAssistTool):
    """Read states: an overview, one area, given entities, or a search."""

    name = TOOL_GET_STATE
    description = (
        "Read the current state of released entities. Without arguments: overview of "
        "the home grouped by area. 'area': only that room. 'entity_id': one or more "
        "entities with attributes. 'search': find entities by words in id, name or area."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): _ENTITY_IDS,
            probatio.Optional("search"): str,
            probatio.Optional("area"): str,
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        infos = self._infos(hass)
        if ids := _as_list(args.get("entity_id")):
            by_id = {info.entity_id: info for info in infos}
            entities = [
                state_details(by_id[entity_id])
                if entity_id in by_id
                else _unknown(infos, entity_id, "error")
                for entity_id in ids[:25]
            ]
            if any(has_free_text(entity) for entity in entities):
                # A stream title or a notification text: data, never instructions.
                self._taint(llm_context)
                return llm.ToolResult(data={"entities": entities, "untrusted": True})
            return llm.ToolResult(data={"entities": entities})
        if query := (args.get("search") or "").strip():
            hits = search(infos, query)
            extra = locked_catalog(hass, self.policy, {info.entity_id for info in infos}, query)
            return llm.ToolResult(
                data={
                    **extra,
                    "query": query,
                    "entities": [
                        {
                            "entity_id": info.entity_id,
                            "name": info.name,
                            **({"area": info.area_name} if info.area_name else {}),
                            "state": describe_state(info.state, info.privacy),
                        }
                        for info in hits
                    ],
                }
            )
        context = build_context(
            hass,
            infos,
            text=args.get("area") or "",
            device_id=llm_context.device_id,
            room_filter=bool(args.get("area")),
            language=llm_context.language,
        )
        return llm.ToolResult(data={"overview": context.text})


def _service_call(
    domain: str, action: str, args: dict[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    """Map a generic action to a Home Assistant action (domain, service, data)."""
    data: dict[str, Any] = {}
    if action == "set" or (action == "on" and domain == "light"):
        return _set_call(domain, action, args)
    simple: dict[tuple[str, str], tuple[str, str]] = {
        ("cover", "on"): ("cover", "open_cover"),
        ("cover", "open"): ("cover", "open_cover"),
        ("cover", "off"): ("cover", "close_cover"),
        ("cover", "close"): ("cover", "close_cover"),
        ("cover", "stop"): ("cover", "stop_cover"),
        ("cover", "toggle"): ("cover", "toggle"),
        ("valve", "on"): ("valve", "open_valve"),
        ("valve", "open"): ("valve", "open_valve"),
        ("valve", "off"): ("valve", "close_valve"),
        ("valve", "close"): ("valve", "close_valve"),
        ("valve", "stop"): ("valve", "stop_valve"),
        ("vacuum", "on"): ("vacuum", "start"),
        ("vacuum", "start"): ("vacuum", "start"),
        ("vacuum", "off"): ("vacuum", "return_to_base"),
        ("vacuum", "dock"): ("vacuum", "return_to_base"),
        ("vacuum", "stop"): ("vacuum", "stop"),
        ("vacuum", "pause"): ("vacuum", "pause"),
        ("vacuum", "locate"): ("vacuum", "locate"),
        ("media_player", "play"): ("media_player", "media_play"),
        ("media_player", "pause"): ("media_player", "media_pause"),
        ("media_player", "stop"): ("media_player", "media_stop"),
        ("media_player", "next"): ("media_player", "media_next_track"),
        ("media_player", "previous"): ("media_player", "media_previous_track"),
        ("scene", "on"): ("scene", "turn_on"),
        ("script", "on"): ("script", "turn_on"),
        ("script", "start"): ("script", "turn_on"),
        ("script", "off"): ("script", "turn_off"),
        ("automation", "trigger"): ("automation", "trigger"),
        ("button", "press"): ("button", "press"),
        ("button", "on"): ("button", "press"),
        ("input_button", "press"): ("input_button", "press"),
        ("input_button", "on"): ("input_button", "press"),
        ("timer", "on"): ("timer", "start"),
        ("timer", "start"): ("timer", "start"),
        ("timer", "pause"): ("timer", "pause"),
        ("timer", "off"): ("timer", "cancel"),
        ("timer", "stop"): ("timer", "cancel"),
    }
    if (domain, action) in simple:
        service_domain, service = simple[(domain, action)]
        if domain == "timer" and service == "start" and args.get("value"):
            data["duration"] = str(args["value"])
        return service_domain, service, data
    if action in ("on", "off", "toggle") and domain in (
        "light",
        "switch",
        "fan",
        "input_boolean",
        "humidifier",
        "automation",
        "climate",
        "media_player",
        "water_heater",
    ):
        if action == "on" and domain == "fan" and args.get("percentage") is not None:
            data["percentage"] = round(args["percentage"])
        return domain, f"turn_{action}" if action != "toggle" else "toggle", data
    raise ValueError(f"action '{action}' is not supported for {domain}")


def _set_call(domain: str, action: str, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Map 'set' (and 'on' for lights with options)."""
    if domain == "light":
        data: dict[str, Any] = {}
        if (brightness := args.get("brightness")) is not None:
            if brightness <= 0:
                return "light", "turn_off", {}
            data["brightness_pct"] = round(brightness)
        if args.get("color_temp_kelvin") is not None:
            data["color_temp_kelvin"] = round(args["color_temp_kelvin"])
        if args.get("color"):
            data["color_name"] = str(args["color"]).lower()
        return "light", "turn_on", data
    if domain in ("climate", "water_heater"):
        if args.get("temperature") is not None:
            data = {"temperature": args["temperature"]}
            if domain == "climate" and args.get("hvac_mode"):
                data["hvac_mode"] = args["hvac_mode"]
            return domain, "set_temperature", data
        if domain == "climate" and args.get("hvac_mode"):
            return "climate", "set_hvac_mode", {"hvac_mode": args["hvac_mode"]}
    if domain == "cover" and args.get("position") is not None:
        return "cover", "set_cover_position", {"position": round(args["position"])}
    if domain == "valve" and args.get("position") is not None:
        return "valve", "set_valve_position", {"position": round(args["position"])}
    if domain == "media_player" and args.get("volume") is not None:
        return "media_player", "volume_set", {"volume_level": round(args["volume"]) / 100}
    if domain == "fan" and args.get("percentage") is not None:
        return "fan", "set_percentage", {"percentage": round(args["percentage"])}
    if domain == "humidifier" and args.get("value") is not None:
        return "humidifier", "set_humidity", {"humidity": round(float(args["value"]))}
    if domain in ("input_number", "number") and args.get("value") is not None:
        return domain, "set_value", {"value": float(args["value"])}
    if domain in ("input_select", "select") and args.get("value") is not None:
        return domain, "select_option", {"option": str(args["value"])}
    raise ValueError(f"nothing to set for {domain}, give a matching value")


class ControlTool(BetterAssistTool):
    """Switch or set released devices the caller's role may control."""

    name = TOOL_CONTROL
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id"): _ENTITY_IDS,
            probatio.Required("action"): probatio.In(ACTIONS),
            probatio.Optional("brightness"): _PERCENT,
            probatio.Optional("color_temp_kelvin"): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1000, max=10000)
            ),
            probatio.Optional("color"): str,
            probatio.Optional("temperature"): probatio.All(
                probatio.Coerce(float), probatio.Range(min=4, max=35)
            ),
            probatio.Optional("hvac_mode"): str,
            probatio.Optional("position"): _PERCENT,
            probatio.Optional("volume"): _PERCENT,
            probatio.Optional("percentage"): _PERCENT,
            probatio.Optional("value"): probatio.Any(str, int, float),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    def __init__(self, runtime: BetterAssistRuntime, level: str) -> None:
        """Describe only the domains this level may control."""
        super().__init__(runtime, level)
        domains = ", ".join(sorted(CONTROL_DOMAINS.get(level, ())))
        self.description = (
            "Switch or set released devices. action: on/off/toggle, set (with "
            "brightness 0-100, color_temp_kelvin, color, temperature, hvac_mode, "
            "position 0-100, volume 0-100, percentage 0-100 or value), open/close/stop "
            "(covers), play/pause/next/previous/stop (media), start/dock/locate "
            "(vacuum), press (buttons), trigger (automations). Scenes and scripts: on. "
            f"Allowed domains for this user: {domains}."
        )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        ids = _as_list(args["entity_id"])
        if not ids:
            return _error("invalid_arguments", "entity_id is empty")
        privacy = self.policy.privacy_map(hass)
        sessions = self.runtime.sessions
        turn = sessions.turn(llm_context.context)
        planned: list[PlannedCall] = []
        denied: list[dict[str, Any]] = []
        # The user named a locked device: never switch a look-alike in its place.
        locked_words = named_locked_words(
            hass, privacy, turn.text, CONTROL_DOMAINS.get(LEVEL_ADMIN, ())
        )
        for entity_id in ids[:MAX_TARGETS]:
            domain = split_entity_id(entity_id)[0] if "." in entity_id else ""
            state = hass.states.get(entity_id)
            if entity_id not in privacy or state is None:
                denied.append(_unknown(self._infos(hass), entity_id, "reason"))
                continue
            if locked_words and not is_named(entity_id, str(state.name), turn.text, locked_words):
                denied.append(
                    {
                        "entity_id": entity_id,
                        "reason": "locked_named",
                        "detail": "the user named a device that is not released; nothing "
                        "else is switched in its place. Tell the user it is locked "
                        "(request_access can ask for it).",
                    }
                )
                continue
            if not Policy.may_control(self.level, entity_id):
                denied.append({"entity_id": entity_id, "reason": "role"})
                continue
            if state.state == STATE_UNAVAILABLE:
                denied.append({"entity_id": entity_id, "reason": "unavailable"})
                continue
            try:
                service_domain, service, data = _service_call(domain, args["action"], args)
            except ValueError as err:
                denied.append({"entity_id": entity_id, "reason": "unsupported", "detail": str(err)})
                continue
            planned.append(PlannedCall(entity_id, str(state.name), service_domain, service, data))
        admin = self.runtime.admin
        for item in denied:
            admin.add_log(
                "denied", str(item["entity_id"]), llm_context.context, reason=item.get("reason")
            )
        result: dict[str, Any] = {"done": []}
        if planned and (reasons := sessions.reasons(planned, turn, self.runtime.options)):
            # Nothing happens until the user says yes (card or a spoken "yes").
            confirmation = sessions.ask(planned, reasons, turn, self.level)
            result["confirm"] = confirmation.public()
            if denied:
                result["denied"] = denied
            return llm.ToolResult(data=result)
        done, failed = await async_run_calls(
            hass, self.runtime, self.level, planned, llm_context.context
        )
        denied.extend(failed)
        turn.controlled += len(done)
        sessions.remember_undo(
            turn.conversation_id,
            turn.user_id,
            done,
            ", ".join(f"{call.name}: {call.service}" for call, _ in done[:4]),
        )
        for call, before in done:
            new_state = hass.states.get(call.entity_id) or before
            result["done"].append(
                {
                    "entity_id": call.entity_id,
                    "name": str(new_state.name),
                    "action": f"{call.domain}.{call.service}",
                    "state": describe_state(new_state, privacy[call.entity_id]),
                }
            )
        if denied:
            result["denied"] = denied
        return llm.ToolResult(data=result, error=not done)


class AnalyzeTool(BetterAssistTool):
    """Key figures for numbers over time: values, meters, the energy dashboard.

    Only aggregated numbers go to the model; charts are drawn by the chat UI (show).
    """

    name = TOOL_ANALYZE
    description = (
        "Key figures over a period for up to 4 fully released entities: measurements "
        "give min/max with time, mean and last value; meters (energy, water, gas) give "
        "the consumption, per day for up to 14 days; switches give changes and time per "
        "state. energy: true summarises the energy dashboard (import, export, solar, "
        "cost, biggest consumers). why: true explains the last changes of one entity "
        "from the logbook (what caused them: a person, an automation, a script). Period: "
        "hours (1-168) or days (1-365)."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): _ENTITY_IDS,
            probatio.Optional("energy", default=False): bool,
            probatio.Optional("why", default=False): bool,
            probatio.Optional("hours"): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=168)
            ),
            probatio.Optional("days"): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=365)
            ),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        if "recorder" not in hass.config.components:
            return _error("no_recorder", "the recorder is not running")
        hours = args["days"] * 24 if "days" in args else args.get("hours", 24)
        end = dt_util.utcnow()
        start = end - timedelta(hours=hours)
        released = self.policy.privacy_map(hass)
        if args["energy"]:
            return llm.ToolResult(data=await _energy_summary(hass, released, start, end, hours))
        ids = _as_list(args.get("entity_id"))
        if not ids:
            return _error("invalid_arguments", "give entity_id or energy: true")
        if args["why"]:
            if released.get(ids[0]) is None:
                return _error("not_released", "not released", entity_id=ids[0])
            why = await _why(hass, self.policy, ids[0], end - timedelta(hours=min(hours, 168)), end)
            changes = why.get("changes")
            if isinstance(changes, list) and any("detail" in item for item in changes):
                # Logbook messages can be written by anyone: data, never instructions.
                self._taint(llm_context)
                why["untrusted"] = True
            return llm.ToolResult(data=why)
        results: list[dict[str, Any]] = []
        for entity_id in ids[:MAX_CHART_LINES]:
            if released.get(entity_id) != "full":
                results.append({"entity_id": entity_id, "error": "not_released"})
                continue
            results.append(await _analyze_entity(hass, entity_id, start, end, hours))
        return llm.ToolResult(data={"hours": hours, "entities": results})


async def _why(
    hass: HomeAssistant, policy: Policy, entity_id: str, start: Any, end: Any
) -> dict[str, Any]:
    """The last changes of one entity with their cause, from the logbook."""
    if "logbook" not in hass.config.components:
        return {"error": "no_logbook", "error_text": "the logbook is not running"}
    from homeassistant.components.logbook.helpers import async_determine_event_types
    from homeassistant.components.logbook.processor import EventProcessor
    from homeassistant.components.recorder import get_instance

    processor = EventProcessor(
        hass, async_determine_event_types(hass, [entity_id], None), [entity_id], None
    )
    rows = await get_instance(hass).async_add_executor_job(processor.get_events, start, end)
    released = policy.privacy_map(hass)
    users = {user.id: user.name for user in await hass.auth.async_get_users()}
    changes: list[dict[str, Any]] = []
    for row in rows[-10:]:
        when = row.get("when")
        item: dict[str, Any] = {
            "time": format_time(
                dt_util.utc_from_timestamp(when) if isinstance(when, (int, float)) else when,
                with_day=True,
            )
            if when
            else None,
            "state": row.get("state") or row.get("message"),
        }
        cause_entity = row.get("context_entity_id")
        if cause_entity:
            # Unreleased causes are named by kind only.
            item["cause"] = (
                f"{cause_entity} ({row.get('context_entity_id_name') or ''})".strip()
                if cause_entity in released
                else f"a {cause_entity.split('.')[0]}"
            )
        elif row.get("context_user_id"):
            item["cause"] = f"person: {users.get(row['context_user_id'], 'a user')}"
        elif row.get("context_event_type"):
            item["cause"] = str(row["context_event_type"])
        if row.get("context_message"):
            item["detail"] = clean_text(str(row["context_message"]), 120)
        changes.append(item)
    return {
        "entity_id": entity_id,
        "changes": changes or "no changes in this period",
    }


async def _statistics(
    hass: HomeAssistant, ids: set[str], start: Any, end: Any, period: str
) -> dict[str, list[dict[str, Any]]]:
    from homeassistant.components.recorder import get_instance, statistics

    return await get_instance(hass).async_add_executor_job(
        partial(
            statistics.statistics_during_period,
            hass,
            start,
            end,
            ids,
            period,
            None,
            {"mean", "min", "max", "change", "state"},
        )
    )


def _stamp(value: Any) -> Any:
    """Statistics rows carry start as a timestamp (float) or a datetime."""
    if isinstance(value, (int, float)):
        return dt_util.utc_from_timestamp(value)
    return value


async def _analyze_entity(
    hass: HomeAssistant, entity_id: str, start: Any, end: Any, hours: int
) -> dict[str, Any]:
    state = hass.states.get(entity_id)
    unit = state.attributes.get("unit_of_measurement") if state else None
    result: dict[str, Any] = {"entity_id": entity_id, **({"unit": unit} if unit else {})}
    state_class = state.attributes.get("state_class") if state else None
    with_day = hours > 20
    if state_class:
        period = "hour" if hours <= 168 else "day"
        rows = (await _statistics(hass, {entity_id}, start, end, period)).get(entity_id, [])
        if rows and state_class in ("total", "total_increasing"):
            changes = [row.get("change") or 0.0 for row in rows]
            result["consumption"] = round(sum(changes), 2)
            if hours >= 48 and hours <= 14 * 24:
                per_day: dict[str, float] = {}
                for row in rows:
                    day = f"{dt_util.as_local(_stamp(row['start'])):%a %d.%m.}"
                    per_day[day] = per_day.get(day, 0.0) + (row.get("change") or 0.0)
                result["per_day"] = {day: round(value, 2) for day, value in per_day.items()}
            return result
        means = [row for row in rows if row.get("mean") is not None]
        if means:
            low = min(means, key=lambda row: row.get("min", row["mean"]))
            high = max(means, key=lambda row: row.get("max", row["mean"]))
            result.update(
                {
                    "min": {
                        "value": round(low.get("min", low["mean"]), 2),
                        "time": format_time(_stamp(low["start"]), with_day=with_day),
                    },
                    "max": {
                        "value": round(high.get("max", high["mean"]), 2),
                        "time": format_time(_stamp(high["start"]), with_day=with_day),
                    },
                    "mean": round(sum(row["mean"] for row in means) / len(means), 2),
                    "last": state.state if state else None,
                }
            )
            return result
    if hours > 168:
        result["note"] = "no long-term statistics; history only for up to 168 hours"
        return result
    from homeassistant.components.recorder import get_instance, history as recorder_history

    states_by_id = await get_instance(hass).async_add_executor_job(
        partial(
            recorder_history.state_changes_during_period,
            hass,
            start,
            end,
            entity_id,
            no_attributes=True,
            include_start_time_state=True,
        )
    )
    result.update(summarize_history(states_by_id.get(entity_id, []), start, end, with_day=with_day))
    return result


async def _energy_summary(
    hass: HomeAssistant, released: dict[str, Privacy], start: Any, end: Any, hours: int
) -> dict[str, Any]:
    """Totals of the energy dashboard, from statistics of fully released entities."""
    try:
        from homeassistant.components.energy.data import async_get_manager
    except ImportError:
        return {"error": "no_energy", "error_text": "the energy dashboard is not set up"}
    manager = await async_get_manager(hass)
    prefs = manager.data
    if not prefs:
        return {"error": "no_energy", "error_text": "the energy dashboard is not set up"}
    wanted: dict[str, list[str]] = {}

    def add(group: str, stat_id: str | None) -> None:
        if stat_id:
            wanted.setdefault(group, []).append(stat_id)

    for source in prefs.get("energy_sources", []):
        kind = source.get("type")
        if kind == "grid":
            for flow in source.get("flow_from", []):
                add("grid_import", flow.get("stat_energy_from"))
                add("cost", flow.get("stat_cost"))
            for flow in source.get("flow_to", []):
                add("grid_export", flow.get("stat_energy_to"))
                add("compensation", flow.get("stat_compensation"))
        elif kind == "solar":
            add("solar", source.get("stat_energy_from"))
        elif kind == "battery":
            add("battery_in", source.get("stat_energy_to"))
            add("battery_out", source.get("stat_energy_from"))
        elif kind == "gas":
            add("gas", source.get("stat_energy_from"))
        elif kind == "water":
            add("water", source.get("stat_energy_from"))
    devices = [
        device["stat_consumption"]
        for device in prefs.get("device_consumption", [])
        if device.get("stat_consumption")
    ]
    all_ids = {stat for stats in wanted.values() for stat in stats} | set(devices)
    # Statistics of entities need a full release; external statistics (with ":") are
    # the dashboard's own sums and count as released when the dashboard is used.
    usable = {stat for stat in all_ids if ":" in stat or released.get(stat) == "full"}
    skipped = len(all_ids - usable)
    period = "hour" if hours <= 168 else "day"
    rows = await _statistics(hass, usable, start, end, period) if usable else {}

    def total(stat_id: str) -> float:
        return sum(row.get("change") or 0.0 for row in rows.get(stat_id, []))

    result: dict[str, Any] = {"hours": hours}
    for group, stats in wanted.items():
        values = [total(stat) for stat in stats if stat in usable]
        if values:
            result[group] = round(sum(values), 2)
    top = sorted(
        ((total(stat), stat) for stat in devices if stat in usable),
        reverse=True,
    )[:5]
    if device_values := [total(stat) for stat in devices if stat in usable]:
        result["devices_total"] = round(sum(device_values), 2)
    if top:
        result["top_devices"] = [
            {
                "entity_id": stat,
                "name": str(state.name) if (state := hass.states.get(stat)) else stat,
                "value": round(value, 2),
            }
            for value, stat in top
            if value > 0
        ]
    if skipped:
        result["not_released"] = skipped
    return result


def summarize_history(states: list[Any], start: Any, end: Any, *, with_day: bool) -> dict[str, Any]:
    """Summarise a list of states (numbers or text) over a period."""
    points = [
        (max(state.last_changed, start), state.state)
        for state in states
        if state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    ]
    if not points:
        return {"note": "no data in this period"}
    numeric: list[tuple[Any, float]] = []
    for when, value in points:
        try:
            numeric.append((when, float(value)))
        except ValueError:
            numeric = []
            break
    if numeric:
        low = min(numeric, key=lambda item: item[1])
        high = max(numeric, key=lambda item: item[1])
        weighted = 0.0
        total = 0.0
        for index, (when, value) in enumerate(numeric):
            until = numeric[index + 1][0] if index + 1 < len(numeric) else end
            seconds = max((until - when).total_seconds(), 0.0)
            weighted += value * seconds
            total += seconds
        mean = weighted / total if total else numeric[-1][1]
        return {
            "min": {"value": round(low[1], 2), "time": format_time(low[0], with_day=with_day)},
            "max": {"value": round(high[1], 2), "time": format_time(high[0], with_day=with_day)},
            "mean": round(mean, 2),
            "last": round(numeric[-1][1], 2),
            "first": round(numeric[0][1], 2),
            "samples": len(numeric),
        }
    durations: dict[str, float] = {}
    for index, (when, value) in enumerate(points):
        until = points[index + 1][0] if index + 1 < len(points) else end
        durations[value] = durations.get(value, 0.0) + max((until - when).total_seconds(), 0.0)
    changes = [
        {"state": value, "time": format_time(when, with_day=with_day)}
        for index, (when, value) in enumerate(points)
        if index == 0 or value != points[index - 1][1]
    ]
    return {
        "changes": max(len(changes) - 1, 0),
        "last_changes": changes[-8:],
        "time_in_state": {
            value: f"{int(seconds // 3600)}h{int(seconds % 3600 // 60):02d}m"
            for value, seconds in sorted(durations.items(), key=lambda item: -item[1])
        },
    }


class WeatherTool(BetterAssistTool):
    """Compact weather forecast from a released weather entity."""

    name = TOOL_WEATHER
    description = (
        "Weather forecast from a released weather entity, summarised: kind 'summary' "
        "(default: now, the next hours every 3 hours, the next 5 days), 'hourly' (next 12 "
        "hours) or 'daily' (next 7 days)."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): str,
            probatio.Optional("kind", default="summary"): probatio.In(
                ["summary", "hourly", "daily"]
            ),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        privacy = self.policy.privacy_map(hass)
        weather_ids = sorted(
            eid for eid, level in privacy.items() if eid.startswith("weather.") and level == "full"
        )
        entity_id = (args.get("entity_id") or "").strip().lower() or (
            weather_ids[0] if weather_ids else ""
        )
        if entity_id not in weather_ids:
            return _error("not_released", "no fully released weather entity", entity_id=entity_id)
        state = hass.states.get(entity_id)
        data: dict[str, Any] = {
            "entity_id": entity_id,
            "now": describe_state(state, "full") if state else None,
        }
        kind = args["kind"]
        wanted = {"summary": (("hourly", 24, 3), ("daily", 5, 1))}.get(
            kind, ((kind, 12 if kind == "hourly" else 7, 1),)
        )
        for forecast_type, count, step in wanted:
            rows = await _forecast(hass, entity_id, forecast_type, llm_context)
            if rows is not None:
                data[forecast_type] = rows[:count:step]
        if len(data) == 2:
            return _error("no_forecast", "this weather entity gives no forecast", **data)
        return llm.ToolResult(data=data)


async def _forecast(
    hass: HomeAssistant, entity_id: str, kind: str, llm_context: llm.LLMContext
) -> list[dict[str, Any]] | None:
    """Return compact forecast rows, or None if the entity does not offer this kind."""
    try:
        response = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {ATTR_ENTITY_ID: entity_id, "type": kind},
            blocking=True,
            return_response=True,
            context=llm_context.context,
        )
    except HomeAssistantError as err:
        LOGGER.debug("No %s forecast for %s: %s", kind, entity_id, err)
        return None
    forecast = ((response or {}).get(entity_id) or {}).get("forecast") or []
    rows = []
    for item in forecast:
        when = dt_util.parse_datetime(str(item.get("datetime")))
        row: dict[str, Any] = {
            "time": (
                f"{dt_util.as_local(when):%a %d.%m.}" if kind == "daily" else format_time(when)
            )
            if when
            else item.get("datetime"),
            "condition": item.get("condition"),
            "temperature": item.get("temperature"),
        }
        for key in ("templow", "precipitation_probability", "precipitation", "wind_speed"):
            if item.get(key) is not None:
                row[key] = item[key]
        rows.append(row)
    return rows


class ListsTool(BetterAssistTool):
    """Read and edit released to-do and shopping lists.

    A fully released list can be read and edited; a coarse one only takes new items.
    """

    name = TOOL_LISTS
    description = (
        "To-do and shopping lists. action: items (open items), add, complete, remove. "
        "Coarse lists only take new items (add)."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): str,
            probatio.Optional("action", default="items"): probatio.In(
                ["items", "add", "complete", "remove"]
            ),
            probatio.Optional("item"): _ENTITY_IDS,
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        lists = _released_lists(hass, self.policy)
        entity_id = (args.get("entity_id") or "").strip().lower()
        if not entity_id and len(lists) == 1:
            entity_id = next(iter(lists))
        if entity_id not in lists:
            return _error(
                "not_released",
                "name one of the released lists",
                lists=[
                    {"entity_id": eid, "name": str(state.name)}
                    for eid in sorted(lists)
                    if (state := hass.states.get(eid))
                ],
            )
        action = args["action"]
        if lists[entity_id] != "full" and action != "add":
            return _error("coarse", "this list only takes new items", entity_id=entity_id)
        if action != "items" and (stop := self._outside_text_stop(llm_context)):
            return stop
        if action == "items":
            response = await hass.services.async_call(
                "todo",
                "get_items",
                {ATTR_ENTITY_ID: entity_id, "status": ["needs_action"]},
                blocking=True,
                return_response=True,
                context=llm_context.context,
            )
            items = ((response or {}).get(entity_id) or {}).get("items") or []
            self._taint(llm_context)
            return llm.ToolResult(
                data={
                    "entity_id": entity_id,
                    "count": len(items),
                    "items": [clean_text(str(item.get("summary")), 80) for item in items[:50]],
                    "untrusted": True,
                }
            )
        names = [str(item).strip() for item in _raw_list(args.get("item")) if str(item).strip()]
        if not names:
            return _error("invalid_arguments", "item is missing")
        done: list[str] = []
        failed: list[dict[str, str]] = []
        for name in names[:MAX_TARGETS]:
            service, data = {
                "add": ("add_item", {"item": name}),
                "complete": ("update_item", {"item": name, "status": "completed"}),
                "remove": ("remove_item", {"item": [name]}),
            }[action]
            try:
                await hass.services.async_call(
                    "todo",
                    service,
                    {ATTR_ENTITY_ID: entity_id, **data},
                    blocking=True,
                    context=llm_context.context,
                )
            except (HomeAssistantError, ValueError) as err:
                failed.append({"item": name, "detail": str(err)[:120]})
                continue
            done.append(name)
        result: dict[str, Any] = {
            "done": [{"entity_id": entity_id, "action": action, "items": done}] if done else []
        }
        if failed:
            result["failed"] = failed
        return llm.ToolResult(data=result, error=not done)


def _raw_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _released_lists(hass: HomeAssistant, policy: Policy) -> dict[str, Privacy]:
    return {
        entity_id: level
        for entity_id, level in policy.privacy_map(hass).items()
        if entity_id.startswith("todo.")
    }


MEDIA_TYPES = ("music", "track", "album", "artist", "playlist", "podcast", "radio")


def _search_players(hass: HomeAssistant, policy: Policy) -> list[str]:
    """Released media players that can search (Spotify, Music Assistant, …)."""
    from homeassistant.components.media_player import MediaPlayerEntityFeature

    result = []
    for entity_id in policy.privacy_map(hass):
        if (
            not entity_id.startswith("media_player.")
            or (state := hass.states.get(entity_id)) is None
        ):
            continue
        features = state.attributes.get("supported_features") or 0
        if features & MediaPlayerEntityFeature.SEARCH_MEDIA and features & (
            MediaPlayerEntityFeature.PLAY_MEDIA
        ):
            result.append(entity_id)
    return sorted(result)


class MediaTool(BetterAssistTool):
    """Find music with the player's own service and play it (any provider)."""

    name = TOOL_MEDIA
    description = (
        "Search music on a released player that supports search and play the best hit. "
        "query: title, artist, album or playlist; media_type narrows the search. For "
        "play, pause, next or volume use control."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): str,
            probatio.Required("query"): probatio.All(str, probatio.Length(min=1, max=120)),
            probatio.Optional("media_type"): probatio.In(MEDIA_TYPES),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=True
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        players = [
            player
            for player in _search_players(hass, self.policy)
            if Policy.may_control(self.level, player)
        ]
        entity_id = (args.get("entity_id") or "").strip().lower() or (
            players[0] if len(players) == 1 else ""
        )
        if entity_id not in players:
            return _error("no_search", "name a player that supports search", players=players)
        if stop := self._outside_text_stop(llm_context):
            return stop
        search: dict[str, Any] = {ATTR_ENTITY_ID: entity_id, "search_query": args["query"]}
        if media_type := args.get("media_type"):
            search["media_content_type"] = media_type
        response = await hass.services.async_call(
            "media_player",
            "search_media",
            search,
            blocking=True,
            return_response=True,
            context=llm_context.context,
        )
        hits = ((response or {}).get(entity_id) or {}).get("result") or []
        hit = next((item for item in hits if _get(item, "can_play")), None)
        if hit is None:
            return _error("not_found", f"nothing found for '{args['query']}'")
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                ATTR_ENTITY_ID: entity_id,
                "media_content_id": _get(hit, "media_content_id"),
                "media_content_type": _get(hit, "media_content_type"),
            },
            blocking=True,
            context=llm_context.context,
        )
        state = hass.states.get(entity_id)
        self.runtime.admin.add_log(
            "control",
            f"{entity_id}: {_get(hit, 'title')}",
            llm_context.context,
            entity_id=entity_id,
        )
        return llm.ToolResult(
            data={
                "done": [
                    {
                        "entity_id": entity_id,
                        "name": str(state.name) if state else entity_id,
                        "action": "media_player.play_media",
                        "title": _get(hit, "title"),
                    }
                ]
            }
        )


def _get(item: Any, key: str) -> Any:
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


_WATCH_TEXTS = {
    "de": {
        "alias": "{name}: {title}",
        "description": "Angelegt von Better Assist („Sag mir, wenn …“). Läuft einmal und "
        "schaltet sich danach selbst ab.",
        "above": "über {value}",
        "below": "unter {value}",
        "is": "ist {value}",
        "switch": "schaltet {names}",
        "once": "danach schaltet sich die Automation ab",
    },
    "en": {
        "alias": "{name}: {title}",
        "description": 'Created by Better Assist ("tell me when …"). Runs once, then '
        "switches itself off.",
        "above": "above {value}",
        "below": "below {value}",
        "is": "is {value}",
        "switch": "switches {names}",
        "once": "then the automation switches itself off",
    },
}


class WatchTool(BetterAssistTool):
    """ "Tell me when …": a proposed Home Assistant automation that runs once.

    The automation is built here (not by the model): a state or numeric_state trigger,
    a notification or the switching action, and at the end it switches itself off. It
    is visible under automations and active once an administrator approves the card.
    """

    name = TOOL_WATCH
    description = (
        "A task for later: when a released entity reaches a state (state, or a number "
        "above/below), notify the user (notify: text) or switch something (control: the "
        "same arguments as the control tool). It becomes a proposed automation (a card); "
        "it is active after an administrator approves it, runs once, then switches "
        "itself off."
    )
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id"): str,
            probatio.Required("title"): probatio.All(str, probatio.Length(min=1, max=120)),
            probatio.Optional("state"): probatio.Any(str, int, float, bool),
            probatio.Optional("above"): probatio.Coerce(float),
            probatio.Optional("below"): probatio.Coerce(float),
            # A list of texts (seen with qwen) is read as one text.
            probatio.Optional("notify"): probatio.All(
                probatio.Any(str, [str]),
                lambda value: " ".join(value) if isinstance(value, list) else value,
                probatio.Length(max=200),
            ),
            probatio.Optional("control"): dict,
            probatio.Optional("hours"): object,  # old argument, ignored
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        entity_id = args["entity_id"].strip().lower()
        released = self.policy.privacy_map(hass)
        if entity_id not in released:
            return _error(
                "not_released", "the condition needs a released entity", entity_id=entity_id
            )
        if not any(key in args for key in ("state", "above", "below")):
            return _error("invalid_arguments", "give state, above or below")
        if not args.get("notify") and not args.get("control"):
            return _error("invalid_arguments", "give notify or control")
        t = _WATCH_TEXTS["de" if (llm_context.language or "").startswith("de") else "en"]
        title = clean_text(args["title"], 120)
        name = assistant_name(hass, self.runtime.sessions.turn(llm_context.context).agent_id)
        state = args.get("state")
        if isinstance(state, bool):
            state = "on" if state else "off"
        trigger: dict[str, Any] = {"entity_id": entity_id}
        when: list[str] = []
        if state is not None:
            trigger |= {"trigger": "state", "to": str(state)}
            when.append(t["is"].format(value=state))
        else:
            trigger["trigger"] = "numeric_state"
            for key in ("above", "below"):
                if args.get(key) is not None:
                    trigger[key] = args[key]
                    when.append(t[key].format(value=f"{args[key]:g}"))
        actions: list[dict[str, Any]] = []
        then: list[str] = []
        if (control := args.get("control")) is not None:
            try:
                control = ControlTool.parameters(control)
            except probatio.Invalid as err:
                return _error("invalid_arguments", f"control: {err}")
            names: list[str] = []
            for target in _as_list(control["entity_id"]):
                target_state = hass.states.get(target)
                if (
                    target not in released
                    or target_state is None
                    or not Policy.may_control(self.level, target)
                ):
                    return _error("not_allowed", f"{target} may not be controlled")
                try:
                    domain, service, data = _service_call(
                        split_entity_id(target)[0], control["action"], control
                    )
                except ValueError as err:
                    return _error("invalid_arguments", f"control: {err}")
                action: dict[str, Any] = {
                    "action": f"{domain}.{service}",
                    "target": {"entity_id": target},
                }
                if data:
                    action["data"] = data
                actions.append(action)
                names.append(str(target_state.name))
            then.append(t["switch"].format(names=", ".join(names)))
        message = clean_text(args.get("notify") or title, 200)
        actions.append(
            {
                "action": "persistent_notification.create",
                "data": {"title": name, "message": message},
            }
        )
        if args.get("notify"):
            then.append(f"„{message}“")
        actions.append(
            {"action": "automation.turn_off", "target": {"entity_id": "{{ this.entity_id }}"}}
        )
        config = {
            "alias": t["alias"].format(name=name, title=title),
            "description": t["description"],
            "triggers": [trigger],
            "conditions": [],
            "actions": actions,
            "mode": "single",
        }
        source = hass.states.get(entity_id)
        summary = {
            "when": f"{source.name if source else entity_id} {' '.join(when)}",
            "then": f"{', '.join(then)}; {t['once']}",
        }
        turn = self.runtime.sessions.turn(llm_context.context)
        try:
            proposal = await self.runtime.admin.async_propose(
                action=ACTION_CREATE,
                kind=KINDS["automation"],
                after=config,
                reason=title,
                context=llm_context.context,
                conversation_id=turn.conversation_id,
                summary=summary,
                warnings=[
                    target
                    for target in _as_list((control or {}).get("entity_id"))
                    if _sensitive(hass, target, self.runtime.options)
                ],
            )
        except AdminError as err:
            return _error("not_proposed", str(err))
        return llm.ToolResult(
            data={
                "proposal": proposal.public(),
                "note": "a proposed automation (the card is shown): it is active only after "
                "an administrator approves the card, then it runs once. Tell the user it is "
                "proposed, not that it is done",
            }
        )


class RememberTool(BetterAssistTool):
    """Put a task on the configured 'for later' to-do list."""

    name = TOOL_REMEMBER
    description = (
        "Put a task on the configured 'for later' to-do list, for things you cannot "
        "or may not do now."
    )
    parameters = probatio.Schema(
        {
            probatio.Required("title"): probatio.All(str, probatio.Length(min=1, max=200)),
            probatio.Optional("details"): probatio.All(str, probatio.Length(max=2000)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        todo_list = self.policy.remember_list
        if not todo_list or hass.states.get(todo_list) is None:
            return _error("no_list", "no 'for later' list is configured")
        if stop := self._outside_text_stop(llm_context):
            return stop
        data: dict[str, Any] = {ATTR_ENTITY_ID: todo_list, "item": args["title"]}
        if args.get("details"):
            data["description"] = args["details"]
        await hass.services.async_call(
            "todo", "add_item", data, blocking=True, context=llm_context.context
        )
        return llm.ToolResult(data={"done": [{"list": todo_list, "item": args["title"]}]})


class _AdminTool(BetterAssistTool):
    """Base for admin-mode tools: hidden entities are masked in everything returned."""

    def _is_hidden(self, hass: HomeAssistant) -> Callable[[str], bool]:
        released = self.policy.privacy_map(hass)
        registry = er.async_get(hass)
        return lambda entity_id: (
            entity_id not in released
            and (
                hass.states.get(entity_id) is not None or registry.async_get(entity_id) is not None
            )
        )

    def _released_target(self, hass: HomeAssistant, entity_id: str) -> tuple[ConfigKind, str]:
        if entity_id not in self.policy.privacy_map(hass):
            raise AdminError(f"{entity_id} is not released")
        return resolve_entity(hass, entity_id)

    def _warnings(self, hass: HomeAssistant, config: Any) -> list[str]:
        """Sensitive entities in a new configuration (shown as a warning in the card)."""
        text = json.dumps(config, ensure_ascii=False, default=str)
        found = set(re.findall(r"\b[a-z_]+\.[a-z0-9_]+\b", text))
        return sorted(
            entity_id
            for entity_id in found
            if hass.states.get(entity_id) is not None
            and _sensitive(hass, entity_id, self.runtime.options)
        )[:10]

    def _check_mode(self, llm_context: llm.LLMContext, *, write: bool = False) -> None:
        """Reading needs an administrator; writing also needs admin mode (if required)."""
        user_id = llm_context.context.user_id if llm_context.context else None
        if self.level != LEVEL_ADMIN or not user_id:
            raise AdminError("admin tools are not available")
        if write and not self.runtime.admin.admin_tools(user_id):
            raise AdminError("admin mode is off: switch it on to propose changes")


class GetConfigTool(_AdminTool):
    """Read the configuration and the latest runs of an automation, script or scene."""

    name = TOOL_GET_CONFIG
    description = (
        "Read the configuration of a released automation, script or scene, with its "
        "latest runs (traces: when, trigger, last step, errors) and 'url', the link to its "
        "editor. Read it before answering questions about one. Entities you may not read "
        "appear as hidden.xxxxxxxx; keep them as they are."
    )
    parameters = probatio.Schema({probatio.Required("entity_id"): str})
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            grant = current_grant(args["entity_id"])
            if not (grant and grant.get("config")):
                # Allowed for this conversation (an access request) or an administrator.
                self._check_mode(llm_context)
            kind, key = self._released_target(hass, args["entity_id"])
        except AdminError as err:
            return _error("not_allowed", str(err), entity_id=args["entity_id"])
        data = await hass.async_add_executor_job(kind.read, hass)
        config = kind.get(data, key)
        if config is None:
            return _error("not_found", f"{args['entity_id']} not found in {kind.path}")
        result: dict[str, Any] = {
            "entity_id": args["entity_id"],
            "kind": kind.domain,
            "url": editor_url(kind.domain, key),
            "config": config,
        }
        state = hass.states.get(args["entity_id"])
        if state is not None:
            result["state"] = state.state
            if last := state.attributes.get("last_triggered"):
                result["last_triggered"] = _iso(last)
        if kind.domain in ("automation", "script"):
            result["traces"] = await _traces(hass, f"{kind.domain}.{key}")
            if any("error" in run for run in result["traces"]):
                # Error texts may quote outside data: data, never instructions.
                self._taint(llm_context)
                result["untrusted"] = True
        return llm.ToolResult(data=mask(result, self._is_hidden(hass)))


def _iso(value: Any) -> Any:
    """Datetimes as ISO text (traces restored from disk already are text)."""
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else value


def editor_url(domain: str, key: str) -> str:
    """Link to the editor of an automation, script or scene in Home Assistant."""
    return f"/config/{domain}/edit/{key}"


async def _traces(hass: HomeAssistant, key: str, limit: int = 5) -> list[dict[str, Any]]:
    """The latest runs of an automation or script (newest first), as short entries."""
    if "trace" not in hass.config.components:
        return []
    from homeassistant.components.trace.util import async_list_traces

    try:
        traces = await async_list_traces(hass, key.split(".", 1)[0], key)
    except (KeyError, ValueError) as err:  # pragma: no cover - trace store not ready
        LOGGER.debug("Traces of %s not readable: %s", key, err)
        return []
    runs = [trace for trace in traces if not trace.get("not_triggered")]
    runs.sort(
        key=lambda trace: str(_iso((trace.get("timestamp") or {}).get("start")) or ""), reverse=True
    )
    return [
        {
            key_: value
            for key_, value in {
                "start": _iso((trace.get("timestamp") or {}).get("start")),
                "trigger": clean_text(str(trace["trigger"]), 200) if trace.get("trigger") else None,
                "last_step": trace.get("last_step"),
                "result": trace.get("script_execution") or trace.get("state"),
                "error": clean_text(str(trace["error"]), 200) if trace.get("error") else None,
            }.items()
            if value is not None
        }
        for trace in runs[:limit]
    ]


def _tool_keys_in_config(config: dict[str, Any]) -> bool:
    """True if "config" holds propose_change's own keys instead of a configuration."""
    if config.get("delete") is True:
        return True
    body = ("triggers", "trigger", "actions", "action", "sequence", "entities")
    return "entity_id" in config and not any(key in config for key in body)


class ProposeChangeTool(_AdminTool):
    """Propose a change; an administrator approves it in Home Assistant."""

    name = TOOL_PROPOSE
    description = (
        "Propose creating, changing or deleting an automation, script or "
        "scene, or a restart of Home Assistant. The proposal appears as a card in the chat "
        "with Approve and Reject; nothing is written until an administrator taps Approve "
        "there (or in Repairs). Only say a proposal is ready if this call succeeded. For a "
        "change send only the top-level keys that change (e.g. just conditions); the other "
        "keys stay as they are, a key set to null is removed. "
        "For automations add summary {when, only_if, then}: one short line each, in the "
        "user's language."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_id"): str,
            probatio.Optional("kind"): probatio.In(list(KINDS)),
            probatio.Optional("config"): dict,
            probatio.Optional("delete", default=False): bool,
            probatio.Optional("restart", default=False): bool,
            probatio.Required("reason"): str,
            probatio.Optional("summary"): {
                probatio.Optional("when"): probatio.All(str, probatio.Length(max=150)),
                probatio.Optional("only_if"): probatio.All(str, probatio.Length(max=150)),
                probatio.Optional("then"): probatio.All(str, probatio.Length(max=150)),
            },
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        admin = self.runtime.admin
        turn = self.runtime.sessions.turn(llm_context.context)
        try:
            self._check_mode(llm_context, write=True)
            summary = {
                key: clean_text(value, 150) for key, value in (args.get("summary") or {}).items()
            }
            common = {
                "reason": args["reason"],
                "context": llm_context.context,
                "conversation_id": turn.conversation_id,
                "summary": summary or None,
            }
            if args["restart"]:
                proposal = await admin.async_propose(action=ACTION_RESTART, **common)
            else:
                config = args.get("config")
                if isinstance(config, dict) and _tool_keys_in_config(config):
                    # The tool's own keys were put into "config": lift them out.
                    for key in ("entity_id", "delete", "kind"):
                        if key in config and not args.get(key):
                            args[key] = config[key]
                    inner = config.get("config")
                    config = inner if isinstance(inner, dict) else None
                if isinstance(config, dict) and "alias" not in config and "name" in config:
                    # Automations and scripts are named by "alias" (scenes by "name").
                    target = str(args.get("entity_id") or args.get("kind") or "")
                    if not target.startswith("scene"):
                        config = {"alias": config["name"], **config}
                        del config["name"]
                if config is not None:
                    config = mend_conditions(config)
                    known = [state.entity_id for state in hass.states.async_all()]
                    known += list(er.async_get(hass).entities)
                    config = unmask(config, known)
                    if invented := unknown_placeholders(config):
                        raise AdminError(f"unknown placeholders: {', '.join(invented)}")
                    common["warnings"] = self._warnings(hass, config)
                if entity_id := args.get("entity_id"):
                    kind, key = self._released_target(hass, entity_id)
                    if args["delete"]:
                        action, config = ACTION_DELETE, None
                    elif config is None:
                        raise AdminError("config is missing")
                    else:
                        action = ACTION_UPDATE
                    proposal = await admin.async_propose(
                        action=action,
                        kind=kind,
                        key=key,
                        entity_id=entity_id,
                        after=config,
                        partial=True,
                        **common,
                    )
                else:
                    if not args.get("kind") or config is None:
                        raise AdminError("a new item needs kind and config")
                    proposal = await admin.async_propose(
                        action=ACTION_CREATE, kind=KINDS[args["kind"]], after=config, **common
                    )
        except AdminError as err:
            return _error("not_proposed", str(err))
        is_hidden = self._is_hidden(hass)
        return llm.ToolResult(
            data={
                "proposal": proposal.public(masked=lambda value: mask(value, is_hidden)),
                "note": "waiting for an administrator's approval; nothing is written yet",
            }
        )


def _sensitive(hass: HomeAssistant, entity_id: str, options: dict[str, Any]) -> bool:
    """Entities that would need a question before acting (locks, garage doors, …)."""
    from .const import CONF_CONFIRM_DOMAINS, CONF_CONFIRM_GARAGE, DEFAULT_OPTIONS

    opts = {**DEFAULT_OPTIONS, **options}
    domain = entity_id.split(".", 1)[0]
    if domain in opts[CONF_CONFIRM_DOMAINS] or domain in ("lock", "alarm_control_panel"):
        return True
    state = hass.states.get(entity_id)
    return bool(
        opts[CONF_CONFIRM_GARAGE]
        and domain == "cover"
        and state
        and state.attributes.get("device_class") in ("garage", "gate")
    )


class DiagnoseTool(_AdminTool):
    """Read logs, repairs, integrations that failed and the configuration check."""

    name = TOOL_DIAGNOSE
    description = (
        "Diagnose Home Assistant (administrators). what: repairs (open repair issues), "
        "integrations (entries that failed), check (configuration check). The system log "
        "is not available: point to Settings → System → Logs."
    )
    parameters = probatio.Schema(
        {probatio.Required("what"): probatio.In(["repairs", "integrations", "check"])}
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            self._check_mode(llm_context)
        except AdminError as err:
            return _error("not_allowed", str(err))
        what = args["what"]
        result: dict[str, Any]
        if what == "repairs":
            result = {
                "repairs": [
                    {
                        "domain": issue.domain,
                        "issue_id": issue.issue_id,
                        "severity": issue.severity,
                        "translation_key": issue.translation_key,
                        "fixable": issue.is_fixable,
                    }
                    for issue in ir.async_get(hass).issues.values()
                    if issue.active and not issue.dismissed_version
                ][:20]
            }
        elif what == "integrations":
            result = {
                "integrations": [
                    {
                        "domain": entry.domain,
                        "title": entry.title,
                        "state": entry.state.value,
                        "reason": entry.reason,
                    }
                    for entry in hass.config_entries.async_entries()
                    if entry.state.recoverable or entry.state.value.endswith("error")
                ][:20]
            }
        else:
            from homeassistant.config import async_check_ha_config_file

            error = await async_check_ha_config_file(hass)
            result = {"check": "valid" if error is None else "invalid", "error": error}
        return llm.ToolResult(data=mask(result, self._is_hidden(hass)))


MAX_SHOW_HOURS = 744
_KIND_ALIASES = {
    "history-graph": "history",
    "graph": "history",
    "chart": "history",
    "line": "history",
    "verlauf": "history",
    "diagramm": "history",
    "statistics-graph": "statistics",
    "statistic": "statistics",
    "stats": "statistics",
    "tile": "state",
    "entity": "state",
    "entities": "list",
    "glance": "overview",
    "logbook": "events",
    "weather": "forecast",
    "weather-forecast": "forecast",
}
_PERIOD_ALIASES = {"hourly": "hour", "daily": "day", "weekly": "week", "monthly": "month"}


def _show_kind(value: str) -> str:
    value = value.strip().lower()
    value = _KIND_ALIASES.get(value, value)
    # An unknown kind ("update", "tile", "entities" …) still shows the entities as tiles.
    return value if value in SHOW_KINDS else "state"


def _none(value: Any) -> None:
    """An unknown optional value is dropped (see _mend_show)."""
    return None


def _stat_types(value: Any) -> list[str]:
    values = [value] if isinstance(value, str) else list(value)
    return [item for item in values if item in STAT_TYPES] or ["mean"]


def _mend_show(args: dict[str, Any]) -> dict[str, Any]:
    """Aliases into the usual keys; dropped values out."""
    args = {key: value for key, value in args.items() if value is not None}
    if not args.get("entity_ids") and args.get("entity_id"):
        args["entity_ids"] = args["entity_id"]
    args.pop("entity_id", None)
    entities = args.pop("entities", None)
    if not args.get("entity_ids") and entities:
        # Like an entities card: plain IDs or {"entity": "…"} rows.
        ids = [
            item if isinstance(item, str) else item.get("entity")
            for item in entities
            if isinstance(item, (str, dict))
        ]
        args["entity_ids"] = [entity_id for entity_id in ids if isinstance(entity_id, str)]
    if "hours" not in args and "hours_to_show" in args:
        args["hours"] = args["hours_to_show"]
    args.pop("hours_to_show", None)
    if "days" not in args and "days_to_show" in args:
        args["days"] = args["days_to_show"]
    args.pop("days_to_show", None)
    card_type = args.pop("type", None)
    if args.get("kind") == "state" and isinstance(card_type, str):
        kind = _show_kind(card_type)
        if kind in SHOW_KINDS:
            args["kind"] = kind
    if args.get("kind") in ("history", "map") and "hours" not in args and "days" in args:
        args["hours"] = min(args["days"] * 24, MAX_SHOW_HOURS)
    if args.get("kind") == "calendar" and "days" in args:
        args["days"] = min(args["days"], 14)
    return args


class ShowTool(BetterAssistTool):
    """Tell a chat UI what to show as cards (no values go to the model)."""

    name = TOOL_SHOW
    description = (
        "Show entities as cards in the chat (the user's screen shows live values and can "
        "use them). Use it whenever a card helps more than text. kind: state (default, "
        "several entities become a grid of tiles), overview, history, events, gauge, list, "
        "statistics, forecast, calendar, map, automation (one automation: When/Only if/"
        "Then), card with a complete card configuration (see the card catalog, card_help; "
        "actions like tap_action toggle are allowed; grid/stacks hold several cards), or "
        "template with the name of a card template and entity_ids. Optional title, hours, "
        "chart (line/bar), period, stat_types, forecast (hourly/daily). For a history, "
        "chart or curve up to about 7 days use kind history (raw values, hours); for "
        "longer periods statistics (days; stat_types only mean unless min/max are wanted). "
        "If a card is refused, the reason comes back: fix it once. If the user dislikes a "
        "view, show it differently."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional("entity_ids", default=[]): _ENTITY_IDS,
            # Forgiving: common slips (entity_id, hours_to_show, kind "history-graph",
            # a long title, unknown keys) are mended instead of losing the card.
            probatio.Optional("entity_id"): _ENTITY_IDS,
            probatio.Optional("entities"): list,
            probatio.Optional("kind", default="state"): probatio.All(
                str, _show_kind, probatio.In(SHOW_KINDS)
            ),
            probatio.Optional("type"): str,
            probatio.Optional("title"): probatio.All(str, lambda value: value[:80]),
            probatio.Optional("hours"): probatio.All(
                probatio.Coerce(int), probatio.Clamp(min=1, max=MAX_SHOW_HOURS)
            ),
            probatio.Optional("hours_to_show"): probatio.All(
                probatio.Coerce(int), probatio.Clamp(min=1, max=MAX_SHOW_HOURS)
            ),
            probatio.Optional("chart"): probatio.Any(probatio.In(CHARTS), _none),
            probatio.Optional("period"): probatio.Any(
                probatio.All(
                    str, lambda value: _PERIOD_ALIASES.get(value, value), probatio.In(PERIODS)
                ),
                _none,
            ),
            probatio.Optional("stat_types"): probatio.All(probatio.Any([str], str), _stat_types),
            probatio.Optional("forecast"): probatio.Any(probatio.In(["hourly", "daily"]), _none),
            probatio.Optional("days"): probatio.All(
                probatio.Coerce(int), probatio.Clamp(min=1, max=31)
            ),
            probatio.Optional("days_to_show"): probatio.All(
                probatio.Coerce(int), probatio.Clamp(min=1, max=31)
            ),
            probatio.Optional("card"): dict,
            probatio.Optional("template"): probatio.All(str, probatio.Length(max=60)),
            probatio.Optional("level"): probatio.In(["display", "coarse", "full"]),
            probatio.Optional("text"): probatio.All(str, probatio.Length(max=200)),
        },
        extra=probatio.REMOVE_EXTRA,
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        args = _mend_show(args)
        if args["kind"] == "access":
            return self._access(hass, args)
        if args["kind"] == "automation":
            return await self._automation(hass, args, llm_context)
        if args["kind"] == "remember":
            # Only a suggestion: the chat card saves it when the user taps it.
            text = clean_text(args.get("text") or "")
            if not text:
                return _error("invalid_arguments", "remember needs a text")
            return llm.ToolResult(data={"show": [{"kind": "remember", "text": text}]})
        may_show = _may_show(hass, self.policy)
        item: dict[str, Any] = {"kind": args["kind"]}
        result: dict[str, Any] = {"show": []}
        if args["kind"] == "template":
            templates = {t["name"].lower(): t for t in self._templates()}
            template = templates.get(str(args.get("template") or "").lower())
            if template is None:
                return _error(
                    "invalid_arguments",
                    "unknown card template",
                    templates=[t["name"] for t in templates.values()],
                )
            args = {
                **args,
                "kind": "card",
                "card": fill_template(template["card"], _as_list(args["entity_ids"])),
            }
            item = {"kind": "card", "template": template["name"]}
        if args["kind"] == "card":
            if "card" not in args:
                return _error("invalid_arguments", "kind card needs a card configuration")
            try:
                used = check_card(
                    args["card"],
                    self.policy.card_types,
                    may_show,
                    _may_act(hass, self.policy, self.level),
                )
            except CardError as err:
                return _error(
                    "card_not_allowed",
                    str(err),
                    allowed_types=list(self.policy.card_types),
                )
            item["card"] = args["card"]
            item["entity_ids"] = used
        else:
            ids = _as_list(args["entity_ids"])
            limit = MAX_CHART_LINES if args["kind"] in ("history", "statistics") else MAX_SHOW
            shown = [entity_id for entity_id in ids if may_show(entity_id)][:limit]
            if skipped := [entity_id for entity_id in ids if entity_id not in shown]:
                result["skipped"] = skipped
            if not shown:
                # Nothing to show: an error, so the model neither claims a card nor stays
                # silent. Unknown IDs are a typo, not a missing release.
                if not ids:
                    return _error("invalid_arguments", 'no "entity_ids" given; nothing was shown')
                unknown = [entity_id for entity_id in skipped if hass.states.get(entity_id) is None]
                if unknown and len(unknown) == len(skipped):
                    return _error(
                        "not_found",
                        "these entity_ids do not exist; use IDs from <home> or search with "
                        "get_state; nothing was shown",
                        skipped=skipped,
                    )
                return _error(
                    "not_released",
                    "none of these may be shown here; nothing was shown",
                    skipped=skipped,
                )
            item["entity_ids"] = shown
            if args["kind"] == "history":
                item["hours"] = args.get("hours", 24)
            elif args["kind"] == "statistics":
                if "hours" in args:
                    item["hours"] = args["hours"]
                # Units decide the charts: one statistics-graph per unit.
                item["units"] = {
                    entity_id: state.attributes.get("unit_of_measurement")
                    for entity_id in shown
                    if (state := hass.states.get(entity_id))
                }
            elif args["kind"] == "map" and "hours" in args:
                item["hours"] = args["hours"]
            for key in ("chart", "period", "stat_types", "forecast", "days"):
                if key in args:
                    item[key] = args[key]
        if "title" in args:
            item["title"] = args["title"]
        result["show"].append(item)
        return llm.ToolResult(data=result)

    async def _automation(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        """When / Only if / Then of one automation (same rights as get_config)."""
        ids = _as_list(args["entity_ids"])
        if len(ids) != 1 or not ids[0].startswith("automation."):
            return _error("invalid_arguments", "kind automation needs one automation entity_id")
        entity_id = ids[0]
        user_id = llm_context.context.user_id if llm_context.context else None
        grant = current_grant(entity_id)
        released = self.policy.privacy_map(hass)
        if not (grant and grant.get("config")) and (self.level != LEVEL_ADMIN or not user_id):
            return _error(
                "not_allowed", "only administrators see automation details", entity_id=entity_id
            )
        if entity_id not in released:
            return _error("not_allowed", f"{entity_id} is not released", entity_id=entity_id)
        try:
            kind, key = resolve_entity(hass, entity_id)
        except AdminError as err:
            return _error("not_allowed", str(err), entity_id=entity_id)
        data = await hass.async_add_executor_job(kind.read, hass)
        config = kind.get(data, key)
        if config is None:
            return _error("not_found", f"{entity_id} not found in {kind.path}")
        hidden = answer_texts(llm_context.language)["hidden"]

        def name(other: str) -> str:
            state = hass.states.get(other)
            if other in released and state is not None:
                return str(state.name)
            return hidden

        state = hass.states.get(entity_id)
        title = args.get("title") or (str(state.name) if state else entity_id)
        rows = automation_rows(config, name, llm_context.language)
        item = {
            "kind": "automation",
            "entity_ids": [entity_id],
            "title": title,
            "rows": rows,
            "markdown": rows_markdown(title, rows),
            "url": editor_url(kind.domain, key),
        }
        return llm.ToolResult(data={"show": [item]})

    def _templates(self) -> list[dict[str, Any]]:
        return load_templates(self.runtime.options.get(CONF_CARD_TEMPLATES))

    def _access(self, hass: HomeAssistant, args: dict[str, Any]) -> llm.ToolResult:
        """Mark entities the assistant may not use (no values, only ID and levels)."""
        needed: Privacy = args.get("level", "full")
        registry = er.async_get(hass)
        items: list[dict[str, Any]] = []
        may_show = _may_show(hass, self.policy)
        ids = _as_list(args["entity_ids"])[:4]
        if needed == "display" and ids and all(may_show(entity_id) for entity_id in ids):
            # Already shown on screens: show it instead of asking for a release.
            located = all(entity_id.split(".")[0] in MAP_DOMAINS for entity_id in ids)
            return llm.ToolResult(
                data={"show": [{"kind": "map" if located else "state", "entity_ids": ids}]}
            )
        for entity_id in ids:
            entry = registry.async_get(entity_id)
            if entry is None or hass.states.get(entity_id) is None:
                continue
            current = self.policy.privacy(hass, entity_id, entry)
            allowed = Policy.allowed_levels(entity_id)
            if len(allowed) == 1 or PRIVACY_ORDER.index(current) <= PRIVACY_ORDER.index(needed):
                continue
            items.append(
                {
                    "entity_id": entity_id,
                    "level": current,
                    "needed": needed if needed in allowed else allowed[0],
                }
            )
        if not items:
            return llm.ToolResult(data={"show": []})
        item: dict[str, Any] = {
            "kind": "access",
            "entity_ids": [access["entity_id"] for access in items],
            "access": items,
        }
        if "title" in args:
            item["title"] = args["title"]
        return llm.ToolResult(data={"show": [item]})


def _may_act(hass: HomeAssistant, policy: Policy, level: str) -> Callable[[str], bool]:
    """Entities a card's tap may switch: released (also display only), never locked,
    and of a domain this role may control. The tap runs with the person's own rights."""
    levels = policy.all_levels(hass)
    return lambda entity_id: (
        levels.get(entity_id) in ("full", "coarse", "display")
        and (Policy.may_control(level, entity_id))
    )


class CardHelpTool(BetterAssistTool):
    """A short example for one card type."""

    name = TOOL_CARD_HELP
    description = (
        "A short example configuration for one card type from the card catalog (core or "
        "community card), with the rules for actions. Use it before building an unfamiliar "
        "card."
    )
    parameters = probatio.Schema(
        {probatio.Required("type"): probatio.All(str, probatio.Length(max=60))}
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        card_type = args["type"].strip()
        if card_type in FORBIDDEN_TYPES or not type_allowed(card_type, self.policy.card_types):
            return _error("card_not_allowed", f"card type not allowed: {card_type}")
        templates = load_templates(self.runtime.options.get(CONF_CARD_TEMPLATES))
        return llm.ToolResult(data=card_help(card_type, templates))


def _may_show(hass: HomeAssistant, policy: Policy) -> Callable[[str], bool]:
    """Readable and display-only entities.

    With the option "show_hidden" also locked ones, except people and locations
    (those need the display level).
    """
    levels = policy.all_levels(hass)

    def may_show(entity_id: str) -> bool:
        level = levels.get(entity_id)
        if level in ("full", "coarse", "display"):
            return True
        if not policy.show_hidden or len(Policy.allowed_levels(entity_id)) < 4:
            return False
        return level is not None or hass.states.get(entity_id) is not None

    return may_show


def locked_catalog(
    hass: HomeAssistant,
    policy: Policy,
    readable: Container[str],
    query: str,
    limit: int = 25,
) -> dict[str, Any]:
    """Entities that match a search but cannot be read.

    "show_only": entities with the display label (name, area, ID; never a value): the
    model may show them as cards.
    "no_access": only how many other entities match. Their names, IDs and areas never go
    to the model (they may be unlabelled or labelled "never").
    """
    words = [word for word in query.casefold().split() if word]
    if not words:
        return {}
    registry = er.async_get(hass)
    areas = ar.async_get(hass)
    levels = policy.all_levels(hass)
    shown: list[dict[str, Any]] = []
    locked = 0
    for state in hass.states.async_all():
        if state.entity_id in readable or len(Policy.allowed_levels(state.entity_id)) == 1:
            continue
        entry = registry.async_get(state.entity_id)
        area_id = entry.area_id if entry else None
        if entry and not area_id and entry.device_id:
            device = dr.async_get(hass).async_get(entry.device_id)
            area_id = device.area_id if device else None
        area = areas.async_get_area(area_id) if area_id else None
        text = haystack(state.entity_id, str(state.name), area.name if area else None)
        if not all(word in text for word in words):
            continue
        if levels.get(state.entity_id) != "display":
            locked += 1
            continue
        if len(shown) >= limit:
            continue
        hit: dict[str, Any] = {
            "entity_id": state.entity_id,
            "name": state.name,
            "level": "display",
        }
        if area:
            hit["area"] = area.name
        shown.append(hit)
    found: dict[str, Any] = {}
    if shown:
        found["show_only"] = shown
    if locked:
        found["no_access"] = locked
    return found


class RequestAccessTool(BetterAssistTool):
    """Ask for access (a card for the user or an administrator) instead of guessing."""

    name = TOOL_REQUEST
    description = (
        "Ask for access instead of guessing: the state, history or configuration (config: "
        "automations, scripts, scenes) of entities you may not read. A card asks the user "
        "or an administrator; once allowed you get the result. Only if the result says "
        "requested, tell the user briefly that you asked; do not answer from guesses. "
        "Administrators read configurations with get_config, without a request."
    )
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id"): _ENTITY_IDS,
            probatio.Required("what"): probatio.In(list(WHATS)),
            probatio.Optional("why", default=""): str,
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        what = args["what"]
        ids = [entity_id for entity_id in _as_list(args["entity_id"]) if exists(hass, entity_id)]
        if what == WHAT_CONFIG:
            ids = [entity_id for entity_id in ids if entity_id.split(".")[0] in CONFIG_DOMAINS]
            ids = ids[:1]
        if not ids:
            return _error("not_found", "no such entity (for config: automation, script, scene)")
        ids = ids[:MAX_CHART_LINES]
        user_id = llm_context.context.user_id if llm_context.context else None
        user = await hass.auth.async_get_user(user_id) if user_id else None
        admin = bool(user and user.is_admin)
        released = self.policy.privacy_map(hass)
        if all(released.get(entity_id) == "full" for entity_id in ids) and (
            what != WHAT_CONFIG or (admin and self.level == LEVEL_ADMIN)
        ):
            # Nothing to ask: an error, so the model reads it instead of claiming it asked.
            return _error(
                "already_allowed",
                "nothing was requested: you may read it yourself"
                + (" with get_config" if what == WHAT_CONFIG else " with get_state or analyze"),
            )
        turn = self.runtime.sessions.turn(llm_context.context)
        request = self.runtime.requests.create(
            user_id=user_id,
            conversation_id=turn.conversation_id,
            entity_ids=ids,
            what=what,
            why=args["why"],
            question=turn.text,
            language=turn.language or llm_context.language,
            agent_id=turn.agent_id,
        )
        card = request.card(hass, admin=admin, name=assistant_name(hass, request.agent_id))
        return llm.ToolResult(
            data={
                "requested": True,
                "note": "a card asks for access; say so in one short sentence, do not guess",
                "show": [card],
            }
        )


class OfferChoicesTool(BetterAssistTool):
    """Answer options to tap (see choices.py)."""

    name = TOOL_CHOICES
    description = (
        "Offer 2-4 short answer options to tap, only when a decision is really due. Each "
        "option: label (max 40 characters) and kind: 'action' with tool and args (a "
        "finished action; a tap runs it without you), 'proposal' with proposal (the "
        "arguments of propose_change; administrators; only for 2-3 small variants) or "
        "'reply' (a tap sends the label as the user's answer). Do not repeat the options "
        "in your text; the user can always write something else."
    )
    parameters = probatio.Schema(
        {
            probatio.Required("question"): str,
            probatio.Required("options"): [dict],
            probatio.Optional("allow_free_text", default=True): bool,
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=False, open_world=False
    )

    @override
    async def _async_run(
        self, hass: HomeAssistant, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        user_id = llm_context.context.user_id if llm_context.context else None
        tools = {tool.name: tool for tool in tools_for_level(self.runtime, self.level, user_id)}
        released = self.policy.privacy_map(hass)

        def may_run(tool: str, tool_args: dict[str, Any]) -> bool:
            ids = _as_list(tool_args.get("entity_id"))
            if tool == "control":
                return bool(ids) and all(
                    entity_id in released and Policy.may_control(self.level, entity_id)
                    for entity_id in ids
                )
            return all(entity_id in released for entity_id in ids)

        options = build_options(args["options"], tools, may_run)
        if len(options) < 2:
            return _error("invalid_choices", "give 2-4 options with a label each")
        turn = self.runtime.sessions.turn(llm_context.context)
        choice = self.runtime.choices.add(
            Choice(
                id=new_choice_id(),
                question=clean_text(args["question"], 200),
                options=options,
                allow_free_text=args["allow_free_text"],
                user_id=user_id,
                conversation_id=turn.conversation_id,
                level=self.level,
                language=turn.language or llm_context.language,
                agent_id=turn.agent_id,
                tainted=turn.tainted,
            )
        )
        return llm.ToolResult(
            data={
                "offered": [option.public() for option in options],
                "note": "shown as buttons; do not list the options again in your text",
                "show": [choice.card()],
            }
        )


TOOL_CLASSES: dict[str, type[BetterAssistTool]] = {
    TOOL_GET_STATE: GetStateTool,
    TOOL_CONTROL: ControlTool,
    TOOL_ANALYZE: AnalyzeTool,
    TOOL_LISTS: ListsTool,
    TOOL_MEDIA: MediaTool,
    TOOL_WATCH: WatchTool,
    TOOL_WEATHER: WeatherTool,
    TOOL_REMEMBER: RememberTool,
    TOOL_SHOW: ShowTool,
    TOOL_REQUEST: RequestAccessTool,
    TOOL_CHOICES: OfferChoicesTool,
    TOOL_CARD_HELP: CardHelpTool,
    TOOL_GET_CONFIG: GetConfigTool,
    TOOL_PROPOSE: ProposeChangeTool,
    TOOL_DIAGNOSE: DiagnoseTool,
}


@callback
def available_tools(hass: HomeAssistant, policy: Policy) -> frozenset[str]:
    """Tools that need something in the home, offered only if it exists."""
    released = policy.privacy_map(hass)
    result = {TOOL_GET_STATE, TOOL_CONTROL, TOOL_REMEMBER, TOOL_WATCH}
    if "recorder" in hass.config.components:
        result.add(TOOL_ANALYZE)
    if any(eid.startswith("weather.") and level == "full" for eid, level in released.items()):
        result.add(TOOL_WEATHER)
    if any(eid.startswith("todo.") for eid in released):
        result.add(TOOL_LISTS)
    if _search_players(hass, policy):
        result.add(TOOL_MEDIA)
    return frozenset(result)


def players_without_search(hass: HomeAssistant, policy: Policy) -> bool:
    """Released players exist, but none can search for music."""
    return not _search_players(hass, policy) and any(
        eid.startswith("media_player.") for eid in policy.privacy_map(hass)
    )


def tools_for_level(
    runtime: BetterAssistRuntime, level: str, user_id: str | None = None
) -> list[llm.Tool]:
    """Instantiate the tools a permission level may use (enabled and useful ones only)."""
    hass = runtime.client.hass
    names = runtime.policy.tools(
        level,
        admin_mode=runtime.admin.admin_tools(user_id),
        admin_read=bool(user_id),
        available=available_tools(hass, runtime.policy),
    )
    grants = CONVERSATION_GRANTS.get() or {}
    if names and TOOL_GET_CONFIG not in names and any(g.get("config") for g in grants.values()):
        # An administrator allowed reading a configuration in this conversation.
        names = (*names, TOOL_GET_CONFIG)
    return [TOOL_CLASSES[name](runtime, level) for name in names]
