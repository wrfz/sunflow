import { LitElement, html, css, nothing } from "../../vendor/lit-all.min.js";
import { api } from "../lib/api.js";
import { showModal } from "../lib/modal.js";
import { t } from "../lib/i18n.js";
import { toggleSheet } from "../lib/display-toggles.js";
import { uiSheet } from "../lib/ui.js";

// What goes and what stays, per button; the sentence to type comes from the App, which checks it as well
const CHOICES = [
  {
    scope: "records",
    title: t("Aufzeichnungen löschen"),
    gone: t("Aufzeichnung von Plan und Messung, Steuerungsprotokoll, Ladevorgänge, Gelerntes und die Sicherungskopien davon."),
    stays: t("Geräte und alle Einstellungen. Sunflow steuert weiter und lernt neu."),
  },
  {
    scope: "settings",
    title: t("Einstellungen löschen"),
    gone: t("Geräte, Fahrzeuge, Tarif, Planung, Grundstück mit Bildern, Zugangsschlüssel und die Sicherungskopien davon. Die Einrichtung beginnt von vorn."),
    stays: t("Aufzeichnungen und Steuerungsprotokoll. Was zu einem bestimmten Gerät gehört, ordnet Sunflow einem neu übernommenen nicht von selbst zu."),
  },
  {
    scope: "all",
    title: t("Alles löschen"),
    gone: t("Alle Aufzeichnungen und alle Einstellungen. Sunflow ist danach wie neu installiert."),
    stays: t("Nur die Schreibzähler, die den Speicher deiner Geräte schützen, und die Verbindung zu Home Assistant."),
  },
];
const POLL_MS = 1500;
// Giving the devices back may take a while; then the App starts again
const RESTART_MAX_MS = 120 * 1000;

/** Capitals, spaces and a final period do not matter (as sunflow/reset.py). */
const plain = (text) => text.trim().replace(/\s+/g, " ").replace(/[ .]+$/, "").toLowerCase();

/** Buttons that delete the records, the settings or both, each after typing a sentence. */
class SunflowReset extends LitElement {
  static properties = {
    _info: { state: true },
    _choice: { state: true },
    _typed: { state: true },
    _state: { state: true },
    _held: { state: true },
    _force: { state: true },
    _error: { state: true },
  };

  constructor() {
    super();
    this._info = null;
    this._clear();
  }

  _clear() {
    this._choice = null;
    this._typed = "";
    // "ask", "busy" (giving back), "restart" or "late"
    this._state = "ask";
    this._held = [];
    this._force = false;
    this._error = null;
  }

  async _open(choice) {
    this._clear();
    try {
      this._info = await api.resetInfo();
    } catch (err) {
      this._error = err.message;
      return;
    }
    this._choice = choice;
    await this.updateComplete;
    showModal(this.renderRoot.querySelector("dialog"));
    this.renderRoot.querySelector("input[type=text]")?.focus();
  }

  _close() {
    // Once it deletes there is no way back
    if (this._state !== "ask") return;
    this.renderRoot.querySelector("dialog")?.close();
    this._clear();
  }

  get _sentence() {
    return this._info?.sentences[this._choice?.scope] ?? "";
  }

  get _ready() {
    return this._state === "ask" && plain(this._typed) === plain(this._sentence) && (!this._held.length || this._force);
  }

  async _delete() {
    if (!this._ready) return;
    const { scope } = this._choice;
    this._state = "busy";
    this._error = null;
    try {
      const result = await api.reset(scope, this._typed, this._force);
      if (!result.deleting) {
        this._held = result.not_given_back;
        this._state = "ask";
        return;
      }
      await this._restarted(result.boot, scope);
    } catch (err) {
      this._error = err.message;
      this._state = "ask";
    }
  }

  async _restarted(boot, scope) {
    this._state = "restart";
    const until = Date.now() + RESTART_MAX_MS;
    while (Date.now() < until) {
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      // Not answering is expected while it stops and starts
      const info = await api.resetInfo().catch(() => null);
      if (!info || info.boot === boot) continue;
      if (scope !== "records") forgetBrowser();
      location.hash = "";
      location.reload();
      return;
    }
    this._state = "late";
  }

  render() {
    return html`
      <section class="device compact">
        <div class="device-title">${t("Daten löschen")}</div>
        <p class="small muted help">${t("Löscht, was Sunflow gespeichert hat. Rückgängig machen lässt sich das nicht; die Werte in Home Assistant bleiben. Vor dem Löschen tippst du einen Satz ab.")}</p>
        ${this._error && !this._choice ? html`<div class="alert error" role="alert">${this._error}</div>` : nothing}
        <div class="actions">${CHOICES.map((c) => html`<button class="secondary danger" @click=${() => this._open(c)}>${c.title} …</button>`)}</div>
      </section>
      <dialog aria-labelledby="title" @cancel=${(e) => { e.preventDefault(); this._close(); }}>
        ${this._choice ? this._renderDialog() : nothing}
      </dialog>
    `;
  }

  _renderDialog() {
    const c = this._choice;
    if (this._state === "restart" || this._state === "late") {
      return html`<div class="box"><h2 id="title">${c.title}</h2>
        <p role="status">${this._state === "restart"
          ? t("Sunflow löscht und startet neu. Die Seite lädt danach von selbst …")
          : t("Sunflow antwortet noch nicht wieder. Lade die Seite in einer Minute neu; im App-Log steht, was passiert ist.")}</p></div>`;
    }
    const busy = this._state === "busy";
    return html`<form class="box" @submit=${(e) => { e.preventDefault(); this._delete(); }}>
      <h2 id="title">${c.title}?</h2>
      <p><strong>${t("Gelöscht wird:")}</strong> ${c.gone}</p>
      <p><strong>${t("Es bleibt:")}</strong> ${c.stays}</p>
      ${c.scope === "records" ? nothing : html`<p>${t("Sunflow schaltet vorher die Steuerung aus und gibt alle Geräte zurück.")}</p>`}
      <p><a href="api/v1/export" download>${t("Vorher Daten exportieren")}</a> ${t("(Aufzeichnung und Konfiguration als ZIP-Datei)")}</p>
      ${this._held.length ? html`<div class="alert warn" role="alert">
          <span>⚠ ${t("Es wurde nichts gelöscht. Noch nicht zurückgegeben: {names}. Die Steuerung ist jetzt aus, und Sunflow versucht es weiter. Warte ein paar Minuten und lösche dann erneut.", { names: this._held.join(", ") })}</span>
          <label class="inline"><input type="checkbox" .checked=${this._force} ?disabled=${busy} @change=${(e) => (this._force = e.target.checked)}>
            ${t("Trotzdem löschen. Ich stelle diese Geräte selbst zurück.")}</label></div>` : nothing}
      <label class="field"><span>${t("Tippe zum Bestätigen diesen Satz ab:")} <strong class="sentence">${this._sentence}</strong></span>
        <input type="text" autocomplete="off" autocorrect="off" spellcheck="false" .value=${this._typed} ?disabled=${busy}
          @input=${(e) => (this._typed = e.target.value)} @paste=${(e) => e.preventDefault()}></label>
      ${this._error ? html`<div class="alert error" role="alert">${this._error}</div>` : nothing}
      <div class="actions end">
        <button type="button" class="secondary" ?disabled=${busy} @click=${() => this._close()}>${t("Abbrechen")}</button>
        <button type="submit" class="delete" ?disabled=${!this._ready}>${busy ? t("Gebe Geräte zurück …") : t("Endgültig löschen")}</button>
      </div>
    </form>`;
  }

  static styles = [uiSheet, toggleSheet, css`
    :host { display: block; }
    section { display: flex; flex-direction: column; gap: 12px; padding: 16px 18px; border: 1px solid var(--sf-border); border-radius: var(--sf-radius); background: var(--sf-surface); }
    section p { margin: 0; font-size: 13px; line-height: 1.5; color: var(--sf-muted); }
    .device-title { font-weight: 600; }
    button { font: inherit; }
    a { color: var(--sf-primary); }
    dialog {
      padding: 0; border: 0; border-radius: 12px; width: min(560px, calc(100vw - 24px)); max-height: calc(100dvh - 24px); overflow: auto;
      background: var(--sf-surface); color: var(--sf-text); box-shadow: 0 12px 40px rgb(0 0 0 / 0.25);
    }
    dialog::backdrop { background: rgb(0 0 0 / 0.4); }
    .box { padding: 20px 22px; display: flex; flex-direction: column; gap: 12px; }
    h2 { margin: 0; font-size: 18px; }
    .box p { margin: 0; font-size: 14px; line-height: 1.5; }
    .actions { display: flex; flex-wrap: wrap; gap: 10px; }
    .end { justify-content: flex-end; }
    .field { display: flex; flex-direction: column; gap: 8px; font-size: 14px; }
    .sentence { display: block; font-size: 16px; user-select: none; }
    input[type="text"] { font: inherit; font-size: 16px; min-height: 44px; padding: 0 12px; border: 1px solid var(--sf-border-strong); border-radius: 8px; background: var(--sf-surface); color: var(--sf-text); }
    .alert { display: flex; flex-direction: column; gap: 8px; }
    .inline { display: flex; gap: 8px; align-items: center; }
    .delete { font: inherit; font-weight: 600; min-height: 44px; padding: 0 18px; border: 0; border-radius: 8px; cursor: pointer; background: var(--sf-error-text); color: var(--sf-surface); }
    .delete:disabled { opacity: 0.45; cursor: default; }
  `];
}

/** What this browser remembers of Sunflow; Home Assistant keeps its own entries in the same place. */
function forgetBrowser() {
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith("sunflow.")) localStorage.removeItem(key);
  } catch {
    // Without storage there is nothing to forget
  }
}

customElements.define("sf-reset", SunflowReset);
