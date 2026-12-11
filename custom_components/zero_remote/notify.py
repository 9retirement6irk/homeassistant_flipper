"""Send a notification to the Flipper (shown while the HA Remote app is open)."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZeroRemoteConfigEntry
from .entity import ZeroRemoteEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZeroRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ZeroRemoteNotify(entry)])


class ZeroRemoteNotify(ZeroRemoteEntity, NotifyEntity):
    def __init__(self, entry) -> None:
        super().__init__(entry, "notify")

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        await self.device.async_notify(title or "Home Assistant", message)
