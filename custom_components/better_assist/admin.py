"""Admin tools: change proposals with diff, approval, drafts, undo and a protocol.

The assistant never writes configuration itself. Administrators' assistants may read
the configuration of automations, scripts and scenes and *propose* a change. A proposal
holds the old and the new configuration and a diff. It is written only after an
administrator approves it in Home Assistant (repairs, a service call or a chat card).
Every applied change can be undone for 24 hours.

New automations can first become a *draft*: created switched off with the draft label,
opened in HA's editor ("view"); "activate" switches it on (taking over the user's edits),
"discard" deletes a draft that was never on. Drafts are never deleted silently: after
seven days a repair issue reminds of them.

Privacy: entities the model may not read appear as stable placeholders
("hidden.1a2b3c4d") in everything the model gets. Placeholders in a proposal are turned
back into the real entity IDs before anything is checked or written.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import difflib
import hashlib
import os
import re
from typing import Any
import uuid

from homeassistant.const import CONF_ID
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.yaml import dump, load_yaml

from .const import DOMAIN, DRAFT_DAYS, DRAFT_LABEL_NAME, EVENT_PROPOSAL

STORAGE_VERSION = 1
UNDO_HOURS = 24
PENDING_HOURS = 24
LOG_DAYS = 30
MAX_LOG = 500
MAX_DIFF_CHARS = 6000

STATUS_PENDING = "pending"
STATUS_APPLIED = "applied"
STATUS_REJECTED = "rejected"
STATUS_UNDONE = "undone"
STATUS_FAILED = "failed"
STATUS_EXPIRED = "expired"

ACTION_CREATE = "create"
ACTION_UPDATE = "update"
ACTION_DELETE = "delete"
ACTION_RESTART = "restart"

_LOGBOOK_EVENTS = {
    "proposed": "proposed",
    "applied": "applied",
    "rejected": "rejected",
    "undone": "undone",
    "failed": "failed",
    "access": "access changed",
    "drafted": "draft created",
    "confirmation": "question before acting",
    "undo": "undone",
    "watch": "task for later",
}
_HIDDEN = re.compile(r"\bhidden\.[0-9a-f]{8}\b")
_ENTITY_ID = re.compile(r"\b[a-z_]+\.[a-z0-9_]+\b")


class AdminError(HomeAssistantError):
    """A change that cannot be proposed, approved or undone (message for people)."""


# --------------------------------------------------------------------- config files


@dataclass(frozen=True, slots=True)
class ConfigKind:
    """One kind of UI-editable configuration (like HA's own editors)."""

    domain: str
    path: str
    keyed: bool  # scripts: {object_id: config}; automations and scenes: [{id: …}]
    platform: str  # entity registry platform

    def read(self, hass: HomeAssistant) -> dict[str, Any] | list[dict[str, Any]]:
        """Read the file (executor)."""
        path = hass.config.path(self.path)
        data = load_yaml(path) if os.path.isfile(path) else None
        if data is None:
            return {} if self.keyed else []
        return data

    def get(self, data: Any, key: str) -> dict[str, Any] | None:
        """Return one item without its id."""
        if self.keyed:
            value = data.get(key)
            return dict(value) if isinstance(value, dict) else None
        for item in data:
            if isinstance(item, dict) and str(item.get(CONF_ID)) == key:
                return {k: v for k, v in item.items() if k != CONF_ID}
        return None

    def put(self, data: Any, key: str, value: dict[str, Any] | None) -> None:
        """Set (or delete with None) one item in the loaded file."""
        if self.keyed:
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
            return
        for index, item in enumerate(data):
            if isinstance(item, dict) and str(item.get(CONF_ID)) == key:
                if value is None:
                    data.pop(index)
                else:
                    data[index] = {CONF_ID: key, **value}
                return
        if value is not None:
            data.append({CONF_ID: key, **value})

    async def validate(self, hass: HomeAssistant, key: str, value: dict[str, Any]) -> None:
        """Validate like HA's editor does (raises AdminError)."""
        try:
            if self.domain == "automation":
                from homeassistant.components.automation.config import (
                    async_validate_config_item,
                )

                await async_validate_config_item(hass, key, value)
            elif self.domain == "script":
                from homeassistant.components.script.config import (
                    async_validate_config_item as validate_script,
                )

                await validate_script(hass, key, value)
            else:
                from homeassistant.components.scene import (
                    PLATFORM_SCHEMA as SCENE_SCHEMA,
                )

                SCENE_SCHEMA({"platform": "homeassistant", **value})
        except Exception as err:
            keys = {
                "automation": "alias, description, triggers, conditions, actions, mode",
                "script": "alias, description, sequence, mode, fields",
            }.get(self.domain, "name, entities")
            message = f"invalid {self.domain} configuration: {err} (top-level keys: {keys})"
            if (part := re.search(r"'(triggers?|conditions?|actions?|sequence)\[", str(err))) and (
                example := _SHAPES.get(part.group(1).rstrip("s"))
            ):
                message += f"; e.g. {example}"
            raise AdminError(message) from err


KINDS: dict[str, ConfigKind] = {
    "automation": ConfigKind("automation", "automations.yaml", False, "automation"),
    "script": ConfigKind("script", "scripts.yaml", True, "script"),
    "scene": ConfigKind("scene", "scenes.yaml", False, "homeassistant"),
}


@callback
def resolve_entity(hass: HomeAssistant, entity_id: str) -> tuple[ConfigKind, str]:
    """Return kind and config key of a UI-editable automation, script or scene."""
    domain = entity_id.split(".", 1)[0]
    kind = KINDS.get(domain)
    entry = er.async_get(hass).async_get(entity_id)
    if kind is None:
        raise AdminError(f"only automations, scripts and scenes can be changed: {entity_id}")
    if entry is None or entry.platform != kind.platform or not entry.unique_id:
        raise AdminError(f"{entity_id} is not editable in the UI (defined in YAML elsewhere)")
    return kind, str(entry.unique_id)


# ------------------------------------------------------------------------ privacy


def hidden_alias(entity_id: str) -> str:
    """Stable placeholder for an entity the model may not read."""
    return "hidden." + hashlib.sha256(entity_id.encode()).hexdigest()[:8]


def mask(value: Any, is_hidden: Callable[[str], bool]) -> Any:
    """Replace hidden entity IDs in strings (recursively) by placeholders."""
    if isinstance(value, dict):
        return {key: mask(item, is_hidden) for key, item in value.items()}
    if isinstance(value, list):
        return [mask(item, is_hidden) for item in value]
    if isinstance(value, str):
        return _ENTITY_ID.sub(
            lambda m: hidden_alias(m.group(0)) if is_hidden(m.group(0)) else m.group(0), value
        )
    return value


def unmask(value: Any, known: list[str]) -> Any:
    """Turn placeholders back into entity IDs (unknown placeholders stay)."""
    aliases = {hidden_alias(entity_id): entity_id for entity_id in known}

    def walk(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: walk(sub) for key, sub in item.items()}
        if isinstance(item, list):
            return [walk(sub) for sub in item]
        if isinstance(item, str):
            return _HIDDEN.sub(lambda m: aliases.get(m.group(0), m.group(0)), item)
        return item

    return walk(value)


def unknown_placeholders(value: Any) -> list[str]:
    """Placeholders left after unmask (the model invented them)."""
    return sorted(set(_HIDDEN.findall(repr(value))))


# Correct shapes, added to a validation error about that part (small models guess).
_SHAPES = {
    "trigger": '{"trigger": "state", "entity_id": "…", "to": "on"} or {"trigger": "time", '
    '"at": "22:00:00"}',
    "condition": '{"condition": "time", "after": "22:00:00", "before": "06:00:00"} (no '
    'entity_id) or {"condition": "state", "entity_id": "…", "state": "on"}',
    "action": '{"action": "light.turn_on", "target": {"entity_id": "…"}}',
    "sequence": '{"action": "light.turn_on", "target": {"entity_id": "…"}}',
}


# The keys of a time condition; models add others (offset, timezone, …).
_TIME_KEYS = {"condition", "after", "before", "weekday", "alias", "enabled"}


def mend_conditions(config: dict[str, Any]) -> dict[str, Any]:
    """Fix guesses at a time window seen in the bench.

    Unknown keys (entity_id, offset, timezone, …) or null values on a time condition;
    "type" instead of "condition", or none next to after/before; "time_range":
    [after, before] or "range": "22:00-06:00"; {"time": {...}} instead of a list.
    """
    conditions = config.get("conditions", config.get("condition"))
    if isinstance(conditions, dict):
        conditions = [conditions]
    if not isinstance(conditions, list):
        return config
    fixed = []
    for item in conditions:
        if (
            isinstance(item, dict)
            and "condition" not in item
            and len(item) == 1
            and isinstance(body := next(iter(item.values())), dict)
        ):
            item = {"condition": next(iter(item)), **body}
        if isinstance(item, dict) and "condition" not in item and item.get("type") == "time":
            item = {"condition": "time", **{k: v for k, v in item.items() if k != "type"}}
        if (
            isinstance(item, dict)
            and "condition" not in item
            and ("after" in item or "before" in item)
        ):
            item = {"condition": "time", **item}
        if isinstance(item, dict) and item.get("condition") == "time":
            span = item.get("time_range") or item.get("range")
            item = {k: v for k, v in item.items() if v is not None and k in _TIME_KEYS}
            if isinstance(span, str) and span.count("-") == 1:
                span = [part.strip() for part in span.split("-")]
            if isinstance(span, list) and len(span) == 2:
                item.setdefault("after", span[0])
                item.setdefault("before", span[1])
        fixed.append(item)
    key = "conditions" if "conditions" in config else "condition"
    return {**config, key: fixed}


# Old and new spelling of the same key: a partial change with one replaces the other.
_KEY_PAIRS = {
    "trigger": "triggers",
    "triggers": "trigger",
    "condition": "conditions",
    "conditions": "condition",
    "action": "actions",
    "actions": "action",
}


def merge_config(before: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The current configuration with the changed top-level keys replaced."""
    merged = dict(before)
    for key, value in changes.items():
        if (twin := _KEY_PAIRS.get(key)) is not None:
            merged.pop(twin, None)
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def make_diff(before: dict[str, Any] | None, after: dict[str, Any] | None) -> str:
    """Unified YAML diff (old → new)."""
    old = dump(before).splitlines() if before else []
    new = dump(after).splitlines() if after else []
    lines = difflib.unified_diff(old, new, "vorher", "nachher", n=3, lineterm="")
    text = "\n".join(lines)
    return text if len(text) <= MAX_DIFF_CHARS else text[:MAX_DIFF_CHARS] + "\n…"


# ---------------------------------------------------------------------- proposals


@dataclass(slots=True)
class Proposal:
    """A change waiting for (or past) an administrator's decision."""

    id: str
    created: str
    action: str
    title: str
    reason: str
    kind: str | None = None
    key: str | None = None
    entity_id: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    diff: str = ""
    status: str = STATUS_PENDING
    user_id: str | None = None
    conversation_id: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None
    error: str | None = None
    # "Wenn / Nur wenn / Dann" in the user's words: {"when", "only_if", "then"}.
    summary: dict[str, str] | None = None
    # Entities in the new configuration that need care (locks, garage doors, …).
    warnings: list[str] = field(default_factory=list)
    # Entities a scene sets (for a preview of the lamps).
    entities: list[str] = field(default_factory=list)
    draft_entity_id: str | None = None
    draft_created: str | None = None
    adapted: bool = False
    # A change the approving administrator's browser still has to save (see _plan).
    saving: dict[str, Any] | None = None

    def public(self, *, masked: Callable[[Any], Any] | None = None) -> dict[str, Any]:
        """The proposal as shown to UIs (or, masked, to the model)."""
        data = {
            "id": self.id,
            "status": self.status,
            "action": self.action,
            "title": self.title,
            "reason": self.reason,
            "kind": self.kind,
            "entity_id": self.entity_id,
            "diff": self.diff,
            "created": self.created,
            "decided_at": self.decided_at,
            "undo_until": self.undo_until,
            "error": self.error,
            "summary": self.summary,
            "warnings": self.warnings or None,
            "entities": self.entities or None,
            "draft": {
                "entity_id": self.draft_entity_id,
                "created": self.draft_created,
                "url": f"/config/automation/edit/{self.key}",
            }
            if self.draft_created
            else None,
            "adapted": self.adapted or None,
            "save": {
                "method": self.saving["method"],
                "path": self.saving["path"],
                "data": self.saving["target"],
            }
            if self.saving and not masked
            else None,
        }
        data = {key: value for key, value in data.items() if value not in (None, "")}
        return masked(data) if masked else data

    @property
    def undo_until(self) -> str | None:
        """Until when an applied change can be undone."""
        if self.status != STATUS_APPLIED or self.action == ACTION_RESTART or not self.decided_at:
            return None
        decided = dt_util.parse_datetime(self.decided_at)
        return (decided + timedelta(hours=UNDO_HOURS)).isoformat() if decided else None


@dataclass(slots=True)
class AdminManager:
    """Admin mode, proposals and the protocol of one config entry."""

    hass: HomeAssistant
    entry_id: str
    minutes: int = 30
    # Admin tools only after switching them on (per user); otherwise always for admins.
    switch_required: bool = False
    # Labels for automations, scripts and scenes the assistant creates (options).
    new_labels: tuple[str, ...] = ()
    proposals: dict[str, Proposal] = field(default_factory=dict)
    log: list[dict[str, Any]] = field(default_factory=list)
    admin_until: dict[str, datetime] = field(default_factory=dict)
    _store: Store[dict[str, Any]] | None = None
    _off_timers: dict[str, Callable[[], None]] = field(default_factory=dict)
    _listeners: list[Callable[[], None]] = field(default_factory=list)

    # ------------------------------------------------------------ storage

    async def async_load(self) -> None:
        """Load proposals and protocol."""
        self._store = Store(self.hass, STORAGE_VERSION, f"{DOMAIN}.{self.entry_id}.admin")
        data = await self._store.async_load() or {}
        for raw in data.get("proposals", []):
            proposal = Proposal(**raw)
            self.proposals[proposal.id] = proposal
        self.log = list(data.get("log", []))
        self._expire()

    @callback
    @callback
    def async_drop_orphan_issues(self) -> list[str]:
        """Remove repair notices of proposals that are not pending here (any more)."""
        registry = ir.async_get(self.hass)
        dropped = []
        for (domain, issue_id), issue in list(registry.issues.items()):
            if domain != DOMAIN or not issue_id.startswith(("proposal_", "draft_")):
                continue
            proposal_id = (issue.data or {}).get("proposal_id") or issue_id.split("_", 1)[1]
            proposal = self.proposals.get(str(proposal_id))
            if issue_id.startswith("proposal_"):
                orphan = proposal is None or proposal.status != STATUS_PENDING
            else:
                orphan = (
                    proposal is None
                    or proposal.status != STATUS_PENDING
                    or not proposal.draft_created
                )
            if orphan:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                dropped.append(issue_id)
        return dropped

    def _save(self) -> None:
        if self._store is not None:
            self._store.async_delay_save(self._data, 1)

    def _data(self) -> dict[str, Any]:
        return {
            "proposals": [asdict(proposal) for proposal in self.proposals.values()],
            "log": self.log[-MAX_LOG:],
        }

    @callback
    def _expire(self) -> None:
        now = dt_util.utcnow()
        for proposal in list(self.proposals.values()):
            created = dt_util.parse_datetime(proposal.created) or now
            if proposal.status == STATUS_PENDING and proposal.draft_created:
                drafted = dt_util.parse_datetime(proposal.draft_created) or now
                if now - drafted > timedelta(days=DRAFT_DAYS):
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        _draft_issue_id(proposal.id),
                        is_fixable=False,
                        is_persistent=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="draft_waiting",
                        translation_placeholders={
                            "title": proposal.title,
                            "entity_id": proposal.draft_entity_id or "-",
                        },
                    )
            elif proposal.status == STATUS_PENDING and now - created > timedelta(
                hours=PENDING_HOURS
            ):
                proposal.status = STATUS_EXPIRED
                ir.async_delete_issue(self.hass, DOMAIN, _issue_id(proposal.id))
            elif proposal.status != STATUS_PENDING and now - created > timedelta(days=LOG_DAYS):
                del self.proposals[proposal.id]
        cutoff = (now - timedelta(days=LOG_DAYS)).isoformat()
        self.log = [item for item in self.log if item.get("time", "") >= cutoff][-MAX_LOG:]

    # --------------------------------------------------------- admin mode

    @callback
    def admin_tools(self, user_id: str | None) -> bool:
        """Whether a user gets the admin tools (the caller checked the admin role).

        Requests without a user (voice satellites, automations) never get them.
        """
        if not user_id:
            return False
        if not self.switch_required:
            return True
        until = self.admin_until.get(user_id)
        return until is not None and dt_util.utcnow() < until

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call back when admin mode or proposals change."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def async_set_admin_mode(self, user_id: str, on: bool, context: Context | None) -> None:
        """Switch one user's admin tools on (for `minutes`) or off."""
        if timer := self._off_timers.pop(user_id, None):
            timer()
        if on:
            self.admin_until[user_id] = dt_util.utcnow() + timedelta(minutes=self.minutes)

            @callback
            def _off(_: datetime) -> None:
                self._off_timers.pop(user_id, None)
                self.admin_until.pop(user_id, None)
                self.add_log(
                    "admin_mode",
                    "Admin mode off (time is up)",
                    Context(user_id=user_id),
                    state="off",
                    via="timer",
                )
                self._notify()

            self._off_timers[user_id] = async_call_later(self.hass, self.minutes * 60, _off)
        else:
            self.admin_until.pop(user_id, None)
        self.add_log(
            "admin_mode",
            f"Admin mode {'on' if on else 'off'}",
            context,
            state="on" if on else "off",
        )
        self._notify()

    @callback
    def async_shutdown(self) -> None:
        """Cancel timers (entry unload)."""
        for timer in self._off_timers.values():
            timer()
        self._off_timers.clear()

    # ------------------------------------------------------------ protocol

    @callback
    def add_log(
        self,
        event: str,
        text: str,
        context: Context | None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Add one protocol line."""
        item = {
            "time": dt_util.utcnow().isoformat(),
            "event": event,
            "text": text,
            "user_id": context.user_id if context else None,
            **{key: value for key, value in extra.items() if value is not None},
        }
        self.log.append(item)
        self.log = self.log[-MAX_LOG:]
        self._save()
        if event in _LOGBOOK_EVENTS and "logbook" in self.hass.config.components:
            from homeassistant.components.logbook import async_log_entry

            async_log_entry(
                self.hass,
                "Better Assist",
                f"{_LOGBOOK_EVENTS[event]}: {text}",
                DOMAIN,
                context=context,
            )
        return item

    # ----------------------------------------------------------- proposals

    async def async_propose(
        self,
        *,
        action: str,
        reason: str,
        context: Context | None,
        conversation_id: str | None,
        kind: ConfigKind | None = None,
        key: str | None = None,
        entity_id: str | None = None,
        after: dict[str, Any] | None = None,
        summary: dict[str, str] | None = None,
        warnings: list[str] | None = None,
        partial: bool = False,
    ) -> Proposal:
        """Check and store a proposal; raises AdminError with a reason.

        partial: an update names only the top-level keys that change; the others are
        kept from the current configuration (a key set to None is removed).
        """
        before: dict[str, Any] | None = None
        if action == ACTION_RESTART:
            title = "Restart Home Assistant"
        else:
            assert kind is not None
            data = await self.hass.async_add_executor_job(kind.read, self.hass)
            if action == ACTION_CREATE:
                key = key or _new_key(kind, data, after or {})
            assert key is not None
            before = kind.get(data, key)
            if action in (ACTION_UPDATE, ACTION_DELETE) and before is None:
                raise AdminError(f"{entity_id or key} not found in {kind.path}")
            if action == ACTION_CREATE and before is not None:
                raise AdminError(f"{key} already exists")
            if partial and action == ACTION_UPDATE and after is not None and before is not None:
                after = merge_config(before, after)
            if after is not None:
                await kind.validate(self.hass, key, after)
                if after == before:
                    raise AdminError("the proposal does not change anything")
            name = (after or before or {}).get("alias") or (after or before or {}).get("name")
            title = f"{kind.domain} {name or key}: {action}"
        proposal = Proposal(
            id=uuid.uuid4().hex[:12],
            created=dt_util.utcnow().isoformat(),
            action=action,
            title=title,
            reason=reason[:300],
            kind=kind.domain if kind else None,
            key=key,
            entity_id=entity_id,
            before=before,
            after=after,
            diff=make_diff(before, after) if kind else "",
            user_id=context.user_id if context else None,
            conversation_id=conversation_id,
            summary=summary,
            warnings=warnings or [],
            entities=sorted((after or {}).get("entities", {}))[:30]
            if kind is not None and kind.domain == "scene"
            else [],
        )
        self.proposals[proposal.id] = proposal
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            _issue_id(proposal.id),
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="proposal",
            translation_placeholders={
                "title": proposal.title,
                "reason": proposal.reason or "-",
                "diff": proposal.diff or "-",
            },
            data={"entry_id": self.entry_id, "proposal_id": proposal.id},
        )
        self.add_log("proposed", proposal.title, context, proposal_id=proposal.id)
        self.hass.bus.async_fire(
            EVENT_PROPOSAL, {"proposal_id": proposal.id, "status": proposal.status}, context=context
        )
        self._notify()
        return proposal

    def get(self, proposal_id: str) -> Proposal:
        """Return a proposal or raise."""
        self._expire()
        if (proposal := self.proposals.get(proposal_id)) is None:
            raise AdminError(f"unknown proposal {proposal_id}")
        return proposal

    async def async_decide(
        self, proposal_id: str, approve: bool, context: Context, via: str | None = None
    ) -> Proposal:
        """Reject a pending proposal, or prepare it for saving (caller checked: admin).

        Better Assist never writes configuration files itself. An approval returns the
        proposal with ``saving``: the approving administrator's browser saves it through
        Home Assistant's own config API (like the automation editor), then calls
        ``async_saved``. A restart needs no file and runs right away.
        """
        proposal = self.get(proposal_id)
        if proposal.status != STATUS_PENDING:
            raise AdminError(f"proposal is {proposal.status}")
        if proposal.draft_created:
            return await self.async_draft(
                proposal_id, "activate" if approve else "discard", context
            )
        if not approve:
            self._decided(proposal, context)
            proposal.status = STATUS_REJECTED
            self.add_log("rejected", proposal.title, context, proposal_id=proposal.id, via=via)
            self._finish(proposal, context)
            return proposal
        if proposal.action == ACTION_RESTART:
            self._decided(proposal, context)
            proposal.status = STATUS_APPLIED
            self.add_log("applied", proposal.title, context, proposal_id=proposal.id, via=via)
            self._finish(proposal, context)
            if self._store is not None:
                await self._store.async_save(self._data())
            await self.hass.services.async_call("homeassistant", "restart", context=context)
            return proposal
        await self._plan(proposal, "approve", proposal.before, proposal.after, via)
        return proposal

    async def async_undo(self, proposal_id: str, context: Context) -> Proposal:
        """Prepare restoring the configuration before an applied proposal (24 h)."""
        proposal = self.get(proposal_id)
        until = proposal.undo_until
        if proposal.status != STATUS_APPLIED or until is None:
            raise AdminError("this change cannot be undone")
        if dt_util.utcnow().isoformat() > until:
            raise AdminError("undo time is over (24 h)")
        await self._plan(proposal, "undo", proposal.after, proposal.before)
        return proposal

    # -------------------------------------------------------------- drafts

    async def async_draft(self, proposal_id: str, action: str, context: Context) -> Proposal:
        """view: create switched off; activate: switch on; discard: delete the draft."""
        proposal = self.get(proposal_id)
        if proposal.status != STATUS_PENDING:
            raise AdminError(f"proposal is {proposal.status}")
        if proposal.kind != "automation" or proposal.action != ACTION_CREATE:
            if action == "view":
                raise AdminError("only new automations can be drafts")
            return await self.async_decide(proposal_id, action == "activate", context, via="card")
        kind = KINDS["automation"]
        key = str(proposal.key)
        if action == "view":
            if not proposal.draft_created:
                # Created switched off: no trigger may fire between saving and turn-off.
                await self._plan(
                    proposal, "view", None, {**(proposal.after or {}), "initial_state": False}
                )
            return proposal
        if action == "activate":
            if not proposal.draft_created:
                await self._plan(proposal, "activate", None, proposal.after)
                return proposal
            data = await self.hass.async_add_executor_job(kind.read, self.hass)
            current = kind.get(data, key)
            if current is None:
                self._decided(proposal, context)
                proposal.status = STATUS_FAILED
                proposal.error = "the draft was deleted meanwhile"
                self._finish(proposal, context)
                raise AdminError(proposal.error)
            if current.get("initial_state") is False:
                # Only the draft was off from the start; the automation is not.
                cleaned = {k: v for k, v in current.items() if k != "initial_state"}
                await self._plan(proposal, "activate", current, cleaned)
                return proposal
            await self._activated(proposal, current, context)
            return proposal
        if proposal.draft_created:
            data = await self.hass.async_add_executor_job(kind.read, self.hass)
            current = kind.get(data, key)
            entity_id = self._entity_id(kind, key)
            state = self.hass.states.get(entity_id) if entity_id else None
            if state is not None and state.state == "on":
                raise AdminError("the draft is switched on; delete it in the editor")
            if current is not None:
                await self._plan(proposal, "discard", current, None)
                return proposal
        self._discarded(proposal, context)
        return proposal

    async def async_saved(self, proposal_id: str, context: Context) -> Proposal:
        """The browser saved the change through Home Assistant: finish it."""
        proposal = self.get(proposal_id)
        saving = proposal.saving
        if not saving:
            raise AdminError("nothing to save for this proposal")
        kind = KINDS[str(proposal.kind)]
        key = str(proposal.key)
        data = await self.hass.async_add_executor_job(kind.read, self.hass)
        current = kind.get(data, key)
        target = saving.get("target")
        if (current is None) != (target is None):
            raise AdminError("the change was not saved; try again")
        proposal.saving = None
        op = saving["op"]
        via = saving.get("via") or "card"
        if op == "approve":
            self._decided(proposal, context)
            proposal.status = STATUS_APPLIED
            await self._label_new(proposal)
            self.add_log("applied", proposal.title, context, proposal_id=proposal.id, via=via)
        elif op == "undo":
            proposal.status = STATUS_UNDONE
            self.add_log("undone", proposal.title, context, proposal_id=proposal.id)
        elif op == "view":
            proposal.draft_created = dt_util.utcnow().isoformat()
            proposal.draft_entity_id = self._entity_id(kind, key)
            if proposal.draft_entity_id:
                await self._turn(proposal.draft_entity_id, False, context)
            await self._label_new(proposal, draft=True)
            self.add_log("drafted", proposal.title, context, proposal_id=proposal.id)
        elif op == "activate":
            await self._activated(proposal, current, context)
            return proposal
        else:
            self._discarded(proposal, context)
            return proposal
        self._finish(proposal, context)
        return proposal

    async def _activated(
        self, proposal: Proposal, current: dict[str, Any] | None, context: Context
    ) -> None:
        kind = KINDS["automation"]
        key = str(proposal.key)
        self._decided(proposal, context)
        ir.async_delete_issue(self.hass, DOMAIN, _draft_issue_id(proposal.id))
        if current is not None and current != proposal.after:
            # The user changed it in the editor: that version counts.
            proposal.adapted = True
            proposal.after = current
            proposal.diff = make_diff(None, current)
        entity_id = self._entity_id(kind, key)
        if entity_id:
            await self._turn(entity_id, True, context)
        proposal.draft_entity_id = entity_id
        await self._label_new(proposal)
        proposal.status = STATUS_APPLIED
        self.add_log("applied", proposal.title, context, proposal_id=proposal.id, via="card")
        self._finish(proposal, context)

    def _discarded(self, proposal: Proposal, context: Context) -> None:
        self._decided(proposal, context)
        ir.async_delete_issue(self.hass, DOMAIN, _draft_issue_id(proposal.id))
        proposal.status = STATUS_REJECTED
        self.add_log("rejected", proposal.title, context, proposal_id=proposal.id, via="card")
        self._finish(proposal, context)

    def _decided(self, proposal: Proposal, context: Context) -> None:
        proposal.decided_by = context.user_id
        proposal.decided_at = dt_util.utcnow().isoformat()
        ir.async_delete_issue(self.hass, DOMAIN, _issue_id(proposal.id))

    @callback
    def _entity_id(self, kind: ConfigKind, key: str) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(kind.domain, kind.platform, key)

    async def _turn(self, entity_id: str, on: bool, context: Context) -> None:
        await self.hass.services.async_call(
            "automation",
            "turn_on" if on else "turn_off",
            {"entity_id": entity_id},
            blocking=True,
            context=context,
        )

    async def _label_new(self, proposal: Proposal, *, draft: bool = False) -> None:
        """Labels for created items (options) and the draft label while a draft."""
        if proposal.action != ACTION_CREATE or proposal.kind is None:
            return
        entity_id = self._entity_id(KINDS[proposal.kind], str(proposal.key))
        if entity_id is None:
            return
        labels_reg = lr.async_get(self.hass)
        draft_label = labels_reg.async_get_label_by_name(DRAFT_LABEL_NAME)
        if draft and draft_label is None:
            draft_label = labels_reg.async_create(DRAFT_LABEL_NAME, icon="mdi:pencil-outline")
        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if entry is None:
            return
        labels = set(entry.labels) | set(self.new_labels)
        if draft_label is not None:
            if draft:
                labels.add(draft_label.label_id)
            else:
                labels.discard(draft_label.label_id)
        registry.async_update_entity(entity_id, labels=labels)

    @callback
    def _finish(self, proposal: Proposal, context: Context | None) -> None:
        self._save()
        self.hass.bus.async_fire(
            EVENT_PROPOSAL, {"proposal_id": proposal.id, "status": proposal.status}, context=context
        )
        self._notify()

    async def _plan(
        self,
        proposal: Proposal,
        op: str,
        expected: dict[str, Any] | None,
        target: dict[str, Any] | None,
        via: str | None = None,
    ) -> None:
        """Check a change and hand it to the browser, which saves it through HA's config API.

        Nothing is written here: Home Assistant's own editor API saves the file (with its
        lock) and reloads. ``saving`` holds the request until ``async_saved``.
        """
        kind = KINDS[str(proposal.kind)]
        key = str(proposal.key)
        if target is not None:
            await kind.validate(self.hass, key, target)
        data = await self.hass.async_add_executor_job(kind.read, self.hass)
        if kind.get(data, key) != expected:
            raise AdminError("the configuration was changed meanwhile; propose again")
        proposal.saving = {
            "op": op,
            "via": via,
            "target": target,
            "method": "delete" if target is None else "post",
            "path": f"config/{kind.domain}/config/{key}",
        }

    @callback
    def pending(self) -> list[Proposal]:
        """Pending proposals, newest first."""
        self._expire()
        return sorted(
            (p for p in self.proposals.values() if p.status == STATUS_PENDING),
            key=lambda p: p.created,
            reverse=True,
        )


def _issue_id(proposal_id: str) -> str:
    return f"proposal_{proposal_id}"


def _draft_issue_id(proposal_id: str) -> str:
    return f"draft_{proposal_id}"


def _new_key(kind: ConfigKind, data: Any, after: dict[str, Any]) -> str:
    """A fresh key: a slug of the alias for scripts, a random ID otherwise."""
    if not kind.keyed:
        return uuid.uuid4().hex[:13]
    base = slugify(str(after.get("alias") or "script")) or "script"
    key, number = base, 2
    while key in data:
        key, number = f"{base}_{number}", number + 1
    return key
