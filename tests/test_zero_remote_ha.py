"""Zero Remote on a minimal Home Assistant core: commands, state updates and the config flow.

The BLE link is replaced by a fake session; the protocol itself is covered by
test_zero_remote_protocol.py.
"""

from __future__ import annotations

import asyncio
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from .conftest import HAS_HA

pytestmark = pytest.mark.skipif(not HAS_HA, reason="Home Assistant is not installed")

ADDRESS = "AA:BB:CC:DD:EE:FF"
TOKEN = "00112233445566778899aabbccddeeff"


class FakeSession:
    def __init__(self) -> None:
        self.ready = True
        self.lists: list[tuple[int, list]] = []
        self.states: list[tuple[int, str]] = []
        self.on_command = None

    async def send_list(self, generation, items):
        self.lists.append((generation, items))

    async def send_state(self, idx, state):
        self.states.append((idx, state))


def run_in_hass(body):
    async def main(tmp):
        from homeassistant import config_entries, loader
        from homeassistant.core import HomeAssistant
        from homeassistant.helpers import (
            area_registry,
            category_registry,
            device_registry,
            entity_registry,
            floor_registry,
            label_registry,
        )

        hass = HomeAssistant(tmp)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        for reg in (area_registry, floor_registry, label_registry, category_registry, device_registry, entity_registry):
            await reg.async_load(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        await hass.async_start()
        try:
            await body(hass)
        finally:
            await hass.async_stop(force=True)

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(main(tmp))


def make_entry(entities):
    from homeassistant.config_entries import ConfigEntry

    return ConfigEntry(
        data={"address": ADDRESS, "token": TOKEN},
        discovery_keys=MappingProxyType({}),
        domain="zero_remote",
        minor_version=1,
        options={"entities": entities},
        source="user",
        subentries_data=None,
        title="Zero Remote",
        unique_id=ADDRESS,
        version=1,
    )


async def settle(hass):
    for _ in range(5):
        await hass.async_block_till_done()


def test_commands_call_services_and_answer_with_the_state():
    async def body(hass):
        from custom_components.zero_remote.device import ZeroRemoteDevice

        hass.states.async_set("light.lamp", "off", {"friendly_name": "Lamp"})
        hass.states.async_set("scene.movie", "unknown", {"friendly_name": "Movie night"})
        hass.states.async_set("sensor.temp", "20.25", {"unit_of_measurement": "°C"})
        calls = []

        async def toggle(call):
            calls.append(("light.toggle", dict(call.data)))
            hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp", "brightness": 255})

        async def scene_on(call):
            calls.append(("scene.turn_on", dict(call.data)))

        hass.services.async_register("light", "toggle", toggle)
        hass.services.async_register("scene", "turn_on", scene_on)

        entry = make_entry(["light.lamp", "scene.movie", "sensor.temp"])
        device = ZeroRemoteDevice(hass, entry)
        device._track_states()
        session = FakeSession()
        device._session = session
        await device._async_send_list()
        gen, items = session.lists[-1]
        assert items == [
            ("light", "off", "Lamp"),
            ("scene", "run", "Movie night"),
            ("sensor", "20.2°C", "sensor.temp"),
        ]

        device._on_command(gen, 0, "ok")
        await settle(hass)
        assert calls == [("light.toggle", {"entity_id": ["light.lamp"]})] or calls == [
            ("light.toggle", {"entity_id": "light.lamp"})
        ]
        assert (0, "100%") in session.states  # from the state change and the answer

        session.states.clear()
        device._on_command(gen, 1, "ok")
        await settle(hass)
        assert calls[-1][0] == "scene.turn_on"
        assert session.states == [(1, "run")]  # no state change, but the Flipper hears back

        session.states.clear()
        device._on_command(gen, 2, "ok")  # read only: just clears the pending mark
        device._on_command(gen - 1, 0, "ok")  # an old list: ignored
        device._on_command(gen, 9, "ok")  # past the end: ignored
        await settle(hass)
        assert session.states == [(2, "20.2°C")]
        assert len(calls) == 2

        await device.async_update_entities(["sensor.temp"])
        assert session.lists[-1][1] == [("sensor", "20.2°C", "sensor.temp")]
        assert session.lists[-1][0] != gen
        session.states.clear()
        hass.states.async_set("light.lamp", "off")  # no longer followed
        hass.states.async_set("sensor.temp", "19", {"unit_of_measurement": "°C"})
        await settle(hass)
        assert session.states == [(0, "19°C")]
        device._unsub_states()

    run_in_hass(body)


def test_failed_service_still_answers():
    async def body(hass):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.zero_remote.device import ZeroRemoteDevice

        hass.states.async_set("switch.pump", "off")

        async def broken(call):
            raise HomeAssistantError("pump offline")

        hass.services.async_register("switch", "toggle", broken)
        device = ZeroRemoteDevice(hass, make_entry(["switch.pump"]))
        session = FakeSession()
        device._session = session
        await device._async_send_list()
        device._on_command(session.lists[-1][0], 0, "ok")
        await settle(hass)
        assert session.states == [(0, "off")]

    run_in_hass(body)


def flow_for(hass):
    from custom_components.zero_remote.config_flow import ZeroRemoteConfigFlow

    flow = ZeroRemoteConfigFlow()
    flow.hass = hass
    flow.handler = "zero_remote"
    flow.flow_id = "test"
    flow.context = {"source": "user"}
    return flow


def test_config_flow_pairs_and_picks_entities():
    async def body(hass):
        from custom_components.zero_remote import config_flow
        from custom_components.zero_remote.const import SERVICE_UUID
        from custom_components.zero_remote.protocol import InvalidPinError

        info = SimpleNamespace(address=ADDRESS, name="HARmt", service_uuids=[SERVICE_UUID])
        other = SimpleNamespace(address="11:22:33:44:55:66", name="Phone", service_uuids=[])
        flow = flow_for(hass)
        pair = AsyncMock(side_effect=[InvalidPinError, None])
        with (
            patch.object(config_flow, "async_discovered_service_info", return_value=[info, other]),
            patch.object(config_flow, "async_pair", pair),
        ):
            result = await flow.async_step_user()
            assert result["type"] == "form" and result["step_id"] == "user"

            result = await flow.async_step_user({"address": ADDRESS})
            assert result["step_id"] == "pair"

            result = await flow.async_step_pair({"pin": "12ab"})
            assert result["errors"] == {"pin": "invalid_pin"}
            assert pair.await_count == 0

            result = await flow.async_step_pair({"pin": "123456"})
            assert result["errors"] == {"pin": "invalid_pin"}

            result = await flow.async_step_pair({"pin": " 123456 "})
            assert result["step_id"] == "entities"
            token = pair.await_args.args[3]
            assert pair.await_args.args[1:3] == (ADDRESS, "123456")

            result = await flow.async_step_entities({"entities": ["light.lamp"] * 49})
            assert result["errors"] == {"entities": "too_many"}

            result = await flow.async_step_entities({"entities": ["light.lamp"]})
            assert result["type"] == "create_entry"
            assert result["data"] == {"address": ADDRESS, "token": token.hex()}
            assert result["options"] == {"entities": ["light.lamp"]}
            assert len(token) == 16

    run_in_hass(body)


def test_config_flow_errors():
    async def body(hass):
        from custom_components.zero_remote import config_flow
        from custom_components.zero_remote.protocol import AlreadyPairedError, ZeroRemoteError

        with patch.object(config_flow, "async_discovered_service_info", return_value=[]):
            result = await flow_for(hass).async_step_user()
            assert result["type"] == "abort" and result["reason"] == "no_devices_found"

        flow = flow_for(hass)
        flow._address = ADDRESS
        for error, key in ((AlreadyPairedError, "already_paired"), (ZeroRemoteError, "cannot_connect"), (RuntimeError, "unknown")):
            with patch.object(config_flow, "async_pair", AsyncMock(side_effect=error)):
                result = await flow.async_step_pair({"pin": "123456"})
                assert result["errors"] == {"base": key}

    run_in_hass(body)


def test_manifest_matches_the_flipper_uuid():
    import json

    from custom_components.zero_remote.const import SERVICE_UUID

    from .conftest import ROOT

    manifest = json.loads((ROOT / "custom_components" / "zero_remote" / "manifest.json").read_text())
    assert manifest["bluetooth"][0]["service_uuid"] == SERVICE_UUID
    profile = (ROOT / "flipper_app" / "ha_remote" / "zr_profile.c").read_text()
    # 7a3e0001-5f2c-4c8b-9d1e-2b6f4a8c0e51, least significant byte first
    assert "{0x51, 0x0e, 0x8c, 0x4a, 0x6f, 0x2b, 0x1e, 0x9d, 0x8b, 0x4c, 0x2c, 0x5f, b, 0x00, 0x3e, 0x7a}" in profile


def test_reconnects_when_the_app_is_reopened():
    """Home Assistant doesn't report an unchanged advertisement again, so the
    device polls for a recently heard Flipper instead."""

    async def body(hass):
        from custom_components.zero_remote import device as device_mod
        from custom_components.zero_remote.device import ZeroRemoteDevice

        dev = ZeroRemoteDevice(hass, make_entry([]))
        now = 1000.0
        info = SimpleNamespace(time=now - 3)
        with (
            patch.object(device_mod, "monotonic_time_coarse", return_value=now),
            patch.object(device_mod.bluetooth, "async_last_service_info", return_value=info),
            patch.object(dev, "_schedule_connect") as schedule,
        ):
            dev._async_poll()
            assert schedule.call_count == 1  # heard 3 s ago: connect

            info.time = now - 60
            dev._async_poll()
            assert schedule.call_count == 1  # not heard for a minute: app closed

            info.time = now - 1
            dev.connected = True
            dev._async_poll()
            assert schedule.call_count == 1  # already connected

            dev.connected = False
            dev._retry_at = float("inf")
            dev._async_poll()
            assert schedule.call_count == 1  # backing off after a failure

            dev._retry_at = 0
            with patch.object(device_mod.bluetooth, "async_last_service_info", return_value=None):
                dev._async_poll()
            assert schedule.call_count == 1  # never heard

            dev._async_poll()
            assert schedule.call_count == 2

    run_in_hass(body)
