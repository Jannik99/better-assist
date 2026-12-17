"""Diagnostics for Better Assist (key redacted, last turns with timings)."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, CONF_BASE_URL, CONF_GUEST_USERS
from .models import BetterAssistConfigEntry

# The API key and Home Assistant user IDs (guests) never go into diagnostics.
TO_REDACT = {CONF_API_KEY, CONF_GUEST_USERS}
_USERINFO = re.compile(r"//[^/@]+@")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BetterAssistConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime = entry.runtime_data
    privacy = runtime.policy.privacy_map(hass)
    return {
        "data": _redact_url(async_redact_data(dict(entry.data), TO_REDACT)),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "subentries": [
            {"type": sub.subentry_type, "title": sub.title, "data": dict(sub.data)}
            for sub in entry.subentries.values()
        ],
        "released_entities": {
            "full": sum(1 for level in privacy.values() if level == "full"),
            "coarse": sum(1 for level in privacy.values() if level == "coarse"),
            "display": len(runtime.policy.display_ids(hass)),
        },
        "last_turns": list(runtime.turns),
    }


def _redact_url(data: dict[str, Any]) -> dict[str, Any]:
    """A base URL may carry a user and password (``https://user:pass@host``)."""
    if isinstance(url := data.get(CONF_BASE_URL), str):
        data[CONF_BASE_URL] = _USERINFO.sub("//**REDACTED**@", url)
    return data
