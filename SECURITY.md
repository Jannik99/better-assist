# Security

## Reporting a problem

Please report security problems **privately** through GitHub:
*Security → Report a vulnerability* in this repository
([direct link](https://github.com/Jannik99/better-assist/security/advisories/new)).
Do not open a public issue. Include the Better Assist and Home Assistant versions, the
answer format, and the steps or the message that triggers it. Remove personal data.

You get an answer within a week. Fixes go into the next release; the advisory is
published once a fixed version is out.

Supported: the latest release. Older versions get no fixes.

## Threat model

### What Better Assist protects

Better Assist lets a language model act in a Home Assistant home. It protects the home
from the **model**: from mistakes, and from text that tries to steer it (prompt
injection). It decides on the server, in Home Assistant, what the model may see and do.
The model, the model server and any chat card are not trusted.

It does **not** limit people. A Home Assistant user can already call actions on any
entity through the websocket API. Labels and roles decide what the assistant does for
a user, not what that user can do in Home Assistant itself.

### Actors

* **Users** of Home Assistant: administrators, users and the users you mark as guests.
* **The model and its server.** An admin sets the server URL and key. The model can
  answer anything; Better Assist checks everything it asks for.
* **Outside text**, which anyone may control: entity names, media titles, to-do items,
  logbook messages, notification texts, automation traces, web search results. The
  system log is never sent to the model.
* **Chat cards** (the built-in page, Pebble Cards or your own) only draw. They call the
  documented websocket commands with the user's own login.

### Controls

| Risk | Control |
|---|---|
| Model reads private data | Entities without a privacy label do not exist for the model. *Coarse only* hides attributes and history; *display only* allows a card without the state; *never* blocks everything. Checked in every tool on the server. A search returns only the number of matching entities the model may not use, never their names, IDs or areas. |
| Model switches locked or dangerous things | Every call is checked against role and label right before it runs, also for confirmations, undo and tapped answer options. Garage doors, many devices at once and high heating targets need a "yes" from the person who asked (60 seconds, once). Locks and alarm panels are never operated. |
| Prompt injection through outside text | Such text is passed as marked data with `<` and `>` escaped. Once it was read in a turn (to-do items, free-text states and attributes, logbook messages, trace errors, web search results), switching needs a "yes", and list changes, music and notes for later do not run in that turn at all (the user asks again in a new message). This cannot be switched off. Media titles are not part of the home overview. |
| Model changes the configuration | The model can only **propose**. Better Assist writes no configuration files: an administrator approves a proposal with its diff in a chat card, and their browser saves it through Home Assistant's own config API (the editor's lock and validation apply). The proposal is checked against the current configuration first; an undo is possible for 24 hours. New automations from a sentence are saved switched off. |
| Cards run code or leak data | Card types come from an allowlist (no custom cards by default). Templates (`{{ }}`, `[[[ ]]]`, `${}`), scripts, `iframe`/`webpage`, external and protocol-relative URLs and `<img>` are refused. Actions in cards must target released entities. Images in answer text are not loaded in the built-in chat: every `<` is escaped and every `![` is broken up before the Markdown is rendered. |
| Releases outlive their purpose | "For this conversation" ends with a new topic, after 12 hours at the latest, and applies only to the user it was given to. Answers that used it are not sent to the model again after it ends. "Always" sets a label (logged, undo for 24 hours). Only administrators can allow. |
| One user reads another's data | History, preferences, activity, answer options and access requests are bound to the logged-in user on the server. |
| Secrets leak | The API key is stored in the config entry and redacted in diagnostics, as are credentials inside the base URL and the user IDs of guests. Stores are private. |

### Known limits

* **Members are not checked.** A released scene, script or group may switch entities that
  are not released. Release such helpers only if everything in them may be switched.
* **Proposal texts are written by the model.** The *when / then* summary and the reason
  of a proposal come from the model. Read the diff before applying, especially for
  `device_id` actions, templates and called scripts.
* **Answer option labels are written by the model.** A tapped option runs with all the
  usual checks, but its label may not describe its action exactly.
* **Voice without a known user.** Confirmations and "undo that" in a conversation
  without a user can be answered by any request without a user in that conversation.
* **No rate limit** on proposals or access requests beyond the model's own requests.
* **Undo** brings devices back to the state before the assistant switched them, even if
  someone changed them since.
* **The model server sees everything the assistant may see.** With a cloud service, the
  released states and your messages leave the house.

## Hardening tips

* Release as little as possible; prefer *coarse only*.
* Keep guests at the lowest role.
* Keep *custom:\** out of the allowed card types unless you trust every installed
  custom card.
* Use *Proposing changes only after switching admin mode on* if administrators share
  devices.
