"""Repair issues: problems are shown in the UI (Settings → Repairs), not only in the log."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .client import ModelAuthError, ModelError, ModelRateLimited
from .const import DOMAIN

ISSUE_AUTH = "invalid_auth"
ISSUE_UNREACHABLE = "model_unreachable"
ISSUE_NO_ENTITIES = "no_entities_released"


@callback
def async_report_model_error(hass: HomeAssistant, err: ModelError) -> None:
    """Show a repair issue for a failed model request (not for short rate limits)."""
    if isinstance(err, ModelRateLimited):
        return
    issue_id = ISSUE_AUTH if isinstance(err, ModelAuthError) else ISSUE_UNREACHABLE
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=issue_id,
        translation_placeholders={"error": (str(err) or type(err).__name__)[:300]},
    )


@callback
def async_clear_model_errors(hass: HomeAssistant) -> None:
    """Remove model issues after a successful request."""
    ir.async_delete_issue(hass, DOMAIN, ISSUE_AUTH)
    ir.async_delete_issue(hass, DOMAIN, ISSUE_UNREACHABLE)


@callback
def async_check_released(hass: HomeAssistant, released: int) -> None:
    """Warn in the UI when the labels release no entity at all."""
    if released:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_NO_ENTITIES)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_NO_ENTITIES,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_NO_ENTITIES,
    )
