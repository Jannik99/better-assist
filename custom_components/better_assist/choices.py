"""Answer options to tap ("offer_choices").

The model offers up to four short options when a decision is due. Each option has a
kind the model chooses:

* ``action``: a finished tool action with arguments. A tap runs it locally with every
  check (role, labels, questions before acting, text from outside), without the model.
* ``proposal``: a prepared change (automation, script, scene). A tap creates the
  proposal and shows the usual draft card, without the model. Options that are not
  chosen leave no trace: nothing is proposed before the tap.
* ``reply``: a tap sends the label as the user's answer (a normal turn).

Better Assist enforces: an action the user may not run (tool not offered, entity not
released or not controllable for the role, invalid arguments) becomes ``reply``; a
proposal needs the admin tools (``propose_change``), else ``reply``; invalid structures
are dropped and the answer stays text. After a tap the other options are gone and the
choice is a status line plus a context note for the model; without a tap the options
stay until the next message.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import llm
from homeassistant.util.ulid import ulid_now
import probatio

if TYPE_CHECKING:
    from .models import BetterAssistRuntime

KIND_ACTION = "action"
KIND_PROPOSAL = "proposal"
KIND_REPLY = "reply"
KINDS = (KIND_ACTION, KIND_PROPOSAL, KIND_REPLY)
# Tools a tap may run without the model.
ACTION_TOOLS = frozenset({"control", "lists", "media", "watch", "remember_for_later"})
MAX_OPTIONS = 4
MAX_LABEL = 40
CHOICE_SECONDS = 24 * 3600

STATUS_OPEN = "open"
STATUS_CHOSEN = "chosen"
STATUS_EXPIRED = "expired"

_TEXTS = {
    "de": {"chosen": "Gewählt: {label}", "failed": "nicht ausgeführt"},
    "en": {"chosen": "Chosen: {label}", "failed": "not done"},
}


def texts(language: str | None) -> dict[str, str]:
    """Texts in German or English."""
    return _TEXTS["de" if (language or "").lower().startswith("de") else "en"]


@dataclass(slots=True)
class Option:
    """One option (what the tap does is kept here, never sent to the card)."""

    id: str
    label: str
    kind: str
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        """For the card: id, label, kind."""
        return {"id": self.id, "label": self.label, "kind": self.kind}


@dataclass(slots=True)
class Choice:
    """One question with options."""

    id: str
    question: str
    options: list[Option]
    allow_free_text: bool
    user_id: str | None
    conversation_id: str | None
    level: str
    language: str | None
    agent_id: str | None
    # Text from outside was read in the offering turn: actions need a "yes".
    tainted: bool = False
    history_id: str | None = None
    status: str = STATUS_OPEN
    chosen: str | None = None
    created: float = field(default_factory=time.monotonic)

    def card(self) -> dict[str, Any]:
        """The chat card (show kind "choices")."""
        return {
            "kind": "choices",
            "choice_id": self.id,
            "question": self.question,
            "options": [option.public() for option in self.options],
            "allow_free_text": self.allow_free_text,
            "status": self.status,
            **({"chosen": self.chosen} if self.chosen else {}),
        }

    def option(self, option_id: str) -> Option | None:
        """One option by ID."""
        return next((option for option in self.options if option.id == option_id), None)


def _label(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_LABEL else text[: MAX_LABEL - 1].rstrip() + "…"


def build_options(raw: list[Any], tools: dict[str, llm.Tool], may_run: Any) -> list[Option]:
    """Valid options; actions and proposals that are not allowed become replies.

    ``tools`` are the tools the user has; ``may_run(tool, args)`` checks the entities.
    """
    options: list[Option] = []
    for item in raw[:MAX_OPTIONS]:
        if not isinstance(item, dict) or not (label := _label(item.get("label"))):
            continue
        kind = item.get("kind") if item.get("kind") in KINDS else KIND_REPLY
        option = Option(id=f"o{len(options) + 1}", label=label, kind=KIND_REPLY)
        if kind == KIND_ACTION:
            tool_name = str(item.get("tool") or "")
            tool = tools.get(tool_name)
            args = item.get("args") if isinstance(item.get("args"), dict) else {}
            if tool is not None and tool_name in ACTION_TOOLS:
                try:
                    args = tool.parameters(args)
                except probatio.Invalid:
                    tool = None
                if tool is not None and may_run(tool_name, args):
                    option.kind, option.tool, option.args = KIND_ACTION, tool_name, args
        elif kind == KIND_PROPOSAL and (tool := tools.get("propose_change")) is not None:
            args = item.get("proposal") if isinstance(item.get("proposal"), dict) else {}
            try:
                args = tool.parameters(args)
            except probatio.Invalid:
                args = None
            if args and (args.get("config") is not None or args.get("delete")):
                option.kind, option.tool, option.args = KIND_PROPOSAL, "propose_change", args
        options.append(option)
    return options


class Choices:
    """Open choices of one config entry (in memory for a day)."""

    def __init__(self, runtime: BetterAssistRuntime) -> None:
        """Start empty."""
        self.runtime = runtime
        self.choices: dict[str, Choice] = {}

    def add(self, choice: Choice) -> Choice:
        """Keep a new choice."""
        now = time.monotonic()
        for choice_id, old in list(self.choices.items()):
            if now - old.created > CHOICE_SECONDS:
                del self.choices[choice_id]
        while len(self.choices) > 100:
            self.choices.pop(next(iter(self.choices)))
        self.choices[choice.id] = choice
        return choice

    def get(self, choice_id: str) -> Choice | None:
        """One choice."""
        return self.choices.get(choice_id)

    def expire_open(self, user_id: str | None, history_id: str | None) -> list[Choice]:
        """A new message: open options of this conversation are gone."""
        expired = []
        for choice in self.choices.values():
            if (
                choice.status == STATUS_OPEN
                and choice.user_id == user_id
                and history_id
                and choice.history_id == history_id
            ):
                choice.status = STATUS_EXPIRED
                expired.append(choice)
        return expired


def new_choice_id() -> str:
    """A new ID."""
    return ulid_now()
