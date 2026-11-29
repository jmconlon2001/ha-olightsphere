/*
 * Olight Sphere Effects Card
 * One tap per effect, with favourites that follow your Home Assistant user across devices.
 * Served and registered automatically by the olight_sphere integration.
 *
 *   type: custom:olight-sphere-effects-card
 *   entity: light.olight_sphere_xxxx
 *   name: Living room orb          # optional
 *   default_view: favorites        # favorites | all (default: favorites when you have some)
 *   show_brightness: true          # optional, default true
 */

const CARD_TAG = "olight-sphere-effects-card";
const FAVORITES_KEY = "olight_sphere_effect_favorites";
const VERSION = "0.4.0";

// Decorative swatches for the Sphere's built-in scenes (unknown effects get a hue from their name).
const SWATCHES = {
  Fireplace: ["#ffb347", "#ff6a00", "#d7263d"],
  Colorful: ["#ff5f6d", "#ffc371", "#47e891", "#4facfe", "#a66cff"],
  Aurora: ["#00ffa3", "#00b3ff", "#9b5cff"],
  Fireworks: ["#ff3d6e", "#ffd93d", "#3dd5ff"],
  Fountain: ["#7ef0ff", "#3ac7ff", "#1e6bff"],
  Spiral: ["#ff4ecd", "#7b5cff", "#2ee6ff"],
  "Red lightning": ["#ff4d6d", "#ff0033", "#3a000c"],
  Confetti: ["#ff5e5e", "#ffd23f", "#3bceac", "#5f7bff"],
  Butterflies: ["#ff9de2", "#a78bfa", "#7dd3fc"],
  Flow: ["#22d3ee", "#818cf8", "#f472b6"],
  Gradient: ["#f97316", "#ec4899", "#8b5cf6"],
  Carousel: ["#f43f5e", "#facc15", "#22c55e", "#3b82f6"],
  "Magic ball": ["#06b6d4", "#a855f7", "#ec4899"],
  Lilac: ["#f0abfc", "#c4b5fd", "#a78bfa"],
  Sunset: ["#feb47b", "#ff7e5f", "#c2557a"],
  Vibrant: ["#ff006e", "#fb5607", "#ffbe0b", "#3a86ff"],
  "Red light": ["#ff5a5a", "#ff1f1f", "#9e0000"],
  "Blue sky": ["#e0f2fe", "#93c5fd", "#38bdf8"],
  Harvest: ["#facc15", "#f59e0b", "#b45309"],
  "Ghost fire": ["#22d3ee", "#3b82f6", "#1e3a8a"],
  Zombie: ["#d9f99d", "#84cc16", "#365314"],
  "Purple ghost": ["#e9d5ff", "#a855f7", "#3b0764"],
  Christmas: ["#dc2626", "#fef3c7", "#16a34a"],
  "Candy cane": ["#ef4444", "#ffffff", "#ef4444", "#ffffff", "#ef4444"],
  Snow: ["#ffffff", "#e0f2fe", "#93c5fd"],
};

function swatchFor(name) {
  const colors = SWATCHES[name];
  if (colors) return colors;
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return [`hsl(${h} 90% 65%)`, `hsl(${(h + 50) % 360} 85% 55%)`];
}

function gradient(colors) {
  return `linear-gradient(135deg, ${colors.join(", ")})`;
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

class OlightSphereEffectsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._favorites = null; // null = not loaded yet
    this._view = null;
    this._lastStateObj = undefined;
    this._pending = null; // effect being applied
  }

  // ---------------------------------------------------------------- Lovelace API

  setConfig(config) {
    if (!config || !config.entity) throw new Error("Choose an Olight Sphere light entity");
    if (!config.entity.startsWith("light.")) throw new Error("The entity must be a light");
    this._config = { show_brightness: true, ...config };
    this._view = null;
    this._lastStateObj = undefined;
    if (this._hass) this._render();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._loadFavorites();
    const stateObj = hass.states[this._config?.entity];
    if (stateObj !== this._lastStateObj) {
      this._lastStateObj = stateObj;
      this._render();
    }
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { domain: "light" } } },
        { name: "name", selector: { text: {} } },
        {
          name: "default_view",
          selector: {
            select: {
              mode: "dropdown",
              options: [
                { value: "favorites", label: "Favourites" },
                { value: "all", label: "All effects" },
              ],
            },
          },
        },
        { name: "show_brightness", selector: { boolean: {} } },
      ],
      computeLabel: (s) =>
        ({ entity: "Sphere", name: "Name", default_view: "Open on", show_brightness: "Show brightness slider" })[s.name],
    };
  }

  static getStubConfig(hass) {
    const lights = Object.values(hass.states).filter(
      (s) => s.entity_id.startsWith("light.") && Array.isArray(s.attributes.effect_list)
    );
    const sphere =
      lights.find((s) => s.entity_id.includes("olight") || s.attributes.effect_list.includes("Aurora")) || lights[0];
    return { entity: sphere ? sphere.entity_id : "light.olight_sphere" };
  }

  // ---------------------------------------------------------------- favourites (per HA user)

  async _loadFavorites() {
    let favorites = null;
    try {
      const result = await this._hass.callWS({ type: "frontend/get_user_data", key: FAVORITES_KEY });
      if (Array.isArray(result?.value)) favorites = result.value;
    } catch (_err) {
      try {
        favorites = JSON.parse(localStorage.getItem(FAVORITES_KEY) || "null");
      } catch (_e) {
        favorites = null;
      }
    }
    this._favorites = Array.isArray(favorites) ? favorites : [];
    this._render();
  }

  async _saveFavorites() {
    try {
      await this._hass.callWS({ type: "frontend/set_user_data", key: FAVORITES_KEY, value: this._favorites });
    } catch (_err) {
      try {
        localStorage.setItem(FAVORITES_KEY, JSON.stringify(this._favorites));
      } catch (_e) {
        /* nothing else to try */
      }
    }
  }

  _toggleFavorite(effect) {
    const favorites = this._favorites || [];
    this._favorites = favorites.includes(effect) ? favorites.filter((f) => f !== effect) : [...favorites, effect];
    this._saveFavorites();
    this._render();
  }

  // ---------------------------------------------------------------- actions

  async _call(service, data = {}) {
    try {
      await this._hass.callService("light", service, { entity_id: this._config.entity, ...data });
    } catch (err) {
      this._toast(`Olight Sphere: ${err.message || err}`);
    }
  }

  async _playEffect(effect) {
    this._pending = effect;
    this._render();
    await this._call("turn_on", { effect });
    this._pending = null;
    this._render();
  }

  _moreInfo() {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", { detail: { entityId: this._config.entity }, bubbles: true, composed: true })
    );
  }

  _toast(message) {
    this.dispatchEvent(new CustomEvent("hass-notification", { detail: { message }, bubbles: true, composed: true }));
  }

  // ---------------------------------------------------------------- rendering

  _render() {
    if (!this._config || !this._hass) return;
    const stateObj = this._hass.states[this._config.entity];
    if (!stateObj) {
      this.shadowRoot.innerHTML = `<ha-card><div class="warning">Entity not found: ${escapeHtml(this._config.entity)}</div></ha-card>${this._styles()}`;
      return;
    }

    const attrs = stateObj.attributes;
    const effects = Array.isArray(attrs.effect_list) ? attrs.effect_list : [];
    const favorites = (this._favorites || []).filter((f) => effects.includes(f));
    const unavailable = stateObj.state === "unavailable" || stateObj.state === "unknown";
    const isOn = stateObj.state === "on";
    const active = isOn ? attrs.effect : null;
    const view = this._view || this._config.default_view || (favorites.length ? "favorites" : "all");
    const shown = view === "favorites" ? favorites : effects;
    const name = this._config.name || attrs.friendly_name || this._config.entity;
    const brightnessPct = Math.round(((attrs.brightness ?? 0) / 255) * 100);

    let status = "Off";
    if (unavailable) status = "Unavailable";
    else if (isOn && active) status = active;
    else if (isOn && attrs.color_mode === "white") status = "White";
    else if (isOn) status = "Colour";

    const orbColors = active ? swatchFor(active) : isOn && attrs.hs_color
      ? [`hsl(${attrs.hs_color[0]} ${attrs.hs_color[1]}% 70%)`, `hsl(${attrs.hs_color[0]} ${attrs.hs_color[1]}% 50%)`]
      : isOn ? ["#fff8e7", "#ffd59a"] : ["#5b5f6a", "#2f323a"];

    const tiles = shown
      .map((effect) => {
        const fav = favorites.includes(effect);
        const playing = effect === active;
        const pending = effect === this._pending;
        return `
          <div class="tile ${playing ? "playing" : ""} ${pending ? "pending" : ""}">
            <button class="effect" data-effect="${escapeHtml(effect)}" aria-pressed="${playing}"
                    style="--swatch: ${gradient(swatchFor(effect))}" ${unavailable ? "disabled" : ""}>
              <span class="swatch"></span>
              <span class="label">${escapeHtml(effect)}</span>
              ${playing ? '<span class="badge">Playing</span>' : ""}
            </button>
            <button class="star ${fav ? "on" : ""}" data-star="${escapeHtml(effect)}"
                    aria-label="${fav ? "Remove from" : "Add to"} favourites: ${escapeHtml(effect)}"
                    title="${fav ? "Remove from favourites" : "Add to favourites"}">${fav ? "★" : "☆"}</button>
          </div>`;
      })
      .join("");

    const empty =
      view === "favorites" && !favorites.length
        ? `<div class="empty">No favourites yet. Open <b>All effects</b> and tap ☆ on the ones you love.</div>`
        : !effects.length
          ? `<div class="empty">This light has no effects.</div>`
          : "";

    this.shadowRoot.innerHTML = `
      ${this._styles()}
      <ha-card class="${unavailable ? "unavailable" : ""}">
        <div class="header">
          <button class="orb ${isOn ? "lit" : ""}" style="--orb: ${gradient(orbColors)}" data-action="more-info"
                  aria-label="More controls for ${escapeHtml(name)}"></button>
          <div class="titles">
            <div class="name">${escapeHtml(name)}</div>
            <div class="status">${escapeHtml(status)}${isOn && !unavailable ? ` · ${brightnessPct}%` : ""}</div>
          </div>
          <button class="power ${isOn ? "on" : ""}" data-action="toggle" ${unavailable ? "disabled" : ""}
                  aria-label="Turn ${isOn ? "off" : "on"}">⏻</button>
        </div>

        ${this._config.show_brightness && !unavailable ? `
          <div class="brightness">
            <span aria-hidden="true">☀︎</span>
            <input type="range" min="1" max="100" value="${isOn ? Math.max(1, brightnessPct) : 1}"
                   aria-label="Brightness" data-action="brightness">
          </div>` : ""}

        <div class="toolbar">
          <div class="tabs" role="tablist">
            <button role="tab" class="tab ${view === "favorites" ? "selected" : ""}" data-view="favorites"
                    aria-selected="${view === "favorites"}">★ Favourites${favorites.length ? ` <span class="count">${favorites.length}</span>` : ""}</button>
            <button role="tab" class="tab ${view === "all" ? "selected" : ""}" data-view="all"
                    aria-selected="${view === "all"}">All effects <span class="count">${effects.length}</span></button>
          </div>
          <div class="quick">
            <button class="chip" data-action="white" ${unavailable ? "disabled" : ""}>White</button>
            <button class="chip" data-action="more-info">Colour…</button>
          </div>
        </div>

        <div class="grid">${tiles}</div>
        ${empty}
      </ha-card>`;

    this._bind();
  }

  _bind() {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-effect]").forEach((el) =>
      el.addEventListener("click", () => this._playEffect(el.dataset.effect))
    );
    root.querySelectorAll("[data-star]").forEach((el) =>
      el.addEventListener("click", (ev) => {
        ev.stopPropagation();
        this._toggleFavorite(el.dataset.star);
      })
    );
    root.querySelectorAll("[data-view]").forEach((el) =>
      el.addEventListener("click", () => {
        this._view = el.dataset.view;
        this._render();
      })
    );
    root.querySelectorAll("[data-action]").forEach((el) => {
      const action = el.dataset.action;
      if (action === "brightness") {
        el.addEventListener("change", () => this._call("turn_on", { brightness_pct: Number(el.value) }));
      } else {
        el.addEventListener("click", () => {
          if (action === "toggle") this._call("toggle");
          else if (action === "white") this._call("turn_on", { white: this._lastStateObj?.attributes?.brightness || 255 });
          else if (action === "more-info") this._moreInfo();
        });
      }
    });
  }

  _styles() {
    return `<style>
      :host { display: block; }
      ha-card { padding: 16px; overflow: hidden; color: var(--primary-text-color); }
      ha-card.unavailable { opacity: 0.65; }
      .warning { padding: 8px; color: var(--error-color, #db4437); }
      button { font: inherit; color: inherit; cursor: pointer; }
      button:disabled { cursor: not-allowed; }

      .header { display: flex; align-items: center; gap: 12px; }
      .orb { width: 44px; height: 44px; flex: none; border: none; border-radius: 50%; background: var(--orb);
             box-shadow: inset -6px -8px 14px rgba(0,0,0,.35), inset 4px 4px 10px rgba(255,255,255,.35); }
      .orb.lit { box-shadow: inset -6px -8px 14px rgba(0,0,0,.25), inset 4px 4px 10px rgba(255,255,255,.45),
                 0 0 18px 2px color-mix(in srgb, var(--primary-color) 35%, transparent); animation: breathe 4s ease-in-out infinite; }
      @keyframes breathe { 50% { filter: brightness(1.15) saturate(1.15); } }
      .titles { flex: 1; min-width: 0; }
      .name { font-size: 16px; font-weight: 500; color: var(--primary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .status { font-size: 13px; color: var(--secondary-text-color); }
      .power { width: 40px; height: 40px; border-radius: 50%; border: 1px solid var(--divider-color);
               background: transparent; font-size: 18px; color: var(--secondary-text-color); }
      .power.on { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }

      .brightness { display: flex; align-items: center; gap: 10px; margin: 14px 2px 4px; color: var(--secondary-text-color); }
      .brightness input { flex: 1; accent-color: var(--primary-color); }

      .toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin: 12px 0 10px; }
      .tabs { display: inline-flex; padding: 3px; border-radius: 999px; background: var(--secondary-background-color); }
      .tab { border: none; background: transparent; padding: 6px 12px; border-radius: 999px; font-size: 13px; color: var(--secondary-text-color); }
      .tab.selected { background: var(--card-background-color); color: var(--primary-text-color); box-shadow: 0 1px 3px rgba(0,0,0,.2); }
      .count { display: inline-block; min-width: 18px; padding: 0 5px; border-radius: 9px; font-size: 11px;
               background: var(--divider-color); color: var(--primary-text-color); }
      .quick { display: flex; gap: 6px; }
      .chip { border: 1px solid var(--divider-color); background: transparent; border-radius: 999px; padding: 5px 12px; font-size: 13px;
              color: var(--primary-text-color); }
      .chip:hover:not(:disabled) { background: var(--secondary-background-color); }

      .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); gap: 10px; }
      .tile { position: relative; }
      .effect { width: 100%; display: flex; flex-direction: column; gap: 6px; padding: 8px; border-radius: 14px;
                border: 1px solid var(--divider-color); background: var(--card-background-color); text-align: left;
                transition: transform .12s ease, box-shadow .2s ease; }
      .effect:hover:not(:disabled) { transform: translateY(-2px); box-shadow: 0 4px 14px rgba(0,0,0,.18); }
      .effect:active:not(:disabled) { transform: scale(.97); }
      .effect:focus-visible, .star:focus-visible, .tab:focus-visible, .chip:focus-visible, .power:focus-visible, .orb:focus-visible {
        outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .swatch { display: block; height: 56px; border-radius: 10px; background: var(--swatch); background-size: 200% 200%; }
      .label { font-size: 13px; font-weight: 500; color: var(--primary-text-color); line-height: 1.2; padding-right: 18px; }
      .badge { position: absolute; top: 14px; left: 14px; padding: 1px 7px; border-radius: 999px; font-size: 10px; font-weight: 600;
               letter-spacing: .03em; text-transform: uppercase; background: rgba(0,0,0,.55); color: #fff; }
      .playing .effect { border-color: var(--primary-color); box-shadow: 0 0 0 2px var(--primary-color), 0 6px 18px rgba(0,0,0,.2); }
      .playing .swatch { animation: shimmer 3s ease-in-out infinite; }
      .pending .swatch { animation: shimmer .8s linear infinite; opacity: .7; }
      @keyframes shimmer { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }
      .star { position: absolute; right: 6px; bottom: 6px; width: 28px; height: 28px; border: none; border-radius: 50%;
              background: transparent; font-size: 17px; line-height: 1; color: var(--secondary-text-color); }
      .star.on { color: #f5b301; }
      .star:hover { background: var(--secondary-background-color); }

      .empty { padding: 18px 8px 6px; text-align: center; font-size: 14px; color: var(--secondary-text-color); }
      @media (prefers-reduced-motion: reduce) { .orb.lit, .playing .swatch, .pending .swatch { animation: none; } .effect { transition: none; } }
    </style>`;
  }
}

if (!customElements.get(CARD_TAG)) {
  customElements.define(CARD_TAG, OlightSphereEffectsCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: CARD_TAG,
    name: "Olight Sphere Effects",
    description: "One-tap effect buttons with favourites for Olight Sphere lamps.",
    preview: true,
    documentationURL: "https://github.com/jmconlon2001/ha-olightsphere#-effects-card",
  });
  console.info(`%c OLIGHT-SPHERE-EFFECTS-CARD %c ${VERSION} `, "background:#f36e48;color:#fff;border-radius:3px 0 0 3px", "background:#333;color:#fff;border-radius:0 3px 3px 0");
}
