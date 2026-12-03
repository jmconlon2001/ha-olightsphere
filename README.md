# Olight Sphere for Home Assistant

[![Validate](https://github.com/jmconlon2001/ha-olightsphere/actions/workflows/validate.yml/badge.svg)](https://github.com/jmconlon2001/ha-olightsphere/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
![Home Assistant 2025.2+](https://img.shields.io/badge/Home%20Assistant-2025.2%2B-41BDF5)
[![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/jmconlon2001)

A custom integration that controls Olight Sphere lamps over Bluetooth Mesh. It talks to the lamps
directly through Home Assistant's Bluetooth stack: a local adapter or ESPHome Bluetooth proxies.
It uses no cloud service, Tuya gateway or Olight app.

Home Assistant creates and owns the mesh network. A Sphere paired with Home Assistant no longer
works with the Olight app until it is factory-reset.

If this integration is useful to you, you can support its development:

<a href="https://buymeacoffee.com/jmconlon2001"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy me a coffee" height="50"></a>

## Entities

Per Sphere:

| Entity | Platform | Source |
|---|---|---|
| Light: on/off, brightness, HS colour, white mode, 25 scene effects | `light` | Generic OnOff, Light Lightness, Light HSL, Tuya DP 102 |
| Battery (%) | `sensor` | Tuya DP 103 |
| Charging | `binary_sensor` | Tuya DP 103 reports published to a group |
| Sleep mode | `switch` | Tuya DP 104 |
| Countdown (minutes; the lamp turns off at 0) | `number` | Tuya DP 7 |
| Identify (lamp blinks) | `button` | Health Attention |

With two or more Spheres, the integration also creates `light.olight_sphere_mesh_all_spheres`. It
broadcasts each command to the mesh all-nodes address, so every lamp changes in the same instant.
A Home Assistant light group sends one command per lamp instead.

Charging: while a Sphere charges, it publishes its battery level to a group address about once a
minute. On battery it does not, and placing it on or lifting it off the charger sends nothing. The
Charging sensor turns on with the first such report, within about a minute of charging starting,
and turns off about 2.5 minutes after the reports stop. It may also turn off once the lamp is full
while it is still on the base.

Scene effects: Fireplace, Colorful, Aurora, Fireworks, Fountain, Spiral, Red lightning, Confetti,
Butterflies, Flow, Gradient, Carousel, Magic ball, Lilac, Sunset, Vibrant, Red light, Blue sky,
Harvest, Ghost fire, Zombie, Purple ghost, Christmas, Candy cane, Snow.

## Requirements

- Home Assistant 2025.2 or later, with the Bluetooth integration configured.
- A connectable Bluetooth adapter or ESPHome Bluetooth proxy (`bluetooth_proxy: active: true`)
  within range of at least one Sphere.
- One free connection slot on that proxy. ESPHome proxies have 3 slots. The integration keeps one
  GATT connection open. The Spheres relay mesh traffic, so one connection reaches every lamp.

## Install

HACS: add `https://github.com/jmconlon2001/ha-olightsphere` as a custom repository (category
Integration). Install Olight Sphere, then restart Home Assistant.

Manual: copy `custom_components/olight_sphere` to `config/custom_components/`, then restart.

## Pair a Sphere

1. Put the Sphere in pairing mode. It flashes green for 3 minutes.
   - New Sphere: charge it to unlock it. Turn it on, then press the switch 3 or more times.
   - Sphere used with the Olight app: open it in the app and select Restore factory settings.
2. Turn off Bluetooth on the phone. A Sphere accepts one GATT connection at a time.
3. In Home Assistant, open Settings > Devices & services. Accept the discovered Olight Sphere.
   Without a discovery card: Add integration > Olight Sphere > Pair a nearby Sphere.

Pairing takes about 15 seconds. Repeat for each Sphere. All Spheres join the same network.

If pairing fails, put the Sphere in pairing mode again and retry. The discovery card reappears
after a failed attempt. The Sphere discards an incomplete pairing after about 30 seconds.

### Pair with a computer when no proxy can

Pairing needs a direct GATT connection to the Sphere. If every proxy fails (`timeout waiting for
provisioning PDU 0x01`, `ESP_GATT_ERROR`), pair it from a computer with the bench CLI, using the
network's keys, then add it to Home Assistant:

1. Get a `keys.json` with this network's keys: the file the network was imported from, or a copy
   of `data` from `config/.storage/olight_sphere.network` with `provisioner_address` set to `1`
   and `nodes` set to `{}`. The CLI and Home Assistant must use different source addresses.
2. `python tools/olight_cli.py provision --unicast 0x0100`. The address range keeps clear of the
   addresses Home Assistant assigns.
3. Add integration > Olight Sphere > Add Spheres paired by the bench CLI. Paste `keys.json`.

Home Assistant adds the Spheres it does not know and reloads. It rejects a `keys.json` from a
different network, and nodes whose addresses overlap a Sphere it already has.

### Import a network from the bench CLI

If you paired Spheres with `tools/olight_cli.py`, select Add integration > Olight Sphere > Import a
network from the bench CLI, and paste the contents of `keys.json`. The Spheres keep working without
a reset. Home Assistant uses mesh source address `0x0002`; the CLI uses `0x0001`. Both can run at
the same time if each connects through a different Sphere.

## Effects card

The integration serves `custom:olight-sphere-effects-card` and loads it on every dashboard. No
resource configuration is needed.

![Effects card](docs/effects-card.png)

- One button per effect. The active effect is highlighted.
- Star an effect to add it to Favourites. Favourites are stored in Home Assistant user data
  (`frontend/set_user_data`, key `olight_sphere_effect_favorites`), so they follow the user across
  devices. If user data is unavailable, the card falls back to `localStorage`.
- Power button, brightness slider, White and Colour shortcuts. Colour opens the more-info dialog.

```yaml
type: custom:olight-sphere-effects-card
entity: light.olight_sphere_xxxx
name: Living room          # optional
default_view: favorites    # favorites | all
show_brightness: true      # optional, default true
```

## Services

`olight_sphere.write_dp` writes one Tuya data point. `olight_sphere.read_dps` reads data points and
returns them as a service response. Both target Sphere lights. On the All Spheres light, they act
on every Sphere.

```yaml
action: olight_sphere.write_dp
target:
  entity_id: light.olight_sphere_xxxx
data:
  dp: 104        # sleep mode
  type: bool     # bool | value | enum | raw (hex)
  value: "on"
```

```yaml
action: olight_sphere.read_dps
target:
  entity_id: light.olight_sphere_xxxx
data:
  dps: [7, 101, 102, 103, 104, 105]
response_variable: dps
```

Known data points: 7 countdown (s), 101 countdown remaining (s), 102 scene, 103 battery (%),
104 sleep mode, 105 unknown boolean.

## Connection behaviour

Option: Settings > Devices & services > Olight Sphere > Configure > Always connected (default on).

- On: one GATT connection stays open. Status changes from the lamps arrive immediately.
- Off: the integration connects for commands and for the 5-minute refresh, then closes the link
  after 60 seconds idle. This frees the proxy slot. Changes made on the lamp appear at the next
  refresh.

In both modes:

- The integration connects to the Sphere with the strongest signal that advertises this network's
  Network ID (service `0x1828`).
- A keepalive (Generic OnOff Get) runs every 60 seconds. Two consecutive failures close the link
  and reconnect.
- After a disconnect, reconnect attempts back off from 2 to 120 seconds. A new advertisement from
  the mesh triggers an immediate attempt.
- Entities stay available for 90 seconds while reconnecting, and become unavailable after
  15 minutes without contact.
- A command that gets no response rebuilds the link and retries once.
- Every Sphere is fully refreshed every 5 minutes. Status messages the lamps send in between are
  applied immediately.
- If no Sphere responds for 15 minutes, a repair issue (`olight_sphere.no_contact`) appears under
  Settings > Repairs. It clears when a Sphere responds.

## Removal

- Deleting a Sphere's device sends Config Node Reset (if reachable) and removes its keys.
- Deleting the integration deletes the network keys from `.storage/olight_sphere.network`.
  Factory-reset the Spheres with the Olight app afterwards.

## Troubleshooting

- Unavailable: check that a proxy with `active: true` is in range and that no phone is connected
  to the lamp. Download diagnostics from the device page. Diagnostics show the connection state
  and proxy address. Keys are redacted.
- Debug logging:

  ```yaml
  logger:
    logs:
      custom_components.olight_sphere: debug
  ```

## Protocol notes

- The Sphere is a Tuya Bluetooth SIG Mesh node (CID `0x07D0`, PID `0x0200`). Device UUID bytes
  8 to 15 hold the Tuya product key. Known keys: `d0dpga0h`, `tnlelbzb`.
- After AppKey Add, the lamp requires at least one 1-byte Config Set within about 30 seconds, or it
  unprovisions itself. The integration reads and writes back Beacon, Default TTL, GATT Proxy and
  Network Transmit. It does not send Model App Bind.
- Tuya vendor opcodes: `C9 D0 07` write, `CC D0 07` read, `CD D0 07` status, `CA D0 07` time.
  The lamp answers a read with one status message per data point.
- White mode: vendor write `00`, then Light Lightness Set. Colour: vendor write `01`, DP 102 = 7,
  then Light HSL Set. Dim a scene with Light HSL Set; Light Lightness Set switches to white.
- In white mode the lamp's Light HSL Status carries stale lightness. The integration reads Light
  Lightness instead.
- A charging Sphere publishes DP 103 (battery) to group `0xD000` about every 55 seconds. Replies
  to polls are addressed to the poller and do not indicate charging.

## Not implemented

- DIY scenes, music mode, button events. The protocol for these is unknown.
- Reply to the lamp's time requests (`CA D0 07 8b01`).
- Firmware updates.

## Development

```bash
uv venv -p 3.13
uv pip install -r requirements_test.txt
.venv/bin/pytest                                   # Python tests
node --test tests/frontend/*.test.mjs              # effects card tests
python tools/olight_cli.py --help                  # bench CLI
```

Layout:

- `custom_components/olight_sphere/olight_mesh/`: mesh stack with no Home Assistant imports.
  Crypto, network and transport layers, proxy SAR, PB-GATT provisioning, Tuya data points.
- `custom_components/olight_sphere/network.py`: connection management, keepalive, provisioning.
- `custom_components/olight_sphere/frontend/`: effects card.
- `tests/`: Mesh Profile sample data, Olight app captures, simulated Sphere, Home Assistant tests.
- `tools/olight_cli.py`: pair, control and monitor Spheres from a computer.

## Support

Development and the reverse engineering behind this integration are done in spare time. Support it at
[buymeacoffee.com/jmconlon2001](https://buymeacoffee.com/jmconlon2001), or use the Sponsor button
at the top of the GitHub repository.

<a href="https://buymeacoffee.com/jmconlon2001"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy me a coffee" height="50"></a>

## References

- [tuya-ble-mesh issue #4](https://github.com/11z4t/tuya-ble-mesh/issues/4): post-pairing Config Set, vendor opcodes
- [Tuya Local](https://github.com/make-all/tuya-local): data point map and scene names
- [olight-mesh](https://github.com/ebw44/olight-mesh), [esp32-blemesh2mqtt](https://github.com/ludodefgh/esp32-blemesh2mqtt)

Not affiliated with Olight. Olight and Olight Sphere are trademarks of their owner. MIT license.
