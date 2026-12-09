"""Conversation agents of Better Assist (one per conversation subentry)."""

from __future__ import annotations

from typing import Literal, override

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .agent import FastAgent
from .const import CONF_MODEL, CONF_STREAM, DOMAIN, SUBENTRY_CONVERSATION
from .models import BetterAssistConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BetterAssistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one agent per conversation subentry."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_CONVERSATION:
            continue
        async_add_entities(
            [BetterAssistConversationEntity(entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class BetterAssistConversationEntity(
    conversation.ConversationEntity, conversation.AbstractConversationAgent
):
    """Fast, label-safe conversation agent."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    def __init__(self, entry: BetterAssistConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialise the agent for a subentry."""
        self.entry = entry
        self.subentry = subentry
        self._attr_unique_id = subentry.subentry_id
        self._attr_supports_streaming = bool(subentry.data.get(CONF_STREAM, True))
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="Better Assist",
            model=subentry.data.get(CONF_MODEL),
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return the supported languages (all, the model decides)."""
        return MATCH_ALL

    @override
    async def async_added_to_hass(self) -> None:
        """Register as agent."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister the agent."""
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Answer one message with the fast agent."""
        agent = FastAgent(self.hass, self.entry.runtime_data, self.subentry.data, self.entity_id)
        return await agent.async_handle(user_input, chat_log)
