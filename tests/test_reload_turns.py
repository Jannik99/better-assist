"""A reload between two turns of one conversation: tools use the new runtime."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.components.conversation.chat_log import ChatLog
from homeassistant.core import HomeAssistant

from custom_components.better_assist.const import DOMAIN

from .test_admin import _admin_mode, config_files  # noqa: F401
from .test_answer import block, send

_provide = ChatLog.async_provide_llm_data


async def _caching_provide(self: ChatLog, llm_context: Any, *args: Any, **kwargs: Any) -> None:
    """Like Home Assistant 2026.12: keep the tools of the first turn."""
    if self.llm_api is not None:
        self.llm_api.llm_context = llm_context
        return
    await _provide(self, llm_context, *args, **kwargs)


async def test_reload_between_turns_uses_new_runtime(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
    fake_model: Any,
    hass_admin_user: Any,
    hass_ws_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    client = await hass_ws_client(hass)
    with patch.object(ChatLog, "async_provide_llm_data", _caching_provide):
        fake_model.answers = [block({"tool": "get_state", "entity_id": "light.flur_decke"}), "ok"]
        await send(client, "Flur?", history_id="g1")
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        old = entry.runtime_data
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "plan_sections": True}
        )
        await hass.async_block_till_done()
        new = entry.runtime_data
        assert old is not new
        fake_model.answers = [
            block({"tool": "get_config", "entity_id": "automation.flur"}, more=True),
            block(
                {
                    "tool": "propose_change",
                    "entity_id": "automation.flur",
                    "delete": True,
                    "reason": "x",
                }
            ),
            "Steht bereit.",
        ]
        result = await send(client, "Lösch die Flur-Automation", history_id="g1")
    assert len(new.admin.proposals) == 1 and not old.admin.proposals
    steps = [s for s in result["activity"]["steps"] if s["kind"] == "tool"]
    assert all(s["duration_ms"] > 0 or s["tool"] == "get_config" for s in steps)
    assert [c["kind"] for c in result["cards"]] == ["proposal"]


async def test_orphan_proposal_notice_goes_away(
    hass: HomeAssistant,
    config_files: Any,  # noqa: F811
) -> None:
    from homeassistant.helpers import issue_registry as ir

    from custom_components.better_assist.repairs import ProposalRepairFlow

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    for issue_id in ("proposal_gone1", "proposal_gone2"):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="proposal",
            translation_placeholders={"title": "x"},
            data={"entry_id": entry.entry_id, "proposal_id": issue_id.split("_", 1)[1]},
        )
    # Rejecting an unknown proposal removes its notice instead of failing.
    flow = ProposalRepairFlow(entry.entry_id, "gone1")
    flow.hass = hass
    result = await flow.async_step_reject()
    assert result["type"] == "abort" and result["reason"] == "gone"
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "proposal_gone1") is None
    # On load, notices without a pending proposal are dropped.
    assert entry.runtime_data.admin.async_drop_orphan_issues() == ["proposal_gone2"]
    assert registry.async_get_issue(DOMAIN, "proposal_gone2") is None
