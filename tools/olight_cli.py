"""Bench CLI: provision and control Olight Spheres directly from this computer (plan phase 3).

Usage (from the repo root, with the .venv active):
    python tools/olight_cli.py scan
    python tools/olight_cli.py provision [ADDRESS]
    python tools/olight_cli.py on|off [NODE]
    python tools/olight_cli.py white BRIGHTNESS [NODE]            # 1..255
    python tools/olight_cli.py colour HUE SAT [BRIGHTNESS] [NODE]  # 0..360, 0..100
    python tools/olight_cli.py scene NAME_OR_NUMBER [NODE]
    python tools/olight_cli.py countdown SECONDS [NODE]
    python tools/olight_cli.py sleep on|off [NODE]
    python tools/olight_cli.py read [NODE]
    python tools/olight_cli.py dp DP TYPE VALUE [NODE]             # TYPE: bool|value|enum
    python tools/olight_cli.py watch [SECONDS]
    python tools/olight_cli.py identify [NODE]
    python tools/olight_cli.py reset [NODE]                        # unprovision (factory reset) the node

Network keys and node device keys are stored in keys.json (git-ignored). Keep it private.
Turn off Bluetooth on phones running the Olight app first: the Sphere accepts one GATT connection.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "olight_sphere"))

from bleak import BleakClient, BleakScanner  # noqa: E402
from bleak.backends.device import BLEDevice  # noqa: E402
from bleak.backends.scanner import AdvertisementData  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from olight_mesh import tuya_vendor as tv  # noqa: E402
from olight_mesh.bearer import GattBearer  # noqa: E402
from olight_mesh.client import MeshClient  # noqa: E402
from olight_mesh.models import Op, access_message  # noqa: E402
from olight_mesh.network import NetworkKeys  # noqa: E402
from olight_mesh.provisioning import Provisioner  # noqa: E402
from olight_mesh.proxy import MESH_PROVISIONING_SERVICE, MESH_PROXY_SERVICE, FilterType, set_filter_type  # noqa: E402
from olight_mesh.sphere import (  # noqa: E402
    Sphere,
    configure_new_sphere,
    hue_to_mesh,
    mesh_to_hue,
    mesh_to_sat,
    sat_to_mesh,
)
from olight_mesh.state import NetworkState, NodeInfo  # noqa: E402

STATE_FILE = Path("keys.json")
_LOGGER = logging.getLogger("olight_cli")


# --------------------------------------------------------------------------- state


def load_state() -> NetworkState:
    if STATE_FILE.exists():
        state = NetworkState.from_dict(json.loads(STATE_FILE.read_text()))
    else:
        state = NetworkState.create()
        print(f"Created a new mesh network; keys saved to {STATE_FILE.resolve()}")
    state.on_reserve = lambda: save_state(state)
    save_state(state)
    return state


def save_state(state: NetworkState) -> None:
    STATE_FILE.write_text(json.dumps(state.to_dict(), indent=2))
    STATE_FILE.chmod(0o600)


def pick_node(state: NetworkState, node: str | None) -> NodeInfo:
    if not state.nodes:
        sys.exit("No provisioned Spheres yet. Run: olight_cli.py provision")
    if node is None:
        if len(state.nodes) > 1:
            sys.exit(f"Several nodes; pass one of: {', '.join(state.nodes)}")
        return next(iter(state.nodes.values()))
    info = state.node(int(node, 16) if node.lower().startswith("0x") else int(node))
    if info is None:
        sys.exit(f"Unknown node {node}; known: {', '.join(state.nodes)}")
    return info


# --------------------------------------------------------------------------- scanning


def unprovisioned_uuid(adv: AdvertisementData) -> bytes | None:
    data = adv.service_data.get(MESH_PROVISIONING_SERVICE)
    if data and len(data) >= 16 and tv.tuya_product_id(bytes(data[:16])) is not None:
        return bytes(data[:16])  # any Tuya-format mesh device; Spheres are flagged in the listing
    return None


async def scan(
    timeout: float,
) -> tuple[list[tuple[BLEDevice, AdvertisementData, bytes]], list[tuple[BLEDevice, AdvertisementData]]]:
    found = await BleakScanner.discover(
        timeout=timeout, return_adv=True, service_uuids=[MESH_PROVISIONING_SERVICE, MESH_PROXY_SERVICE]
    )
    unprov, proxies = [], []
    for dev, adv in found.values():
        if (uuid := unprovisioned_uuid(adv)) is not None:
            unprov.append((dev, adv, uuid))
        elif MESH_PROXY_SERVICE in adv.service_data:
            proxies.append((dev, adv))
    unprov.sort(key=lambda t: -t[1].rssi)
    proxies.sort(key=lambda t: -t[1].rssi)
    return unprov, proxies


def advertises_network(adv: AdvertisementData, network_id: bytes) -> bool:
    """True if the proxy advertisement carries this network's Network ID."""
    data = adv.service_data.get(MESH_PROXY_SERVICE)
    return bool(data) and data[0] == 0x00 and bytes(data[1:9]) == network_id


async def find_proxy(prefer: str, network_id: bytes, timeout: float = 15.0) -> BLEDevice:
    """The just-provisioned node (Node Identity advert), else any Sphere of this network after half the timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _, proxies = await scan(3.0)
        for dev, _ in proxies:
            if dev.address.lower() == prefer.lower():
                return dev
        if time.monotonic() > deadline - timeout / 2:
            ours = [dev for dev, adv in proxies if advertises_network(adv, network_id)]
            if ours:
                return ours[0]  # never a proxy of another network (e.g. Home Assistant's)
    sys.exit("No provisioned Sphere (mesh proxy) of this network found nearby")


async def our_proxies(network_id: bytes, timeout: float = 6.0) -> list[tuple[BLEDevice, int]]:
    """Spheres advertising this network's Network ID, strongest signal first."""
    found = await BleakScanner.discover(timeout=timeout, return_adv=True, service_uuids=[MESH_PROXY_SERVICE])
    out = [(dev, adv.rssi) for dev, adv in found.values() if advertises_network(adv, network_id)]
    return sorted(out, key=lambda t: -t[1])


# --------------------------------------------------------------------------- connections


class ProxySession:
    """Connected GATT proxy + MeshClient."""

    def __init__(self, state: NetworkState) -> None:
        self.state = state
        self.ble: BleakClient | None = None
        self.client: MeshClient | None = None

    async def __aenter__(self) -> MeshClient:
        network_id = NetworkKeys.from_net_key(bytes.fromhex(self.state.net_key)).network_id
        candidates = await our_proxies(network_id)
        if not candidates:
            sys.exit("No Sphere of this network is advertising nearby (is HA or a phone holding every one?)")
        last_exc: Exception | None = None
        for dev, rssi in candidates:  # strongest first; skip Spheres busy with another connection (e.g. HA)
            print(f"Connecting to proxy {dev.address} (rssi {rssi}) ...")
            self.ble = BleakClient(dev, timeout=15.0)
            try:
                await self.ble.connect()
                break
            except (TimeoutError, OSError, BleakError) as exc:
                last_exc = exc
                print(f"  failed ({exc!r}); trying the next Sphere")
        else:
            raise SystemExit(f"Could not connect to any Sphere: {last_exc!r}")
        bearer = GattBearer(self.ble)
        self.client = MeshClient(
            net_keys=NetworkKeys.from_net_key(bytes.fromhex(self.state.net_key)),
            app_key=bytes.fromhex(self.state.app_key),
            iv_index=self.state.iv_index,
            address=self.state.provisioner_address,
            seq_source=self.state.next_seq,
            send=bearer.send,
        )
        for node in self.state.nodes.values():
            self.client.device_keys[node.unicast] = bytes.fromhex(node.device_key)
        bearer.set_handler(self.client.handle_proxy_message)
        await bearer.start()
        status = await self.client.send_proxy_config(set_filter_type(FilterType.REJECT_LIST))
        _LOGGER.debug("proxy filter status %s", status.hex() if status else None)
        return self.client

    async def __aexit__(self, *exc) -> None:
        save_state(self.state)
        if self.ble is not None:
            await self.ble.disconnect()


# --------------------------------------------------------------------------- commands


async def cmd_scan(args, state: NetworkState) -> None:
    unprov, proxies = await scan(args.timeout)
    print("Unprovisioned Tuya mesh devices:")
    for dev, adv, uuid in unprov:
        kind = "Olight Sphere" if tv.is_olight_sphere(uuid) else "other Tuya mesh device"
        product = tv.tuya_product_id(uuid).decode()
        print(f"  {dev.address}  rssi={adv.rssi}  uuid={uuid.hex()}  product={product}  ({kind})")
    print("Provisioned mesh proxies (any network):")
    for dev, adv in proxies:
        print(f"  {dev.address}  rssi={adv.rssi}  name={adv.local_name}")


async def cmd_provision(args, state: NetworkState) -> None:
    unprov, _ = await scan(args.timeout)
    if args.address:
        unprov = [u for u in unprov if u[0].address.lower() == args.address.lower()]
    else:  # without an explicit address only pair known Olight Spheres
        unprov = [u for u in unprov if tv.is_olight_sphere(u[2])]
    if not unprov:
        sys.exit("No unprovisioned Olight Sphere found. Factory-reset it and keep it close.")
    dev, adv, uuid = unprov[0]
    print(f"Provisioning {dev.address} (uuid {uuid.hex()}, rssi {adv.rssi}) ...")

    async with BleakClient(dev, timeout=20.0) as ble:
        bearer = GattBearer(ble, provisioning=True)
        prov = Provisioner(bearer.send)
        bearer.set_handler(prov.handle_proxy_message)
        await bearer.start()
        if args.unicast is not None:  # e.g. a range Home Assistant will not use; see README
            state.next_unicast = max(state.next_unicast, args.unicast)
        unicast = state.next_unicast
        result = await prov.provision(
            net_key=bytes.fromhex(state.net_key), key_index=0, iv_index=state.iv_index, unicast=unicast
        )
    t_complete = time.monotonic()
    state.allocate(result.num_elements)
    node = NodeInfo(unicast, result.device_key.hex(), uuid.hex(), dev.address, result.num_elements)
    state.add_node(node)
    save_state(state)
    print(f"Provisioned as 0x{unicast:04X} ({result.num_elements} elements). Configuring (must finish < 30 s) ...")

    configured = asyncio.Event()
    try:
        await configure_after_provisioning(state, dev, unicast, result, t_complete, configured)
    except BaseException:
        if configured.is_set():  # configured in time: the Sphere stays provisioned, so keep its keys
            print("Configured, but the 40 s check did not finish; the Sphere is kept. Check it with: read")
            raise
        state.remove_node(unicast)  # the Sphere unprovisions itself ~30 s after an incomplete setup
        save_state(state)
        print("Setup failed; the Sphere should return to pairing mode within ~30 s. Retry provision.")
        raise


async def configure_after_provisioning(state, dev, unicast, result, t_complete, configured: asyncio.Event) -> None:
    network_id = NetworkKeys.from_net_key(bytes.fromhex(state.net_key)).network_id
    proxy_dev = await find_proxy(dev.address, network_id, timeout=12.0)
    async with BleakClient(proxy_dev, timeout=20.0) as ble:
        bearer = GattBearer(ble)
        client = MeshClient(
            net_keys=NetworkKeys.from_net_key(bytes.fromhex(state.net_key)),
            app_key=bytes.fromhex(state.app_key),
            iv_index=state.iv_index,
            address=state.provisioner_address,
            seq_source=state.next_seq,
            send=bearer.send,
        )
        client.device_keys[unicast] = result.device_key
        bearer.set_handler(client.handle_proxy_message)
        await bearer.start()
        await client.send_proxy_config(set_filter_type(FilterType.REJECT_LIST))
        composition = await configure_new_sphere(client, unicast)
        configured.set()
        print(f"Configured in {time.monotonic() - t_complete:.1f} s after provisioning.")
        print(f"Composition: CID=0x{composition.cid:04X} PID=0x{composition.pid:04X} VID=0x{composition.vid:04X}")
        for i, el in enumerate(composition.elements):
            print(f"  element {i}: SIG {[hex(m) for m in el.sig_models]} vendor {[hex(m) for m in el.vendor_models]}")
        print("Verifying it stays provisioned: waiting 40 s, then sending Generic OnOff Get ...")
        await asyncio.sleep(40)
        params = await client.request(unicast, access_message(Op.ONOFF_GET), Op.ONOFF_STATUS, timeout=4.0, attempts=3)
        print(f"Still responding after 40 s (on={bool(params[0])}). Provisioning OK.")
    save_state(state)


def print_state(sphere: Sphere) -> None:
    s = sphere.state
    scene = tv.SCENES.get(s.scene, s.scene) if s.scene is not None else None
    print(
        f"on={s.on} mode={s.mode.value} lightness={s.lightness} hue={mesh_to_hue(s.hue):.0f} "
        f"sat={mesh_to_sat(s.saturation):.0f}% scene={scene} battery={s.battery}% "
        f"countdown={s.countdown}s sleep={s.sleep}"
    )
    other = {dp: v.value for dp, v in s.dps.items() if dp not in (7, 102, 103, 104)}
    if other:
        print(f"other DPs: {other}")


async def with_sphere(state: NetworkState, node_arg: str | None, action) -> None:
    node = pick_node(state, node_arg)
    async with ProxySession(state) as client:
        sphere = Sphere(client, node.unicast)
        await action(sphere)


def parse_scene(value: str) -> int:
    if value.isdigit():
        return int(value)
    for name, num in tv.SCENE_BY_NAME.items():
        if name.lower() == value.lower():
            return num
    sys.exit(f"Unknown scene {value!r}. Known: {', '.join(tv.SCENE_BY_NAME)}")


async def cmd_watch(args, state: NetworkState) -> None:
    async with ProxySession(state) as client:

        def show(src: int, dst: int, opcode: int, params: bytes) -> None:
            extra = ""
            if opcode == tv.OP_STATUS:
                values, rest = tv.parse_status(params)
                extra = f" dps={[(v.dp, v.value) for v in values]} rest={rest.hex()}"
            print(f"{time.strftime('%X')} 0x{src:04X}->0x{dst:04X} op=0x{opcode:X} {params.hex()}{extra}")

        client.add_listener(show)
        print(f"Listening for {args.seconds} s (press the Sphere's button to see events) ...")
        await asyncio.sleep(args.seconds)


async def cmd_reset(args, state: NetworkState) -> None:
    node = pick_node(state, args.node)
    async with ProxySession(state) as client:
        await client.request(
            node.unicast, access_message(Op.NODE_RESET), Op.NODE_RESET_STATUS, device_key=True, timeout=4.0, attempts=2
        )
    state.remove_node(node.unicast)
    save_state(state)
    print(f"Node 0x{node.unicast:04X} reset and removed.")


DP_TYPES = {"bool": tv.DpType.BOOL, "value": tv.DpType.VALUE, "enum": tv.DpType.ENUM}
DP_MAX = {"bool": 1, "value": 0xFFFFFFFF, "enum": 0xFF}


def parse_dp_value(dp_type: str, value: str) -> int:
    if dp_type == "bool" and value.lower() in ("true", "on", "false", "off"):
        return int(value.lower() in ("true", "on"))
    try:
        number = int(value, 0)
    except ValueError:
        sys.exit(f"Invalid {dp_type} value {value!r}")
    if not 0 <= number <= DP_MAX[dp_type]:
        sys.exit(f"{dp_type} value must be 0..{DP_MAX[dp_type]}")
    return number


async def run(args) -> None:
    c = args.command
    if c == "scan":  # read-only: never creates keys.json
        return await cmd_scan(args, None)
    state = load_state()
    if c == "provision":
        return await cmd_provision(args, state)
    if c == "watch":
        return await cmd_watch(args, state)
    if c == "reset":
        return await cmd_reset(args, state)

    async def act(sphere: Sphere) -> None:
        await sphere.refresh()
        if c in ("on", "off"):
            await sphere.set_power(c == "on")
        elif c == "white":
            await sphere.set_white(tv.brightness_to_lightness(args.brightness))
        elif c == "colour":
            await sphere.set_colour(
                hue_to_mesh(args.hue), sat_to_mesh(args.sat), tv.brightness_to_lightness(args.brightness)
            )
        elif c == "scene":
            await sphere.set_scene(parse_scene(args.scene))
        elif c == "countdown":
            await sphere.set_countdown(args.seconds)
        elif c == "sleep":
            await sphere.set_sleep(args.value == "on")
        elif c == "dp":
            await sphere.write_dp(args.dp, DP_TYPES[args.type], parse_dp_value(args.type, args.value))
        elif c == "identify":
            await sphere.identify()
        if c != "read":
            await asyncio.sleep(0.5)
            await sphere.refresh()
        print_state(sphere)

    await with_sphere(state, getattr(args, "node", None), act)


def main() -> None:
    p = argparse.ArgumentParser(description="Olight Sphere bench CLI")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--timeout", type=float, default=8.0)
    s = sub.add_parser("provision")
    s.add_argument(
        "--unicast",
        type=lambda v: int(v, 0),
        help="lowest mesh address to assign (e.g. 0x0100), so it cannot collide with Home Assistant's allocations",
    )
    s.add_argument("address", nargs="?")
    s.add_argument("--timeout", type=float, default=10.0)
    for name in ("on", "off", "read", "identify", "reset"):
        sub.add_parser(name).add_argument("node", nargs="?")
    s = sub.add_parser("white")
    s.add_argument("brightness", type=int)
    s.add_argument("node", nargs="?")
    s = sub.add_parser("colour")
    s.add_argument("hue", type=float)
    s.add_argument("sat", type=float)
    s.add_argument("brightness", type=int, nargs="?", default=200)
    s.add_argument("node", nargs="?")
    s = sub.add_parser("scene")
    s.add_argument("scene")
    s.add_argument("node", nargs="?")
    s = sub.add_parser("countdown")
    s.add_argument("seconds", type=int)
    s.add_argument("node", nargs="?")
    s = sub.add_parser("sleep")
    s.add_argument("value", choices=["on", "off"])
    s.add_argument("node", nargs="?")
    s = sub.add_parser("dp")
    s.add_argument("dp", type=int)
    s.add_argument("type", choices=list(DP_TYPES))
    s.add_argument("value")
    s.add_argument("node", nargs="?")
    s = sub.add_parser("watch")
    s.add_argument("seconds", type=float, nargs="?", default=60.0)
    args = p.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
