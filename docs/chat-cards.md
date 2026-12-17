# Better Assist for chat card developers

Everything a chat card needs uses standard Home Assistant APIs plus a few websocket
commands and services of Better Assist. None of the actions below sends a request to
the model: questions, decisions, undo, preferences, activity and drafts are handled
locally by the integration.

The conversation ID in all commands is Home Assistant's `conversation_id`.

## Build your own chat card

Better Assist's chat page can show any chat card instead of its own (option *Chat view*
→ *Own card*, then the card type, for example `custom:my-chat-card`). The page creates
the card with `loadCardHelpers().createCardElement(config)` and sets `hass`. The config
is:

```json
{"type": "custom:my-chat-card", "agent_id": "conversation.better_assist", "conversation_id": "…"}
```

`conversation_id` is only set when the page was opened for a conversation
(`/better-assist?conversation=<id>`). Everything else the card needs is below. The
integration keeps history, questions and activity; a card only draws.

### Send a message

`better_assist/chat/send {text, conversation_id?, history_id?, agent_id?, language?, new_topic?}`
sends one message, stores the user message and the answer in the user's chat history and
returns the result below.

Each user has one history (`history_id` is always `"verlauf"`; any other ID is mapped to
it). Home Assistant gives a conversation a new `conversation_id` once it has expired
(about five minutes without a message); this does not matter: the model sees the last
messages of the history (default 10 from the last 12 hours, set per agent), also after a
restart. Voice requests with a known user are stored in the same history
(`extra.via: "voice"`). `new_topic: true` first adds a status line "New topic"
(`extra.kind: "topic"`): the model sees nothing before it, and releases for the
conversation end. Opening a page without IDs is not a new topic.

```json
{
  "conversation_id": "…",
  "history_id": "…",
  "agent_id": "conversation.better_assist",
  "text": "The kitchen light is on.",
  "cards": [{"kind": "state", "entity_ids": ["light.kitchen"]}],
  "confirm": null,
  "done": [{"entity_id": "light.kitchen", "name": "Kitchen", "state": "on"}],
  "denied": [],
  "activity": {"version": 1, "steps": []},
  "sources": [],
  "proposals": [],
  "parts": [{"type": "text", "text": "The kitchen light is on.", "speech": "…"},
            {"type": "card", "card": 0, "speech": "Kitchen: on"}],
  "speech": "The kitchen light is on. Kitchen: on",
  "message": {"role": "assistant", "text": "…", "cards": [], "parts": [], "extra": {"turn_id": "…"}}
}
```

`text` is Markdown (see *Answer parts*); `speech` is the whole answer as plain text.

`cards` uses the `show` format below; `confirm` the format of *Questions before
acting*; `activity` the format of *Activity*; `sources` repeats `activity.sources` (web
search sources, see *Activity*). Without `agent_id` the first Better Assist
agent answers. Other conversation agents work too; then `cards`, `confirm` and
`activity` are only filled if they use the Better Assist tools.

### Settings and texts

`better_assist/ui {language?}` returns `{view, card, agents: [{agent_id, name, thinking,
thorough_agent}], is_admin, texts}`. `texts` holds the translated labels of the built-in
chat (English if the language is not translated); a card may use them or its own.

### Thorough button

An agent may name another Better Assist agent as its *thorough agent* (option per agent,
e.g. a larger model with *Think first* on). The everyday agent is the first one that is
no other agent's thorough agent. If it has a `thorough_agent`, show a toggle ("Thorough",
`texts.deep`, `deep_on`, `deep_off`): while it is on, send `chat/send` with
`agent_id: thorough_agent` and drop the old `conversation_id` (Home Assistant's short
conversation belongs to one agent); the history stays the same. Switch it off with a new
topic. Nothing else changes: any number of agents, any OpenAI-compatible server.

## Talking to the agent

* `assist_pipeline/run` (or `conversation/process`) with the Better Assist agent.
* `intent-progress` events carry `chat_log_delta`: `{"role": "assistant"}`,
  `{"content": "…"}` (streamed text), `{"tool_calls": [{"tool_name": "control",
  "tool_args": {"entity_id": "light.kitchen", "action": "on"}}]}` and
  `{"role": "tool_result", "tool_name": "control", "result": {"data": {"done":
  [{"entity_id": "light.kitchen", "name": "…", "state": "on"}], "denied": […]}}}`.

From the entity IDs in tool calls and results a card can show matching tiles locally.

## Answer parts

Chat screens (everything through `chat/send`) get a small Markdown subset: **bold** for
what matters most, lists, numbered lists and short tables. No headings, images, HTML or
links. Draw it with Home Assistant's `ha-markdown` (or your own renderer). Every other
channel (voice pipelines, the Home Assistant dialog, HomePod) gets plain text: the
prompt asks for it and Better Assist removes Markdown before it is spoken.

An answer is an ordered list of `parts`; text and cards may alternate:

* `{"type": "text", "text": "…Markdown…", "speech": "…plain…"}`
* `{"type": "card", "card": 0, "speech": "Kitchen: on"}`: `card` is the index in
  `cards`. At most 12 cards with values per answer; a grid or stack counts once (and
  holds at most 12 cards).
* `{"type": "interaction", "card": 3, "speech": "…"}` (answer options, access
  requests, release cards, "remember?") or `{"type": "interaction", "confirm": true}`
  (the question in `confirm`). Interactions come last.

Every card carries `configs`, a list of standard Home Assistant card configurations
built by Better Assist (`tile`, `glance`, `history-graph`, `statistics-graph`,
`logbook`, `weather-forecast`, `calendar`, `map`, `gauge`, `entities`), and `speech`,
a short plain text. Draw `configs` with the card helpers, or swap them for your own
cards by `kind`. `parts` and the cards are stored with the message in the history;
without `parts` (older answers) show the text, then the cards.

## Cards (`show`)

When an answer is about devices or values, the assistant adds a `show` result:

```json
{"show": [{"kind": "state", "entity_ids": ["sensor.living_room_temperature"]}]}
```

`kind` is one of `state` (several entities: one grid of tiles), `overview`, `history`,
`events`, `gauge`, `list`, `statistics`, `forecast`, `calendar`, `map`, `automation`,
`card`, `template`, `access` or `remember`. `template` is filled by Better Assist and
arrives as `card` with `template: "<name>"`. Optional keys: `title`, `hours`,
`chart` (`line` | `bar`), `period`, `stat_types`, `forecast`, `days`, `card`, `text`.

* For `card` the card shows the given configuration (Home Assistant cards and
  installed community cards, grids and stacks included). Better Assist checked it
  before, also inside grids and stacks:
  * only types allowed in the options (default: the common core cards and `custom:*`);
    never `iframe` or `webpage`; no templates, links, pictures or `card_mod`;
  * only entities that may be shown;
  * actions (`tap_action`, `hold_action`, `double_tap_action`, `icon_*_action`):
    `toggle`, `more-info`, `perform-action` (with `target.entity_id` of the same domain,
    or `homeassistant.*`) and `navigate` (paths inside Home Assistant). The entities of
    an action must be visible in the card, released for the assistant, never locked and
    of a domain the person's role may control. The tap is the person's confirmation and
    runs in the browser with their own rights; the assistant's own questions before
    acting do not apply to it.

  Keep the actions: they are why the card is there. Cards stay usable in the history.
* `remember` carries `text`: show a "Remember?" chip. A tap saves it as a preference
  (see below). The assistant never saves a preference itself.
* `automation` (administrators, or a configuration release in the conversation) is a
  profile of one automation, filled from its real configuration: `rows` (`[{label:
  "When" | "Only if" | "Then", text}]`), `markdown` (the same as a small table), `title`
  and `url` (its editor). Entities that are not shared are not named. It has no
  `configs`; draw `markdown` or `rows`.
* Values never go back to the model.

## No access: release card

If the user asks about an entity the assistant may not use, it adds
`{"kind": "access", "entity_ids": [...], "access": [{"entity_id", "level", "needed"}]}`.

* `better_assist/access/get {entity_id}`: name, area, current level, possible levels
  and the labels behind them (administrators); other users only get `{entity_id, name,
  admin: false}` and should see "ask an administrator".
* `better_assist/access/set {entity_id, level, scope: "once" | "permanent"}`
  (administrators only): ten minutes without changing a label, or set the label of that
  level. Logged; event `better_assist_access`.

The model and its tools can never change access.

## Access requests ("may I read this?")

Instead of guessing, the assistant asks with the tool `request_access {entity_id, what:
"state" | "history" | "config", why}`. If a read tool is refused anyway, Better Assist
adds the same card itself, whatever the model wrote. The model only learns that locked
things exist (counts, e.g. "12 automations not released"), never their names.

The card in `cards`:

```json
{"kind": "access_request", "request_id": "01J…", "entity_ids": ["automation.dwd"],
 "title": "Robin would like to read", "what": "the configuration of DWD warning",
 "why": "to see why it fires so often", "level": "full", "permanent": true,
 "admin": true, "status": "pending"}
```

* `admin: true` (the person is an administrator): buttons *Allow*, *Always share*
  (only if `permanent` is true; hint "changes the label, applies to everyone") and *No*.
* `admin: false`: "I don't have access to that" and *Ask an admin*.
* `status`: `pending`, `asked`, `allowed`, `always`, `denied` (cards in the history
  keep the status they had; ask `access/requests` for the current one).

Websocket:

* `better_assist/access/decide {request_id, decision: "allow" | "always" | "deny"}`.
  Only administrators allow; a person may decline their own request.
  * `allow`: allowed for this conversation only: until the next new topic, at most
    12 hours. Answers that used such a release (`extra.granted`) are no longer sent to
    the model once it has ended.
  * `always`: sets the privacy label of that level in the entity registry (for
    everyone), logged, returns `undo_id` (24 hours).
  * `deny`: a status line, and the model learns it with the next message. No model run.
  * For the administrator's own request, `allow` and `always` answer right away:
    Better Assist runs the read tool itself, gives the result to the model as a tool
    result and makes exactly one more model run. The result then has `answer` in the
    chat/send format. The history gets a status line ("Allowed for this conversation
    · Robin is reading") and the answer, **no user message**. Show the status line
    and the answer; do not send the question again.
* `better_assist/access/ask {request_id}` (the person themself): notifies the
  administrators: a push to their Home Assistant apps with *Allow (this time)* and
  *No*, else a persistent notification. Returns `{status: "asked", push}`; the chat
  gets the status line "Asked an administrator". When an administrator decides, the
  person's chat gets a status line ("Allowed by …" or "Declined: …"). The assistant
  answers with their next message. There is no *Always* from a push: more rights
  only come from the roles in the options.
* `better_assist/access/requests` → `{requests: [...]}` open requests (administrators:
  all, others: their own), for a list of open requests.
* `better_assist/access/undo {undo_id}` (administrators): undo *Always share*.

Status lines are history messages with `role: "event"` and
`extra: {kind: "access", request_id, status}`. Reload the history (or append the line
yourself) after a decision.

## Answer options ("offer_choices")

When a decision is really due, the model offers 2 to 4 options to tap. `show` then has
one card:

```json
{
  "kind": "choices",
  "choice_id": "01J…",
  "question": "Which light?",
  "options": [
    {"id": "o1", "label": "Hallway on", "kind": "action"},
    {"id": "o2", "label": "At 10 pm", "kind": "proposal"},
    {"id": "o3", "label": "Rather not", "kind": "reply"}
  ],
  "allow_free_text": true,
  "status": "open"
}
```

Labels have at most 40 characters. The card never carries what a tap does; that stays
in the integration. Draw the options as buttons and, with `allow_free_text`, a
*Something else …* button that only focuses the input (free text is a normal message).

* `better_assist/choices/choose {choice_id, option_id}` taps one option of one's own
  open choice:
  * `action` runs the prepared tool call (`control`, `lists`, `media`, `watch`,
    `remember_for_later`) here, with every check (role, labels, questions before
    acting, text from outside), without the model. Result
    `{kind: "action", text: "Chosen: …", done, denied, confirm}`; draw `confirm` as
    a question card.
  * `proposal` (administrators with `propose_change`) creates the proposal now and
    returns `{kind: "proposal", proposal: {…}}`: draw the usual draft card (see
    *Proposals and drafts*). Options not tapped leave no trace.
  * `reply` sends the label as the user's message, a normal turn:
    `{kind: "reply", answer: {…like chat/send…}}`. The history gets a user message with
    `extra: {kind: "choice", choice_id}`; draw it as a small user bubble.
* Errors: `not_found` (unknown, expired or someone else's), `not_open` (already tapped
  or expired).

Better Assist checks the options when they are offered: an action the user may not
run (tool, labels, role, invalid arguments) becomes `reply`, a proposal without
`propose_change` becomes `reply`, fewer than 2 valid options means no card (the answer
stays text). After a tap the card in the history gets `status: "chosen"` and
`chosen: "o1"`, plus a status line `extra: {kind: "choice", choice_id, option_id}`
(with `proposal_id` or `confirm_id`); the model gets "Chosen: …" as context with the
next message. Options nobody tapped get `status: "expired"` with the next message.

## Questions before acting

Some actions need a yes first (see *Questions before acting* in the README). The result
of `control` is then:

```json
{"done": [], "confirm": {
  "id": "…", "status": "pending", "title": "Front door: unlock",
  "actions": [{"entity_id": "lock.front_door", "name": "Front door", "action": "lock.unlock"}],
  "reasons": ["domain:lock"], "created": "2026-12-07T14:32:05+00:00", "seconds": 60}}
```

* `reasons`: `outside_text` (text from outside was read in this turn), `domain:<domain>`,
  `garage`, `label`, `temperature`, `many`.
* The agent replaces the model's text with a short question.
* Answer with a tap: service `better_assist.confirm {confirmation_id, approve}`. Only
  the user who was asked may answer; questions expire after 60 seconds. The response is
  `{confirmation, done, denied}`.
* A spoken "yes" or "no" is recognised locally.
* Event `better_assist_confirmation {confirmation_id, status}` with `pending`,
  `approved`, `rejected` or `expired`.

## Decisions in the history

Decisions (answered questions, drafts) are stored in the chat
history as `{"role": "event", "text": "<title>: <status>", "extra": {…}}`. Show them as
a status line. The model gets them as one short context line and does not propose the
same again.

## Undo

Service `better_assist.undo_last {conversation_id}` (own conversations) restores the
states before the last actions and returns `{title, done, denied}`. "Undo that" by
voice does the same.

## Chat history

`better_assist/history/list | get | save | append | delete` keeps each user's history in
Home Assistant. All IDs mean the one history: `save` with another ID only adds messages
newer than the last stored one; `delete` removes the history. Older stores with several
conversations are joined into one on load, a "New topic" line between them. Cards are stored as references (`kind`, `entity_ids`, period, options),
so reopened chats show the current state. Pictures only as small `data:image/…`
thumbnails (60 kB). `list` returns a `preview` per conversation. Limits are set in the
options.

## Preferences

Per user, at most 30 entries of 200 characters; control characters are removed.

* `better_assist/preferences/list` → `{preferences: [{id, text, created, …}], max, max_chars}`
* `better_assist/preferences/add {text}`
* `better_assist/preferences/update {preference_id, text}`
* `better_assist/preferences/delete {preference_id}`

## Activity

`better_assist/activity {conversation_id, limit?}` returns the records of an own
conversation, oldest first. One record per answer (format version 1):

```json
{
  "version": 1,
  "turn_id": "…",
  "conversation_id": "…",
  "time": "2026-12-07T14:32:05+00:00",
  "agent": "conversation.better_assist",
  "duration_ms": 3412,
  "cost": {"requests": 1, "tokens_in": 5400, "tokens_out": 80, "estimated": false},
  "steps": [
    {"kind": "context", "title": "Home context", "entities": 42, "duration_ms": 3,
     "detail": {"areas": ["Kitchen"], "display_only": 1, "preferences": 2}},
    {"kind": "request", "title": "Model request", "duration_ms": 2900,
     "cost": {"requests": 1, "tokens_in": 5400, "tokens_out": 80}},
    {"kind": "tool", "tool": "control", "title": "control",
     "entities": ["light.kitchen"], "duration_ms": 120, "error": false}
  ]
}
```

Step kinds: `context`, `request`, `tool`, `local` (answered without the model),
`confirm` (an action waits for a yes), `access` (an access request card was added),
`check` (the answer claimed a lookup in the home that no tool made; a note was added).

**Web search sources.** If the model server reports web search sources (for example
`lumo_sources` from a Lumo gateway), the record has `"sources": [{"title", "url", "domain"}]`: only
http/https, each URL once, at most 20, in the order given; `domain` without `www.`.
Other servers send none; then the key is missing. Grouping by domain is up to the
card. chat/send also returns them as `sources`. Titles are short English labels; cards translate
by kind and tool. Without usage data from the server, tokens are estimated and
`estimated` is true. Event `better_assist_activity` fires when a record is stored. The
option *Record activity* switches recording off. No reasoning is requested from the
model.

## Tasks for later ("tell me when …")

The tool `watch` proposes a normal automation (a proposal card): a state or
numeric_state trigger, a persistent notification or the action of `control`, and at the
end `automation.turn_off` on itself, so it runs once. It is active once an administrator
approves the card and is visible under Settings → Automations.

## Admin tools

* `better_assist/admin_mode {on?}` (administrators): `{admin_mode, admin_until}`;
  without `on` it only reads. Only needed with the option *Admin tools only after
  switching them on*. Service `better_assist.admin_mode {on}` does the same.
* `better_assist/proposals` returns pending and recent proposals with the real diff and
  the caller's `admin_mode`; `better_assist/log` returns the protocol.

## Proposals and drafts

`propose_change` results carry `{"proposal": {…}}` with `id`, `status`, `action`,
`title`, `reason`, `kind`, `diff` (hidden entities masked) and for new items:

* `summary`: `{when, only_if?, then}` in a few words;
* `warnings`: sensitive actions (locks, alarm panels, …);
* `entities`: lights of a scene, for a preview;
* `draft`: `{entity_id, created, url}`; `url` opens the automation editor;
* `adapted`: true if the user changed the draft in the editor.

`chat/send` turns every proposal of the turn into a card, built from the stored
proposal (also when the tool result itself went missing):

```json
{"kind": "proposal", "proposal_id": "3f2a…", "proposal": {"id": "…", "status": "pending", …}}
```

The tap on this card is the approval. The stored card follows the proposal's status
(`applied`, `rejected`, `undone`, `failed`, `expired`); the services below return
`{"proposal": {…}}` to redraw it. A proposal that failed and was not fixed in the same
turn gives a status line in `events` (and in the history):
`{"role": "event", "text": "No proposal was created: …", "extra": {"kind": "proposal_failed", "turn_id"}}`,
like `card_failed` for refused cards.

Buttons:

* Change, delete, restart: `better_assist.decide {proposal_id, approve}`, and
  `better_assist.undo {proposal_id}` for 24 hours.
* New automations: `better_assist.draft {proposal_id, action}` with
  * `activate`: create if needed and switch on (keeps changes made in the editor);
  * `view`: create switched off with the label *Better Assist draft*, then open
    `draft.url`;
  * `discard`: drop it; an automation that is switched on is never deleted.

**Saving.** Better Assist writes no configuration files. When a button needs a file
change (approve, undo, view, activate a draft that is off, discard a saved draft), the
service returns the proposal still `pending` (or `applied`, for undo) with a `save`
request:

```json
{"proposal": {"id": "…", "status": "pending", "save": {"method": "post", "path": "config/automation/config/1a2b…", "data": {…}}}}
```

Send it with the administrator's own login through Home Assistant's config API, like
the automation editor does (`hass.callApi("POST", save.path, save.data)`, or
`"DELETE"` without a body), then call `better_assist.saved {proposal_id}` and redraw
with the proposal it returns. Without `save`, the proposal is already finished.
*Settings → Repairs* can only reject a proposal.

The event `better_assist_proposal` fires on every change of a proposal. After seven
days a draft that is still off shows a notice under *Settings → Repairs*.
