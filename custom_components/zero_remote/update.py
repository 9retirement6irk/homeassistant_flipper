"""Update entity for the HA Remote app on the Flipper.

The Flipper reports its app version and firmware when it connects; the newest
fitting build comes from this repo's GitHub releases. Installing sends it over
the Bluetooth link and the app restarts into the new version. The Flipper also
offers the update on its own screen.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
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
    async_add_entities([ZeroRemoteAppUpdate(entry)])


class ZeroRemoteAppUpdate(ZeroRemoteEntity, UpdateEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    _attr_title = "HA Remote (Flipper app)"

    def __init__(self, entry) -> None:
        super().__init__(entry, "app_update")

    @property
    def installed_version(self) -> str | None:
        return self.device.app_version

    @property
    def latest_version(self) -> str | None:
        device = self.device
        if device.old_app:
            newest = device.newest_known
            return newest.version if newest else None
        if device.update_available:
            return device.latest.version
        return device.app_version

    @property
    def release_url(self) -> str | None:
        device = self.device
        build = device.newest_known if device.old_app else device.latest
        return build.release_url if build else None

    @property
    def release_summary(self) -> str | None:
        if self.device.old_app:
            return (
                "The app on the Flipper is too old to update over Bluetooth. Copy the "
                ".fap for your firmware from the release to apps/Bluetooth with qFlipper "
                "once; after that, updates install from here or from the Flipper."
            )
        return None

    @property
    def in_progress(self) -> bool:
        return self.device.update_progress is not None

    @property
    def update_percentage(self) -> int | None:
        return self.device.update_progress

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        await self.device.async_install_update()
