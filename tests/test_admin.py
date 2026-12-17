"""Tests for admin mode: config tools, proposals, approval, undo and protocol."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er, issue_registry as ir, llm
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import dump, load_yaml
import pytest

from custom_components.better_assist.admin import hidden_alias
from custom_components.better_assist.const import DOMAIN, LLM_API_ID

from .test_llm_api import ctx

AUTOMATION = {
    "alias": "Flur Licht",
    "triggers": [{"trigger": "state", "entity_id": "switch.tresor", "to": "on"}],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.flur_decke"}}],
}


@pytest.fixture
async def config_files(hass: HomeAssistant, tmp_path: Path, setup_integration: Any) -> Path:
    """automations.yaml with one automation, registered and released."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "automations.yaml").write_text(dump([{"id": "a1", **AUTOMATION}]))
    (tmp_path / "configuration.yaml").write_text("automation: !include automations.yaml\n")
    registry = er.async_get(hass)
    registry.async_get_or_create("automation", "automation", "a1", suggested_object_id="flur")
    registry.async_update_entity("automation.flur", labels={"share_full"})
    # Home Assistant's own editor API: the browser saves approved changes through it.
    assert await async_setup_component(
        hass, "automation", {"automation": [{"id": "a1", **AUTOMATION}]}
    )
    assert await async_setup_component(hass, "config", {})
    await hass.async_block_till_done()
    return tmp_path


async def _browser_saves(
    hass: HomeAssistant, client: Any, proposal: dict[str, Any], user_id: str
) -> dict[str, Any]:
    """What the chat card does: save through HA's config API, then report back."""
    save = proposal["save"]
    url = f"/api/{save['path']}"
    response = await (
        client.delete(url) if save["method"] == "delete" else client.post(url, json=save["data"])
    )
    assert response.status == 200, await response.text()
    result = await hass.services.async_call(
        DOMAIN,
        "saved",
        {"proposal_id": proposal["id"]},
        blocking=True,
        return_response=True,
        context=Context(user_id=user_id),
    )
    await hass.async_block_till_done()
    return result["proposal"]


async def _admin_mode(hass: HomeAssistant, user_id: str, on: bool = True) -> None:
    await hass.services.async_call(
        DOMAIN, "admin_mode", {"on": on}, blocking=True, context=Context(user_id=user_id)
    )


async def test_admin_tools_default_and_switch(
    hass: HomeAssistant,
    setup_integration: Any,
    hass_admin_user: Any,
    hass_read_only_user: Any,
    hass_ws_client: Any,
) -> None:
    # Admins have the admin tools by default.
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    assert {"get_config", "propose_change", "diagnose"} <= {tool.name for tool in api.tools}
    # Never without a user (voice satellites, automations).
    nobody = await llm.async_get_api(hass, LLM_API_ID, ctx(None))
    assert "propose_change" not in [tool.name for tool in nobody.tools]

    # Option "admin tools only after switching on": per user, via service or websocket.
    admin = setup_integration.runtime_data.admin
    admin.switch_required = True
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    names = [tool.name for tool in api.tools]
    # Reading stays allowed without admin mode; only proposing changes needs it.
    assert "propose_change" not in names
    assert {"get_config", "diagnose"} <= set(names)
    with pytest.raises(Unauthorized):
        await _admin_mode(hass, hass_read_only_user.id)
    await _admin_mode(hass, hass_admin_user.id)
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    assert {"get_config", "propose_change", "diagnose"} <= {tool.name for tool in api.tools}
    # never for non-admins
    guest = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_read_only_user.id))
    assert not {"get_config", "propose_change", "diagnose"} & {t.name for t in guest.tools}
    assert "get_config" not in [tool.name for tool in nobody.tools]

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "better_assist/admin_mode", "on": False})
    msg = await client.receive_json()
    assert msg["success"] and msg["result"]["admin_mode"] is False


async def test_propose_approve_undo(
    hass: HomeAssistant,
    config_files: Path,
    hass_admin_user: Any,
    hass_read_only_user: Any,
    hass_ws_client: Any,
    hass_client: Any,
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    http = await hass_client()

    read = await api.async_call_tool(llm.ToolInput("get_config", {"entity_id": "automation.flur"}))
    config = read.data["config"]
    hidden = hidden_alias("switch.tresor")
    assert config["triggers"][0]["entity_id"] == hidden  # not released: masked
    assert config["actions"][0]["target"]["entity_id"] == "light.flur_decke"

    config["alias"] = "Flur Licht neu"
    result = await api.async_call_tool(
        llm.ToolInput(
            "propose_change",
            {"entity_id": "automation.flur", "config": config, "reason": "Neuer Name"},
        )
    )
    proposal = result.data["proposal"]
    assert proposal["status"] == "pending"
    assert "+alias: Flur Licht neu" in proposal["diff"]
    assert "switch.tresor" not in str(result.data)  # masked for the model
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"proposal_{proposal['id']}")
    assert issue is not None and issue.is_fixable

    # nothing written yet
    assert load_yaml(str(config_files / "automations.yaml"))[0]["alias"] == "Flur Licht"

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "decide",
            {"proposal_id": proposal["id"], "approve": True},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )

    response = await hass.services.async_call(
        DOMAIN,
        "decide",
        {"proposal_id": proposal["id"], "approve": True},
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    # Better Assist writes nothing itself: the approving browser saves through HA.
    assert response["proposal"]["status"] == "pending"
    assert load_yaml(str(config_files / "automations.yaml"))[0]["alias"] == "Flur Licht"
    assert response["proposal"]["save"]["path"] == "config/automation/config/a1"
    applied = await _browser_saves(hass, http, response["proposal"], hass_admin_user.id)
    assert applied["status"] == "applied" and "save" not in applied
    assert hass.states.get("automation.flur").attributes["friendly_name"] == "Flur Licht neu"
    written = load_yaml(str(config_files / "automations.yaml"))[0]
    assert written["alias"] == "Flur Licht neu"
    assert written["triggers"][0]["entity_id"] == "switch.tresor"  # placeholder resolved
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"proposal_{proposal['id']}") is None

    undo = await hass.services.async_call(
        DOMAIN,
        "undo",
        {"proposal_id": proposal["id"]},
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    await _browser_saves(hass, http, undo["proposal"], hass_admin_user.id)
    assert load_yaml(str(config_files / "automations.yaml"))[0]["alias"] == "Flur Licht"

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "better_assist/proposals"})
    msg = await client.receive_json()
    assert msg["result"]["admin_mode"] is True
    assert msg["result"]["recent"][0]["status"] == "undone"
    await client.send_json_auto_id({"type": "better_assist/log"})
    msg = await client.receive_json()
    events = [item["event"] for item in msg["result"]["log"]]
    assert events[:3] == ["undone", "applied", "proposed"]


async def test_create_reject_and_invalid(
    hass: HomeAssistant, config_files: Path, hass_admin_user: Any
) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    bad = await api.async_call_tool(
        llm.ToolInput(
            "propose_change",
            {"kind": "automation", "config": {"alias": "x"}, "reason": "test"},
        )
    )
    assert bad.error and bad.data["error"] == "not_proposed"

    invented = await api.async_call_tool(
        llm.ToolInput(
            "propose_change",
            {
                "entity_id": "automation.flur",
                "config": {**AUTOMATION, "description": "hidden.deadbeef"},
                "reason": "test",
            },
        )
    )
    assert invented.error and "unknown placeholders" in invented.data["error_text"]

    created = await api.async_call_tool(
        llm.ToolInput(
            "propose_change",
            {"kind": "automation", "config": {**AUTOMATION, "alias": "Neu"}, "reason": "neu"},
        )
    )
    proposal_id = created.data["proposal"]["id"]
    await hass.services.async_call(
        DOMAIN,
        "decide",
        {"proposal_id": proposal_id, "approve": False},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert len(load_yaml(str(config_files / "automations.yaml"))) == 1


async def test_admin_tools_refuse_without_mode(
    hass: HomeAssistant, config_files: Path, setup_integration: Any, hass_admin_user: Any
) -> None:
    setup_integration.runtime_data.admin.switch_required = True
    await _admin_mode(hass, hass_admin_user.id)
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    await _admin_mode(hass, hass_admin_user.id, on=False)
    # Reading needs no admin mode ...
    result = await api.async_call_tool(
        llm.ToolInput("get_config", {"entity_id": "automation.flur"})
    )
    assert not result.error
    assert result.data["url"] == "/config/automation/edit/a1"
    # ... proposing a change does.
    result = await api.async_call_tool(
        llm.ToolInput(
            "propose_change",
            {"entity_id": "automation.flur", "delete": True, "reason": "test"},
        )
    )
    assert result.error and result.data["error"] == "not_proposed"
    assert "admin mode" in result.data["error_text"]


async def test_diagnose(hass: HomeAssistant, config_files: Path, hass_admin_user: Any) -> None:
    await _admin_mode(hass, hass_admin_user.id)
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    for what in ("repairs", "integrations"):
        result = await api.async_call_tool(llm.ToolInput("diagnose", {"what": what}))
        assert not result.error and what in result.data
    # The system log never goes to the model.
    errors = await api.async_call_tool(llm.ToolInput("diagnose", {"what": "errors"}))
    assert errors.error and errors.data["error"] == "invalid_arguments"


async def test_draft_view_adapt_activate_and_discard(
    hass: HomeAssistant, config_files: Path, hass_admin_user: Any, hass_client: Any
) -> None:
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    http = await hass_client()
    admin_ctx = Context(user_id=hass_admin_user.id)

    async def propose(alias: str) -> str:
        created = await api.async_call_tool(
            llm.ToolInput(
                "propose_change",
                {
                    "kind": "automation",
                    "config": {**AUTOMATION, "alias": alias},
                    "reason": "neu",
                    "summary": {"when": "Tresor an", "then": "Flurlicht an"},
                },
            )
        )
        proposal = created.data["proposal"]
        assert proposal["summary"]["when"] == "Tresor an"
        return proposal["id"]

    async def draft(proposal_id: str, action: str) -> dict[str, Any]:
        response = await hass.services.async_call(
            DOMAIN,
            "draft",
            {"proposal_id": proposal_id, "action": action},
            blocking=True,
            return_response=True,
            context=admin_ctx,
        )
        proposal = response["proposal"]
        if "save" in proposal:
            proposal = await _browser_saves(hass, http, proposal, hass_admin_user.id)
        return proposal

    # view: written (switched off), still pending; edited in the editor; activate keeps the edit
    first = await propose("Entwurf eins")
    viewed = await draft(first, "view")
    assert viewed["status"] == "pending" and viewed["draft"]["created"]
    data = load_yaml(str(config_files / "automations.yaml"))
    assert [item["alias"] for item in data] == ["Flur Licht", "Entwurf eins"]
    # Written switched off, so no trigger fires before it is turned off.
    assert data[1]["initial_state"] is False
    data[1]["alias"] = "Entwurf eins angepasst"
    (config_files / "automations.yaml").write_text(dump(data))
    activated = await draft(first, "activate")
    assert activated["status"] == "applied" and activated["adapted"] is True
    assert "initial_state" not in load_yaml(str(config_files / "automations.yaml"))[1]

    # discard of a viewed (switched off) draft removes it again
    second = await propose("Entwurf zwei")
    await draft(second, "view")
    assert len(load_yaml(str(config_files / "automations.yaml"))) == 3
    # activate without edits: the same automation, not "adapted", no initial_state left
    third = await propose("Entwurf drei")
    await draft(third, "view")
    same = await draft(third, "activate")
    assert same["status"] == "applied" and not same.get("adapted")
    assert "initial_state" not in load_yaml(str(config_files / "automations.yaml"))[-1]
    discarded = await draft(second, "discard")
    assert discarded["status"] == "rejected"
    assert [item["alias"] for item in load_yaml(str(config_files / "automations.yaml"))] == [
        "Flur Licht",
        "Entwurf eins angepasst",
        "Entwurf drei",
    ]


async def test_get_config_with_traces_and_editor_links(
    hass: HomeAssistant, config_files: Path, hass_admin_user: Any
) -> None:
    from datetime import UTC, datetime

    from custom_components.better_assist.tools import editor_url

    assert editor_url("script", "abend") == "/config/script/edit/abend"
    assert editor_url("scene", "123") == "/config/scene/edit/123"
    hass.config.components.add("trace")
    hass.states.async_set("binary_sensor.tresor", "off")  # exists, not released
    traces = [
        {
            "timestamp": {"start": datetime(2026, 12, 7, 9, 0, tzinfo=UTC)},
            "trigger": "state of binary_sensor.tresor",
            "last_step": "action/0",
            "script_execution": "finished",
        },
        {"timestamp": {"start": "2026-12-07T10:00:00+00:00"}, "error": "boom"},
        {"timestamp": {"start": "2026-12-07T11:00:00+00:00"}, "not_triggered": True},
    ]
    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_admin_user.id))
    with patch(
        "homeassistant.components.trace.util.async_list_traces", return_value=traces
    ) as listed:
        result = await api.async_call_tool(
            llm.ToolInput("get_config", {"entity_id": "automation.flur"})
        )
    assert listed.call_args.args[1:] == ("automation", "automation.a1")
    runs = result.data["traces"]
    # newest first, not-triggered evaluations left out, hidden entities masked
    assert [run.get("error") for run in runs] == ["boom", None]
    assert runs[1]["start"] == "2026-12-07T09:00:00+00:00"
    assert "binary_sensor.tresor" not in runs[1]["trigger"]
    assert runs[1]["result"] == "finished"


async def test_config_allowed_for_one_conversation(
    hass: HomeAssistant, config_files: Path, hass_read_only_user: Any
) -> None:
    """An administrator allowed a non-admin to read one configuration in this chat."""
    from custom_components.better_assist.policy import CONVERSATION_GRANTS

    api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_read_only_user.id))
    assert "get_config" not in [tool.name for tool in api.tools]
    token = CONVERSATION_GRANTS.set({"automation.flur": {"level": "full", "config": True}})
    try:
        api = await llm.async_get_api(hass, LLM_API_ID, ctx(hass_read_only_user.id))
        assert "get_config" in [tool.name for tool in api.tools]
        result = await api.async_call_tool(
            llm.ToolInput("get_config", {"entity_id": "automation.flur"})
        )
        assert not result.error and result.data["config"]["alias"]
    finally:
        CONVERSATION_GRANTS.reset(token)
