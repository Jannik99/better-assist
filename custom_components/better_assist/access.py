"""Release entities from a chat card: only administrators, only by a deliberate tap.

The model can mark an entity it may not use (show kind "access"). A chat card then
offers administrators a small release card. The change itself never comes from the
model or a tool: it is one of these websocket commands, sent by the card with the
logged-in user's connection, which must be an administrator.

* better_assist/access/get {"entity_id"} → name, area, current level, the levels it
  can have and the labels behind them (for other users only the name)
* better_assist/access/set {"entity_id", "level", "scope": "once" | "permanent"}
  "once" releases it for a few minutes without changing a label; "permanent" sets the
  label of that level (and removes the labels of the other levels).

Every change is written to the protocol and fires the event better_assist_access.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util
import probatio

from .const import DOMAIN, EVENT_ACCESS, GRANT_SECONDS
from .models import BetterAssistRuntime
from .policy import PRIVACY_ORDER, Policy, Privacy


@callback
def _runtime(hass: HomeAssistant) -> BetterAssistRuntime | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    return None


@callback
def describe_access(hass: HomeAssistant, policy: Policy, entity_id: str) -> dict[str, Any] | None:
    """Everything a release card needs (no values of the entity)."""
    entry = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    if entry is None and state is None:
        return None
    area_id = entry.area_id if entry else None
    if entry and not area_id and entry.device_id:
        device = dr.async_get(hass).async_get(entry.device_id)
        area_id = device.area_id if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    allowed = Policy.allowed_levels(entity_id)
    grant = policy.grants.get(entity_id)
    result: dict[str, Any] = {
        "entity_id": entity_id,
        "name": str(state.name) if state else (entry.name or entry.original_name or entity_id),
        "area": area.name if area else None,
        "level": policy.privacy(hass, entity_id, entry),
        "label_level": policy.label_level(entry.labels) if entry else "never",
        "levels": [level for level in PRIVACY_ORDER if level in allowed],
        # Without a label of its own a level cannot be set permanently.
        "labels": {level: sorted(policy.labels_for(level)) for level in PRIVACY_ORDER},
        "registry": entry is not None,
    }
    if grant:
        result["once"] = {"level": grant[0]}
    return result


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/access/get",
        probatio.Required("entity_id"): str,
    }
)
@callback
def ws_access_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Describe the access of one entity for a release card.

    Users who are not administrators only get the name (for "ask an administrator").
    """
    if (runtime := _runtime(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Better Assist is not loaded")
        return
    if (info := describe_access(hass, runtime.policy, msg["entity_id"])) is None:
        connection.send_error(msg["id"], "not_found", "unknown entity")
        return
    if not connection.user.is_admin:
        info = {"entity_id": info["entity_id"], "name": info["name"], "admin": False}
    connection.send_result(msg["id"], info)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/access/set",
        probatio.Required("entity_id"): str,
        probatio.Required("level"): probatio.In(PRIVACY_ORDER),
        probatio.Required("scope"): probatio.In(["once", "permanent"]),
    }
)
@callback
def ws_access_set(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Release (or lock) an entity once or permanently."""
    if (runtime := _runtime(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Better Assist is not loaded")
        return
    policy = runtime.policy
    entity_id: str = msg["entity_id"]
    level: Privacy = msg["level"]
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None:
        connection.send_error(
            msg["id"], "not_supported", "only entities with a unique ID can be released"
        )
        return
    if level not in Policy.allowed_levels(entity_id):
        connection.send_error(msg["id"], "not_allowed", f"{entity_id} cannot become {level}")
        return
    context = connection.context(msg)
    extra: dict[str, Any] = {}
    if msg["scope"] == "once":
        policy.grant(entity_id, level, GRANT_SECONDS)
        extra["until"] = (dt_util.utcnow() + timedelta(seconds=GRANT_SECONDS)).isoformat()
    else:
        target = policy.labels_for(level)
        if level != "never" and not target:
            connection.send_error(
                msg["id"],
                "no_label",
                f"no label is set for the level {level} in the Better Assist options",
            )
            return
        managed = set().union(*(policy.labels_for(other) for other in PRIVACY_ORDER))
        labels = (set(entry.labels) - managed) | ({min(target)} if target else set())
        registry.async_update_entity(entity_id, labels=labels)
        policy.grants.pop(entity_id, None)
    runtime.admin.add_log(
        "access",
        f"{entity_id}: {level} ({msg['scope']})",
        context,
        entity_id=entity_id,
        level=level,
        scope=msg["scope"],
    )
    hass.bus.async_fire(
        EVENT_ACCESS,
        {"entity_id": entity_id, "level": level, "scope": msg["scope"]},
        context=context,
    )
    connection.send_result(msg["id"], {**(describe_access(hass, policy, entity_id) or {}), **extra})
