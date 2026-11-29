// Behaviour tests for the effects card, using a minimal DOM stand-in (run: node --test tests/frontend).
import { test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import path from "node:path";

const store = new Map();
globalThis.window = globalThis;
globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) };
globalThis.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init?.detail; } };
globalThis.HTMLElement = class {
  attachShadow() { this.shadowRoot = { innerHTML: "", querySelectorAll: () => [] }; return this.shadowRoot; }
  dispatchEvent(ev) { (this.events ||= []).push(ev); }
};
const registry = new Map();
globalThis.customElements = { define: (n, c) => registry.set(n, c), get: (n) => registry.get(n) };

const here = path.dirname(fileURLToPath(import.meta.url));
await import(path.join(here, "../../custom_components/olight_sphere/frontend/olight-sphere-effects-card.js"));
const Card = registry.get("olight-sphere-effects-card");

const EFFECTS = ["Aurora", "Fireworks", "Candy cane", "Snow"];
function makeHass({ state = "on", effect = "Aurora", userData = null, wsFails = false } = {}) {
  const calls = { services: [], ws: [] };
  return {
    calls,
    states: {
      "light.olight_sphere_5566": {
        entity_id: "light.olight_sphere_5566",
        state,
        attributes: { friendly_name: "Orb", effect_list: EFFECTS, effect, brightness: 128, color_mode: "hs", hs_color: [240, 100] },
      },
      "light.kitchen": { entity_id: "light.kitchen", state: "on", attributes: {} },
    },
    async callService(domain, service, data) { calls.services.push({ domain, service, data }); },
    async callWS(msg) {
      calls.ws.push(msg);
      if (wsFails) throw new Error("no ws");
      if (msg.type === "frontend/get_user_data") return { value: userData };
      return null;
    },
  };
}
const tick = () => new Promise((r) => setTimeout(r, 0));

async function mount(opts, config = {}) {
  const card = new Card();
  card.setConfig({ entity: "light.olight_sphere_5566", ...config });
  const hass = makeHass(opts);
  card.hass = hass;
  await tick();
  return { card, hass, html: () => card.shadowRoot.innerHTML };
}

test("renders a button per effect and marks the playing one", async () => {
  const { html } = await mount();
  for (const e of EFFECTS) assert.match(html(), new RegExp(`data-effect="${e}"`));
  assert.match(html(), /aria-pressed="true"[^>]*>\s*<span class="swatch"><\/span>\s*<span class="label">Aurora/);
  assert.match(html(), /Playing/);
  assert.match(html(), /Aurora · 50%/);
});

test("tapping an effect calls light.turn_on with that effect", async () => {
  const { card, hass } = await mount();
  await card._playEffect("Candy cane");
  assert.deepEqual(hass.calls.services.at(-1), {
    domain: "light", service: "turn_on", data: { entity_id: "light.olight_sphere_5566", effect: "Candy cane" },
  });
});

test("favourites load from the HA user profile and open by default", async () => {
  const { html } = await mount({ userData: ["Snow"] });
  assert.match(html(), /aria-selected="true">★ Favourites/);
  assert.match(html(), /data-effect="Snow"/);
  assert.doesNotMatch(html(), /data-effect="Fireworks"/);
});

test("starring saves favourites to the user profile", async () => {
  const { card, hass } = await mount();
  card._toggleFavorite("Fireworks");
  await tick();
  assert.deepEqual(hass.calls.ws.at(-1), { type: "frontend/set_user_data", key: "olight_sphere_effect_favorites", value: ["Fireworks"] });
  card._toggleFavorite("Fireworks");
  await tick();
  assert.deepEqual(hass.calls.ws.at(-1).value, []);
});

test("falls back to localStorage when user data is unavailable", async () => {
  const { card } = await mount({ wsFails: true });
  card._toggleFavorite("Aurora");
  await tick();
  assert.equal(store.get("olight_sphere_effect_favorites"), '["Aurora"]');
});

test("empty favourites view explains how to add some", async () => {
  const { html } = await mount({ userData: [] }, { default_view: "favorites" });
  assert.match(html(), /No favourites yet/);
});

test("unavailable light disables the buttons", async () => {
  const { html } = await mount({ state: "unavailable" });
  assert.match(html(), /Unavailable/);
  assert.match(html(), /data-effect="Aurora"[^>]*disabled/);
});

test("escapes effect names", async () => {
  const card = new Card();
  card.setConfig({ entity: "light.x" });
  const hass = makeHass();
  hass.states["light.x"] = { entity_id: "light.x", state: "on", attributes: { effect_list: ["<b>x</b>"], effect: null } };
  card.hass = hass;
  await tick();
  assert.doesNotMatch(card.shadowRoot.innerHTML, /<b>x<\/b>/);
});

test("config validation and stub config", () => {
  const card = new Card();
  assert.throws(() => card.setConfig({}), /Choose an Olight Sphere/);
  assert.throws(() => card.setConfig({ entity: "switch.x" }), /must be a light/);
  assert.equal(Card.getStubConfig(makeHass()).entity, "light.olight_sphere_5566");
  assert.ok(window.customCards.some((c) => c.type === "olight-sphere-effects-card"));
});
