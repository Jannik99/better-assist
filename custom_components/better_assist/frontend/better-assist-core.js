// Better Assist: shared drawing code for the chat page and the dashboard card.
// Only draws; history, questions and activity are handled by the integration.
// Styling uses Home Assistant theme variables only.

export const DOMAIN = "better_assist";

// English defaults; the integration sends translated texts (better_assist/ui).
export const DEFAULT_TEXTS = {
  title: "Assistant",
  placeholder: "Ask anything…",
  send: "Send",
  mic: "Speak",
  stop_mic: "Stop listening",
  new_chat: "New topic",
  history: "History",
  menu: "Menu",
  preferences: "Preferences",
  preferences_hint:
    "The assistant follows these in every answer. It never saves them itself.",
  add: "Add",
  save: "Save",
  delete: "Delete",
  close: "Close",
  cancel: "Cancel",
  run: "Run",
  confirm_title: "Confirm before running",
  expired: "The question expired.",
  approved: "Done",
  rejected: "Cancelled",
  activity: "Activity",
  request: "request",
  requests: "requests",
  estimated: "estimated",
  entities: "entities",
  step_context: "Read the home",
  step_request: "Asked the model",
  step_tool: "Used a tool",
  step_local: "Answered locally",
  step_check: "Claim without a lookup",
  step_access: "Asked for access",
  req_allow: "Allow",
  req_always: "Always share",
  req_always_hint: "Changes the label, applies to everyone",
  req_no: "No",
  req_ask: "Ask an admin",
  req_no_access: "I don't have access to that",
  req_denied: "Declined",
  req_asked: "Administrator asked",
  req_reading: "Allowed for this conversation · reading",
  step_confirm: "Waiting for a yes",
  choice_chosen: "Chosen",
  choice_expired: "No longer open",
  choice_other: "Something else …",
  choice_proposed: "Draft created; approve it under Better Assist proposals.",
  proposal: "Proposal",
  proposal_approve: "Approve",
  proposal_reject: "Reject",
  proposal_undo: "Undo",
  proposal_view: "View draft",
  proposal_open: "Open in the editor",
  proposal_activate: "Activate",
  proposal_discard: "Discard",
  proposal_pending: "Waiting for your decision",
  proposal_applied: "Applied",
  proposal_rejected: "Rejected",
  proposal_undone: "Undone",
  proposal_failed: "Failed",
  proposal_expired: "Expired",
  proposal_undo_until: "Undo possible until {time}",
  no_access: "No access",
  ask_admin: "Ask an administrator to release it.",
  release_once: "Only this time",
  release_permanent: "Permanently",
  remember: "Remember?",
  remembered: "Remembered",
  empty: "How can I help?",
  no_conversations: "No conversations yet",
  error: "Something went wrong.",
  thinking: "Thinking…",
  open_chat: "Open chat",
  delete_chat: "Delete this chat",
  reason_outside_text: "Text from outside was read",
  reason_domain: "Sensitive device",
  reason_garage: "Garage door or gate",
  reason_label: "Marked to ask first",
  reason_temperature: "High temperature",
  reason_many: "Many devices at once",
  card_not_found: "Card type not found: {type}",
};

let uiCache = null;

/** Settings and translated texts (cached per page load). */
export async function loadUi(hass) {
  if (!uiCache) {
    uiCache = hass
      .callWS({ type: `${DOMAIN}/ui`, language: hass.language })
      .then((ui) => ({ ...ui, texts: { ...DEFAULT_TEXTS, ...(ui.texts || {}) } }))
      .catch(() => ({ view: "builtin", agents: [], texts: { ...DEFAULT_TEXTS } }));
  }
  return uiCache;
}

export const api = {
  send: (hass, text, conversationId, agentId, historyId, newTopic) =>
    hass.callWS({
      type: `${DOMAIN}/chat/send`,
      text,
      ...(newTopic ? { new_topic: true } : {}),
      ...(conversationId ? { conversation_id: conversationId } : {}),
      ...(historyId ? { history_id: historyId } : {}),
      ...(agentId ? { agent_id: agentId } : {}),
      language: hass.language,
    }),
  history: (hass) => hass.callWS({ type: `${DOMAIN}/history/list` }),
  conversation: (hass, id) =>
    hass.callWS({ type: `${DOMAIN}/history/get`, conversation_id: id }),
  deleteConversation: (hass, id) =>
    hass.callWS({ type: `${DOMAIN}/history/delete`, conversation_id: id }),
  activity: (hass, id) =>
    hass.callWS({ type: `${DOMAIN}/activity`, conversation_id: id }),
  preferences: (hass) => hass.callWS({ type: `${DOMAIN}/preferences/list` }),
  addPreference: (hass, text) =>
    hass.callWS({ type: `${DOMAIN}/preferences/add`, text }),
  updatePreference: (hass, id, text) =>
    hass.callWS({ type: `${DOMAIN}/preferences/update`, preference_id: id, text }),
  deletePreference: (hass, id) =>
    hass.callWS({ type: `${DOMAIN}/preferences/delete`, preference_id: id }),
  confirm: (hass, id, approve) =>
    hass.callWS({
      type: "call_service",
      domain: DOMAIN,
      service: "confirm",
      service_data: { confirmation_id: id, approve },
      return_response: true,
    }),
  decide: (hass, requestId, decision) =>
    hass.callWS({ type: "better_assist/access/decide", request_id: requestId, decision }),
  ask: (hass, requestId) => hass.callWS({ type: "better_assist/access/ask", request_id: requestId }),
  choose: (hass, choiceId, optionId) =>
    hass.callWS({ type: `${DOMAIN}/choices/choose`, choice_id: choiceId, option_id: optionId }),
  proposal: (hass, service, data) =>
    hass
      .callWS({
        type: "call_service",
        domain: DOMAIN,
        service,
        service_data: data,
        return_response: true,
      })
      .then((result) => (result.response || result).proposal),
  release: (hass, entityId, level, scope) =>
    hass.callWS({ type: `${DOMAIN}/access/set`, entity_id: entityId, level, scope }),
};

export const BASE_STYLE = `
  :host { color: var(--primary-text-color); font-family: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, sans-serif)); }
  .messages { display: flex; flex-direction: column; gap: 8px; }
  .answer { display: flex; flex-direction: column; gap: 8px; }
  .md ha-markdown { display: block; }
  .md table { border-collapse: collapse; }
  .md td, .md th { padding: 2px 8px 2px 0; text-align: left; }
  .md ha-markdown strong { color: var(--primary-color); }
  .bubble { max-width: 85%; padding: 8px 12px; border-radius: 15px; line-height: 1.4;
    white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--ha-font-size-m, 14px); }
  .user { align-self: flex-end; background: var(--primary-color);
    color: var(--text-primary-color, #fff); border-bottom-right-radius: 4px; }
  .assistant { align-self: flex-start; background: var(--secondary-background-color);
    border-bottom-left-radius: 4px; }
  .thinking { opacity: 0.7; font-style: italic; }
  .error { color: var(--error-color); }
  .event { align-self: center; color: var(--secondary-text-color);
    font-size: var(--ha-font-size-s, 12px); padding: 2px 8px; }
  .cards { display: flex; flex-direction: column; gap: 8px; align-self: stretch; }
  .panel-box { border: 1px solid var(--divider-color); border-radius: var(--ha-card-border-radius, 12px);
    background: var(--card-background-color); padding: 12px; }
  .panel-box h3 { margin: 0 0 6px; font-size: var(--ha-font-size-m, 14px); font-weight: 500; }
  .muted { color: var(--secondary-text-color); font-size: var(--ha-font-size-s, 12px); }
  .actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px; flex-wrap: wrap; }
  button.text { background: none; border: none; color: var(--primary-color); cursor: pointer;
    font: inherit; font-weight: 500; padding: 6px 10px; border-radius: 6px; text-transform: none; }
  button.text:hover { background: var(--secondary-background-color); }
  button.text.danger { color: var(--error-color); }
  button.icon { background: none; border: none; cursor: pointer; color: var(--primary-text-color);
    width: 40px; height: 40px; border-radius: 50%; display: inline-flex; align-items: center;
    justify-content: center; padding: 0; }
  button.icon:hover { background: var(--secondary-background-color); }
  button.icon[disabled] { opacity: 0.4; cursor: default; }
  button.icon.active { color: var(--primary-color); }
  .chip { display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--divider-color);
    border-radius: 16px; padding: 4px 12px; cursor: pointer; background: var(--card-background-color);
    color: var(--primary-text-color); font: inherit; font-size: var(--ha-font-size-s, 12px); }
  details.activity { align-self: flex-start; color: var(--secondary-text-color);
    font-size: var(--ha-font-size-s, 12px); }
  details.activity summary { cursor: pointer; }
  details.activity ul { margin: 4px 0 0; padding-left: 18px; }
  .inputbar { display: flex; align-items: flex-end; gap: 4px; border: 1px solid var(--divider-color);
    border-radius: 24px; padding: 4px 4px 4px 16px; background: var(--card-background-color); }
  .inputbar textarea { flex: 1; border: none; outline: none; resize: none; background: transparent;
    color: var(--primary-text-color); font: inherit; font-size: var(--ha-font-size-m, 14px);
    max-height: 120px; padding: 10px 0; line-height: 20px; }
  svg { width: 24px; height: 24px; fill: currentColor; }
`;

export const ICONS = {
  send: "M2,21L23,12L2,3V10L17,12L2,14V21Z",
  mic: "M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z",
  history: "M13.5,8H12V13L16.28,15.54L17,14.33L13.5,12.25V8M13,3A9,9 0 0,0 4,12H1L4.96,16.03L9,12H6A7,7 0 0,1 13,5A7,7 0 0,1 20,12A7,7 0 0,1 13,19C11.07,19 9.32,18.21 8.06,16.94L6.64,18.36C8.27,20 10.5,21 13,21A9,9 0 0,0 22,12A9,9 0 0,0 13,3",
  dots: "M12,16A2,2 0 0,1 14,18A2,2 0 0,1 12,20A2,2 0 0,1 10,18A2,2 0 0,1 12,16M12,10A2,2 0 0,1 14,12A2,2 0 0,1 12,14A2,2 0 0,1 10,12A2,2 0 0,1 12,10M12,4A2,2 0 0,1 14,6A2,2 0 0,1 12,8A2,2 0 0,1 10,6A2,2 0 0,1 12,4Z",
  menu: "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
  close: "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
  plus: "M19,13H13V19H11V13H5V11H11V5H13V11H19V13Z",
  thorough: "M12,2A7,7 0 0,1 19,9C19,11.38 17.81,13.47 16,14.74V17A1,1 0 0,1 15,18H9A1,1 0 0,1 8,17V14.74C6.19,13.47 5,11.38 5,9A7,7 0 0,1 12,2M9,21V20H15V21A1,1 0 0,1 14,22H10A1,1 0 0,1 9,21M12,4A5,5 0 0,0 7,9C7,11.05 8.23,12.81 10,13.58V16H14V13.58C15.77,12.81 17,11.05 17,9A5,5 0 0,0 12,4Z",
};

/**
 * Model text may not load images: a picture URL could carry data to another site.
 * Every "<" is escaped (no HTML at all, so no <img>, however nested) and every "![" is
 * broken up (no inline or reference-style Markdown image). Links stay links: they only
 * load when tapped.
 */
export const noImages = (text) => String(text || "").replace(/</g, "&lt;").replace(/!\[/g, "!\\[");

export const svg = (path) =>
  `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"></path></svg>`;

export const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (key === "html") {
      node.innerHTML = value; // only for our own static icons
    } else {
      node.setAttribute(key, value === true ? "" : value);
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
};

const format = (text, values) =>
  String(text).replace(/\{(\w+)\}/g, (_, key) => (key in values ? values[key] : `{${key}}`));

/** Home Assistant card configurations for one "show" entry. */
export function cardConfigs(show) {
  const ids = show.entity_ids || [];
  const title = show.title;
  switch (show.kind) {
    case "card":
      return show.card ? [show.card] : [];
    case "history":
      return [{ type: "history-graph", entities: ids, hours_to_show: show.hours || 24, title }];
    case "statistics":
      return [
        {
          type: "statistics-graph",
          entities: ids,
          period: show.period || "day",
          stat_types: show.stat_types || ["mean", "min", "max"],
          chart_type: show.chart === "bar" ? "bar" : "line",
          days_to_show: show.days || 7,
          title,
        },
      ];
    case "gauge":
      return ids.map((entity) => ({ type: "gauge", entity }));
    case "list":
      return [{ type: "entities", entities: ids, title }];
    case "forecast":
      return ids.map((entity) => ({
        type: "weather-forecast",
        entity,
        show_forecast: true,
        forecast_type: show.forecast || "daily",
      }));
    case "calendar":
      return [{ type: "calendar", entities: ids, initial_view: "list", title }];
    case "map":
      return [{ type: "map", entities: ids, hours_to_show: show.hours || 0, title }];
    case "state":
    default:
      return ids.map((entity) => ({ type: "tile", entity }));
  }
}

let helpersPromise = null;
const helpers = () => {
  if (!helpersPromise) helpersPromise = window.loadCardHelpers();
  return helpersPromise;
};

/** A Home Assistant card element (standard or custom type). */
export async function createCard(hass, config) {
  const help = await helpers();
  const card = help.createCardElement(config);
  card.hass = hass;
  return card;
}

/** Draws messages, cards, questions and activity. */
export class ChatRenderer {
  constructor(host, options = {}) {
    this.host = host;
    this.options = options;
    this.cards = new Set();
  }

  get hass() {
    return this.host.hass;
  }

  get texts() {
    return this.host.texts || DEFAULT_TEXTS;
  }

  setHass(hass) {
    for (const card of this.cards) card.hass = hass;
  }

  clearCards() {
    this.cards.clear();
  }

  /** Markdown subset (bold, lists, tables) through Home Assistant's own renderer. */
  markdown(text, cls = "bubble assistant") {
    if (!customElements.get("ha-markdown")) return el("div", { class: cls }, text);
    const md = document.createElement("ha-markdown");
    md.breaks = true;
    md.content = noImages(text);
    return el("div", { class: `${cls} md` }, md);
  }

  /** One answer: text and cards in the order of its parts (older answers: text, cards). */
  async answer(result, { confirm = true } = {}) {
    const box = el("div", { class: "answer" });
    const cards = result.cards || [];
    if (!result.parts?.length) {
      box.append(this.markdown(result.text || ""));
      if (cards.length) box.append(await this.cardsFor(cards));
      if (confirm && result.confirm) box.append(this.confirm(result.confirm));
    } else {
      for (const part of result.parts) {
        if (part.type === "text") box.append(this.markdown(part.text));
        else if (part.confirm) {
          if (confirm && result.confirm) box.append(this.confirm(result.confirm));
        } else if (cards[part.card]) box.append(await this.cardsFor([cards[part.card]]));
      }
    }
    // Status lines of the turn (e.g. a card that could not be shown).
    for (const event of result.events || []) box.append(this.bubble("event", event.text));
    return box;
  }

  bubble(role, text) {
    if (role === "event") return el("div", { class: "event" }, text);
    return el("div", { class: `bubble ${role}` }, text);
  }

  async cardsFor(shows) {
    const box = el("div", { class: "cards" });
    for (const show of shows || []) {
      if (show.kind === "access") {
        box.append(this.access(show));
        continue;
      }
      if (show.kind === "remember") {
        box.append(this.remember(show));
        continue;
      }
      if (show.kind === "access_request") {
        box.append(this.accessRequest(show));
        continue;
      }
      if (show.kind === "automation") {
        box.append(this.markdown(show.markdown || "", "panel-box"));
        continue;
      }
      if (show.kind === "choices") {
        box.append(this.choices(show));
        continue;
      }
      if (show.kind === "proposal") {
        box.append(this.proposal(show));
        continue;
      }
      let failed = false;
      for (const config of show.configs || cardConfigs(show)) {
        try {
          const card = await createCard(this.hass, config);
          this.cards.add(card);
          box.append(card);
          if (card.localName === "hui-error-card") failed = true;
        } catch (err) {
          failed = true;
        }
      }
      // A card that cannot be drawn: its short text instead.
      if (failed && show.speech) box.append(el("div", { class: "muted" }, show.speech));
    }
    return box;
  }

  access(show) {
    const t = this.texts;
    const box = el("div", { class: "panel-box" });
    const items = show.access || (show.entity_ids || []).map((entity_id) => ({ entity_id }));
    for (const item of items) {
      const state = this.hass.states[item.entity_id];
      const name = state?.attributes?.friendly_name || item.entity_id;
      box.append(el("h3", {}, `${t.no_access}: ${name}`));
      if (!this.host.isAdmin) {
        box.append(el("div", { class: "muted" }, t.ask_admin));
        continue;
      }
      const level = item.needed || show.level || "full";
      const status = el("div", { class: "muted" });
      const release = (scope) => async () => {
        try {
          await api.release(this.hass, item.entity_id, level, scope);
          status.textContent = t.approved;
        } catch (err) {
          status.textContent = err.message || t.error;
        }
      };
      box.append(
        el(
          "div",
          { class: "actions" },
          el("button", { class: "text", onclick: release("once") }, t.release_once),
          el("button", { class: "text", onclick: release("permanent") }, t.release_permanent),
        ),
        status,
      );
    }
    return box;
  }

  /** "May I read this?": administrators decide here, others ask an administrator. */
  accessRequest(show) {
    const t = this.texts;
    const box = el("div", { class: "panel-box" });
    box.append(el("h3", {}, show.admin ? show.title : t.req_no_access));
    box.append(el("div", {}, show.what || ""));
    if (show.why) box.append(el("div", { class: "muted" }, show.why));
    const status = el("div", { class: "muted" });
    const after = el("div");
    const buttons = el("div", { class: "actions" });
    const done = (text) => {
      buttons.remove();
      status.textContent = text;
    };
    const decide = (decision) => async () => {
      try {
        const result = await api.decide(this.hass, show.request_id, decision);
        if (decision === "deny") return done(t.req_denied);
        done(t.req_reading);
        const answer = result.answer;
        if (!answer) return;
        after.append(await this.answer(answer));
        const details = this.activity(answer.activity);
        if (details) after.append(details);
      } catch (err) {
        status.textContent = err.message || t.error;
      }
    };
    if (show.status && !["pending", "asked"].includes(show.status)) {
      status.textContent = show.status === "denied" ? t.req_denied : t.req_reading;
    } else if (show.admin) {
      buttons.append(el("button", { class: "text", onclick: decide("allow") }, t.req_allow));
      if (show.permanent) {
        buttons.append(
          el("button", { class: "text", title: t.req_always_hint, onclick: decide("always") }, t.req_always),
        );
      }
      buttons.append(el("button", { class: "text", onclick: decide("deny") }, t.req_no));
    } else if (show.status === "asked") {
      status.textContent = t.req_asked;
    } else {
      buttons.append(
        el("button", {
          class: "text",
          onclick: async () => {
            try {
              await api.ask(this.hass, show.request_id);
              done(t.req_asked);
            } catch (err) {
              status.textContent = err.message || t.error;
            }
          },
        }, t.req_ask),
      );
    }
    box.append(buttons, status, after);
    return box;
  }

  /** Answer options: a tap runs the action, creates the draft or sends the label. */
  choices(show) {
    const t = this.texts;
    const box = el("div", { class: "panel-box" });
    if (show.question) box.append(el("h3", {}, show.question));
    const status = el("div", { class: "muted" });
    const after = el("div");
    const buttons = el("div", { class: "actions" });
    const label = (id) => (show.options || []).find((option) => option.id === id)?.label || "";
    const choose = (option) => async () => {
      buttons.querySelectorAll("button").forEach((button) => (button.disabled = true));
      try {
        const result = await api.choose(this.hass, show.choice_id, option.id);
        buttons.remove();
        if (result.kind === "reply") {
          status.remove();
          after.append(this.bubble("user", option.label));
          const answer = result.answer || {};
          after.append(await this.answer(answer));
          const details = this.activity(answer.activity);
          if (details) after.append(details);
          return;
        }
        status.textContent = result.text || `${t.choice_chosen}: ${option.label}`;
        if (result.confirm) after.append(this.confirm(result.confirm));
        if (result.proposal) after.append(el("div", { class: "muted" }, t.choice_proposed));
      } catch (err) {
        buttons.querySelectorAll("button").forEach((button) => (button.disabled = false));
        status.textContent = err.message || t.error;
      }
    };
    if (show.status === "chosen") {
      status.textContent = `${t.choice_chosen}: ${label(show.chosen)}`;
    } else if (show.status === "expired") {
      status.textContent = t.choice_expired;
    } else {
      for (const option of show.options || []) {
        buttons.append(el("button", { class: "text", onclick: choose(option) }, option.label));
      }
      if (show.allow_free_text !== false) {
        buttons.append(
          el("button", {
            class: "text",
            onclick: () => this.host.focusInput?.(),
          }, t.choice_other),
        );
      }
    }
    box.append(buttons, status, after);
    return box;
  }

  /** A change proposal: the tap here is the approval (applied changes can be undone for 24 h). */
  proposal(show) {
    const t = this.texts;
    const box = el("div", { class: "panel-box" });
    const draw = (proposal) => {
      box.replaceChildren();
      box.append(el("h3", {}, `${t.proposal}: ${proposal.title || proposal.entity_id || ""}`));
      if (proposal.reason) box.append(el("div", {}, proposal.reason));
      const summary = proposal.summary;
      if (summary && typeof summary === "object") {
        for (const key of ["when", "only_if", "then"]) {
          if (summary[key]) {
            box.append(el("div", { class: "muted" }, `${t[key] || key}: ${summary[key]}`));
          }
        }
      } else if (summary) {
        box.append(el("div", { class: "muted" }, String(summary)));
      }
      for (const warning of proposal.warnings || []) {
        box.append(el("div", { class: "muted" }, `⚠ ${warning}`));
      }
      if (proposal.diff) {
        box.append(
          el("details", {}, el("summary", {}, proposal.action || ""), el("pre", {}, proposal.diff)),
        );
      }
      const status = el("div", { class: "muted" });
      const buttons = el("div", { class: "actions" });
      const run = (service, data) => async () => {
        buttons.querySelectorAll("button").forEach((button) => (button.disabled = true));
        try {
          const id = proposal.id || show.proposal_id;
          let next = await api.proposal(this.hass, service, { proposal_id: id, ...data });
          if (next?.save) {
            // Better Assist writes no files: this admin's browser saves through Home
            // Assistant's own config API (like the automation editor), then reports back.
            const { method, path, data: body } = next.save;
            await this.hass.callApi(method === "delete" ? "DELETE" : "POST", path, body || undefined);
            next = await api.proposal(this.hass, "saved", { proposal_id: id });
          }
          draw(next || proposal);
        } catch (err) {
          buttons.querySelectorAll("button").forEach((button) => (button.disabled = false));
          status.textContent = err.message || t.error;
        }
      };
      const button = (label, onclick) => el("button", { class: "text", onclick }, label);
      const undoUntil = proposal.undo_until ? new Date(proposal.undo_until) : null;
      if (proposal.status === "pending") {
        status.textContent = t.proposal_pending;
        const draft = proposal.kind === "automation" && proposal.action === "create";
        if (draft) {
          if (proposal.draft?.url) {
            buttons.append(
              el("a", { class: "text", href: proposal.draft.url, target: "_top" }, t.proposal_open),
            );
          } else {
            buttons.append(button(t.proposal_view, run("draft", { action: "view" })));
          }
          buttons.append(
            button(t.proposal_discard, run("draft", { action: "discard" })),
            button(t.proposal_activate, run("draft", { action: "activate" })),
          );
        } else {
          buttons.append(
            button(t.proposal_reject, run("decide", { approve: false })),
            button(t.proposal_approve, run("decide", { approve: true })),
          );
        }
      } else {
        status.textContent = t[`proposal_${proposal.status}`] || proposal.status || "";
        if (proposal.error) status.textContent += ` · ${proposal.error}`;
        if (proposal.status === "applied" && undoUntil && undoUntil > new Date()) {
          status.textContent += ` · ${t.proposal_undo_until.replace(
            "{time}",
            undoUntil.toLocaleString(this.hass.language, { dateStyle: "short", timeStyle: "short" }),
          )}`;
          buttons.append(button(t.proposal_undo, run("undo", {})));
        }
      }
      box.append(status);
      if (buttons.childElementCount) box.append(buttons);
    };
    draw({ id: show.proposal_id, ...(show.proposal || {}) });
    return box;
  }

  remember(show) {
    const t = this.texts;
    const chip = el("button", { class: "chip" }, `${t.remember} ${show.text}`);
    chip.addEventListener("click", async () => {
      try {
        await api.addPreference(this.hass, show.text);
        chip.textContent = `${t.remembered}: ${show.text}`;
        chip.disabled = true;
      } catch (err) {
        chip.textContent = err.message || t.error;
      }
    });
    return el("div", {}, chip);
  }

  confirm(confirm, onDone) {
    const t = this.texts;
    const box = el("div", { class: "panel-box" });
    box.append(el("h3", {}, t.confirm_title));
    box.append(el("div", {}, confirm.title));
    const reasons = (confirm.reasons || []).map((reason) => {
      const key = `reason_${reason.split(":")[0]}`;
      return t[key] || reason;
    });
    if (reasons.length) box.append(el("div", { class: "muted" }, reasons.join(" · ")));
    const status = el("div", { class: "muted" });
    const buttons = el("div", { class: "actions" });
    const answer = (approve) => async () => {
      buttons.remove();
      try {
        await api.confirm(this.hass, confirm.id, approve);
        status.textContent = approve ? t.approved : t.rejected;
      } catch (err) {
        status.textContent = err.message || t.expired;
      }
      onDone?.();
    };
    if (confirm.status && confirm.status !== "pending") {
      status.textContent = confirm.status === "approved" ? t.approved : t.rejected;
    } else {
      buttons.append(
        el("button", { class: "text", onclick: answer(false) }, t.cancel),
        el("button", { class: "text", onclick: answer(true) }, t.run),
      );
      box.append(buttons);
    }
    box.append(status);
    return box;
  }

  activity(record) {
    if (!record) return null;
    const t = this.texts;
    const cost = record.cost || {};
    const requests = cost.requests || 0;
    const seconds = ((record.duration_ms || 0) / 1000).toFixed(1);
    const summary = `${t.activity} · ${requests} ${requests === 1 ? t.request : t.requests} · ${seconds} s`;
    const list = el("ul");
    for (const step of record.steps || []) {
      const label = t[`step_${step.kind}`] || step.kind;
      const parts = [label];
      if (step.tool) parts.push(step.tool);
      if (Array.isArray(step.entities) && step.entities.length) parts.push(step.entities.join(", "));
      if (typeof step.entities === "number") parts.push(`${step.entities} ${t.entities}`);
      if (step.cost) {
        parts.push(
          `${step.cost.tokens_in || 0} → ${step.cost.tokens_out || 0}` +
            (step.cost.estimated === false ? "" : ` (${t.estimated})`),
        );
      }
      parts.push(`${step.duration_ms || 0} ms`);
      list.append(el("li", {}, parts.join(" · ")));
    }
    return el("details", { class: "activity" }, el("summary", {}, summary), list);
  }
}

export { format };

/** Browser speech input where the browser offers it (otherwise no mic button). */
export function speechInput(lang, onText, onState) {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return null;
  let rec = null;
  return {
    toggle() {
      if (rec) {
        rec.stop();
        return;
      }
      rec = new Recognition();
      rec.lang = lang || navigator.language;
      rec.interimResults = false;
      rec.onresult = (event) => onText(event.results[0][0].transcript);
      rec.onend = () => {
        rec = null;
        onState(false);
      };
      rec.onerror = () => {
        rec = null;
        onState(false);
      };
      rec.start();
      onState(true);
    },
  };
}
