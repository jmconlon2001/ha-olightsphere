# Olight Sphere for Home Assistant

Local control of Olight Sphere lamps over Bluetooth Mesh. Works through Home Assistant's own Bluetooth
adapter or ESPHome Bluetooth proxies. No cloud, no Tuya gateway, no Olight app.

Home Assistant becomes the owner of the Spheres' mesh network. A Sphere paired with Home Assistant
can no longer be controlled by the Olight app, until you factory-reset it again.

## What you get

For each Sphere:

| Entity | What it does |
|---|---|
| Light | On/off, brightness, colour, white mode, and the app's scenes as effects (Aurora, Fireworks, Candy cane, and more) |
| Battery sensor | Battery charge in % |
| Sleep mode switch | The Sphere's sleep mode |
| Countdown number | Minutes until the lamp turns itself off (0 cancels) |
| Identify button | Makes the lamp blink |

Changes made with the lamp's own button show up in Home Assistant, because the Spheres report them.

## Requirements

- Home Assistant 2025.2 or newer, with the Bluetooth integration set up.
- Something that can make Bluetooth *connections* near your Spheres, either:
  - the Home Assistant host's own Bluetooth adapter, or
  - an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) with `active: true`.
- The integration keeps one Bluetooth connection open. Through that one connection it reaches every
  Sphere, because the lamps relay messages to each other.

## Install

1. Install the files, using either method:
   - **HACS:** add this repository as a custom repository (category *Integration*), then install
     *Olight Sphere*.
   - **Manually:** copy `custom_components/olight_sphere` into your Home Assistant
     `config/custom_components/` folder.
2. Restart Home Assistant.

## Pair a Sphere

1. Factory-reset the Sphere. In the Olight app, open the Sphere and choose **Restore factory settings**.
   The Sphere then blinks, waiting to be paired.
2. Turn off Bluetooth on any phone running the Olight app. A Sphere accepts only one connection at a time.
3. Home Assistant discovers the Sphere (**Settings → Devices & services**) and asks to pair it.
   Pairing takes about 15 seconds.
4. Pair more Spheres the same way. They join the same network.

If pairing fails, wait about 30 seconds until the Sphere blinks again, then retry.

### Already paired with the bench CLI?

Choose **Add integration → Olight Sphere → Import a network from the bench CLI**. Paste the contents of
`keys.json`. The Spheres keep working, with no reset needed.

## Removing

- **Delete a Sphere's device in Home Assistant:** this factory-resets the Sphere (if reachable) and forgets it.
- **Delete the whole integration:** this deletes the network keys. Factory-reset the Spheres afterwards
  with the Olight app.

## Bench CLI (development)

`tools/olight_cli.py` pairs and controls Spheres directly from a computer. It's useful for protocol
work. Run it with `python tools/olight_cli.py --help`.

## Development

```
uv venv -p 3.13 && uv pip install -r requirements_test.txt
.venv/bin/pytest
```

The protocol library in `custom_components/olight_sphere/olight_mesh/` has no Home Assistant
dependency. It is tested against the Bluetooth Mesh specification's sample data, byte strings
captured from the Olight app, and a simulated Sphere.

## Not supported yet

- DIY scenes
- Music mode
- The Bash-A-Mole game and button events
- Charging state

These need more reverse engineering of the Olight app.
