"""Constants for Zero Remote."""

from __future__ import annotations

DOMAIN = "zero_remote"

# What the Flipper is called in Home Assistant; it only advertises "HARmt"
DEVICE_NAME = "HA Remote on Flipper"

# Must match zr_profile.c in the Flipper app
SERVICE_UUID = "7a3e0001-5f2c-4c8b-9d1e-2b6f4a8c0e51"
RX_CHAR_UUID = "7a3e0002-5f2c-4c8b-9d1e-2b6f4a8c0e51"  # Home Assistant writes here
TX_CHAR_UUID = "7a3e0003-5f2c-4c8b-9d1e-2b6f4a8c0e51"  # the Flipper notifies here

CONF_TOKEN = "token"
CONF_ENTITIES = "entities"

MAX_ENTITIES = 48  # ZR_MAX_ENTITIES in zr_proto.h

# Entity domains the Flipper can show. Sensors and binary sensors are read only.
SUPPORTED_DOMAINS = [
    "automation",
    "binary_sensor",
    "button",
    "climate",
    "cover",
    "fan",
    "humidifier",
    "input_boolean",
    "input_button",
    "input_number",
    "input_select",
    "light",
    "lock",
    "media_player",
    "scene",
    "script",
    "select",
    "sensor",
    "siren",
    "switch",
    "valve",
]

SIGNAL_CONNECTION = f"{DOMAIN}_connection_{{}}"
