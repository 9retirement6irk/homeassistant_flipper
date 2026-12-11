"""Shows whether the Flipper is connected right now."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZeroRemoteConfigEntry
from .const import DOMAIN, SIGNAL_CONNECTION


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZeroRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ZeroRemoteConnected(entry)])


class ZeroRemoteConnected(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ZeroRemoteConfigEntry) -> None:
        self._entry = entry
        address = entry.runtime_data.address
        self._attr_unique_id = f"{address}_connected"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(dr.CONNECTION_BLUETOOTH, address)},
            name="Flipper Zero",
            manufacturer="Flipper Devices",
            model="Flipper Zero (HA Remote app)",
        )

    @property
    def is_on(self) -> bool:
        return self._entry.runtime_data.connected

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CONNECTION.format(self._entry.entry_id),
                self._async_changed,
            )
        )

    @callback
    def _async_changed(self) -> None:
        self.async_write_ha_state()
