"""Constants for the Olight Sphere integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "olight_sphere"
NETWORK_UNIQUE_ID = "olight_sphere_mesh"  # one HA-owned mesh network per installation

STORAGE_KEY = f"{DOMAIN}.network"
STORAGE_VERSION = 1

# Provisioner (HA) unicast address. 0x0002 so a network imported from the bench CLI (0x0001)
# never shares a source address/sequence space with the CLI.
HA_PROVISIONER_ADDRESS = 0x0002
IMPORT_SEQ_MARGIN = 10_000  # skip ahead of the CLI's sequence numbers on import

POLL_INTERVAL = timedelta(minutes=5)  # full state refresh of every Sphere
KEEPALIVE_INTERVAL = timedelta(seconds=60)  # cheap OnOff Get that proves the link still works
LINK_FAILURES_BEFORE_RESET = 2  # consecutive failed keepalives/refreshes before forcing a reconnect
AVAILABILITY_TIMEOUT = timedelta(minutes=15)
# Charging lamps publish their battery level to a group about every 55 s; off after ~2.5 missed reports.
CHARGING_TIMEOUT = timedelta(seconds=150)
RECONNECT_GRACE = timedelta(seconds=90)  # stay "available" while reconnecting after a brief drop
RECONNECT_BACKOFF = (2, 5, 15, 30, 60, 120)
IDLE_DISCONNECT = 60.0  # seconds; "connect on demand" mode closes the link after this much idle time

CONF_KEEP_CONNECTED = "keep_connected"
ISSUE_NO_CONTACT = "no_contact"

MANUFACTURER = "Olight"
MODEL = "Sphere"
