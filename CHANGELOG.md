# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0] - 2026-12-09

First public release.

### Added
- Conversation agent for any OpenAI-compatible model server (Ollama, LM Studio,
  LocalAI, vLLM, OpenAI, OpenRouter or your own gateway). Several agents per setup, each
  with its own model, persona, answer style for chat and voice, answer format (action
  block or native tool calls), history, timeout, *Think first* and an optional
  *thorough agent* that the chat's "Thorough" button switches to.
- One model request for a typical command: the released home state goes into the
  message, room-based context, actions run while the answer streams.
- Privacy labels: full, coarse (state only), display only (cards) and never. Entities
  without a label do not exist for the model. Setup can create the recommended labels.
- Roles (administrator, user, guest, no user) with their own tools and control domains.
  Locks, alarm panels, garage doors, many devices at once and high heating targets need
  a yes first; "undo that" restores the previous state.
- Text from outside (to-do items, logs, free-text states, web search results) is passed
  as marked data; after such text was read, every action needs a yes.
- Tools: states and search, control, key figures and energy, history and statistics,
  weather, to-do lists, music, "why did this happen?", tasks for later, personal
  preferences, automations and scenes from a description (as proposals that an
  administrator accepts), access requests and answer options.
- Chat page in the sidebar and a dashboard chat card, drawn with Home Assistant's own
  cards: live device cards, history charts, card catalog and templates, one history per
  user with topics.
- Actions (services) for other cards and automations, repairs for model errors,
  diagnostics with timings and token sizes, English and German translations, brand
  icon.
- Security policy (`SECURITY.md`) with the threat model and how to report a problem.

[Unreleased]: https://github.com/Jannik99/better-assist/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/Jannik99/better-assist/releases/tag/v1.0.0
