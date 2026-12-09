// Better Assist chat page (sidebar panel). Built in, or a chat card chosen in the options.
import {
  BASE_STYLE,
  ChatRenderer,
  ICONS,
  api,
  createCard,
  el,
  format,
  loadUi,
  speechInput,
  svg,
} from "./better-assist-core.js";

// The one history per user (chat_history.THREAD).
const THREAD = "verlauf";

const STYLE = `
  ${BASE_STYLE}
  :host { display: flex; flex-direction: column; height: 100vh; height: 100dvh; background: var(--primary-background-color); }
  .assistant { background: var(--card-background-color); border: 1px solid var(--divider-color); }
  header { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px);
    padding: 0 4px; box-sizing: border-box; flex: none;
    background: var(--app-header-background-color, var(--primary-background-color));
    color: var(--app-header-text-color, var(--primary-text-color));
    border-bottom: var(--app-header-border-bottom, 1px solid var(--divider-color)); }
  header .title { flex: 1; font-size: var(--ha-font-size-xl, 20px); margin-left: 12px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  header button.icon { color: inherit; }
  header button.icon.active { color: var(--primary-color); }
  .body { flex: 1; display: flex; min-height: 0; position: relative; }
  .scroll { flex: 1; overflow-y: auto; }
  .column { max-width: 820px; margin: 0 auto; padding: 16px; box-sizing: border-box; }
  .empty { text-align: center; color: var(--secondary-text-color); margin-top: 20vh;
    font-size: var(--ha-font-size-l, 16px); }
  footer { flex: none; padding: 8px 16px 16px; }
  footer .inputbar { max-width: 820px; margin: 0 auto; }
  .overlay { position: absolute; inset: 0; background: var(--primary-background-color);
    overflow-y: auto; z-index: 2; }
  .overlay .column h2 { font-size: var(--ha-font-size-l, 16px); font-weight: 500; margin: 8px 0 12px; }
  .head { display: flex; align-items: center; gap: 8px; padding: 0 0 0 8px; }
  .head .grow { flex: 1; }
  .row { display: flex; align-items: center; gap: 8px; padding: 10px 8px; border-radius: 8px;
    cursor: pointer; }
  .row:hover { background: var(--secondary-background-color); }
  .row .grow { flex: 1; min-width: 0; }
  .row .grow div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pref { display: flex; gap: 8px; align-items: center; margin-bottom: 8px; }
  .pref input, .newpref input { flex: 1; font: inherit; color: var(--primary-text-color);
    background: var(--card-background-color); border: 1px solid var(--divider-color);
    border-radius: 8px; padding: 8px 10px; }
  .newpref { display: flex; gap: 8px; margin-top: 12px; }
  .menu { position: absolute; right: 8px; top: 4px; z-index: 3; min-width: 200px;
    background: var(--card-background-color); border-radius: 8px; padding: 4px 0;
    box-shadow: var(--ha-card-box-shadow, 0 2px 8px rgba(0,0,0,0.2)); border: 1px solid var(--divider-color); }
  .menu button { display: block; width: 100%; text-align: left; background: none; border: none;
    padding: 10px 16px; font: inherit; color: var(--primary-text-color); cursor: pointer; }
  .menu button:hover { background: var(--secondary-background-color); }
  .menu button.danger { color: var(--error-color); }
  .custom { flex: 1; min-height: 0; overflow: auto; padding: 8px; box-sizing: border-box; }
`;

class BetterAssistPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.conversationId = null;
    this.ui = null;
    this.renderer = new ChatRenderer(this);
    this.busy = false;
    this.overlay = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    this.renderer.setHass(hass);
    if (this.customCard) this.customCard.hass = hass;
    if (first) this.start();
  }

  get hass() {
    return this._hass;
  }

  set narrow(value) {
    this._narrow = value;
    if (this.menuButton) this.menuButton.style.display = value ? "" : "none";
  }

  set panel(panel) {
    this._panel = panel;
  }

  get texts() {
    return this.ui?.texts;
  }

  focusInput() {
    this.input?.focus();
  }

  get isAdmin() {
    return Boolean(this.ui?.is_admin);
  }

  // The everyday agent: the first one that is not another agent's "thorough agent".
  get baseAgent() {
    const agents = this.ui?.agents || [];
    const targets = new Set(agents.map((agent) => agent.thorough_agent).filter(Boolean));
    return agents.find((agent) => !targets.has(agent.agent_id)) || agents[0];
  }

  get agentId() {
    const base = this.baseAgent;
    return (this.thorough && base?.thorough_agent) || base?.agent_id;
  }

  setThorough(on) {
    // Another agent: Home Assistant's short conversation starts anew, the history stays.
    if (Boolean(this.thorough) !== on) this.haConversationId = null;
    this.thorough = on;
    if (!this.thoroughButton) return;
    const t = this.texts;
    this.thoroughButton.classList.toggle("active", on);
    this.thoroughButton.title = on ? t.deep_on : t.deep_off;
    this.thoroughButton.setAttribute("aria-pressed", on ? "true" : "false");
  }

  async start() {
    this.ui = await loadUi(this.hass);
    if (this.ui.view === "card" && this.ui.card) {
      await this.renderCustom();
      return;
    }
    this.renderShell();
    const params = new URLSearchParams(window.location.search);
    // One history per user: open it (an old link's ID shows the same thread).
    await this.open(params.get("conversation") || THREAD);
  }

  // ---- custom chat card (option "own card") ----

  async renderCustom() {
    const t = this.texts;
    this.shadowRoot.innerHTML = "";
    this.shadowRoot.append(el("style", {}, STYLE));
    this.shadowRoot.append(this.header(false));
    const box = el("div", { class: "custom" });
    this.shadowRoot.append(box);
    const config = { type: this.ui.card, agent_id: this.agentId };
    const params = new URLSearchParams(window.location.search);
    if (params.get("conversation")) config.conversation_id = params.get("conversation");
    try {
      if (this.ui.card.startsWith("custom:")) {
        await customElements.whenDefined(this.ui.card.slice(7)).catch(() => {});
      }
      this.customCard = await createCard(this.hass, config);
      box.append(this.customCard);
    } catch (err) {
      box.append(el("div", { class: "muted" }, format(t.card_not_found, { type: this.ui.card })));
    }
  }

  // ---- built-in chat ----

  header(withButtons = true) {
    const t = this.texts;
    this.menuButton = el("button", {
      class: "icon",
      title: t.menu,
      "aria-label": t.menu,
      html: svg(ICONS.menu),
      onclick: () =>
        this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })),
    });
    this.menuButton.style.display = this._narrow ? "" : "none";
    const title = this._panel?.title || t.title;
    const header = el("header", {}, this.menuButton, el("div", { class: "title" }, title));
    if (withButtons && this.baseAgent?.thorough_agent) {
      this.thoroughButton = el("button", {
        class: "icon",
        "aria-label": t.deep,
        html: svg(ICONS.thorough),
        onclick: () => this.setThorough(!this.thorough),
      });
      header.append(this.thoroughButton);
      this.setThorough(Boolean(this.thorough));
    }
    if (withButtons) {
      header.append(
        el("button", {
          class: "icon",
          title: t.history,
          "aria-label": t.history,
          html: svg(ICONS.history),
          onclick: () => this.showHistory(),
        }),
        el("button", {
          class: "icon",
          title: t.menu,
          "aria-label": t.menu,
          html: svg(ICONS.dots),
          onclick: () => this.toggleMenu(),
        }),
      );
    }
    return header;
  }

  renderShell() {
    const t = this.texts;
    this.shadowRoot.innerHTML = "";
    this.shadowRoot.append(el("style", {}, STYLE));
    this.shadowRoot.append(this.header());
    this.messages = el("div", { class: "messages" });
    this.scroller = el("div", { class: "scroll" }, el("div", { class: "column" }, this.messages));
    this.bodyEl = el("div", { class: "body" }, this.scroller);
    this.shadowRoot.append(this.bodyEl);

    this.input = el("textarea", { rows: 1, placeholder: t.placeholder, "aria-label": t.placeholder });
    this.input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        this.send();
      }
    });
    this.input.addEventListener("input", () => {
      this.input.style.height = "auto";
      this.input.style.height = `${this.input.scrollHeight}px`;
    });
    const bar = el("div", { class: "inputbar" }, this.input);
    const speech = speechInput(this.hass.language, (text) => {
      this.input.value = text;
      this.send();
    }, (on) => {
      micButton.classList.toggle("active", on);
      micButton.title = on ? t.stop_mic : t.mic;
    });
    const micButton = el("button", {
      class: "icon",
      title: t.mic,
      "aria-label": t.mic,
      html: svg(ICONS.mic),
      onclick: () => speech?.toggle(),
    });
    if (speech) bar.append(micButton);
    bar.append(
      el("button", {
        class: "icon",
        title: t.send,
        "aria-label": t.send,
        html: svg(ICONS.send),
        onclick: () => this.send(),
      }),
    );
    this.shadowRoot.append(el("footer", {}, bar));
    this.showEmpty();
  }

  showEmpty() {
    this.messages.innerHTML = "";
    this.renderer.clearCards();
    this.messages.append(el("div", { class: "empty" }, this.texts.empty));
  }

  scrollDown() {
    requestAnimationFrame(() => {
      this.scroller.scrollTop = this.scroller.scrollHeight;
    });
  }

  newChat() {
    // A new topic in the same history: the next message starts it (a separator).
    this.newTopic = true;
    this.setThorough(false);
    this.haConversationId = null;
    this.closeOverlay();
    this.showEmpty();
    this.setUrl(null);
    this.input?.focus();
  }

  setUrl(id) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("conversation", id);
    else url.searchParams.delete("conversation");
    window.history.replaceState(window.history.state, "", url);
  }

  async send() {
    const text = this.input.value.trim();
    if (!text || this.busy) return;
    const t = this.texts;
    this.busy = true;
    this.input.value = "";
    this.input.style.height = "auto";
    if (this.newTopic && this.messages.querySelector(".empty")) this.messages.innerHTML = "";
    this.messages.append(this.renderer.bubble("user", text));
    const waiting = el("div", { class: "bubble assistant thinking" }, t.thinking);
    this.messages.append(waiting);
    this.scrollDown();
    try {
      const result = await api.send(
        this.hass, text, this.haConversationId || this.conversationId, this.agentId, this.conversationId,
        this.newTopic,
      );
      this.newTopic = false;
      // The history stays under its ID; HA may hand out a new conversation ID.
      this.conversationId = result.history_id || result.conversation_id;
      this.haConversationId = result.conversation_id;
      this.setUrl(this.conversationId);
      waiting.replaceWith(await this.renderer.answer(result));
      await this.appendExtras(null, null, result.activity);
    } catch (err) {
      waiting.replaceWith(el("div", { class: "bubble assistant error" }, err.message || t.error));
    }
    this.busy = false;
    this.scrollDown();
  }

  async appendExtras(cards, confirm, activity) {
    if (cards?.length) this.messages.append(await this.renderer.cardsFor(cards));
    if (confirm) {
      this.messages.append(this.renderer.confirm(confirm));
    }
    const details = this.renderer.activity(activity);
    if (details) this.messages.append(details);
  }

  async open(id) {
    this.closeOverlay();
    let conversation;
    try {
      conversation = await api.conversation(this.hass, id);
    } catch (err) {
      this.showEmpty();
      return;
    }
    let records = [];
    try {
      records = (await api.activity(this.hass, id)).records || [];
    } catch (err) {
      records = [];
    }
    const byTurn = Object.fromEntries(records.map((record) => [record.turn_id, record]));
    this.conversationId = id;
    this.haConversationId = null;
    this.setUrl(id);
    this.messages.innerHTML = "";
    this.renderer.clearCards();
    for (const message of conversation.messages || conversation.conversation?.messages || []) {
      if (message.role === "assistant") {
        const turn = message.extra?.turn_id;
        this.messages.append(await this.renderer.answer(message, { confirm: false }));
        await this.appendExtras(null, null, turn ? byTurn[turn] : null);
        continue;
      }
      this.messages.append(this.renderer.bubble(message.role, message.text || ""));
    }
    this.scrollDown();
  }

  // ---- overlays: history, preferences, menu ----

  closeOverlay() {
    this.overlay?.remove();
    this.overlay = null;
    this.menuEl?.remove();
    this.menuEl = null;
  }

  overlayBox(title) {
    this.closeOverlay();
    const column = el("div", { class: "column" });
    const close = el("button", {
      class: "icon",
      title: this.texts.close,
      "aria-label": this.texts.close,
      html: svg(ICONS.close),
      onclick: () => this.closeOverlay(),
    });
    column.append(
      el("div", { class: "head" }, el("h2", { class: "grow" }, title), close),
    );
    this.overlay = el("div", { class: "overlay" }, column);
    this.bodyEl.append(this.overlay);
    return column;
  }

  async showHistory() {
    const t = this.texts;
    const column = this.overlayBox(t.history);
    column.append(
      el(
        "div",
        { class: "row", onclick: () => this.newChat() },
        el("span", { html: svg(ICONS.plus) }),
        el("div", { class: "grow" }, t.new_chat),
      ),
    );
    let list;
    try {
      list = (await api.history(this.hass)).conversations || [];
    } catch (err) {
      list = [];
    }
    if (!list.length) column.append(el("div", { class: "muted" }, t.no_conversations));
    for (const conv of list) {
      column.append(
        el(
          "div",
          { class: "row", onclick: () => this.open(conv.id) },
          el(
            "div",
            { class: "grow" },
            el("div", {}, conv.title || conv.id),
            el("div", { class: "muted" }, conv.preview || ""),
          ),
        ),
      );
    }
  }

  toggleMenu() {
    if (this.menuEl) {
      this.closeOverlay();
      return;
    }
    const t = this.texts;
    const item = (label, action, cls) =>
      el("button", { class: cls, onclick: () => { this.menuEl?.remove(); this.menuEl = null; action(); } }, label);
    this.menuEl = el(
      "div",
      { class: "menu" },
      item(t.new_chat, () => this.newChat()),
      item(t.preferences, () => this.showPreferences()),
      this.conversationId ? item(t.delete_chat, () => this.deleteChat(), "danger") : null,
    );
    this.bodyEl.append(this.menuEl);
  }

  async deleteChat() {
    if (!this.conversationId) return;
    try {
      await api.deleteConversation(this.hass, this.conversationId);
    } catch (err) {
      // already gone
    }
    this.newChat();
  }

  async showPreferences() {
    const t = this.texts;
    const column = this.overlayBox(t.preferences);
    column.append(el("p", { class: "muted" }, t.preferences_hint));
    const list = el("div");
    column.append(list);
    const refresh = async () => {
      list.innerHTML = "";
      let data;
      try {
        data = await api.preferences(this.hass);
      } catch (err) {
        list.append(el("div", { class: "error" }, err.message || t.error));
        return;
      }
      for (const pref of data.preferences || []) {
        const input = el("input", { value: pref.text, maxlength: data.max_chars || 200 });
        list.append(
          el(
            "div",
            { class: "pref" },
            input,
            el("button", {
              class: "text",
              onclick: async () => {
                await api.updatePreference(this.hass, pref.id, input.value);
                refresh();
              },
            }, t.save),
            el("button", {
              class: "text danger",
              onclick: async () => {
                await api.deletePreference(this.hass, pref.id);
                refresh();
              },
            }, t.delete),
          ),
        );
      }
    };
    const newInput = el("input", { maxlength: 200, placeholder: t.add, "aria-label": t.add });
    column.append(
      el(
        "div",
        { class: "newpref" },
        newInput,
        el("button", {
          class: "text",
          onclick: async () => {
            if (!newInput.value.trim()) return;
            await api.addPreference(this.hass, newInput.value);
            newInput.value = "";
            refresh();
          },
        }, t.add),
      ),
    );
    refresh();
  }
}

if (!customElements.get("better-assist-panel")) {
  customElements.define("better-assist-panel", BetterAssistPanel);
}
