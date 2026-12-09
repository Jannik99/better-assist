"""Cards a model may ask a chat UI to show.

Models only say *what* to show (entities and a kind like "history"); the chat UI picks
its own card for it. For special wishes a model may send a complete card configuration
(kind "card"). That configuration is checked here before it reaches any screen:

* only allowed card types (options; "*" is a wildcard, e.g. "custom:pebble-*"),
* no actions (tap, hold, double tap) and no links,
* no templates and no JavaScript,
* only entities the model may show.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
import re
from typing import Any

SHOW_KINDS = (
    "state",
    "overview",
    "history",
    "events",
    "gauge",
    "list",
    "statistics",
    "forecast",
    "calendar",
    "map",
    "card",
    # A card template from the options, filled with entity_ids.
    "template",
    # When / Only if / Then of an automation, filled from its real configuration.
    "automation",
    # Not a card with values: tells the chat UI that the assistant may not use these
    # entities; administrators get a small release card there.
    "access",
    # A suggestion to save a personal preference; the chat card saves it on a tap.
    "remember",
)
CHARTS = ("line", "bar")
PERIODS = ("5minute", "hour", "day", "week", "month")
STAT_TYPES = ("mean", "min", "max", "sum", "state", "change")

# Never in cards (links, pictures, scripts); actions are checked separately below.
_FORBIDDEN_KEYS = frozenset(
    {
        "url",
        "url_path",
        "navigation_path",
        "service",
        "service_data",
        "action",
        "perform_action",
        "camera_image",
        "camera_view",
        "image",
        "card_mod",
    }
)
# Never these card types: they show other pages.
FORBIDDEN_TYPES = frozenset({"iframe", "webpage"})
ACTION_KEYS = frozenset(
    {
        "tap_action",
        "hold_action",
        "double_tap_action",
        "icon_tap_action",
        "icon_hold_action",
        "icon_double_tap_action",
    }
)
ACTIONS = frozenset({"none", "toggle", "more-info", "perform-action", "call-service", "navigate"})
_ACTION_FIELDS = frozenset(
    {
        "action",
        "entity",
        "perform_action",
        "service",
        "target",
        "data",
        "service_data",
        "navigation_path",
        "confirmation",
    }
)
# Templates (Jinja, JS of custom cards like "[[[ … ]]]" or "${…}"), scripts and any
# external or protocol-relative URL (images in markdown would leak data).
_FORBIDDEN_TEXT = re.compile(
    r"\{\{|\{%|\[\[\[|\$\{|javascript:|<script|<img|https?://|//", re.IGNORECASE
)
_ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_SERVICE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_PATH = re.compile(r"^/[a-z0-9_\-/?=&.]*$", re.IGNORECASE)
MAX_CARD_DEPTH = 4
MAX_CARD_CHARS = 12000
# Cards in one configuration (a grid of switches counts each switch).
MAX_LEAF_CARDS = 12


class CardError(ValueError):
    """The card configuration is not allowed (the message says why)."""


def type_allowed(card_type: str, allowed: Iterable[str]) -> bool:
    """Return whether a card type matches one of the allowed patterns."""
    return any(fnmatchcase(card_type, pattern) for pattern in allowed)


def lift_card_type(card: dict[str, Any]) -> None:
    """{"tile": {"entity": …}} → {"type": "tile", "entity": …} (seen with qwen), in place."""
    if "type" in card or len(card) != 1:
        return
    ((name, body),) = card.items()
    if isinstance(body, dict) and "type" not in body and re.fullmatch(r"[a-z][a-z0-9:_-]*", name):
        card.clear()
        card.update({"type": name, **body})


def check_card(
    card: Any,
    allowed_types: Iterable[str],
    may_show: Callable[[str], bool],
    may_act: Callable[[str], bool] | None = None,
) -> list[str]:
    """Check a card configuration; return the entity IDs it shows.

    Actions (tap, hold, double tap) are allowed: toggle, more-info, perform-action and
    navigate (paths inside Home Assistant). Their entities must be visible in the card
    and controllable for the person (``may_act``); a service must belong to the domain
    of its entities. The person's tap is the confirmation; it runs in the browser with
    the person's own rights.

    Raises CardError with a short, model-readable reason.
    """
    allowed = tuple(allowed_types)
    if not isinstance(card, dict):
        raise CardError("card must be an object")
    lift_card_type(card)
    if len(repr(card)) > MAX_CARD_CHARS:
        raise CardError("card is too large")
    state = _State(allowed, may_show, may_act or (lambda _entity_id: False))
    state.walk(card, depth=0, is_card=True, context_entity=None)
    if state.leaves > MAX_LEAF_CARDS:
        raise CardError(f"at most {MAX_LEAF_CARDS} cards in one card")
    visible = set(state.entities)
    for target in state.targets:
        if target not in visible:
            raise CardError(f"action target must be visible in the card: {target}")
    return list(dict.fromkeys(state.entities))


class _State:
    def __init__(
        self,
        allowed: tuple[str, ...],
        may_show: Callable[[str], bool],
        may_act: Callable[[str], bool],
    ) -> None:
        self.allowed = allowed
        self.may_show = may_show
        self.may_act = may_act
        self.entities: list[str] = []
        self.targets: list[str] = []
        self.leaves = 0

    def walk(self, value: Any, *, depth: int, is_card: bool, context_entity: str | None) -> None:
        if depth > MAX_CARD_DEPTH * 3:
            raise CardError("card is nested too deeply")
        if isinstance(value, dict):
            if is_card:
                card_type = value.get("type")
                if (
                    not isinstance(card_type, str)
                    or card_type in FORBIDDEN_TYPES
                    or not type_allowed(card_type, self.allowed)
                ):
                    raise CardError(f"card type not allowed: {card_type}")
                if "cards" not in value and "card" not in value:
                    self.leaves += 1
            entity = value.get("entity") if isinstance(value.get("entity"), str) else None
            context_entity = entity or context_entity
            for key, item in value.items():
                if key in ACTION_KEYS:
                    self.action(item, context_entity, depth)
                    continue
                if key in _FORBIDDEN_KEYS:
                    raise CardError(f"not allowed in cards: {key}")
                nested_card = key in ("card", "cards")
                if isinstance(item, list):
                    for element in item:
                        self.walk(
                            element,
                            depth=depth + 1,
                            is_card=nested_card and isinstance(element, dict),
                            context_entity=context_entity,
                        )
                else:
                    self.walk(
                        item, depth=depth + 1, is_card=nested_card, context_entity=context_entity
                    )
            return
        if isinstance(value, list):
            for element in value:
                self.walk(element, depth=depth + 1, is_card=False, context_entity=context_entity)
            return
        if isinstance(value, str):
            self.text(value)
            if _ENTITY_ID.match(value):
                if not self.may_show(value):
                    raise CardError(f"entity not available: {value}")
                self.entities.append(value)

    def text(self, value: str) -> None:
        if _FORBIDDEN_TEXT.search(value):
            raise CardError("templates, links and scripts are not allowed in cards")

    def action(self, action: Any, context_entity: str | None, depth: int) -> None:
        if not isinstance(action, dict):
            raise CardError("an action must be an object")
        kind = action.get("action")
        if kind not in ACTIONS:
            raise CardError(f"action not allowed: {kind} (allowed: {', '.join(sorted(ACTIONS))})")
        if unknown := set(action) - _ACTION_FIELDS:
            raise CardError(f"not allowed in actions: {', '.join(sorted(unknown))}")
        if isinstance(action.get("confirmation"), dict):
            for item in action["confirmation"].values():
                if isinstance(item, str):
                    self.text(item)
        if kind == "none":
            return
        if kind == "navigate":
            path = action.get("navigation_path")
            if not isinstance(path, str) or not _PATH.match(path) or path.startswith("//"):
                raise CardError("navigate only to paths inside Home Assistant, like /lovelace/0")
            return
        entity = action.get("entity", context_entity)
        if kind == "more-info":
            if entity is not None:
                self.targets.append(str(entity))
            return
        if kind == "toggle":
            if not isinstance(entity, str):
                raise CardError("toggle needs an entity")
            self.act(entity)
            return
        service = action.get("perform_action") or action.get("service")
        if not isinstance(service, str) or not _SERVICE.match(service):
            raise CardError("perform-action needs perform_action like light.turn_on")
        targets: list[str] = []
        for holder in (action.get("target"), action.get("data"), action.get("service_data")):
            if isinstance(holder, dict):
                ids = holder.get("entity_id")
                targets.extend([ids] if isinstance(ids, str) else list(ids or []))
                for key, item in holder.items():
                    if key != "entity_id":
                        self.walk(item, depth=depth + 1, is_card=False, context_entity=None)
        if not targets:
            raise CardError("perform-action needs target.entity_id")
        domain = service.split(".", 1)[0]
        for target in targets:
            if not isinstance(target, str) or not _ENTITY_ID.match(target):
                raise CardError(f"invalid target: {target}")
            if domain != "homeassistant" and target.split(".", 1)[0] != domain:
                raise CardError(f"{service} does not fit {target}")
            self.act(target)

    def act(self, entity_id: str) -> None:
        if not self.may_act(entity_id):
            raise CardError(f"this person may not control {entity_id}")
        self.targets.append(entity_id)
