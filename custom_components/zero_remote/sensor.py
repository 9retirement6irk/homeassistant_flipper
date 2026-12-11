"""The Flipper's battery, as last reported by the HA Remote app.

It only updates while the app is open, so the last value is kept, across
restarts too, rather than going unavailable.
"""

from __future__ import annotations

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZeroRemoteConfigEntry
from .entity import ZeroRemoteEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZeroRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ZeroRemoteBattery(entry)])


class ZeroRemoteBattery(ZeroRemoteEntity, RestoreSensor):
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, entry) -> None:
        super().__init__(entry, "battery")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.device.battery is None and (last := await self.async_get_last_sensor_data()):
            if isinstance(last.native_value, (int, float)):
                self.device.battery = int(last.native_value)

    @property
    def native_value(self) -> int | None:
        return self.device.battery
