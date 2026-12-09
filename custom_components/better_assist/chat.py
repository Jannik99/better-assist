"""Chat page in the sidebar, the dashboard card, and the chat interface they share.

The panel and the card only draw. History, questions before acting and activity stay
in the integration:

* better_assist/chat/send {text, conversation_id?, history_id?, agent_id?, language?}
  sends one message to a conversation agent, stores the user message and the answer in
  the user's chat history (under history_id, else the given conversation_id) and returns
  {conversation_id, history_id, agent_id, text, cards, confirm, done, denied, activity,
  message, proposals}. Home Assistant gives an expired conversation a new conversation_id; keep
  sending the newest conversation_id, and history_id for the history.
* better_assist/choices/choose {choice_id, option_id, language?} taps an answer option
  (offer_choices): an action runs locally with every check, a proposal is created, a
  reply is sent as the user's answer. Returns {status, kind, text, done, denied,
  confirm, proposal, answer}.
* better_assist/ui {language?} returns the settings and texts for chat screens:
  {view, card, agents: [{agent_id, name, thinking, thorough_agent}], is_admin, texts: {...}}.

Any chat card can use these commands; nothing here knows a particular card.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from homeassistant.components import conversation, frontend, websocket_api
from homeassistant.components.conversation.chat_log import async_subscribe_chat_logs
from homeassistant.components.conversation.const import ChatLogEventType
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util
import probatio

from .access_requests import (
    DECISION_ALLOW,
    DECISION_ALWAYS,
    DECISION_DENY,
    RESUME,
    STATUS_ALLOWED,
    STATUS_ALWAYS,
    STATUS_ASKED,
    STATUS_DENIED,
    STATUS_PENDING,
    AccessRequest,
    assistant_name,
    grant_entries,
    texts as access_texts,
)
from .activity import get_activity
from .answer import (
    CHANNEL,
    CHANNEL_CHAT,
    INTERACTIONS,
    build_parts,
    card_configs,
    card_speech,
    speech_of,
)
from .chat_history import CARD_KEYS, THREAD, get_chat_history
from .choices import (
    KIND_PROPOSAL,
    KIND_REPLY,
    STATUS_CHOSEN,
    STATUS_EXPIRED,
    STATUS_OPEN,
    Choice,
    Option,
    texts as choice_texts,
)
from .const import (
    CHAT_VIEW_OFF,
    CONF_CHAT_CARD,
    CONF_CHAT_VIEW,
    CONF_DASHBOARD_CARDS,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    CONF_THINKING,
    CONF_THOROUGH_AGENT,
    DEFAULT_OPTIONS,
    DOMAIN,
    EVENT_ACCESS,
    LOGGER,
    PANEL_URL_PATH,
)
from .models import BetterAssistRuntime
from .policy import CONVERSATION_GRANTS
from .session import MAX_DECISIONS

STATIC_URL = f"/{DOMAIN}_static"
_STATIC_DIR = Path(__file__).parent / "frontend"
DATA_STATIC = f"{DOMAIN}_static_registered"
DATA_CARD_URL = f"{DOMAIN}_card_url"
PANEL_COMPONENT = "better-assist-panel"


def _content_hash() -> str:
    """Short hash of the frontend files: a new URL whenever they change (no stale cache)."""
    digest = hashlib.sha256()
    for path in sorted(_STATIC_DIR.glob("*.js")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


async def async_setup_frontend(hass: HomeAssistant, options: dict[str, Any]) -> None:
    """Register the chat page and the dashboard card (both optional)."""
    opts = {**DEFAULT_OPTIONS, **options}
    if "frontend" not in hass.config.components:
        return  # e.g. a minimal setup without the web interface
    version = await hass.async_add_executor_job(_content_hash)
    base = f"{STATIC_URL}/{version}"
    registered: set[str] = hass.data.setdefault(DATA_STATIC, set())
    if base not in registered and hass.http is not None:
        # Static paths cannot be removed again: one per content version and run.
        # The version is part of the path, so relative imports get it too.
        await hass.http.async_register_static_paths(
            [StaticPathConfig(base, str(_STATIC_DIR), cache_headers=True)]
        )
        registered.add(base)
    if opts[CONF_CHAT_VIEW] != CHAT_VIEW_OFF:
        frontend.async_register_built_in_panel(
            hass,
            component_name="custom",
            sidebar_title=opts[CONF_SIDEBAR_TITLE] or "Assistant",
            sidebar_icon=opts[CONF_SIDEBAR_ICON] or "mdi:chat-processing-outline",
            frontend_url_path=PANEL_URL_PATH,
            require_admin=False,
            config={
                "_panel_custom": {
                    "name": PANEL_COMPONENT,
                    "module_url": f"{base}/better-assist-chat.js",
                    "embed_iframe": False,
                    "trust_external": False,
                }
            },
            update=True,
        )
    if opts[CONF_DASHBOARD_CARDS]:
        url = f"{base}/better-assist-bar.js"
        frontend.add_extra_js_url(hass, url)
        hass.data[DATA_CARD_URL] = url


@callback
def async_unload_frontend(hass: HomeAssistant) -> None:
    """Remove the chat page and the card script (on unload or option change)."""
    if "frontend" not in hass.config.components:
        return
    frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    if url := hass.data.pop(DATA_CARD_URL, None):
        frontend.remove_extra_js_url(hass, url)


@callback
def _agents(hass: HomeAssistant) -> list[dict[str, str]]:
    registry = er.async_get(hass)
    agents = []
    for entry in registry.entities.values():
        if entry.platform == DOMAIN and entry.domain == "conversation":
            state = hass.states.get(entry.entity_id)
            name = state.name if state else entry.entity_id
            agents.append(
                {
                    "agent_id": entry.entity_id,
                    "name": str(name),
                    **_agent_options(hass, entry.config_entry_id, entry.config_subentry_id),
                }
            )
    return sorted(agents, key=lambda agent: agent["name"])


@callback
def _agent_options(
    hass: HomeAssistant, entry_id: str | None, subentry_id: str | None
) -> dict[str, Any]:
    """Whether the agent thinks first, and which agent the "Thorough" button picks."""
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    subentry = entry.subentries.get(subentry_id) if entry and subentry_id else None
    data = subentry.data if subentry else {}
    return {
        "thinking": bool(data.get(CONF_THINKING)),
        "thorough_agent": data.get(CONF_THOROUGH_AGENT) or None,
    }


@callback
def _options(hass: HomeAssistant) -> dict[str, Any]:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return {**DEFAULT_OPTIONS, **entry.options}
    return dict(DEFAULT_OPTIONS)


@websocket_api.websocket_command(
    {probatio.Required("type"): f"{DOMAIN}/ui", probatio.Optional("language"): str}
)
@websocket_api.async_response
async def ws_ui(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Settings and texts for chat screens (translated)."""
    language = msg.get("language") or hass.config.language
    prefix = f"component.{DOMAIN}.selector.ui.options."
    strings = await async_get_translations(hass, language, "selector", {DOMAIN})
    if not any(key.startswith(prefix) for key in strings):
        strings = await async_get_translations(hass, "en", "selector", {DOMAIN})
    texts = {key[len(prefix) :]: value for key, value in strings.items() if key.startswith(prefix)}
    opts = _options(hass)
    connection.send_result(
        msg["id"],
        {
            "view": opts[CONF_CHAT_VIEW],
            "card": opts[CONF_CHAT_CARD] or None,
            "agents": _agents(hass),
            "is_admin": connection.user.is_admin,
            "texts": texts,
        },
    )


def _collect(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Cards, questions and results from the tool results of one turn."""
    cards: list[dict[str, Any]] = []
    confirm: dict[str, Any] | None = None
    done: list[dict[str, Any]] = []
    denied: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    # Reason of a refused card that no later card replaced.
    card_error: str | None = None
    # Reason of a proposal that failed and was not fixed later.
    proposal_error: str | None = None
    for content in events:
        if content.get("role") != "tool_result":
            continue
        result = content.get("result")
        data = result.get("data") if isinstance(result, dict) else content.get("tool_result")
        if not isinstance(data, dict):
            continue
        for card in data.get("show") or []:
            if isinstance(card, dict):
                cards.append(
                    {key: value for key, value in card.items() if key in CARD_KEYS | {"text"}}
                )
        if isinstance(data.get("confirm"), dict):
            confirm = data["confirm"]
        done.extend(item for item in data.get("done") or [] if isinstance(item, dict))
        denied.extend(item for item in data.get("denied") or [] if isinstance(item, dict))
        if isinstance(data.get("proposal"), dict):
            proposals.append(data["proposal"])
        if content.get("tool_name") == "propose_change":
            proposal_error = (
                str(data.get("error_text") or data.get("error") or "?")[:160]
                if data.get("error")
                else None
            )
        if content.get("tool_name") == "show":
            card_error = (
                str(data.get("error_text") or data.get("error") or "?")[:160]
                if data.get("error")
                else None
            )
    return {
        "cards": cards[:16],
        "confirm": confirm,
        "done": done,
        "denied": denied,
        "proposals": proposals,
        "card_error": card_error,
        "proposal_error": proposal_error,
    }


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/chat/send",
        probatio.Required("text"): probatio.All(str, probatio.Length(min=1, max=2000)),
        probatio.Optional("conversation_id"): probatio.Any(None, str),
        # Where the history is kept; HA may give an expired conversation a new ID.
        # Every ID maps to the user's one history now (chat_history.THREAD).
        probatio.Optional("history_id"): probatio.Any(None, str),
        # Start a new topic in the history (a separator; the model sees nothing before).
        probatio.Optional("new_topic", default=False): bool,
        probatio.Optional("agent_id"): str,
        probatio.Optional("language"): str,
    }
)
@websocket_api.async_response
async def ws_chat_send(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send one message and keep both sides in the user's history."""
    result = await async_send(
        hass,
        connection.user.id,
        msg["text"],
        conversation_id=msg.get("conversation_id"),
        history_id=msg.get("history_id"),
        agent_id=msg.get("agent_id"),
        language=msg.get("language"),
        new_topic=msg["new_topic"],
    )
    connection.send_result(msg["id"], result)


async def async_send(
    hass: HomeAssistant,
    user_id: str,
    text: str,
    *,
    conversation_id: str | None,
    history_id: str | None,
    agent_id: str | None,
    language: str | None,
    resume: AccessRequest | None = None,
    event_text: str | None = None,
    user_extra: dict[str, Any] | None = None,
    new_topic: bool = False,
) -> dict[str, Any]:
    """One turn: ask the agent, keep the history, collect cards and activity.

    With ``resume`` (an allowed access request) no user message is stored; a status line
    (``event_text``) goes before the answer instead.
    """
    agent_id = agent_id or next((agent["agent_id"] for agent in _agents(hass)), None)
    context = Context(user_id=user_id)
    events: list[tuple[str, dict[str, Any]]] = []
    history = get_chat_history(hass)
    # One history per user: whatever ID a client keeps, it is this thread.
    history_key = THREAD
    if new_topic and resume is None:
        await history.async_topic(user_id, language or hass.config.language)
        if (topic_runtime := _runtime(hass)) is not None:
            topic_runtime.requests.clear_session_grants(user_id)

    @callback
    def _listen(conv_id: str, event_type: str, data: dict[str, Any]) -> None:
        if event_type == ChatLogEventType.CONTENT_ADDED:
            events.append((conv_id, data.get("content") or {}))

    runtime = _runtime(hass)
    if runtime is not None and resume is None:
        # A new message: options nobody tapped are gone.
        for expired in runtime.choices.expire_open(user_id, history_key):
            await history.async_update_card(
                user_id, history_key, "choice_id", expired.id, {"status": STATUS_EXPIRED}
            )
    grants = await history.async_grants(user_id, history_key)
    grant_token = CONVERSATION_GRANTS.set(grants or None)
    resume_token = RESUME.set(resume)
    channel_token = CHANNEL.set(CHANNEL_CHAT)
    started = dt_util.utcnow()
    unsub = async_subscribe_chat_logs(hass, _listen)
    try:
        result = await conversation.async_converse(
            hass,
            text,
            conversation_id,
            context,
            language=language or hass.config.language,
            agent_id=agent_id,
        )
    finally:
        unsub()
        CHANNEL.reset(channel_token)
        RESUME.reset(resume_token)
        CONVERSATION_GRANTS.reset(grant_token)
    conv_id = result.conversation_id or conversation_id or context.id
    history_id = history_key or conv_id
    collected = _collect([content for cid, content in events if cid == conv_id])
    speech = result.response.speech.get("plain", {}).get("speech", "")
    activity = None
    if runtime is not None:
        activity = runtime.turn_records.pop(context.id, None)
        # Request cards the integration added itself (a read tool was refused).
        extra_cards = runtime.requests.turn_cards.pop(context.id, [])
        known = {card.get("request_id") for card in collected["cards"]} - {None}
        collected["cards"] = [
            *collected["cards"],
            *(card for card in extra_cards if card.get("request_id") not in known),
        ][:16]
        for card in collected["cards"]:
            if card.get("kind") == "access_request" and (
                request := runtime.requests.get(str(card.get("request_id")))
            ):
                request.history_id = history_id
                request.conversation_id = conv_id
            if card.get("kind") == "choices" and (
                choice := runtime.choices.get(str(card.get("choice_id")))
            ):
                choice.history_id = history_id
                choice.conversation_id = conv_id

    card_error = collected.pop("card_error", None)
    proposal_error = collected.pop("proposal_error", None)
    if runtime is not None and history_id:
        # Every proposal of this turn becomes a card, from the stored proposal itself.
        proposal_cards = _proposal_cards(
            runtime, collected["proposals"], user_id, history_id, conv_id, started
        )
        collected["proposals"] = [card["proposal"] for card in proposal_cards]
        collected["cards"] = [*collected["cards"], *proposal_cards][:16]
        if proposal_cards:
            proposal_error = None
    speech, collected["cards"], parts = _parts(
        hass, runtime, speech, collected["cards"], collected["confirm"], language
    )
    now = dt_util.utcnow().isoformat(timespec="seconds")
    if resume is None:
        await history.async_append(
            user_id,
            history_id,
            {
                "role": "user",
                "text": text,
                "time": now,
                **({"extra": user_extra} if user_extra else {}),
            },
            None,
        )
    elif event_text:
        await history.async_append(
            user_id,
            history_id,
            {"role": "event", "text": event_text, "time": now, "extra": {"kind": "access"}},
            None,
        )
    message: dict[str, Any] = {
        "role": "assistant",
        "text": speech,
        "time": dt_util.utcnow().isoformat(timespec="seconds"),
        "extra": {"agent_id": agent_id, "turn_id": context.id},
    }
    if grants:
        # Answered with a release "for this conversation": the model sees it only
        # while that release lasts (chat_history.async_recent).
        message["extra"]["granted"] = ",".join(sorted(grants)[:10])
    if collected["cards"]:
        message["cards"] = collected["cards"]
    if parts:
        message["parts"] = parts
    if collected["confirm"]:
        message["extra"]["confirm_id"] = collected["confirm"]["id"]
    await history.async_append(user_id, history_id, message, None)
    events: list[dict[str, Any]] = []
    lang = "de" if (language or hass.config.language).startswith("de") else "en"
    # Failures stay visible as status lines; the model's text stays as it is.
    for reason, texts, kind in (
        (card_error, _NO_CARD, "card_failed"),
        (proposal_error, _NO_PROPOSAL, "proposal_failed"),
    ):
        if reason:
            event = {
                "role": "event",
                "text": texts[lang].format(reason=reason),
                "time": dt_util.utcnow().isoformat(timespec="seconds"),
                "extra": {"kind": kind, "turn_id": context.id},
            }
            events.append(event)
            await history.async_append(user_id, history_id, event, None)
    if activity and history_id != conv_id:
        # Keep the activity with the history, so a reopened chat shows it.
        await get_activity(hass).async_add(user_id, {**activity, "conversation_id": history_id})
    return {
        "conversation_id": conv_id,
        "history_id": history_id,
        "agent_id": agent_id,
        "text": speech,
        **collected,
        "parts": parts,
        "speech": speech_of(parts),
        "activity": activity,
        "sources": (activity or {}).get("sources") or [],
        "message": message,
        "events": events,
    }


_NO_CARD = {
    "de": "Karte konnte nicht angezeigt werden: {reason}",
    "en": "Card could not be shown: {reason}",
}
_NO_PROPOSAL = {
    "de": "Vorschlag wurde nicht angelegt: {reason}",
    "en": "No proposal was created: {reason}",
}


def _proposal_cards(
    runtime: BetterAssistRuntime,
    proposals: list[dict[str, Any]],
    user_id: str,
    history_id: str,
    conv_id: str,
    started: Any,
) -> list[dict[str, Any]]:
    """Cards for the proposals of this turn, built from the stored proposals.

    Besides the tool results, a pending proposal this user created during the turn
    counts too (a tool result can be missing from the turn's events).
    """
    stored = runtime.admin.proposals
    ids = [str(item.get("id")) for item in proposals if item.get("id") in stored]
    for proposal in stored.values():
        created = dt_util.parse_datetime(proposal.created or "")
        if (
            proposal.id not in ids
            and proposal.user_id == user_id
            and proposal.conversation_id in (None, conv_id)
            and created is not None
            and created >= started
        ):
            ids.append(proposal.id)
    cards = []
    for proposal_id in ids:
        proposal = stored[proposal_id]
        if proposal.conversation_id is None:
            proposal.conversation_id = conv_id
        runtime.proposal_homes[proposal_id] = (user_id, history_id)
        cards.append(
            {"kind": "proposal", "proposal_id": proposal_id, "proposal": proposal.public()}
        )
    return cards


def _parts(
    hass: HomeAssistant,
    runtime: BetterAssistRuntime | None,
    text: str,
    cards: list[dict[str, Any]],
    confirm: dict[str, Any] | None,
    language: str | None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Card configurations and short texts, then the parts of the answer."""
    from .context import describe_state

    language = language or hass.config.language
    privacy = runtime.policy.privacy_map(hass) if runtime else {}

    def describe(entity_id: str) -> str | None:
        state = hass.states.get(entity_id)
        if state is None or entity_id not in privacy:
            return None
        value = describe_state(state, privacy[entity_id])
        unit = state.attributes.get("unit_of_measurement")
        return f"{value} {unit}" if unit and value == state.state else value

    for card in cards:
        if card.get("kind") not in INTERACTIONS and (configs := card_configs(card)):
            card["configs"] = configs
        card["speech"] = card_speech(hass, card, describe, language)
    return build_parts(text, cards, confirm=confirm, language=language)


# ----------------------------------------------------------------- answer options


async def async_choose(
    hass: HomeAssistant,
    runtime: BetterAssistRuntime,
    choice: Choice,
    option: Option,
    *,
    language: str | None = None,
) -> dict[str, Any]:
    """Tap one option (the caller checked that it is the user's open choice).

    reply: a normal turn with the label as the user's message. action and proposal run
    the stored tool call here, with the rights of the person, without the model.
    """
    from homeassistant.helpers import llm

    from .tools import tools_for_level

    user_id = choice.user_id
    language = choice.language or language
    history = get_chat_history(hass)
    choice.status, choice.chosen = STATUS_CHOSEN, option.id
    await history.async_update_card(
        user_id,
        choice.history_id,
        "choice_id",
        choice.id,
        {"status": STATUS_CHOSEN, "chosen": option.id},
    )
    base = {"status": STATUS_CHOSEN, "kind": option.kind, "option_id": option.id}
    if option.kind == KIND_REPLY or not user_id:
        answer = await async_send(
            hass,
            user_id or "",
            option.label,
            conversation_id=choice.conversation_id,
            history_id=choice.history_id,
            agent_id=choice.agent_id,
            language=language,
            user_extra={"kind": "choice", "choice_id": choice.id},
        )
        return {**base, "kind": KIND_REPLY, "answer": answer}

    t = choice_texts(language)
    status_text = t["chosen"].format(label=option.label)
    if session := runtime.sessions.session(choice.conversation_id, user_id):
        session.decisions = [*session.decisions, status_text][-MAX_DECISIONS:]
    context = Context(user_id=user_id)
    turn = runtime.sessions.start_turn(
        context,
        choice.conversation_id,
        text=option.label,
        language=language,
        agent_id=choice.agent_id,
    )
    # Text from outside was read when the options were made: the usual "yes" first.
    turn.tainted = choice.tainted
    grant_token = CONVERSATION_GRANTS.set(
        await history.async_grants(user_id, choice.history_id) or None
    )
    data: dict[str, Any]
    failed = False
    try:
        # The role now, not when the options were made (it may have changed).
        level = await runtime.policy.async_level(hass, context)
        tools = {tool.name: tool for tool in tools_for_level(runtime, level, user_id)}
        tool = tools.get(option.tool or "")
        if tool is None:
            data, failed = {"error": "not_allowed"}, True
        else:
            result = await tool.async_call(
                hass,
                llm.ToolInput(tool_name=tool.name, tool_args=dict(option.args)),
                llm.LLMContext(
                    platform=DOMAIN,
                    context=context,
                    language=language,
                    assistant=conversation.DOMAIN,
                    device_id=None,
                ),
            )
            data = dict(result.data or {})
            failed = bool(result.error)
    except Exception as err:
        LOGGER.warning("Answer option %s failed: %s", choice.id, err)
        data, failed = {"error": "failed"}, True
    finally:
        CONVERSATION_GRANTS.reset(grant_token)
        runtime.sessions.end_turn(context)
    proposal = data.get("proposal") if option.kind == KIND_PROPOSAL else None
    confirm = data.get("confirm")
    if failed and not confirm and not proposal:
        status_text = f"{status_text} ({t['failed']})"
    extra: dict[str, Any] = {"kind": "choice", "choice_id": choice.id, "option_id": option.id}
    if isinstance(proposal, dict):
        extra["proposal_id"] = proposal.get("id")
    if isinstance(confirm, dict):
        extra["confirm_id"] = confirm.get("id")
    message = {
        "role": "event",
        "text": status_text,
        "time": dt_util.utcnow().isoformat(timespec="seconds"),
        "extra": extra,
    }
    if user_id and choice.history_id:
        await history.async_append(user_id, choice.history_id, message, None)
    return {
        **base,
        "text": status_text,
        "done": data.get("done") or [],
        "denied": data.get("denied") or [],
        "confirm": confirm if isinstance(confirm, dict) else None,
        "proposal": proposal if isinstance(proposal, dict) else None,
        "error": data.get("error"),
        "message": message,
    }


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/choices/choose",
        probatio.Required("choice_id"): str,
        probatio.Required("option_id"): str,
        probatio.Optional("language"): str,
    }
)
@websocket_api.async_response
async def ws_choices_choose(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Tap an answer option of one's own open choice."""
    runtime = _runtime(hass)
    choice = runtime.choices.get(msg["choice_id"]) if runtime else None
    option = choice.option(msg["option_id"]) if choice else None
    if runtime is None or choice is None or option is None or choice.user_id != connection.user.id:
        connection.send_error(msg["id"], "not_found", "unknown or expired options")
        return
    if choice.status != STATUS_OPEN:
        connection.send_error(msg["id"], "not_open", f"options are {choice.status}")
        return
    result = await async_choose(hass, runtime, choice, option, language=msg.get("language"))
    connection.send_result(msg["id"], result)


# ----------------------------------------------------------------- access requests


async def _status_line(
    hass: HomeAssistant, request: AccessRequest, text: str, kind: str = "access"
) -> None:
    """A status line in the requesting person's chat."""
    if request.user_id and request.history_id:
        await get_chat_history(hass).async_append(
            request.user_id,
            request.history_id,
            {
                "role": "event",
                "text": text,
                "extra": {"kind": kind, "request_id": request.id, "status": request.status},
            },
            None,
        )


async def async_decide_request(
    hass: HomeAssistant,
    runtime: BetterAssistRuntime,
    request: AccessRequest,
    decision: str,
    context: Context,
    *,
    language: str | None = None,
) -> dict[str, Any]:
    """Allow, share for good or decline a request (the caller checked the rights).

    An administrator's own request is answered right away (one more model run); a
    request of someone else only gets a status line in their chat.
    """
    t = access_texts(request.language or language)
    what = request.describe(hass)
    name = assistant_name(hass, request.agent_id)
    _dismiss(hass, request)
    decider = await hass.auth.async_get_user(context.user_id) if context.user_id else None
    if request.status not in (STATUS_PENDING, STATUS_ASKED):
        return {"status": request.status}
    request.decided_by = decider.name if decider else None
    if decision == DECISION_DENY:
        request.status = STATUS_DENIED
        if session := runtime.sessions.session(request.conversation_id, request.user_id):
            session.decisions = [*session.decisions, t["denied"].format(what=what)]
        await _status_line(hass, request, t["denied"].format(what=what))
        return {"status": request.status}
    undo_id = None
    if decision == DECISION_ALWAYS:
        undo_id = runtime.requests.share_permanently(request, context)
        if undo_id is None:
            raise ValueError("only a privacy label locks this; it cannot be shared for good")
        request.status = STATUS_ALWAYS
    else:
        request.status = STATUS_ALLOWED
        if request.user_id and request.history_id:
            await get_chat_history(hass).async_add_grants(
                request.user_id, request.history_id, grant_entries(request)
            )
        runtime.requests.add_session_grant(request)
    own = decider is not None and decider.id == request.user_id and decider.is_admin
    hass.bus.async_fire(
        EVENT_ACCESS,
        {"request_id": request.id, "entity_ids": request.entity_ids, "scope": request.status},
        context=context,
    )
    if not own or not request.user_id:
        await _status_line(
            hass,
            request,
            t["allowed_by"].format(admin=request.decided_by or "Admin", what=what),
        )
        return {"status": request.status, "undo_id": undo_id}
    answer = await async_send(
        hass,
        request.user_id,
        t["marker"].format(what=what),
        conversation_id=request.conversation_id,
        history_id=request.history_id,
        agent_id=request.agent_id,
        language=request.language or language,
        resume=request,
        event_text=t["always" if undo_id else "allowed"].format(name=name),
    )
    return {"status": request.status, "undo_id": undo_id, "answer": answer}


@callback
def _dismiss(hass: HomeAssistant, request: AccessRequest) -> None:
    from homeassistant.components import persistent_notification

    persistent_notification.async_dismiss(hass, f"better_assist_access_{request.id}")


@websocket_api.websocket_command({probatio.Required("type"): f"{DOMAIN}/access/requests"})
@callback
def ws_access_requests(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Open requests: all for administrators, the own ones for others."""
    runtime = _runtime(hass)
    requests = list(runtime.requests.requests.values()) if runtime else []
    connection.send_result(
        msg["id"],
        {
            "requests": [
                request.public(hass)
                for request in requests
                if request.status in (STATUS_PENDING, STATUS_ASKED)
                and (connection.user.is_admin or request.user_id == connection.user.id)
            ]
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/access/decide",
        probatio.Required("request_id"): str,
        probatio.Required("decision"): probatio.In(
            [DECISION_ALLOW, DECISION_ALWAYS, DECISION_DENY]
        ),
        probatio.Optional("language"): str,
    }
)
@websocket_api.async_response
async def ws_access_decide(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Decide a request. Only administrators allow; the person may decline their own."""
    runtime = _runtime(hass)
    request = runtime.requests.get(msg["request_id"]) if runtime else None
    if runtime is None or request is None:
        connection.send_error(msg["id"], "not_found", "unknown or expired request")
        return
    user = connection.user
    if msg["decision"] != DECISION_DENY and not user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "only administrators can allow")
        return
    if not user.is_admin and request.user_id != user.id:
        connection.send_error(msg["id"], "unauthorized", "not your request")
        return
    try:
        result = await async_decide_request(
            hass,
            runtime,
            request,
            msg["decision"],
            connection.context(msg),
            language=msg.get("language"),
        )
    except ValueError as err:
        connection.send_error(msg["id"], "not_allowed", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/access/ask",
        probatio.Required("request_id"): str,
    }
)
@websocket_api.async_response
async def ws_access_ask(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Ask the administrators (push with actions, else a notification)."""
    runtime = _runtime(hass)
    request = runtime.requests.get(msg["request_id"]) if runtime else None
    if runtime is None or request is None or request.user_id != connection.user.id:
        connection.send_error(msg["id"], "not_found", "unknown or expired request")
        return
    if request.status == STATUS_PENDING:
        request.status = STATUS_ASKED
        push = await runtime.requests.async_notify_admins(request, connection.user.name or "")
        await _status_line(
            hass,
            request,
            access_texts(request.language)["asked"].format(what=request.describe(hass)),
        )
        connection.send_result(msg["id"], {"status": request.status, "push": push})
        return
    connection.send_result(msg["id"], {"status": request.status})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/access/undo",
        probatio.Required("undo_id"): str,
    }
)
@callback
def ws_access_undo(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Undo an "always share" (labels back as before, within 24 hours)."""
    runtime = _runtime(hass)
    undone = runtime.requests.async_undo(msg["undo_id"], connection.context(msg)) if runtime else []
    connection.send_result(msg["id"], {"undone": undone})


@callback
def _runtime(hass: HomeAssistant) -> BetterAssistRuntime | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    return None


@callback
def async_register_chat_commands(hass: HomeAssistant) -> None:
    """Websocket commands for chat screens."""
    websocket_api.async_register_command(hass, ws_ui)
    websocket_api.async_register_command(hass, ws_chat_send)
    for command in (
        ws_access_requests,
        ws_access_decide,
        ws_access_ask,
        ws_access_undo,
        ws_choices_choose,
    ):
        websocket_api.async_register_command(hass, command)
