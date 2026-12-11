"""Zero Remote: control Home Assistant from a Flipper Zero over Bluetooth proxies."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_ENTITIES
from .device import ZeroRemoteDevice

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.UPDATE,
]

type ZeroRemoteConfigEntry = ConfigEntry[ZeroRemoteDevice]


async def async_setup_entry(hass: HomeAssistant, entry: ZeroRemoteConfigEntry) -> bool:
    device = ZeroRemoteDevice(hass, entry)
    entry.runtime_data = device
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The Flipper only advertises while the app is open, so setup never waits for it
    await device.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ZeroRemoteConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def _async_options_updated(hass: HomeAssistant, entry: ZeroRemoteConfigEntry) -> None:
    await entry.runtime_data.async_update_entities(entry.options.get(CONF_ENTITIES, []))
