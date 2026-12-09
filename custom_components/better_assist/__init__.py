"""Better Assist: fast, label-safe conversation agent for OpenAI-compatible models."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er, llm
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .access_requests import AccessRequests, push_listener
from .activity import get_activity
from .admin import STATUS_PENDING, AdminManager
from .card_catalog import CardCatalog
from .chat import async_register_chat_commands, async_setup_frontend, async_unload_frontend
from .chat_history import get_chat_history
from .choices import Choices
from .client import ModelClient
from .const import (
    CHAT_VIEW_OFF,
    CONF_ADMIN_MINUTES,
    CONF_ADMIN_SWITCH,
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_CARD_TYPES,
    CONF_CHAT_MESSAGES,
    CONF_CHAT_VIEW,
    CONF_HISTORY,
    CONF_HISTORY_HOURS,
    CONF_NEW_LABELS,
    CONF_SIDEBAR,
    DEFAULT_CARD_TYPES,
    DEFAULT_HISTORY,
    DEFAULT_HISTORY_HOURS,
    DEFAULT_OPTIONS,
    DOMAIN,
    EVENT_PROPOSAL,
    LLM_API_ID,
    LLM_API_NAME,
    LOGGER,
    OLD_DEFAULT_CARD_TYPES,
    SUBENTRY_CONVERSATION,
)
from .issues import async_check_released
from .llm_api import BetterAssistAPI
from .models import BetterAssistConfigEntry, BetterAssistRuntime
from .policy import Policy
from .preferences import get_preferences
from .services import async_setup_services
from .session import SessionManager

PLATFORMS = (Platform.CONVERSATION,)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services and websocket commands (they need a loaded entry to act)."""
    async_setup_services(hass)
    async_register_chat_commands(hass)
    return True


# How a tap on a proposal card reads in the next turn's <decisions>.
_DECISION_WORDS = {
    "de": {
        "title": "Vorschlagskarte",
        "applied": "vom Nutzer bestätigt und übernommen",
        "rejected": "vom Nutzer abgelehnt, nichts wurde geändert",
        "undone": "rückgängig gemacht",
        "failed": "bestätigt, aber fehlgeschlagen",
        "expired": "abgelaufen, nichts wurde geändert",
    },
    "en": {
        "title": "Proposal card",
        "applied": "approved by the user and applied",
        "rejected": "rejected by the user, nothing was changed",
        "undone": "undone",
        "failed": "approved, but failed",
        "expired": "expired, nothing was changed",
    },
}


async def async_setup_entry(hass: HomeAssistant, entry: BetterAssistConfigEntry) -> bool:
    """Set up Better Assist from a config entry.

    The model endpoint is not contacted here: that would cost nothing for most
    servers, but some (like a rate-limited gateway) count every request.
    """
    client = ModelClient(hass, entry.data[CONF_BASE_URL], entry.data.get(CONF_API_KEY))
    options = {**DEFAULT_OPTIONS, **entry.options}
    admin = AdminManager(
        hass,
        entry.entry_id,
        minutes=int(options[CONF_ADMIN_MINUTES]),
        switch_required=bool(options[CONF_ADMIN_SWITCH]),
        new_labels=tuple(options[CONF_NEW_LABELS]),
    )
    await admin.async_load()
    admin.async_drop_orphan_issues()
    entry.async_on_unload(admin.async_shutdown)
    runtime = BetterAssistRuntime(
        client=client, policy=Policy.from_options(entry.options), admin=admin, options=options
    )
    runtime.sessions = SessionManager(hass, runtime)
    runtime.requests = AccessRequests(hass, runtime)
    runtime.choices = Choices(runtime)
    runtime.cards = CardCatalog(hass)
    await get_preferences(hass).async_load()
    await get_activity(hass).async_load()
    history = get_chat_history(hass)

    @callback
    def _decision(conversation_id: str | None, user_id: str | None, item: dict) -> None:
        # Decisions are kept as a status line in the user's chat history.
        if conversation_id and user_id:
            hass.async_create_task(
                history.async_append(
                    user_id,
                    conversation_id,
                    {"role": "event", "text": f"{item['title']}: {item['status']}", "extra": item},
                    None,
                )
            )

    runtime.sessions.on_decision = _decision

    async def _proposal_changed(event: Event) -> None:
        # The card of a proposal follows its status (applied, rejected, undone, …).
        proposal_id = str(event.data.get("proposal_id"))
        proposal = runtime.admin.proposals.get(proposal_id)
        home = runtime.proposal_homes.get(proposal_id) or (
            (proposal.user_id, proposal.conversation_id) if proposal else None
        )
        if home and proposal:
            await history.async_update_card(
                home[0], home[1], "proposal_id", proposal_id, {"proposal": proposal.public()}
            )
            if proposal.status != STATUS_PENDING:
                # The tap on the card happened outside the chat: tell the next turn.
                german = (hass.config.language or "").lower().startswith("de")
                words = _DECISION_WORDS["de" if german else "en"]
                runtime.sessions.add_decision(
                    proposal.conversation_id or home[1],
                    proposal.user_id or home[0],
                    f"{words['title']} „{proposal.title}“"
                    if german
                    else f'{words["title"]} "{proposal.title}"',
                    words.get(proposal.status, proposal.status),
                    kind="proposal",
                    history=False,
                )

    entry.async_on_unload(hass.bus.async_listen(EVENT_PROPOSAL, _proposal_changed))

    async def _push_decision(request_id: str, decision: str, context: Context) -> None:
        # An administrator tapped a push action (never "always" from a phone).
        from .chat import async_decide_request

        if (request := runtime.requests.get(request_id)) is not None:
            await async_decide_request(hass, runtime, request, decision, context)

    entry.async_on_unload(push_listener(hass, _push_decision))
    entry.runtime_data = runtime
    _remove_old_switch(hass, entry.entry_id)

    entry.async_on_unload(
        llm.async_register_api(
            hass, BetterAssistAPI(hass=hass, id=LLM_API_ID, name=LLM_API_NAME, runtime=runtime)
        )
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _check_released(_: HomeAssistant) -> None:
        async_check_released(hass, len(runtime.policy.privacy_map(hass)))

    # Check once HA has started (entities may still be loading before that).
    entry.async_on_unload(async_at_started(hass, _check_released))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await async_setup_frontend(hass, options)
    entry.async_on_unload(lambda: async_unload_frontend(hass))
    return True


@callback
def _remove_old_switch(hass: HomeAssistant, entry_id: str) -> None:
    """The global admin mode switch was replaced by a per-user setting (0.3)."""
    registry = er.async_get(hass)
    if entity_id := registry.async_get_entity_id("switch", DOMAIN, f"{entry_id}_admin_mode"):
        registry.async_remove(entity_id)


async def async_migrate_entry(hass: HomeAssistant, entry: BetterAssistConfigEntry) -> bool:
    """Migrate old options.

    1.2: the switch "show the chat page in the sidebar" became the choice
    "chat page: off / built in / own card" (switch off → "off").
    1.3: card types that still hold all old defaults get the new ones (more core
    cards, custom:*); own additions stay.
    1.4: planned dashboard sections and tasks for later ("watch") are gone: their
    options and stores are removed (a task for later is now a proposed automation).
    1.5: one history per user: the model sees 10 earlier messages (was 6) from the last
    12 hours; a history keeps up to 1000 messages (was 300). Own values stay.
    """
    if entry.version > 1:
        return False  # downgrade from a newer version
    if entry.minor_version < 2:
        options = dict(entry.options)
        if options.pop(CONF_SIDEBAR, True) is False:
            options[CONF_CHAT_VIEW] = CHAT_VIEW_OFF
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    if entry.minor_version < 3:
        # Unchanged card types: now with Home Assistant's other cards and community cards.
        options = dict(entry.options)
        current = list(options.get(CONF_CARD_TYPES) or OLD_DEFAULT_CARD_TYPES)
        if set(OLD_DEFAULT_CARD_TYPES) <= set(current):
            # All old defaults still there (own additions are kept).
            options[CONF_CARD_TYPES] = list(dict.fromkeys([*DEFAULT_CARD_TYPES, *current]))
        hass.config_entries.async_update_entry(entry, options=options, minor_version=3)
    if entry.minor_version < 4:
        options = {k: v for k, v in entry.options.items() if k not in _OLD_OPTIONS}
        await _async_remove_old_stores(hass, entry.entry_id)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=4)
    if entry.minor_version < 5:
        options = dict(entry.options)
        if options.get(CONF_CHAT_MESSAGES) == 300:
            options[CONF_CHAT_MESSAGES] = 1000
        for subentry in entry.subentries.values():
            if subentry.subentry_type != SUBENTRY_CONVERSATION:
                continue
            data = dict(subentry.data)
            if data.get(CONF_HISTORY) in (6, 6.0):
                data[CONF_HISTORY] = DEFAULT_HISTORY
            data.setdefault(CONF_HISTORY_HOURS, DEFAULT_HISTORY_HOURS)
            hass.config_entries.async_update_subentry(entry, subentry, data=data)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=5)
    return True


_OLD_OPTIONS = ("plan_sections", "plan_user")


async def _async_remove_old_stores(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the stores of planned sections and tasks for later (named in the log)."""
    for key in (f"{DOMAIN}.sections", f"{DOMAIN}.{entry_id}.watches"):
        store: Store[dict] = Store(hass, 1, key)
        if (data := await store.async_load()) is None:
            continue
        if key.endswith(".watches"):
            titles = [str(item.get("title")) for item in data.get("watches", [])]
            if titles:
                LOGGER.warning(
                    "Tasks for later ended with the update (ask again: now an automation): %s",
                    ", ".join(titles),
                )
        await store.async_remove()
        LOGGER.info("Removed the old store %s", key)


async def async_unload_entry(hass: HomeAssistant, entry: BetterAssistConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: BetterAssistConfigEntry) -> None:
    """Reload when options or subentries change."""
    await hass.config_entries.async_reload(entry.entry_id)
