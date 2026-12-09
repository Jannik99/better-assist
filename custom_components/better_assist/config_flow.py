"""Config flow for Better Assist: source, policy (options) and agents (subentries)."""

from __future__ import annotations

from typing import Any, override

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    IconSelector,
    LabelSelector,
    LabelSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .client import ModelAuthError, ModelClient, ModelError
from .const import (
    CHAT_VIEW_BUILTIN,
    CHAT_VIEW_CARD,
    CHAT_VIEW_OFF,
    CONF_ACTIVITY,
    CONF_ADMIN_MINUTES,
    CONF_ADMIN_SWITCH,
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_CARD_TEMPLATES,
    CONF_CARD_TYPES,
    CONF_CHAT_CARD,
    CONF_CHAT_CONVERSATIONS,
    CONF_CHAT_DAYS,
    CONF_CHAT_MESSAGES,
    CONF_CHAT_VIEW,
    CONF_CONFIRM_CLIMATE,
    CONF_CONFIRM_COUNT,
    CONF_CONFIRM_DOMAINS,
    CONF_CONFIRM_GARAGE,
    CONF_CONFIRM_LABELS,
    CONF_CREATE_LABELS,
    CONF_DASHBOARD_CARDS,
    CONF_GUEST_USERS,
    CONF_HISTORY,
    CONF_HISTORY_HOURS,
    CONF_LABELS_COARSE,
    CONF_LABELS_DISPLAY,
    CONF_LABELS_FULL,
    CONF_LABELS_NEVER,
    CONF_MAX_ROUNDS,
    CONF_MODE,
    CONF_MODEL,
    CONF_NEW_LABELS,
    CONF_PROMPT,
    CONF_REMEMBER_LIST,
    CONF_REQUIRE_EXPOSED,
    CONF_RESET_TEXTS,
    CONF_ROLE_ADMIN,
    CONF_ROLE_GUEST,
    CONF_ROLE_NO_USER,
    CONF_ROLE_USER,
    CONF_ROOM_CONTEXT,
    CONF_SHOW_HIDDEN,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    CONF_STREAM,
    CONF_STYLE_CHAT,
    CONF_STYLE_VOICE,
    CONF_THINKING,
    CONF_THOROUGH_AGENT,
    CONF_TIMEOUT,
    CONF_TOOLS,
    DEFAULT_CARD_TYPES,
    DEFAULT_CONVERSATION_OPTIONS,
    DEFAULT_NAME,
    DEFAULT_OPTIONS,
    DEFAULT_PROMPT,
    DEFAULT_STYLE_CHAT,
    DEFAULT_STYLE_VOICE,
    DOMAIN,
    EXAMPLE_BASE_URL,
    LEVEL_ADMIN,
    LEVELS,
    LOGGER,
    MODE_BLOCK,
    MODE_TOOLS,
    RECOMMENDED_LABELS,
    SUBENTRY_CONVERSATION,
)
from .policy import ALL_TOOLS, TOOL_ANALYZE, TOOL_HISTORY

_GUEST_NAMES = {"gast", "guest", "gäste", "guests"}


async def _async_models(hass: HomeAssistant, base_url: str, api_key: str | None) -> list[str]:
    """Return the model list; an endpoint without /models gives an empty list."""
    try:
        return await ModelClient(hass, base_url, api_key).async_list_models()
    except ModelAuthError:
        raise
    except ModelError as err:
        if (err.translation_placeholders or {}).get("status") == "404":
            return []
        raise


def _source_schema(defaults: dict[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(
                CONF_BASE_URL, description={"suggested_value": defaults.get(CONF_BASE_URL)}
            ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
            probatio.Optional(
                CONF_API_KEY, description={"suggested_value": defaults.get(CONF_API_KEY)}
            ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        }
    )


def _model_selector(models: list[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=sorted(models), custom_value=True, mode=SelectSelectorMode.DROPDOWN
        )
    )


def _level_selector(*, admin: bool = True) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[level for level in LEVELS if admin or level != LEVEL_ADMIN],
            translation_key="level",
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


PEBBLE_CARDS_URL = "https://github.com/Jannik99/pebble-cards"

# Domains offered for "always ask first" (any other domain can be typed in).
CONFIRM_DOMAIN_CHOICES = [
    "lock",
    "alarm_control_panel",
    "cover",
    "valve",
    "siren",
    "climate",
    "water_heater",
    "switch",
    "vacuum",
    "lawn_mower",
]


def _label_selector() -> LabelSelector:
    return LabelSelector(LabelSelectorConfig(multiple=True))


async def _async_guest_users(hass: HomeAssistant) -> list[str]:
    """Suggest users whose name says they are guests."""
    return [
        user.id
        for user in await hass.auth.async_get_users()
        if not user.system_generated
        and not user.is_admin
        and user.name
        and user.name.casefold() in _GUEST_NAMES
    ]


@callback
def _create_recommended_labels(
    hass: HomeAssistant, only: set[str] | None = None
) -> dict[str, list[str]]:
    """Create (or reuse) the recommended labels and return their ids."""
    registry = lr.async_get(hass)
    result: dict[str, list[str]] = {}
    for key, (name, icon, color) in RECOMMENDED_LABELS.items():
        if only is not None and key not in only:
            continue
        label = registry.async_get_label_by_name(name) or registry.async_create(
            name, icon=icon, color=color
        )
        result[key] = [label.label_id]
    return result


def _number(low: int, high: int, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(min=low, max=high, step=1, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _privacy_errors(data: dict[str, Any]) -> dict[str, str]:
    if (
        not data.get(CONF_CREATE_LABELS, False)
        and not data.get(CONF_LABELS_FULL)
        and not data.get(CONF_LABELS_COARSE)
    ):
        return {"base": "no_labels"}
    return {}


class BetterAssistConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up source, first agent and privacy, all in the UI."""

    VERSION = 1
    MINOR_VERSION = 5

    def __init__(self) -> None:
        """Remember the answers between steps."""
        self._models: list[str] = []
        self._source: dict[str, Any] = {}
        self._agent: dict[str, Any] = {}

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 1: the OpenAI-compatible endpoint."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_BASE_URL] = user_input[CONF_BASE_URL].strip().rstrip("/")
            self._async_abort_entries_match({CONF_BASE_URL: user_input[CONF_BASE_URL]})
            errors = await self._async_validate(user_input)
            if not errors:
                self._source = user_input
                return await self.async_step_agent()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_source_schema({}), user_input or {}),
            errors=errors,
            description_placeholders={"example_url": EXAMPLE_BASE_URL},
        )

    async def async_step_agent(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 2: model and persona of the first agent."""
        if user_input is not None and user_input.get(CONF_MODEL):
            self._agent = user_input
            return await self.async_step_privacy()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_MODEL): _model_selector(self._models),
                probatio.Optional(CONF_PROMPT): TemplateSelector(),
            }
        )
        suggested = {
            CONF_MODEL: self._models[0] if self._models else None,
            CONF_PROMPT: DEFAULT_PROMPT,
        }
        return self.async_show_form(
            step_id="agent",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or suggested),
            errors={"base": "no_model"} if user_input is not None else {},
        )

    async def async_step_privacy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 3: which labels release entities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _privacy_errors(user_input)
            if not errors:
                options = {**DEFAULT_OPTIONS, **user_input}
                if options.pop(CONF_CREATE_LABELS, False):
                    for key, ids in _create_recommended_labels(self.hass).items():
                        options[key] = sorted({*options.get(key, []), *ids})
                options[CONF_GUEST_USERS] = await _async_guest_users(self.hass)
                return self.async_create_entry(
                    title=DEFAULT_NAME,
                    data=self._source,
                    options=options,
                    subentries=[
                        {
                            "subentry_type": SUBENTRY_CONVERSATION,
                            "data": {**DEFAULT_CONVERSATION_OPTIONS, **self._agent},
                            "title": DEFAULT_NAME,
                            "unique_id": None,
                        }
                    ],
                )
        schema = probatio.Schema(
            {
                probatio.Required(CONF_CREATE_LABELS): BooleanSelector(),
                probatio.Optional(CONF_LABELS_FULL): _label_selector(),
                probatio.Optional(CONF_LABELS_COARSE): _label_selector(),
                probatio.Optional(CONF_LABELS_DISPLAY): _label_selector(),
                probatio.Optional(CONF_LABELS_NEVER): _label_selector(),
            }
        )
        suggested = user_input or {CONF_CREATE_LABELS: not lr.async_get(self.hass).labels}
        return self.async_show_form(
            step_id="privacy",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change endpoint or key."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_BASE_URL] = user_input[CONF_BASE_URL].strip().rstrip("/")
            errors = await self._async_validate(user_input)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_source_schema(dict(user_input or entry.data)),
            errors=errors,
        )

    async def _async_validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        try:
            self._models = await _async_models(
                self.hass, user_input[CONF_BASE_URL], user_input.get(CONF_API_KEY)
            )
        except ModelAuthError:
            return {"base": "invalid_auth"}
        except ModelError:
            return {"base": "cannot_connect"}
        except Exception:
            LOGGER.exception("Unexpected error while checking the endpoint")
            return {"base": "unknown"}
        return {}

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the policy options flow."""
        return BetterAssistOptionsFlow()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Agents are subentries."""
        return {SUBENTRY_CONVERSATION: ConversationSubentryFlow}


class BetterAssistOptionsFlow(OptionsFlow):
    """Privacy labels, roles and tools (home-wide, also used by the LLM API)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the policy form."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _privacy_errors({CONF_CREATE_LABELS: False, **user_input})
            if not errors:
                options = dict(user_input)
                if options.pop(CONF_CREATE_LABELS, False):
                    # Only for levels without a label yet (e.g. the newer "display only").
                    missing = {key for key in RECOMMENDED_LABELS if not options.get(key)}
                    for key, ids in _create_recommended_labels(self.hass, missing).items():
                        options[key] = ids
                return self.async_create_entry(data=options)
        current = {**DEFAULT_OPTIONS, **self.config_entry.options, **(user_input or {})}
        current[CONF_TOOLS] = sorted(
            {TOOL_ANALYZE if tool == TOOL_HISTORY else tool for tool in current[CONF_TOOLS]}
            & set(ALL_TOOLS)
        )
        users = [
            SelectOptionDict(value=user.id, label=user.name or user.id)
            for user in await self.hass.auth.async_get_users()
            if not user.system_generated and not user.is_admin
        ]
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_LABELS_FULL): _label_selector(),
                probatio.Optional(CONF_LABELS_COARSE): _label_selector(),
                probatio.Optional(CONF_LABELS_DISPLAY): _label_selector(),
                probatio.Optional(CONF_LABELS_NEVER): _label_selector(),
                probatio.Optional(CONF_CREATE_LABELS, default=False): BooleanSelector(),
                probatio.Required(CONF_ROLE_ADMIN): _level_selector(),
                probatio.Required(CONF_ROLE_USER): _level_selector(),
                probatio.Required(CONF_ROLE_GUEST): _level_selector(),
                # Requests without a user are never admin.
                probatio.Required(CONF_ROLE_NO_USER): _level_selector(admin=False),
                probatio.Optional(CONF_GUEST_USERS): SelectSelector(
                    SelectSelectorConfig(
                        options=users, multiple=True, mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                probatio.Required(CONF_TOOLS): SelectSelector(
                    SelectSelectorConfig(
                        options=list(ALL_TOOLS),
                        multiple=True,
                        translation_key="tool",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                probatio.Optional(CONF_REMEMBER_LIST): EntitySelector(
                    EntitySelectorConfig(domain="todo")
                ),
                probatio.Required(CONF_REQUIRE_EXPOSED): BooleanSelector(),
                probatio.Required(CONF_SHOW_HIDDEN): BooleanSelector(),
                probatio.Required(CONF_ADMIN_SWITCH): BooleanSelector(),
                probatio.Required(CONF_ADMIN_MINUTES): NumberSelector(
                    NumberSelectorConfig(
                        min=5,
                        max=240,
                        step=5,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                ),
                probatio.Optional(CONF_CARD_TYPES): SelectSelector(
                    SelectSelectorConfig(
                        options=list(DEFAULT_CARD_TYPES),
                        multiple=True,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Optional(CONF_CARD_TEMPLATES): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                probatio.Optional(CONF_NEW_LABELS): _label_selector(),
                probatio.Optional(CONF_CONFIRM_DOMAINS): SelectSelector(
                    SelectSelectorConfig(
                        options=CONFIRM_DOMAIN_CHOICES,
                        multiple=True,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_CONFIRM_GARAGE): BooleanSelector(),
                probatio.Optional(CONF_CONFIRM_LABELS): _label_selector(),
                probatio.Required(CONF_CONFIRM_COUNT): _number(2, 100),
                probatio.Required(CONF_CONFIRM_CLIMATE): NumberSelector(
                    NumberSelectorConfig(
                        min=15,
                        max=35,
                        step=0.5,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="°C",
                    )
                ),
                probatio.Required(CONF_ACTIVITY): BooleanSelector(),
                probatio.Required(CONF_CHAT_VIEW): SelectSelector(
                    SelectSelectorConfig(
                        options=[CHAT_VIEW_OFF, CHAT_VIEW_BUILTIN, CHAT_VIEW_CARD],
                        translation_key="chat_view",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                probatio.Optional(CONF_CHAT_CARD): TextSelector(),
                probatio.Optional(CONF_SIDEBAR_TITLE): TextSelector(),
                probatio.Optional(CONF_SIDEBAR_ICON): IconSelector(),
                probatio.Required(CONF_DASHBOARD_CARDS): BooleanSelector(),
                probatio.Required(CONF_CHAT_DAYS): _number(1, 365, "d"),
                probatio.Required(CONF_CHAT_CONVERSATIONS): _number(1, 500),
                probatio.Required(CONF_CHAT_MESSAGES): _number(10, 5000),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, current),
            errors=errors,
            description_placeholders={"pebble_url": PEBBLE_CARDS_URL},
        )


def _store_texts(data: dict[str, Any], *, reset: bool) -> None:
    """Keep only texts that differ from the shipped ones (so later updates still arrive).

    With reset, persona and answer style go back to the shipped English defaults.
    """
    if reset:
        data[CONF_PROMPT] = DEFAULT_PROMPT
    for key, default in (
        (CONF_STYLE_CHAT, DEFAULT_STYLE_CHAT),
        (CONF_STYLE_VOICE, DEFAULT_STYLE_VOICE),
    ):
        text = str(data.get(key) or "").strip()
        if reset or not text or text == default.strip():
            data.pop(key, None)
        else:
            data[key] = text
    if not str(data.get(CONF_PROMPT) or "").strip():
        data[CONF_PROMPT] = DEFAULT_PROMPT


class ConversationSubentryFlow(ConfigSubentryFlow):
    """Add or change a conversation agent."""

    options: dict[str, Any]

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add an agent."""
        self.options = dict(DEFAULT_CONVERSATION_OPTIONS)
        return await self.async_step_init()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change an agent."""
        self.options = {**DEFAULT_CONVERSATION_OPTIONS, **self._get_reconfigure_subentry().data}
        return await self.async_step_init()

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show the agent form."""
        entry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        is_new = self.source == "user"
        if user_input is not None:
            data = {**self.options, **user_input}
            if not user_input.get(CONF_THOROUGH_AGENT):
                data.pop(CONF_THOROUGH_AGENT, None)
            _store_texts(data, reset=bool(data.pop(CONF_RESET_TEXTS, False)))
            name = data.pop(CONF_NAME, None)
            if is_new:
                return self.async_create_entry(title=name or DEFAULT_NAME, data=data)
            return self.async_update_and_abort(entry, self._get_reconfigure_subentry(), data=data)

        try:
            models = await entry.runtime_data.client.async_list_models()
        except ModelError:
            models = []
        if self.options.get(CONF_MODEL) and self.options[CONF_MODEL] not in models:
            models.append(self.options[CONF_MODEL])

        schema: dict[Any, Any] = {}
        if is_new:
            schema[probatio.Required(CONF_NAME, default=DEFAULT_NAME)] = str
        schema.update(
            {
                probatio.Required(CONF_MODEL): SelectSelector(
                    SelectSelectorConfig(
                        options=sorted(models), custom_value=True, mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                probatio.Required(CONF_THINKING): BooleanSelector(),
                probatio.Optional(CONF_THOROUGH_AGENT): EntitySelector(
                    EntitySelectorConfig(domain="conversation", integration=DOMAIN)
                ),
                probatio.Optional(CONF_PROMPT): TemplateSelector(),
                probatio.Optional(CONF_STYLE_CHAT): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                probatio.Optional(CONF_STYLE_VOICE): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                probatio.Optional(CONF_RESET_TEXTS, default=False): BooleanSelector(),
                probatio.Required(CONF_MODE): SelectSelector(
                    SelectSelectorConfig(options=[MODE_BLOCK, MODE_TOOLS], translation_key="mode")
                ),
                probatio.Required(CONF_ROOM_CONTEXT): BooleanSelector(),
                probatio.Required(CONF_MAX_ROUNDS): NumberSelector(
                    NumberSelectorConfig(min=1, max=4, step=1, mode=NumberSelectorMode.SLIDER)
                ),
                probatio.Required(CONF_HISTORY): NumberSelector(
                    NumberSelectorConfig(min=0, max=20, step=1, mode=NumberSelectorMode.BOX)
                ),
                probatio.Required(CONF_HISTORY_HOURS): NumberSelector(
                    NumberSelectorConfig(
                        min=1, max=72, step=1, unit_of_measurement="h", mode=NumberSelectorMode.BOX
                    )
                ),
                probatio.Required(CONF_STREAM): BooleanSelector(),
                probatio.Required(CONF_TIMEOUT): NumberSelector(
                    NumberSelectorConfig(
                        min=10,
                        max=180,
                        step=5,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema),
                {
                    **self.options,
                    # Show the shipped text, so it can be read, translated or changed.
                    CONF_STYLE_CHAT: self.options.get(CONF_STYLE_CHAT) or DEFAULT_STYLE_CHAT,
                    CONF_STYLE_VOICE: self.options.get(CONF_STYLE_VOICE) or DEFAULT_STYLE_VOICE,
                },
            ),
        )
