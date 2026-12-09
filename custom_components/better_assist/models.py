"""Runtime data of a Better Assist config entry."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry

from .admin import AdminManager
from .client import ModelClient
from .policy import Policy

if TYPE_CHECKING:
    from .access_requests import AccessRequests
    from .card_catalog import CardCatalog
    from .choices import Choices
    from .session import SessionManager


@dataclass(slots=True)
class BetterAssistRuntime:
    """Everything the agents and the LLM API share."""

    client: ModelClient
    policy: Policy
    admin: AdminManager
    # Options of the config entry with defaults filled in.
    options: dict[str, Any] = field(default_factory=dict)
    sessions: SessionManager = field(init=False)
    requests: AccessRequests = field(init=False)
    choices: Choices = field(init=False)
    cards: CardCatalog = field(init=False)
    # The last turns with timings, rounds and sizes (shown in diagnostics).
    turns: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=30))
    # Duration of tool calls by tool call ID (read by the agent for the activity).
    tool_ms: dict[str, int] = field(default_factory=dict)
    # Activity records of recent turns by context ID (returned by chat/send).
    turn_records: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Where the card of a proposal lives (user ID, history ID), to update its status.
    proposal_homes: dict[str, tuple[str, str]] = field(default_factory=dict)


type BetterAssistConfigEntry = ConfigEntry[BetterAssistRuntime]
