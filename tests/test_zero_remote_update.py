"""Picking the right HA Remote build, and sending it from Home Assistant."""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, patch

import pytest

from .conftest import HAS_HA, ROOT

pytestmark = pytest.mark.skipif(not HAS_HA, reason="Home Assistant is not installed")

RELEASES = [
    {
        "html_url": "https://github.com/x/releases/tag/v0.3.0",
        "assets": [
            {"name": "ha_remote-0.6-unleashed-api88.30.fap", "browser_download_url": "u1", "size": 20000},
            {"name": "ha_remote-0.6-unleashed-api88.33.fap", "browser_download_url": "u2", "size": 20100},
            {"name": "ha_remote-0.6-official-api88.2.fap", "browser_download_url": "u3", "size": 19000},
            {"name": "zero_remote.zip", "browser_download_url": "zip", "size": 1},
        ],
    },
    {
        "html_url": "https://github.com/x/releases/tag/v0.2.0",
        "assets": [
            {"name": "ha_remote-0.5-unleashed-api88.30.fap", "browser_download_url": "old", "size": 18000},
        ],
    },
    {"draft": True, "assets": [{"name": "ha_remote-9.9-unleashed-api88.30.fap", "browser_download_url": "d"}]},
]


def test_app_version_matches_the_manifest():
    app = ROOT / "flipper_app" / "ha_remote"
    fam = re.search(r'fap_version="([^"]+)"', (app / "application.fam").read_text())[1]
    header = re.search(r'ZR_APP_VERSION "([^"]+)"', (app / "zr_version.h").read_text())[1]
    assert fam == header


def test_best_build():
    from custom_components.zero_remote.updater import best_build, parse_releases

    builds = parse_releases(RELEASES)
    assert len(builds) == 4  # not the zip, not the draft
    # Unleashed release (API 88.30): the 88.30 build, not 88.33
    assert best_build(builds, "Unleashed", 88, 30).url == "u1"
    # Unleashed dev (88.33): the newest that fits
    assert best_build(builds, "Unleashed", 88, 33).url == "u2"
    assert best_build(builds, "Official", 88, 5).url == "u3"
    # Firmware older than any build, another major, or a firmware with no builds
    assert best_build(builds, "Unleashed", 88, 29) is None
    assert best_build(builds, "Unleashed", 89, 40) is None
    assert best_build(builds, "Momentum", 88, 30) is None


def test_install_from_home_assistant_and_from_the_flipper():
    from .test_zero_remote_ha import FakeSession, make_entry, run_in_hass, settle

    async def body(hass):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.zero_remote.device import ZeroRemoteDevice
        from custom_components.zero_remote.updater import parse_releases

        class UpdateSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.offers = []
                self.sent = []

            async def send_update_offer(self, version, size):
                self.offers.append((version, size))

            async def send_update(self, version, data, install, progress=None):
                for pct in (50, 100):
                    progress(pct)
                self.sent.append((version, data, install))

        device = ZeroRemoteDevice(hass, make_entry([]))
        session = UpdateSession()
        device._session = session
        device.updates.async_refresh = AsyncMock()
        device.updates.builds = parse_releases(RELEASES)
        device.updates.async_download = AsyncMock(return_value=b"FAP")

        # The Flipper reports in: an update is offered on its screen
        device._on_version("0.5", "Unleashed", 88, 30)
        await settle(hass)
        assert device.update_available and device.latest.version == "0.6"
        assert session.offers == [("0.6", 20000)]

        # Install from Home Assistant
        await device.async_install_update()
        assert session.sent == [("0.6", b"FAP", True)]
        assert device.update_progress is None

        # The user said yes on the Flipper
        device._on_update_request("0.6")
        await settle(hass)
        assert len(session.sent) == 2

        # Up to date: nothing offered
        session.offers.clear()
        device._on_version("0.6", "Unleashed", 88, 30)
        await settle(hass)
        assert not device.update_available and session.offers == []

        # Not connected, or no build for the firmware
        device._session = None
        with pytest.raises(HomeAssistantError, match="isn't connected"):
            await device.async_install_update()
        device._session = session
        device._on_version("0.5", "Momentum", 88, 30)
        await settle(hass)
        with pytest.raises(HomeAssistantError, match="no HA Remote build"):
            await device.async_install_update()

    run_in_hass(body)
