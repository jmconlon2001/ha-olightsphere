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

POLL_INTERVAL = timedelta(minutes=5)
AVAILABILITY_TIMEOUT = timedelta(minutes=15)
RECONNECT_BACKOFF = (2, 5, 15, 30, 60, 120)

MANUFACTURER = "Olight"
MODEL = "Sphere"
