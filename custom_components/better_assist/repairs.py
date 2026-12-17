"""Approve or reject a change proposal from Settings → Repairs."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .admin import AdminError
from .const import DOMAIN


class ProposalRepairFlow(RepairsFlow):
    """Show the diff; reject here, approve on the Better Assist page."""

    def __init__(self, entry_id: str, proposal_id: str) -> None:
        """Remember which proposal this flow decides."""
        self._entry_id = entry_id
        self._proposal_id = proposal_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> RepairsFlowResult:
        """Offer approve and reject."""
        return self.async_show_menu(step_id="init", menu_options=["approve", "reject"])

    async def async_step_approve(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Point to the Better Assist page: only a browser saves (through HA's editor API)."""
        return self.async_abort(reason="approve_in_page")

    async def async_step_reject(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Drop the change."""
        return await self._decide(False)

    async def _decide(self, approve: bool) -> RepairsFlowResult:
        """Reject (approving happens on the Better Assist page)."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or not hasattr(entry, "runtime_data"):
            return self.async_abort(reason="not_loaded")
        if self._proposal_id not in entry.runtime_data.admin.proposals:
            # An orphaned notice: nothing to decide, so it goes away instead of staying.
            ir.async_delete_issue(self.hass, DOMAIN, f"proposal_{self._proposal_id}")
            return self.async_abort(reason="gone")
        # HA opens repairs flows to administrators only; the flow carries no user ID.
        try:
            await entry.runtime_data.admin.async_decide(
                self._proposal_id, approve, Context(), via="repairs"
            )
        except AdminError as err:
            return self.async_abort(reason="failed", description_placeholders={"error": str(err)})
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow for one proposal."""
    if not data or "proposal_id" not in data or "entry_id" not in data:
        raise ValueError("missing proposal data")
    return ProposalRepairFlow(str(data["entry_id"]), str(data["proposal_id"]))
