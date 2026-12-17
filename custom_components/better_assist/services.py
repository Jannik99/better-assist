"""Services and websocket commands for change proposals (used by chat cards).

Services (administrators only, they return the proposal):
* better_assist.decide {proposal_id, approve}
* better_assist.undo {proposal_id}

Websocket (administrators only):
* better_assist/proposals → {"admin_mode", "admin_until", "pending": [...], "recent": [...]}
* better_assist/log {"limit"?} → {"log": [...]} newest first
* better_assist/access/get and /access/set: releases from a chat card (access.py)

Websocket (any user, their own data): better_assist/history/… (chat_history.py)
"""

from __future__ import annotations

from typing import Any

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
import probatio

from .access import ws_access_get, ws_access_set
from .activity import ws_activity
from .admin import AdminError, AdminManager
from .chat_history import (
    ws_history_append,
    ws_history_delete,
    ws_history_get,
    ws_history_list,
    ws_history_save,
)
from .const import DOMAIN
from .models import BetterAssistRuntime
from .preferences import (
    ws_preferences_add,
    ws_preferences_delete,
    ws_preferences_list,
    ws_preferences_update,
)

SERVICE_DECIDE = "decide"
SERVICE_UNDO = "undo"
SERVICE_DRAFT = "draft"
SERVICE_SAVED = "saved"
SERVICE_CONFIRM = "confirm"
SERVICE_UNDO_LAST = "undo_last"
SERVICE_ADMIN_MODE = "admin_mode"


@callback
def _runtime(hass: HomeAssistant) -> BetterAssistRuntime:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")


@callback
def _manager(hass: HomeAssistant) -> AdminManager:
    return _runtime(hass).admin


def _failed(err: Exception) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="action_failed",
        translation_placeholders={"error": str(err)},
    )


async def _require_admin(hass: HomeAssistant, call: ServiceCall) -> None:
    user_id = call.context.user_id
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if user is None or not user.is_admin:
        raise Unauthorized(context=call.context)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services and websocket commands (once per HA start)."""

    async def decide(call: ServiceCall) -> ServiceResponse:
        await _require_admin(hass, call)
        try:
            proposal = await _manager(hass).async_decide(
                call.data["proposal_id"], call.data["approve"], call.context, via="service"
            )
        except AdminError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="proposal_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return {"proposal": proposal.public()}

    async def undo(call: ServiceCall) -> ServiceResponse:
        await _require_admin(hass, call)
        try:
            proposal = await _manager(hass).async_undo(call.data["proposal_id"], call.context)
        except AdminError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="proposal_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return {"proposal": proposal.public()}

    async def draft(call: ServiceCall) -> ServiceResponse:
        await _require_admin(hass, call)
        try:
            proposal = await _manager(hass).async_draft(
                call.data["proposal_id"], call.data["action"], call.context
            )
        except AdminError as err:
            raise _failed(err) from err
        return {"proposal": proposal.public()}

    async def saved(call: ServiceCall) -> ServiceResponse:
        """The admin's browser saved a proposal through Home Assistant's config API."""
        await _require_admin(hass, call)
        try:
            proposal = await _manager(hass).async_saved(call.data["proposal_id"], call.context)
        except AdminError as err:
            raise _failed(err) from err
        return {"proposal": proposal.public()}

    async def confirm(call: ServiceCall) -> ServiceResponse:
        runtime = _runtime(hass)
        try:
            conf, result = await runtime.sessions.async_decide(
                call.data["confirmation_id"], call.data["approve"], call.context
            )
        except HomeAssistantError as err:
            raise _failed(err) from err
        return {"confirmation": conf.public(), **result}

    async def undo_last(call: ServiceCall) -> ServiceResponse:
        runtime = _runtime(hass)
        level = await runtime.policy.async_level(hass, call.context)
        try:
            title, done, denied = await runtime.sessions.async_undo(
                call.data["conversation_id"], call.context, level
            )
        except HomeAssistantError as err:
            raise _failed(err) from err
        return {"title": title, "done": done, "denied": denied}

    async def admin_mode(call: ServiceCall) -> ServiceResponse:
        await _require_admin(hass, call)
        admin = _manager(hass)
        assert call.context.user_id
        admin.async_set_admin_mode(call.context.user_id, call.data["on"], call.context)
        return _admin_state(admin, call.context.user_id)

    hass.services.async_register(
        DOMAIN,
        SERVICE_DRAFT,
        draft,
        schema=probatio.Schema(
            {
                probatio.Required("proposal_id"): str,
                probatio.Required("action"): probatio.In(["view", "activate", "discard"]),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SAVED,
        saved,
        schema=probatio.Schema({probatio.Required("proposal_id"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CONFIRM,
        confirm,
        schema=probatio.Schema(
            {probatio.Required("confirmation_id"): str, probatio.Required("approve"): bool}
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UNDO_LAST,
        undo_last,
        schema=probatio.Schema({probatio.Required("conversation_id"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADMIN_MODE,
        admin_mode,
        schema=probatio.Schema({probatio.Required("on"): bool}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DECIDE,
        decide,
        schema=probatio.Schema(
            {probatio.Required("proposal_id"): str, probatio.Required("approve"): bool}
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UNDO,
        undo,
        schema=probatio.Schema({probatio.Required("proposal_id"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    websocket_api.async_register_command(hass, ws_proposals)
    websocket_api.async_register_command(hass, ws_log)
    websocket_api.async_register_command(hass, ws_admin_mode)
    for command in (
        ws_preferences_list,
        ws_preferences_add,
        ws_preferences_update,
        ws_preferences_delete,
        ws_activity,
        ws_access_get,
        ws_access_set,
        ws_history_list,
        ws_history_get,
        ws_history_save,
        ws_history_append,
        ws_history_delete,
    ):
        websocket_api.async_register_command(hass, command)


@callback
def _admin_state(admin: AdminManager, user_id: str | None) -> dict[str, Any]:
    """Admin tools of one user: always, or only after switching them on (option)."""
    until = admin.admin_until.get(user_id or "")
    return {
        "admin_switch": admin.switch_required,
        "admin_mode": admin.admin_tools(user_id),
        "admin_until": until.isoformat() if until and admin.admin_tools(user_id) else None,
    }


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/admin_mode",
        probatio.Optional("on"): bool,
    }
)
@callback
def ws_admin_mode(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read or switch the admin tools of the logged-in administrator."""
    try:
        admin = _manager(hass)
    except ServiceValidationError:
        connection.send_error(msg["id"], "not_loaded", "Better Assist is not loaded")
        return
    if "on" in msg:
        admin.async_set_admin_mode(connection.user.id, msg["on"], connection.context(msg))
    connection.send_result(msg["id"], _admin_state(admin, connection.user.id))


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): f"{DOMAIN}/proposals"})
@callback
def ws_proposals(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Pending and recent proposals with their real (unmasked) diff."""
    try:
        admin = _manager(hass)
    except ServiceValidationError:
        connection.send_error(msg["id"], "not_loaded", "Better Assist is not loaded")
        return
    pending = admin.pending()
    recent = sorted(
        (p for p in admin.proposals.values() if p not in pending),
        key=lambda p: p.decided_at or p.created,
        reverse=True,
    )[:20]
    connection.send_result(
        msg["id"],
        {
            **_admin_state(admin, connection.user.id),
            "pending": [p.public() for p in pending],
            "recent": [p.public() for p in recent],
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/log",
        probatio.Optional("limit", default=100): probatio.All(int, probatio.Range(1, 500)),
    }
)
@callback
def ws_log(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The protocol, newest first."""
    try:
        admin = _manager(hass)
    except ServiceValidationError:
        connection.send_error(msg["id"], "not_loaded", "Better Assist is not loaded")
        return
    connection.send_result(msg["id"], {"log": list(reversed(admin.log))[: msg["limit"]]})
