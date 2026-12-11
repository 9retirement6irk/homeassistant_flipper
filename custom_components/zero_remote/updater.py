"""Finds HA Remote builds on this repo's GitHub releases.

The release workflow attaches one .fap per firmware build, named
ha_remote-<app version>-<firmware>-api<major>.<minor>.fap. A .fap runs on
firmware with the same API major version and at least its minor version.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import time

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

RELEASES_URL = "https://api.github.com/repos/9retirement6irk/homeassistant_flipper/releases"
ASSET_RE = re.compile(
    r"^ha_remote-(?P<version>\d+(?:\.\d+)*)-(?P<firmware>[a-z0-9]+)"
    r"-api(?P<major>\d+)\.(?P<minor>\d+)\.fap$"
)
REFRESH_EVERY = 6 * 3600
MAX_SIZE = 512 * 1024


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def firmware_key(origin: str) -> str:
    """'Official', 'Unleashed', ... to the name used in asset names."""
    words = re.findall(r"[a-z0-9]+", origin.lower())
    return words[0] if words else "official"


@dataclass(frozen=True)
class Build:
    version: str
    firmware: str
    api_major: int
    api_minor: int
    url: str
    size: int
    release_url: str


def parse_releases(releases: list[dict]) -> list[Build]:
    builds = []
    for release in releases:
        if release.get("draft"):
            continue
        for asset in release.get("assets", []):
            match = ASSET_RE.match(asset.get("name", ""))
            if not match:
                continue
            builds.append(
                Build(
                    version=match["version"],
                    firmware=match["firmware"],
                    api_major=int(match["major"]),
                    api_minor=int(match["minor"]),
                    url=asset["browser_download_url"],
                    size=int(asset.get("size", 0)),
                    release_url=release.get("html_url", ""),
                )
            )
    return builds


def best_build(builds: list[Build], origin: str, api_major: int, api_minor: int) -> Build | None:
    """The newest build that runs on this firmware, if any."""
    firmware = firmware_key(origin)
    fitting = [
        b
        for b in builds
        if b.firmware == firmware and b.api_major == api_major and b.api_minor <= api_minor
    ]
    if not fitting:
        return None
    return max(fitting, key=lambda b: (version_key(b.version), b.api_minor))


class AppUpdates:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.builds: list[Build] = []
        self._fetched_at = 0.0

    async def async_refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._fetched_at < REFRESH_EVERY and self._fetched_at:
            return
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                RELEASES_URL,
                headers={"Accept": "application/vnd.github+json"},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                resp.raise_for_status()
                releases = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("Couldn't check for HA Remote updates: %s", err)
            return
        self.builds = parse_releases(releases)
        self._fetched_at = time.monotonic()

    async def async_download(self, build: Build) -> bytes:
        session = async_get_clientsession(self.hass)
        async with session.get(build.url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
            resp.raise_for_status()
            data = await resp.content.read(MAX_SIZE + 1)
        if len(data) > MAX_SIZE:
            raise ValueError("The download is too big to be a Flipper app")
        return data
