"""Find my Flipper: beeps, vibrates and flashes until a key is pressed."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZeroRemoteConfigEntry
from .entity import ZeroRemoteEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZeroRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ZeroRemoteFind(entry)])


class ZeroRemoteFind(ZeroRemoteEntity, ButtonEntity):
    _attr_icon = "mdi:bell-ring"

    def __init__(self, entry) -> None:
        super().__init__(entry, "find")

    async def async_press(self) -> None:
        await self.device.async_notify("Find my Flipper", "Here I am! Press any key.", find=True)
