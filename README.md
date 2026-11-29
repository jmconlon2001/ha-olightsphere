<p align="center">
  <img src="custom_components/olight_sphere/brand/icon@2x.png" width="160" alt="Olight Sphere icon">
</p>

<h1 align="center">Olight Sphere for Home Assistant</h1>

<p align="center">
  <b>Your Olight Spheres, finally part of your smart home.</b><br>
  100% local · No cloud · No hub · No Olight app · Works through the ESPHome Bluetooth proxies you already have
</p>

<p align="center">
  <a href="https://github.com/jmconlon2001/ha-olightsphere/actions/workflows/validate.yml"><img src="https://github.com/jmconlon2001/ha-olightsphere/actions/workflows/validate.yml/badge.svg" alt="Validate"></a>
  <a href="https://hacs.xyz"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2025.2%2B-41BDF5?logo=homeassistant&logoColor=white" alt="Home Assistant 2025.2+">
  <img src="https://img.shields.io/badge/IoT%20class-local%20push-brightgreen" alt="Local push">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT license"></a>
</p>

---

The Olight Sphere is a lovely little glowing orb, but it only talks to one phone app. So it can't
join your automations, scenes or dashboards. **Until now.**

This integration speaks the Sphere's own language, Bluetooth Mesh, directly from Home Assistant.
Change colours at sunset, fade to a warm white at bedtime, or flash red when the door opens.
Play *Aurora* while the movie starts, or run *Candy cane* for the whole of December. All local, all instant.

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=jmconlon2001&repository=ha-olightsphere&category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open in HACS"></a>
  &nbsp;
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=olight_sphere"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Add integration"></a>
</p>

## ✨ Highlights

- 🌈 **Full colour control:** any hue and saturation, plus a dedicated white mode.
- 🎆 **25 built-in scenes as light effects:** Aurora, Fireworks, Fireplace, Ghost fire, Christmas,
  Candy cane, Snow, Sunset, Magic ball, and more. They're dimmable too.
- 🔋 **Battery level** as a real sensor, so you can automate "charge me" reminders.
- ⏲️ **Countdown timer**: "turn off in 30 minutes", straight from an automation.
- 😴 **Sleep mode** switch, and an **identify** button that makes the lamp blink.
- 👆 **Changes made on the lamp itself reach HA:** instantly whenever a Sphere reports them, and
  at the latest with the 5-minute refresh.
- 📡 **Uses your existing ESPHome Bluetooth proxies.** One connection reaches *every* Sphere, because
  the lamps relay messages to each other.
- 🛟 **Self-healing connection:** it reconnects automatically after drops, and fails over to a
  better-placed proxy. A 60-second keepalive also catches "zombie" links that look connected but have
  stopped working.
- 🔍 **Auto-discovery:** factory-reset a Sphere and Home Assistant offers to pair it.

## 🤯 Why this is a big deal

Other Bluetooth Mesh projects can see a Sphere, but it ignores their commands or quietly unpairs
itself 30 seconds later. The cause is an undocumented handshake that the Olight app performs right
after pairing. This integration reproduces that handshake, so the Sphere **stays paired and does
what it's told.** That's been verified on real hardware.

| | This integration | Tuya gateway + Tuya Local | Generic SIG Mesh projects |
|---|:---:|:---:|:---:|
| Extra hardware | None (uses BT proxies) | Tuya BLE gateway | Varies |
| Cloud account / app keys | ❌ Not needed | Needs a local key extracted from the app | — |
| Sphere stays paired | ✅ | ✅ | ❌ unpairs after ~30 s |
| Colours, scenes and white | ✅ | ✅ | ❌ |
| Wakes a sleeping battery Sphere | ✅ Bluetooth wakes it¹ | ❌ | — |

<sub>¹ Reported by the community: Bluetooth wakes a Sphere that's in deep sleep on battery. Not yet tested with this integration.</sub>

## 🚀 Get started in 3 minutes

### 1. Install

- **HACS (recommended):** click **Open in HACS** above, or add `https://github.com/jmconlon2001/ha-olightsphere`
  as a custom repository (category *Integration*). Install **Olight Sphere**, then restart Home Assistant.
- **Manual:** copy `custom_components/olight_sphere` into your `config/custom_components/` folder,
  then restart Home Assistant.

### 2. Put a Sphere in pairing mode

In the Olight app, open the Sphere and choose **Restore factory settings**. The Sphere starts blinking.
Then **turn off your phone's Bluetooth**, because a Sphere accepts only one connection at a time.

### 3. Pair it

Home Assistant pops up a **"Discovered: Olight Sphere"** card under **Settings → Devices & services**.
Click **Add**. About 15 seconds later your Sphere is a light entity. 🎉

Have more Spheres? Repeat steps 2 and 3. They all join the same network.

## 🧩 What you get, per Sphere

| Entity | Example use |
|---|---|
| 💡 `light.olight_sphere_xxxx` | `effect: Aurora` at movie time, or `hs_color` for a team-colour goal flash |
| 🔋 Battery sensor | Notify when the battery is below 20% |
| ⏲️ Countdown (minutes) | Kids' night light that turns itself off after 30 minutes |
| 😴 Sleep mode switch | Enable at bedtime |
| 📍 Identify button | "Which one is the bedroom Sphere?" |

```yaml
# Sunset glow: every Sphere fades into the Sunset scene
automation:
  - alias: Sphere sunset glow
    triggers:
      - trigger: sun
        event: sunset
    actions:
      - action: light.turn_on
        target:
          entity_id: light.olight_sphere_xxxx
        data:
          effect: Sunset
          brightness: 180
```

## 🎛️ Effects card

A dashboard card made for the Sphere. Every effect is a big, colourful **one-tap button**, and you
can **⭐ star your favourites** so they're always one tap away.

<p align="center"><img src="docs/effects-card.png" alt="Effects card: all effects in a light theme, favourites in a dark theme" width="900"></p>

- Live "Playing" highlight on the current effect, an animated orb, a power button and a brightness slider
- **Favourites follow you:** they're saved to your Home Assistant user, so your phone, tablet and
  desktop all show the same list
- Quick **White** and **Colour…** buttons (Colour opens the full colour picker)
- Uses your theme's colours in light and dark mode, and is keyboard-friendly

**Zero setup:** the integration ships and loads the card itself. On any dashboard, choose
**Edit → Add card → Olight Sphere Effects**, or add it in YAML:

```yaml
type: custom:olight-sphere-effects-card
entity: light.olight_sphere_xxxx
name: Living room orb      # optional
default_view: favorites    # or: all
show_brightness: true
```

## 📡 Requirements

- Home Assistant **2025.2 or newer**, with the Bluetooth integration set up.
- A Bluetooth adapter or proxy within range of a Sphere that can make **connections**, either:
  - the Home Assistant host's own adapter, or
  - an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) with `active: true`.
  The ready-made proxy firmware has this switched on.
- The integration holds **one** connection slot on one proxy. An ESPHome proxy has 3 slots.

## 🛠️ How it works

```mermaid
flowchart LR
    HA[Home Assistant<br/>olight_sphere] -- HA Bluetooth --> P[ESPHome<br/>Bluetooth proxy]
    P -- one GATT connection --> S1((Sphere 1))
    S1 -- mesh relay --> S2((Sphere 2))
    S1 -- mesh relay --> S3((Sphere 3))
```

- Home Assistant creates and **owns its own Bluetooth Mesh network**. It generates the keys and
  pairs each Sphere into it, using the standard Bluetooth Mesh method with full encryption.
- It connects to whichever Sphere advertises the network with the best signal. The lamps relay
  messages for the rest.
- Colours and brightness use standard Bluetooth Mesh light models. Scenes, the battery, the
  countdown and sleep mode use the Sphere's Tuya vendor "data points".
- The protocol library (`custom_components/olight_sphere/olight_mesh/`) is pure Python with no
  Home Assistant dependency. It's tested against the Bluetooth Mesh specification's sample data,
  byte strings captured from the Olight app, and a simulated Sphere.

## 🩺 Troubleshooting

<details>
<summary><b>The Sphere shows "Unavailable"</b></summary>

- Make sure a proxy with `active: true` is within range. A Sphere on battery may be in deep sleep;
  Bluetooth wakes it, and the integration retries on its own.
- Close the Olight app, or turn off the phone's Bluetooth. The Sphere allows only one connection.
- Open the device page → **⋮ → Download diagnostics**. The file shows whether HA is connected, and
  through which proxy. All keys are redacted.
</details>

<details>
<summary><b>Pairing failed</b></summary>

Wait until the Sphere blinks in pairing mode again (about 30 seconds), keep it close to a proxy, and retry.
If the card belongs to a Sphere that's already paired, click **Ignore**.
</details>

<details>
<summary><b>I want to use the Olight app again</b></summary>

Delete the Sphere's device in Home Assistant. That factory-resets it. Then pair it in the Olight app.
Deleting the *whole integration* deletes the network keys, so factory-reset your Spheres first.
</details>

<details>
<summary><b>Debug logging</b></summary>

```yaml
logger:
  logs:
    custom_components.olight_sphere: debug
```
</details>

## 🗺️ Roadmap

- [x] On/off, brightness, colour, white mode, 25 scenes
- [x] Battery, countdown, sleep mode, identify
- [x] Self-healing connection with proxy failover
- [x] Effects card with one-tap buttons and favourites
- [ ] DIY / custom scenes
- [ ] Button-press events (for automations and Bash-A-Mole-style games)
- [ ] Charging state
- [ ] Music mode (if the lamp supports it without the phone's microphone)
- [ ] One "all Spheres" light that changes every lamp at exactly the same moment

Want to help reverse-engineer the remaining features? The bench CLI (`tools/olight_cli.py watch`)
prints every message a Sphere sends. Issues and PRs are very welcome!

## 🧪 Development

```bash
uv venv -p 3.13 && uv pip install -r requirements_test.txt
.venv/bin/pytest                         # protocol library, simulator and Home Assistant tests
python tools/olight_cli.py --help        # pair and control Spheres directly from a computer
```

## 🙏 Credits

Built on public detective work by the community:
- [tuya-ble-mesh issue #4](https://github.com/11z4t/tuya-ble-mesh/issues/4): the post-pairing handshake and vendor opcodes
- [Tuya Local](https://github.com/make-all/tuya-local): the Sphere's data-point map and scene names
- [olight-mesh](https://github.com/ebw44/olight-mesh) and [esp32-blemesh2mqtt](https://github.com/ludodefgh/esp32-blemesh2mqtt)

---

<sub>Not affiliated with or endorsed by Olight. "Olight" and "Olight Sphere" are trademarks of their respective owner.
Pairing a Sphere with Home Assistant removes it from the Olight app until it is factory-reset.</sub>
