"""Whether the Flipper is connected right now, and whether it's charging."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZeroRemoteConfigEntry
from .entity import ZeroRemoteEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZeroRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ZeroRemoteConnected(entry), ZeroRemoteCharging(entry)])


class ZeroRemoteConnected(ZeroRemoteEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry) -> None:
        super().__init__(entry, "connected")

    @property
    def is_on(self) -> bool:
        return self.device.connected


class ZeroRemoteCharging(ZeroRemoteEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    def __init__(self, entry) -> None:
        super().__init__(entry, "charging")

    @property
    def is_on(self) -> bool | None:
        return self.device.charging
