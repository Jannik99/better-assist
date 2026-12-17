# Better Assist

A fast, privacy-first conversation agent for Home Assistant: one model request per
message, any OpenAI-compatible model, and the assistant only ever sees what you label.

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![GitHub release](https://img.shields.io/github/v/release/Jannik99/better-assist)](https://github.com/Jannik99/better-assist/releases)
[![Validate](https://github.com/Jannik99/better-assist/actions/workflows/validate.yml/badge.svg)](https://github.com/Jannik99/better-assist/actions/workflows/validate.yml)
[![Tests](https://github.com/Jannik99/better-assist/actions/workflows/tests.yml/badge.svg)](https://github.com/Jannik99/better-assist/actions/workflows/tests.yml)
![Home Assistant 2026.10+](https://img.shields.io/badge/Home%20Assistant-2026.10%2B-41BDF5)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> **Recommended with [Pebble Cards](https://github.com/Jannik99/pebble-cards).** Better
> Assist works with every Assist screen, voice satellite and the companion apps. Pebble
> Cards adds a chat card that shows live device cards, asks before sensitive actions,
> lets you release entities with one tap, and shows what the assistant did.

## What it does

* **Fast.** The home's current state goes into the message, so a typical command costs
  one model request. Actions run while the answer streams.
* **Private by label.** Entities without a privacy label do not exist for the model.
  Labels decide whether it may read the full state, only a coarse state, only show a
  card, or nothing at all.
* **Safe to act.** Every action is checked against the user's role and the entity's
  label. Garage doors, many devices at once and high heating targets need a yes first;
  locks and alarm panels are never operated. "Undo that" restores the previous state.
* **Hard to trick.** Text from outside (to-do items, media titles, web results) is
  passed to the model as marked data. After such text was read, nothing runs without
  the user: switching needs a yes, list changes, music and notes need a new request.
  This cannot be switched off.
* **Useful beyond switching.** Key figures and energy, weather, to-do lists, music,
  "why did this happen?", tasks for later ("tell me when the washing machine is done"),
  personal preferences, automations and scenes from a description.
* **A chat page and a dashboard card included.** A chat page in the sidebar and a
  simple dashboard card, drawn with Home Assistant's own cards and theme.
* **Standard Home Assistant.** Users, Assist pipelines, the chat log, speech, Apple
  Watch and CarPlay stay as they are. Setup is all in the UI; no YAML.
* **Works with any model server** that speaks the OpenAI API: Ollama, LM Studio,
  LocalAI, vLLM, OpenRouter or your own gateway.

## Quick start

1. Install through HACS: *HACS → ⋮ → Custom repositories*, add
   `https://github.com/Jannik99/better-assist` as *Integration*, install
   **Better Assist** and restart Home Assistant.
2. *Settings → Devices & services → Add integration → Better Assist*. Enter the base
   URL of your model server (including `/v1`) and an API key if it needs one.
3. Pick a model and, if you like, a persona.
4. Let the setup create the recommended privacy labels (or pick your own).
5. Add those labels to the entities the assistant may use
   (*Settings → Entities → select → Add label*).
6. *Settings → Voice assistants*: create an assistant with the Better Assist agent and
   turn on *Prefer handling commands locally*.

### Model servers

Better Assist needs a server with the OpenAI chat API (`/v1/chat/completions` and
`/v1/models`). Some common setups:

| Server | Base URL | API key | Model, for example |
|---|---|---|---|
| [Ollama](https://ollama.com) on another machine | `http://192.168.1.20:11434/v1` | none | `qwen3:8b` |
| [LM Studio](https://lmstudio.ai) | `http://192.168.1.20:1234/v1` | none | the loaded model |
| [OpenAI](https://platform.openai.com) | `https://api.openai.com/v1` | your key | `gpt-5-mini` |
| [OpenRouter](https://openrouter.ai) | `https://openrouter.ai/api/v1` | your key | any listed model |

* **Ollama:** let it listen on the network (`OLLAMA_HOST=0.0.0.0`) and pull the model
  first (`ollama pull qwen3:8b`). Use a model with at least 7–8 B parameters; smaller
  ones often ignore the rules. If the model handles native tool calls better than the
  action block, switch the agent's *answer format* to *Native tool calls*.
* **OpenAI and other cloud services:** what the assistant may see is sent to that
  service. Keep the privacy labels tight; the *coarse only* level helps.
* **Speed:** the first answer of a local model can take long while it loads. Raise the
  agent's *timeout* if requests fail with a timeout.
* **Two agents, one fast and one thorough:** add a second agent (*Add conversation agent* on the
  integration) with a larger model and *Think first* on, then name it as *thorough
  agent* in the everyday agent. The chat then shows a *Thorough* button.

The setup checks the server with one `/v1/models` request; after that the model is
only asked when someone talks to the assistant.

## Chat page and dashboard card

**Chat page.** Better Assist adds a chat page to the sidebar for everyone who may use
the assistant; what each person can do follows their role. It looks like Home
Assistant: speech bubbles, answers with standard cards (tile, history graph, weather
forecast, …), questions with *Cancel* / *Run*, a collapsed activity line, the chat
history and the preferences. Title and icon can be changed.

The option *Chat page* is one choice: *Off* (no page and no sidebar entry, e.g. if you
already have your own chat dashboard), *Built in*, or *Own card*. With *Own card* enter
its card type; the page then shows that card instead. Any card can use the documented
[chat interface](docs/chat-cards.md#build-your-own-chat-card). Recommended:
[Pebble Cards](https://github.com/Jannik99/pebble-cards).

**Dashboard card.** *Better Assist bar* is a simple card with an input bar that shows
the last question and answer with their cards below, or opens the chat page. Add it
from the card picker; it has a visual editor. It is switched on separately (*Provide
dashboard cards*); with the chat page off it always shows the answer itself. For more layouts: Pebble Cards
(`pebble-chat-bar`).

The microphone uses the browser's speech recognition where the browser offers it.

## How it works

```mermaid
flowchart LR
    U[User message] --> L{Simple command?}
    L -- yes --> HA[Home Assistant handles it locally]
    L -- no --> Y{"Yes / no / undo?"}
    Y -- yes --> LOC[Answered by Better Assist, no model]
    Y -- no --> C[Context: labelled entities,<br/>preferences, decisions]
    C --> M[One model request]
    M --> B[Answer text + action block]
    B --> P{Allowed by role<br/>and label?}
    P -- no --> D[Refused and reported]
    P -- yes --> Q{Needs a yes?}
    Q -- yes --> ASK[Question to the user]
    Q -- no --> X[Run with the user's context]
    X --> R[Chat log, cards, activity]
    M -. data missing .-> M2[Second request<br/>with summaries]
```

1. **Local first.** With *Prefer handling commands locally*, Home Assistant answers
   simple commands itself.
2. **Local answers.** A spoken "yes", "no" or "undo that" is answered by Better Assist
   without the model.
3. **One request.** The message carries a compact, label-filtered snapshot of the home
   (one line per device, grouped by area; only the named room if a room is mentioned),
   the user's preferences and recent decisions.
4. **Text and actions together.** In *action block* mode the model starts its answer
   with a small JSON block and then writes the reply. A second mode uses native tool
   calls with the same tools.
5. **Every action is checked** against role, label and the question rules, then run
   with the user's context and written to the Home Assistant chat log.
6. **A second request only when data is missing** (history, forecast, an unlisted
   value). Tools return summaries, never raw history.

## Configuration

Everything is set in the UI. *Configure* on the integration page holds the home-wide
settings; each agent has its own settings (⚙ next to the agent).

### Privacy labels

| Level | The model may |
| --- | --- |
| Full | read state and attributes, use history |
| Coarse only | read the state only (no attributes, no history); lists only take new items |
| Display only | know name, kind and area, never a value; show the entity as a card, which the screen renders locally |
| Never | nothing; wins over every other label |
| No label | nothing |

People, device trackers, zones, calendars, locks, alarm panels and updates are never
readable, whatever their labels say. Locks and alarm panels are never operated either. With *display only* they can be shown as cards,
for example a car's location on a map. Cameras and pictures are never shown.

### Roles

| Role | Tools | May control |
| --- | --- | --- |
| Admin | everything below, remember for later, admin tools | everyday + scripts, automations, helpers, buttons, timers |
| Everyday | read, control, analyze, weather, lists, music, tasks for later | lights, switches, climate, covers, media, fans, vacuums, humidifiers, valves, water heaters, scenes |
| Guest | read, control, weather, music | lights, covers, media, fans, scenes |
| Read only | read, weather | nothing |
| None | — | — |

Defaults: administrators → Admin, other users → Everyday, selected guest users →
Guest, requests without a user (voice satellites, automations) → Everyday. Requests
without a user are never Admin.

Tools are only offered when they can work: *analyze* needs the recorder, *weather* a
released weather entity, *lists* a released to-do list, *music* a released player that
supports search.

### Questions before acting

| Setting | Default |
| --- | --- |
| Always ask for these domains | none (locks and alarm panels are never operated) |
| Always ask for garage doors and gates | on |
| Always ask for entities with these labels | none |
| Ask from this many entities at once | 10 |
| Ask when heating above | 24 °C |
| After text from outside was read | always (cannot be switched off); list changes, music and notes do not run at all, the user asks again in a new message |

Answer by voice ("yes" / "no") or with a tap in a chat card. Questions expire after 60
seconds.

### Access requests

When something is locked, the assistant asks instead of guessing ("Robin would like to
read the configuration of …"). Administrators allow it for this conversation, share it
for good (sets the privacy label, undo for 24 hours) or decline; the assistant then
reads it and answers. Other users can ask an administrator, who gets a push with
*Allow (this time)* / *No* in the Home Assistant app. The model only learns that locked
things exist (a search returns only how many match), never what they are. Details: [docs/chat-cards.md](docs/chat-cards.md#access-requests-may-i-read-this).

### How answers look

In chat screens answers are short, may use **bold**, lists and short tables, and put
values from the home into cards (also in the middle of the text). For voice and the
Home Assistant dialog the answer stays plain text of one or two sentences; Markdown is
removed before it is spoken. Details:
[docs/chat-cards.md](docs/chat-cards.md#answer-parts).

### Cards from the assistant

"UI first": where a card helps more than text, the assistant sends one, also a grid of
switches for a room. It may use Home Assistant's cards and installed community cards
(a short catalog is in its context, `card_help` gives an example), with tap and hold
actions. Better Assist checks every card: allowed types, released entities, actions only
on entities visible in the card that the person may control, no links or templates.
Card templates in the options (name, one sentence, YAML with `$entity`) can be used by
name. The assistant may switch something and send the switch in the same answer.

### Answer options

When a decision is due, the assistant can offer up to four short answers to tap. A
prepared action runs right away with all the usual checks, without asking the model
again; a draft for an automation appears as the usual draft card; any other answer is
sent as your reply. Writing something else always works. Details:
[docs/chat-cards.md](docs/chat-cards.md#answer-options-offer_choices).

### Admin tools

Administrators can let the assistant read automations, scripts and scenes (with
their latest runs and a link to the editor), look at repairs, failed integrations and
the configuration check, and propose changes. The system log is never sent to the
model. **Better Assist writes no configuration files:** every proposal shows up in a
chat card (and in *Settings → Repairs*) with its diff. When an administrator approves
it in the chat, their browser saves it through Home Assistant's own editor API, the
same way the automation editor does. Applied changes can be undone for 24 hours the
same way. In *Repairs* you can only reject a proposal.

New automations described in a sentence ("turn on the hallway light when someone comes
home after dark") come with a short *when / only if / then* summary. *View* saves
them switched off with a draft label and opens the editor; *Activate* switches them on
and keeps your edits. Drafts left for seven days show a notice under Repairs.

Reading is always allowed for administrators. By default they may also always let the
assistant propose changes; the option *Proposing changes only after switching admin
mode on* makes each administrator switch admin mode on for a while first (30 minutes by
default). Hidden entities stay placeholders in everything the assistant reads.

The assistant is told to read an automation before answering questions about it, never
to claim it looked something up without a tool result, and to link the editor of an
automation, script or scene when asked to show it. If the Better Assist agent answers
"I looked it up" although no tool read anything in that turn, a short note is added to
the answer and the activity shows it.

### Other options

* Which users count as guests; which tools exist at all.
* The to-do list for *remember for later*.
* Whether entities must also be exposed to Assist; whether hidden entities count.
* Labels for automations and scenes the assistant creates.
* Card types allowed in custom cards.
* Chat page: on or off, title, icon, built in or your own chat card; dashboard cards on
  or off.
* *Record activity* (on by default) and chat history limits (days, conversations, messages per user;
  one history per user, default 30 days and 1000 messages).
* Per agent: model, persona (a template; `{{ user_name }}` works), answer format,
  room-based context, maximum model requests per message, earlier messages sent along
  (default 10 from the last 12 hours),
  streaming, timeout, *Think first* (sends `reasoning_effort: "high"`; nothing is sent
  when off) and a *thorough agent*: another Better Assist agent that the chat's
  "Thorough" button switches to (for example a larger model that thinks first).
* Per agent, editable texts: the persona and the answer style for chat and for voice.
  They ship in English and are shown in the form, so you can translate or change them;
  *Restore the shipped texts* puts them back. Texts you did not change follow updates.
  The rules for tools, privacy and confirmations are fixed English text and always
  added; the agent answers in the user's language (or Home Assistant's).

### Actions

| Action | What it does |
|---|---|
| `better_assist.decide` | Reject a change the assistant proposed, or prepare it for saving: the response carries the request (`save`) that the administrator's browser sends to Home Assistant's config API (administrators only) |
| `better_assist.saved` | Finish a change after the browser saved it through Home Assistant's config API (administrators only) |
| `better_assist.undo` | Prepare restoring the configuration before an applied proposal, saved the same way (24 hours, administrators only) |
| `better_assist.draft` | View, activate or discard a drafted automation or scene (administrators only) |
| `better_assist.confirm` | Answer a question before acting (only the person who was asked, 60 seconds) |
| `better_assist.undo_last` | Bring the devices last switched in a conversation back to their earlier state |
| `better_assist.admin_mode` | Switch your admin tools on or off (only with that option) |

Fields and examples: *Developer tools → Actions*, and [docs/chat-cards.md](docs/chat-cards.md).

### Toolbox for other agents

The same tools are registered as the LLM API **Better Assist**. Select it in any
conversation agent (OpenAI, Anthropic, Ollama, …) instead of or next to *Assist*. The
same labels, roles and questions apply.

| Tool | Purpose |
| --- | --- |
| `get_state` | Overview by area, one area, given entities, or a search |
| `control` | Switch, set, open, close, play, … |
| `analyze` | Key figures (min/max with time, mean, consumption per day), the energy dashboard, or "why did this happen?" |
| `weather` | Summary, hourly or daily forecast |
| `lists` | Read, add, complete, remove (released lists only) |
| `media` | Search and play music |
| `watch` | "Tell me when …": proposes a one-shot automation (active after approval) |
| `remember_for_later` | Add a task to a to-do list (admins) |
| `show` | Cards for chat screens |
| `get_config`, `diagnose`, `propose_change` | Admin tools |
| `request_access` | Ask for access instead of guessing (a card for the user or an administrator) |
| `offer_choices` | Up to four answers to tap (action, draft or reply) |

## Privacy and security

* **Labels are the only door.** The model never sees an entity without a label. Values
  of *display only* entities never reach it; cards are rendered locally.
* **Checked in code, not in the prompt.** Roles, labels and question rules are checked
  on every tool call, also when another agent uses the toolbox.
* **The model cannot widen its own access.** Only an administrator can release an
  entity, with a deliberate tap. Every release is logged.
* **Outside text is data.** To-do items, log and logbook lines, free-text states (media
  titles, notifications) and web results are passed in marked blocks, without control
  characters and with length limits. After reading them, actions need a yes.
* **Cards from an allowlist.** Custom cards may only use allowed types, no actions,
  links, templates or scripts, and only allowed entities.
* **Hidden stays hidden.** Entities the model may not read appear as `hidden.xxxxxxxx`
  in configurations, diffs and logs.
* **Your data stays in Home Assistant.** Chat history, preferences and activity
  are stored in Home Assistant's own storage. Only the message and its context
  go to the model server you configured.
* **Diagnostics** redact the API key.

Threat model, known limits and how to report a problem: [SECURITY.md](SECURITY.md).

## FAQ

**Which models work?** Any model behind an OpenAI-compatible API. The action block
needs a model that follows instructions well; smaller local models may do better with
native tool calls.

**How fast is it?** Usually one model request per message. Simple commands are handled
by Home Assistant before the model is asked.

**Does the assistant think before acting?** Only if you switch *Think first* on for an
agent; then it sends `reasoning_effort: "high"` (models without reasoning ignore it or
the server may reject it). The activity record shows what it looked at, which tools it
used, how long each step took and what it cost.

**Can it lock my door?** No. Locks and alarm panels are never read or operated, whatever
their labels say. With *display only* they can be shown as a card.

**Why can't it see my new automation?** New items get no privacy label. Add one, or set
labels for new items in the options.

**Which languages?** The fixed instructions are English; the model answers in the
user's language. Persona and answer style can be translated per agent.

**How do I remove it?** Delete the integration entry, remove it in HACS and restart.
Labels created by the setup stay; delete them under *Settings → Labels*.

## Known limitations

* Configuration editing covers automations, scripts and scenes from the UI files, not
  dashboards or helpers.
* Entities are matched by their own labels; device and area labels are not inherited.
* Questions before acting and "undo that" work per conversation and are forgotten after
  a restart of Home Assistant.

## For developers

* Chat card interface (websocket commands, services, events, formats):
  [docs/chat-cards.md](docs/chat-cards.md)
* Changes: [CHANGELOG.md](CHANGELOG.md)

```bash
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python pytest-homeassistant-custom-component hassil home-assistant-intents gazetteer-matcher SQLAlchemy fnv-hash-fast psutil-home-assistant ruff
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

## License

[MIT](LICENSE)
