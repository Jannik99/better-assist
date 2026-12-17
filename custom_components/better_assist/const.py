"""Constants for Better Assist."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "better_assist"
LOGGER = logging.getLogger(__package__)

# Config entry data (the model source)
CONF_BASE_URL: Final = "base_url"
CONF_API_KEY: Final = "api_key"

# Config entry options (home-wide policy, also used by the LLM API for other agents)
CONF_LABELS_FULL: Final = "labels_full"
CONF_LABELS_COARSE: Final = "labels_coarse"
CONF_LABELS_NEVER: Final = "labels_never"
CONF_LABELS_DISPLAY: Final = "labels_display"
CONF_ROLE_ADMIN: Final = "role_admin"
CONF_ROLE_USER: Final = "role_user"
CONF_ROLE_GUEST: Final = "role_guest"
CONF_ROLE_NO_USER: Final = "role_no_user"
CONF_GUEST_USERS: Final = "guest_users"
CONF_REMEMBER_LIST: Final = "remember_list"
CONF_REQUIRE_EXPOSED: Final = "require_exposed"
CONF_SHOW_HIDDEN: Final = "show_hidden"
CONF_CARD_TYPES: Final = "card_types"
# Card templates: YAML list of {name, description, card} with $entity placeholders.
CONF_CARD_TEMPLATES: Final = "card_templates"
CONF_ADMIN_MINUTES: Final = "admin_minutes"
CONF_TOOLS: Final = "tools"
# Chat history kept for chat cards (per HA user)
CONF_CHAT_DAYS: Final = "chat_days"
CONF_CHAT_CONVERSATIONS: Final = "chat_conversations"
CONF_CHAT_MESSAGES: Final = "chat_messages"
# Admin tools only after an administrator switched them on (per user)
CONF_ADMIN_SWITCH: Final = "admin_switch"
# Ask before acting (for every role)
CONF_CONFIRM_DOMAINS: Final = "confirm_domains"
CONF_CONFIRM_GARAGE: Final = "confirm_garage"
CONF_CONFIRM_LABELS: Final = "confirm_labels"
CONF_CONFIRM_COUNT: Final = "confirm_count"
CONF_CONFIRM_CLIMATE: Final = "confirm_climate"
# Activity records per answer (for chat cards)
CONF_ACTIVITY: Final = "activity"
# Labels for automations, scripts and scenes the assistant creates
CONF_NEW_LABELS: Final = "new_labels"
# Chat page in the sidebar and dashboard cards
# Old switch "show the chat page in the sidebar" (migrated to chat_view "off").
CONF_SIDEBAR: Final = "sidebar"
CONF_SIDEBAR_TITLE: Final = "sidebar_title"
CONF_SIDEBAR_ICON: Final = "sidebar_icon"
CONF_CHAT_VIEW: Final = "chat_view"
CONF_CHAT_CARD: Final = "chat_card"
CONF_DASHBOARD_CARDS: Final = "dashboard_cards"
CHAT_VIEW_OFF: Final = "off"
CHAT_VIEW_BUILTIN: Final = "builtin"
CHAT_VIEW_CARD: Final = "card"
PANEL_URL_PATH: Final = "better-assist"
CONF_CREATE_LABELS: Final = "create_labels"

# Conversation subentry
SUBENTRY_CONVERSATION: Final = "conversation"
CONF_MODEL: Final = "model"
CONF_PROMPT: Final = "prompt"
CONF_MODE: Final = "mode"
CONF_ROOM_CONTEXT: Final = "room_context"
CONF_MAX_ROUNDS: Final = "max_rounds"
CONF_HISTORY: Final = "history_messages"
# Only messages of the last hours go to the model (the history is kept 30 days).
CONF_HISTORY_HOURS: Final = "history_hours"
CONF_STREAM: Final = "stream"
# Ask the model to think first (OpenAI "reasoning_effort"; slower, for hard requests).
CONF_THINKING: Final = "thinking"
# Another agent of this integration that the chat's "Thorough" button switches to.
CONF_THOROUGH_AGENT: Final = "thorough_agent"
CONF_TIMEOUT: Final = "timeout"
# The agent's own answer style per channel (empty or missing: the shipped English default).
CONF_STYLE_CHAT: Final = "style_chat"
CONF_STYLE_VOICE: Final = "style_voice"
# Form only: put persona and answer style back to the shipped defaults.
CONF_RESET_TEXTS: Final = "reset_texts"

MODE_BLOCK: Final = "block"
MODE_TOOLS: Final = "tools"

EXAMPLE_BASE_URL: Final = "http://192.168.1.20:11434/v1"
DEFAULT_MODEL: Final = ""
DEFAULT_NAME: Final = "Better Assist"
DEFAULT_PROMPT: Final = (
    "You are the assistant of this home in Home Assistant. "
    "Answer truthfully, friendly and briefly, in the language of the user."
)
# How answers look, per channel (editable per agent; empty = these).
DEFAULT_STYLE_CHAT: Final = (
    "How the answer looks (chat with a screen):\n"
    '- First the answer in 1 or 2 sentences, then only what is needed. Go into detail only if the user asks ("explain", "why exactly") or the question is really complex. Instead of explaining everything up front, offer a reply option "More". If the user asks for a length ("in two sentences"), keep to it exactly.\n'
    '- Allowed Markdown: **bold** for what matters most, lists, numbered lists (for steps), short tables (for key figures or comparisons). No headings, no images, no HTML, no outside links (the chat shows sources itself); link pages in Home Assistant with "url" from results.\n'
    "- UI first: where a card, a switch or a grid helps more than text, use the card; the text is only the short link between them. Values from the home as cards, not as numbers in the text. Explanations as text with a list or table; decisions as options (offer_choices).\n"
    '- Never refer to a card ("here is the history") that you do not put in show in the same turn. If the user wants a history, a chart or a curve, show a card: up to about 7 days kind history (raw values, "hours"), longer statistics ("days"); numbers in the text do not replace it. If show refuses a card, fix it using the reason.\n'
    "- A card in the middle of the answer: write [[1]] for the first card from show, [[2]] for the second. Without a mark the cards follow the text."
)
DEFAULT_STYLE_VOICE: Final = "The answer is read aloud: 1 or 2 short sentences, easy to understand, no Markdown, no lists and no tables. Say values directly in the sentence."
DEFAULT_MAX_ROUNDS: Final = 2
DEFAULT_HISTORY: Final = 10
DEFAULT_HISTORY_HOURS: Final = 12
DEFAULT_TIMEOUT: Final = 60

# Labels the setup can create for you (name, icon, colour)
RECOMMENDED_LABELS: Final = {
    CONF_LABELS_FULL: ("Assistant: full access", "mdi:eye-check", "green"),
    CONF_LABELS_COARSE: ("Assistant: coarse only", "mdi:eye-outline", "amber"),
    CONF_LABELS_DISPLAY: ("Assistant: display only", "mdi:monitor-eye", "blue"),
    CONF_LABELS_NEVER: ("Assistant: never", "mdi:eye-off", "red"),
}

# Permission levels a role can be mapped to (most to least)
LEVEL_ADMIN: Final = "admin"
LEVEL_EVERYDAY: Final = "everyday"
LEVEL_GUEST: Final = "guest"
LEVEL_READ: Final = "read"
LEVEL_NONE: Final = "none"
LEVELS: Final = [LEVEL_ADMIN, LEVEL_EVERYDAY, LEVEL_GUEST, LEVEL_READ, LEVEL_NONE]

# Card types a model may use in its own card configurations ("*" works as a wildcard,
# e.g. "custom:pebble-*"). Cards that show cameras, maps or pictures are left out.
# Card types until 1.3 (kept to recognize unchanged options when migrating).
OLD_DEFAULT_CARD_TYPES: Final = (
    "entities",
    "entity",
    "tile",
    "gauge",
    "glance",
    "history-graph",
    "statistics-graph",
    "statistic",
    "sensor",
    "weather-forecast",
    "thermostat",
    "humidifier",
    "light",
    "media-control",
    "heading",
    "vertical-stack",
    "horizontal-stack",
    "grid",
)
DEFAULT_CARD_TYPES: Final = (
    "button",
    "logbook",
    "calendar",
    "map",
    "area",
    "markdown",
    "alarm-panel",
    "conditional",
    "entities",
    "entity",
    "tile",
    "gauge",
    "glance",
    "history-graph",
    "statistics-graph",
    "statistic",
    "sensor",
    "weather-forecast",
    "thermostat",
    "humidifier",
    "light",
    "media-control",
    "heading",
    "vertical-stack",
    "horizontal-stack",
    "grid",
)

DEFAULT_OPTIONS: Final = {
    CONF_LABELS_FULL: [],
    CONF_LABELS_COARSE: [],
    CONF_LABELS_NEVER: [],
    CONF_LABELS_DISPLAY: [],
    CONF_ROLE_ADMIN: LEVEL_ADMIN,
    CONF_ROLE_USER: LEVEL_EVERYDAY,
    CONF_ROLE_GUEST: LEVEL_GUEST,
    CONF_ROLE_NO_USER: LEVEL_EVERYDAY,
    CONF_GUEST_USERS: [],
    CONF_REQUIRE_EXPOSED: False,
    CONF_SHOW_HIDDEN: False,
    CONF_ADMIN_MINUTES: 30,
    CONF_CARD_TYPES: list(DEFAULT_CARD_TYPES),
    CONF_CARD_TEMPLATES: "",
    CONF_TOOLS: [
        "get_state",
        "control",
        "analyze",
        "weather",
        "lists",
        "media",
        "watch",
        "remember_for_later",
    ],
    CONF_CHAT_DAYS: 30,
    CONF_CHAT_CONVERSATIONS: 50,
    CONF_CHAT_MESSAGES: 1000,
    CONF_ADMIN_SWITCH: False,
    # Locks and alarm panels are never operated at all (NEVER_DOMAINS).
    CONF_CONFIRM_DOMAINS: [],
    CONF_CONFIRM_GARAGE: True,
    CONF_CONFIRM_LABELS: [],
    CONF_CONFIRM_COUNT: 10,
    CONF_CONFIRM_CLIMATE: 24,
    CONF_ACTIVITY: True,
    CONF_NEW_LABELS: [],
    CONF_SIDEBAR_TITLE: "Assistant",
    CONF_SIDEBAR_ICON: "mdi:chat-processing-outline",
    CONF_CHAT_VIEW: "builtin",
    CONF_CHAT_CARD: "",
    CONF_DASHBOARD_CARDS: True,
}

DEFAULT_CONVERSATION_OPTIONS: Final = {
    CONF_MODEL: DEFAULT_MODEL,
    CONF_PROMPT: DEFAULT_PROMPT,
    CONF_MODE: MODE_BLOCK,
    CONF_ROOM_CONTEXT: True,
    CONF_MAX_ROUNDS: DEFAULT_MAX_ROUNDS,
    CONF_HISTORY: DEFAULT_HISTORY,
    CONF_HISTORY_HOURS: DEFAULT_HISTORY_HOURS,
    CONF_STREAM: True,
    CONF_THINKING: False,
    CONF_TIMEOUT: DEFAULT_TIMEOUT,
}

LLM_API_ID: Final = "better_assist"
LLM_API_NAME: Final = "Better Assist"
AGENT_API_ID: Final = "better_assist_agent"

# Fired when a change proposal is created or decided ({"proposal_id", "status"}).
EVENT_PROPOSAL: Final = "better_assist_proposal"
# Fired when an administrator changes the access of an entity ({"entity_id", "level", "scope"}).
EVENT_ACCESS: Final = "better_assist_access"
# A one-time release from a chat card lasts this long (seconds).
GRANT_SECONDS: Final = 600
# A question before acting stays open this long (seconds).
CONFIRM_SECONDS: Final = 60
# Fired when a question before acting is asked or decided ({"confirmation_id", "status"}).
EVENT_CONFIRMATION: Final = "better_assist_confirmation"
# Fired when an activity record was written ({"conversation_id", "turn_id"}).
EVENT_ACTIVITY: Final = "better_assist_activity"
# Label of automations the assistant created as drafts (switched off).
DRAFT_LABEL_NAME: Final = "Better Assist draft"
DRAFT_DAYS: Final = 7
