// Better Assist bar: a simple dashboard card with an input bar and the last answer.
import {
  BASE_STYLE,
  ChatRenderer,
  DEFAULT_TEXTS,
  ICONS,
  api,
  el,
  loadUi,
  speechInput,
  svg,
} from "./better-assist-core.js";

const PANEL_PATH = "/better-assist";
const STORE_KEY = "better-assist-bar-conversation";
const HA_KEY = "better-assist-bar-ha-conversation";

const STYLE = `
  ${BASE_STYLE}
  ha-card { padding: 12px; display: flex; flex-direction: column; gap: 10px; }
  .answer { display: flex; flex-direction: column; gap: 8px; }
  .answer[hidden] { display: none; }
  .footer { display: flex; justify-content: flex-end; }
`;

class BetterAssistBar extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.renderer = new ChatRenderer(this);
    this.ui = null;
    this.busy = false;
  }

  static getConfigElement() {
    return document.createElement("better-assist-bar-editor");
  }

  static getStubConfig() {
    return { show_mic: true, answer: "expand" };
  }

  setConfig(config) {
    this.config = { show_mic: true, answer: "expand", ...config };
    if (this._hass) this.render();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    this.renderer.setHass(hass);
    if (first) {
      loadUi(hass).then((ui) => {
        this.ui = ui;
        this.render();
      });
    }
  }

  get hass() {
    return this._hass;
  }

  get texts() {
    return this.ui?.texts || DEFAULT_TEXTS;
  }

  focusInput() {
    this.input?.focus();
  }

  get isAdmin() {
    return Boolean(this.ui?.is_admin);
  }

  get agentId() {
    return this.config?.agent_id || this.ui?.agents?.[0]?.agent_id;
  }

  getCardSize() {
    return 2;
  }

  // Same conversation across reloads (per browser), no history in the card itself.
  get conversationId() {
    return this.config?.conversation_id || window.localStorage.getItem(STORE_KEY);
  }

  set conversationId(id) {
    if (id) window.localStorage.setItem(STORE_KEY, id);
  }

  render() {
    if (!this.config || !this.ui) return;
    const t = this.texts;
    this.shadowRoot.innerHTML = "";
    this.shadowRoot.append(el("style", {}, STYLE));
    this.input = el("textarea", {
      rows: 1,
      placeholder: this.config.placeholder || t.placeholder,
      "aria-label": this.config.placeholder || t.placeholder,
    });
    this.input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        this.send();
      }
    });
    const bar = el("div", { class: "inputbar" }, this.input);
    if (this.config.show_mic) {
      const speech = speechInput(this.hass.language, (text) => {
        this.input.value = text;
        this.send();
      }, (on) => mic.classList.toggle("active", on));
      const mic = el("button", {
        class: "icon",
        title: t.mic,
        "aria-label": t.mic,
        html: svg(ICONS.mic),
        onclick: () => speech?.toggle(),
      });
      if (speech) bar.append(mic);
    }
    bar.append(
      el("button", {
        class: "icon",
        title: t.send,
        "aria-label": t.send,
        html: svg(ICONS.send),
        onclick: () => this.send(),
      }),
    );
    this.answer = el("div", { class: "answer messages", hidden: true });
    const card = el("ha-card", {}, bar, this.answer);
    this.shadowRoot.append(card);
  }

  async send() {
    const text = this.input.value.trim();
    if (!text || this.busy) return;
    const t = this.texts;
    this.busy = true;
    this.input.value = "";
    // Without a chat page ("off" in the options) the answer always opens in the card.
    const hasPage = this.ui?.view !== "off";
    const toPage = hasPage && this.config.answer === "chat_page";
    this.answer.hidden = false;
    this.answer.innerHTML = "";
    this.renderer.clearCards();
    this.answer.append(this.renderer.bubble("user", text));
    const waiting = el("div", { class: "bubble assistant thinking" }, t.thinking);
    this.answer.append(waiting);
    try {
      const historyId = this.conversationId;
      const result = await api.send(
        this.hass, text, window.localStorage.getItem(HA_KEY) || historyId, this.agentId, historyId,
      );
      this.conversationId = result.history_id || result.conversation_id;
      if (result.conversation_id) window.localStorage.setItem(HA_KEY, result.conversation_id);
      const chatId = this.conversationId;
      if (toPage) {
        this.answer.hidden = true;
        this.answer.innerHTML = "";
        const url = `${PANEL_PATH}?conversation=${encodeURIComponent(chatId)}`;
        window.history.pushState(null, "", url);
        window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
        this.busy = false;
        return;
      }
      waiting.replaceWith(await this.renderer.answer(result));
      const details = this.renderer.activity(result.activity);
      if (details) this.answer.append(details);
      if (hasPage) this.answer.append(
        el(
          "div",
          { class: "footer" },
          el("button", {
            class: "text",
            onclick: () => {
              const url = `${PANEL_PATH}?conversation=${encodeURIComponent(chatId)}`;
              window.history.pushState(null, "", url);
              window.dispatchEvent(new CustomEvent("location-changed"));
            },
          }, t.open_chat),
        ),
      );
    } catch (err) {
      waiting.replaceWith(el("div", { class: "bubble assistant error" }, err.message || t.error));
    }
    this.busy = false;
  }
}

const EDITOR_LABELS = {
  agent_id: "ed_agent",
  placeholder: "ed_placeholder",
  show_mic: "ed_mic",
  answer: "ed_answer",
};
const EDITOR_DEFAULTS = {
  ed_agent: "Conversation agent (optional)",
  ed_placeholder: "Placeholder (optional)",
  ed_mic: "Show microphone",
  ed_answer: "Show the answer",
  ed_answer_expand: "Expand below the bar",
  ed_answer_page: "Open the chat page",
};

class BetterAssistBarEditor extends HTMLElement {
  setConfig(config) {
    this.config = config;
    this.render();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (this.form) this.form.hass = hass;
    if (first) {
      loadUi(hass).then((ui) => {
        this.texts = { ...EDITOR_DEFAULTS, ...(ui.texts || {}) };
        this.render();
      });
    }
  }

  render() {
    if (!this._hass || !this.config) return;
    const t = this.texts || EDITOR_DEFAULTS;
    if (!this.form) {
      this.form = document.createElement("ha-form");
      this.form.computeLabel = (schema) => t[EDITOR_LABELS[schema.name]] || schema.name;
      this.form.addEventListener("value-changed", (event) => {
        this.config = event.detail.value;
        this.dispatchEvent(
          new CustomEvent("config-changed", {
            detail: { config: this.config },
            bubbles: true,
            composed: true,
          }),
        );
      });
      this.append(this.form);
    }
    this.form.computeLabel = (schema) => t[EDITOR_LABELS[schema.name]] || schema.name;
    this.form.hass = this._hass;
    this.form.data = { show_mic: true, answer: "expand", ...this.config };
    this.form.schema = [
      {
        name: "agent_id",
        selector: { entity: { filter: { domain: "conversation", integration: "better_assist" } } },
      },
      { name: "placeholder", selector: { text: {} } },
      { name: "show_mic", selector: { boolean: {} } },
      {
        name: "answer",
        selector: {
          select: {
            mode: "list",
            options: [
              { value: "expand", label: t.ed_answer_expand },
              { value: "chat_page", label: t.ed_answer_page },
            ],
          },
        },
      },
    ];
  }
}

if (!customElements.get("better-assist-bar")) {
  customElements.define("better-assist-bar", BetterAssistBar);
}
if (!customElements.get("better-assist-bar-editor")) {
  customElements.define("better-assist-bar-editor", BetterAssistBarEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "better-assist-bar")) {
  window.customCards.push({
    type: "better-assist-bar",
    name: "Better Assist bar",
    description: "Ask the assistant from a dashboard: input bar, last answer and cards.",
    preview: true,
    documentationURL: "https://github.com/Jannik99/better-assist#chat-page-and-dashboard-card",
  });
}
