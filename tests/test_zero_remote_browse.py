"""The media browser against a fake player shaped like a Music Assistant one."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from .conftest import HAS_HA
from .test_zero_remote_ha import FakeSession, make_entry, run_in_hass, settle

pytestmark = pytest.mark.skipif(not HAS_HA, reason="Home Assistant is not installed")


def fake_player(fail_on: str | None = None, can_browse: bool = True):
    from homeassistant.components.media_player import (
        BrowseError,
        BrowseMedia,
        MediaClass,
        MediaPlayerEntityFeature,
    )

    def folder(title, content_id, children=None, can_play=False):
        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=content_id,
            media_content_type=content_id,
            title=title,
            can_play=can_play,
            can_expand=True,
            children=children,
        )

    def playlist(i):
        return BrowseMedia(
            media_class=MediaClass.PLAYLIST,
            media_content_id=f"library://playlist/{i}",
            media_content_type="playlist",
            title=f"Playlist {i}",
            can_play=True,
            can_expand=True,
        )

    library = {
        None: folder(
            "Music Assistant",
            None,
            [
                folder("Playlists", "playlists"),
                folder("Artists", "artists"),
                folder("Radio stations", "radio"),
                folder("Podcasts", "podcasts"),
                # Neither playable nor openable: left out
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id="x",
                    media_content_type="x",
                    title="Nothing",
                    can_play=False,
                    can_expand=False,
                ),
            ],
        ),
        "playlists": folder("Playlists", "playlists", [playlist(i) for i in range(45)]),
        "library://playlist/3": folder(
            "Playlist 3", "library://playlist/3", [playlist(99)], can_play=True
        ),
    }

    class Player:
        supported_features = MediaPlayerEntityFeature.BROWSE_MEDIA if can_browse else 0
        calls: list = []

        async def async_browse_media(self, content_type=None, content_id=None):
            self.calls.append((content_type, content_id))
            if (fail_on is not None and content_id == fail_on) or content_id not in library:
                raise BrowseError("nope")
            return library[content_id]

    return Player()


def with_player(hass, player):
    from homeassistant.components.media_player import DATA_COMPONENT

    hass.data[DATA_COMPONENT] = SimpleNamespace(
        get_entity=lambda entity_id: player if entity_id == "media_player.office" else None
    )
    hass.states.async_set("media_player.office", "idle", {"friendly_name": "Office"})


def test_pages_nodes_and_playing():
    async def body(hass):
        from custom_components.zero_remote.browse import (
            BrowseFailed,
            MediaBrowser,
            call_for,
        )

        player = fake_player()
        with_player(hass, player)
        browser = MediaBrowser(hass)

        title, total, items = await browser.async_page("media_player.office", 0, 0)
        assert title == "Office"
        assert [i.name for i in items] == [
            "Play / pause",
            "Next",
            "Previous",
            "Playlists",
            "Artists",
            "Radio stations",
            "Podcasts",
        ]
        assert total == 7
        assert [i.flags for i in items] == ["c", "c", "c", "e", "e", "e", "e"]
        playlists = items[3].child
        assert playlists and len({i.child for i in items[3:]}) == 4

        title, total, page = await browser.async_page("media_player.office", playlists, 20)
        assert (title, total, len(page)) == ("Playlists", 45, 20)
        assert page[0].name == "Playlist 20" and page[0].flags == "pe"
        _, _, last = await browser.async_page("media_player.office", playlists, 40)
        assert [i.name for i in last] == [f"Playlist {i}" for i in range(40, 45)]
        assert player.calls.count(("playlists", "playlists")) == 1  # cached

        # Playing: the controls and a playlist
        assert call_for("media_player.office", browser.item("media_player.office", 0, 1)).service == (
            "media_next_track"
        )
        call = call_for("media_player.office", browser.item("media_player.office", playlists, 23))
        assert call.service == "play_media"
        assert call.data == {
            "entity_id": "media_player.office",
            "media_content_id": "library://playlist/23",
            "media_content_type": "playlist",
        }
        assert browser.item("media_player.office", playlists, 99) is None
        assert browser.item("media_player.kitchen", playlists, 1) is None

        # A node of another player, or one that was never handed out
        with pytest.raises(BrowseFailed):
            await browser.async_page("media_player.kitchen", playlists, 0)
        with pytest.raises(BrowseFailed):
            await browser.async_page("media_player.office", 9999, 0)

        # Opening something that fails
        artists = items[4].child
        player_fail = fake_player(fail_on="artists")
        with_player(hass, player_fail)
        with pytest.raises(BrowseFailed):
            await browser.async_page("media_player.office", artists, 0)

    run_in_hass(body)


def test_players_that_cant_browse_still_get_controls():
    async def body(hass):
        from custom_components.zero_remote.browse import MediaBrowser

        with_player(hass, fake_player(can_browse=False))
        _, total, items = await MediaBrowser(hass).async_page("media_player.office", 0, 0)
        assert total == 3 and all(i.flags == "c" for i in items)

        # Top level failing to browse: controls only, no error
        player = fake_player()

        async def broken(*args):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError("offline")

        player.async_browse_media = broken
        with_player(hass, player)
        _, total, _ = await MediaBrowser(hass).async_page("media_player.office", 0, 0)
        assert total == 3

    run_in_hass(body)


def test_device_answers_the_flipper():
    async def body(hass):
        from custom_components.zero_remote.device import ZeroRemoteDevice

        with_player(hass, fake_player())
        played = []

        async def play_media(call):
            played.append(dict(call.data))

        hass.services.async_register("media_player", "play_media", play_media)

        class BrowseSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.pages = []
                self.errors = []

            async def send_browse_page(self, node, offset, total, title, items):
                self.pages.append((node, offset, total, title, items))

            async def send_browse_error(self, node, offset, message):
                self.errors.append((node, offset, message))

        device = ZeroRemoteDevice(hass, make_entry(["light.lamp", "media_player.office"]))
        session = BrowseSession()
        device._session = session
        await device._async_send_list()
        gen = session.lists[-1][0]

        device._on_browse(gen, 1, 0, 0)
        await settle(hass)
        node, offset, total, title, items = session.pages[-1]
        assert (node, offset, total, title) == (0, 0, 7, "Office")
        assert items[3][1:] == ("e", "Playlists")
        playlists = items[3][0]

        device._on_browse(gen, 1, playlists, 0)
        await settle(hass)
        assert session.pages[-1][2] == 45

        device._on_browse_play(gen, 1, playlists, 5)
        await settle(hass)
        assert played == [
            {
                "entity_id": ["media_player.office"],
                "media_content_id": "library://playlist/5",
                "media_content_type": "playlist",
            }
        ] or played[0]["media_content_id"] == "library://playlist/5"

        device._on_browse(gen, 1, 424242, 0)  # unknown node
        await settle(hass)
        assert session.errors[-1][:2] == (424242, 0)

        device._on_browse(gen - 1, 1, 0, 0)  # old list: ignored
        device._on_browse_play(gen, 1, playlists, 999)  # nothing there
        await settle(hass)
        assert len(session.pages) == 2 and len(played) == 1

    run_in_hass(body)


def test_select_opens_as_its_options():
    async def body(hass):
        from custom_components.zero_remote.browse import MediaBrowser, call_for

        hass.states.async_set(
            "input_select.house_mode",
            "Away",
            {"friendly_name": "House mode", "options": ["Home", "Away", "Night | quiet"]},
        )
        browser = MediaBrowser(hass)
        title, total, items = await browser.async_page("input_select.house_mode", 0, 0)
        assert (title, total) == ("House mode", 3)
        assert [(i.name, i.flags) for i in items] == [
            ("Home", "p"),
            ("* Away", "p"),
            ("Night | quiet", "p"),
        ]
        call = call_for("input_select.house_mode", browser.item("input_select.house_mode", 0, 2))
        assert (call.domain, call.service, call.data) == (
            "input_select",
            "select_option",
            {"entity_id": "input_select.house_mode", "option": "Night | quiet"},
        )

        # Reopening shows the new current option
        hass.states.async_set(
            "input_select.house_mode",
            "Night | quiet",
            {"friendly_name": "House mode", "options": ["Home", "Away", "Night | quiet"]},
        )
        _, _, items = await browser.async_page("input_select.house_mode", 0, 0)
        assert [i.name for i in items] == ["Home", "Away", "* Night | quiet"]

        hass.states.async_set("select.fan_speed", "low", {"options": ["low", "high"]})
        call = call_for(
            "select.fan_speed",
            (await browser.async_page("select.fan_speed", 0, 0))[2][1],
        )
        assert (call.domain, call.data["option"]) == ("select", "high")

    run_in_hass(body)


def test_light_menu():
    async def body(hass):
        from custom_components.zero_remote.browse import MediaBrowser, call_for

        hass.states.async_set(
            "light.lamp",
            "on",
            {
                "friendly_name": "Lamp",
                "brightness": 128,
                "supported_color_modes": ["hs", "color_temp"],
                "min_color_temp_kelvin": 2200,
                "max_color_temp_kelvin": 6000,
            },
        )
        browser = MediaBrowser(hass)
        title, total, items = await browser.async_page("light.lamp", 0, 0)
        assert title == "Lamp 50%"
        assert [i.name for i in items] == [
            "Turn off",
            "Brightness 10%",
            "Brightness 25%",
            "Brightness 50%",
            "Brightness 75%",
            "Brightness 100%",
            "Color",
            "White",
        ]
        assert call_for("light.lamp", items[2]).data == {"entity_id": "light.lamp", "brightness_pct": 25}
        assert items[6].flags == "e"

        _, _, colors = await browser.async_page("light.lamp", items[6].child, 0)
        blue = next(i for i in colors if i.name == "Blue")
        assert call_for("light.lamp", blue).data == {"entity_id": "light.lamp", "hs_color": [240, 100]}

        _, _, whites = await browser.async_page("light.lamp", items[7].child, 0)
        assert whites[-1].name == "Daylight (6000K)"  # clamped to what the lamp can do
        assert call_for("light.lamp", whites[0]).data["color_temp_kelvin"] == 2700

        # On/off only: just the toggle
        hass.states.async_set("light.plug", "off", {"supported_color_modes": ["onoff"]})
        _, total, items = await browser.async_page("light.plug", 0, 0)
        assert [i.name for i in items] == ["Turn on"]

    run_in_hass(body)


def test_full_setup_loads_every_platform(tmp_path):
    """Set the integration up for real, with Bluetooth patched out."""
    import asyncio
    from unittest.mock import AsyncMock, patch

    from .conftest import ROOT

    (tmp_path / "custom_components").symlink_to(ROOT / "custom_components")

    async def main():
        from homeassistant import config_entries, loader
        from homeassistant.core import HomeAssistant
        from homeassistant.exceptions import HomeAssistantError
        from homeassistant.helpers import (
            area_registry,
            category_registry,
            device_registry,
            entity_registry,
            floor_registry,
            label_registry,
        )

        hass = HomeAssistant(str(tmp_path))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        for reg in (area_registry, floor_registry, label_registry, category_registry, device_registry, entity_registry):
            await reg.async_load(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        await hass.async_start()

        from custom_components.zero_remote import device as device_mod

        entry = make_entry(["light.lamp"])
        with (
            patch.object(device_mod.bluetooth, "async_register_callback", return_value=lambda: None),
            patch.object(device_mod.bluetooth, "async_address_present", return_value=False),
            patch("homeassistant.setup.async_process_deps_reqs", AsyncMock()),
        ):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            assert entry.state is config_entries.ConfigEntryState.LOADED, entry.reason

            states = {s.entity_id: s for s in hass.states.async_all()}
            names = {s.attributes.get("friendly_name") for s in states.values()}
            for name in ("Connected", "Charging", "Battery", "Notification", "Find Flipper", "HA Remote app"):
                assert any(n and n.endswith(name) for n in names), (name, names)

            notify_id = next(e for e in states if e.startswith("notify."))
            with pytest.raises(HomeAssistantError, match="isn't connected"):
                await hass.services.async_call(
                    "notify", "send_message", {"entity_id": notify_id, "message": "hi"}, blocking=True
                )

            entry.runtime_data._on_battery(64, True)
            await hass.async_block_till_done()
            battery = next(s for s in hass.states.async_all("sensor") if s.entity_id.endswith("battery"))
            assert battery.state == "64"
            charging = next(s for s in hass.states.async_all("binary_sensor") if s.entity_id.endswith("charging"))
            assert charging.state == "on"

            assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_stop(force=True)

    asyncio.run(main())


def test_player_volume_controls():
    async def body(hass):
        from homeassistant.components.media_player import MediaPlayerEntityFeature as F

        from custom_components.zero_remote.browse import MediaBrowser, call_for

        player = fake_player()
        player.supported_features = F.BROWSE_MEDIA | F.VOLUME_SET | F.VOLUME_STEP | F.VOLUME_MUTE
        with_player(hass, player)
        hass.states.async_set(
            "media_player.office",
            "playing",
            {"friendly_name": "Office", "volume_level": 0.34, "is_volume_muted": False},
        )
        browser = MediaBrowser(hass)
        title, _, items = await browser.async_page("media_player.office", 0, 0)
        assert title == "Office 34%"
        names = [i.name for i in items]
        assert names[:7] == [
            "Play / pause",
            "Next",
            "Previous",
            "Volume up",
            "Volume down",
            "Mute",
            "Set volume (34%)",
        ]
        assert names[7] == "Playlists"  # the library follows
        assert call_for("media_player.office", items[3]).service == "volume_up"
        assert call_for("media_player.office", items[5]).data == {
            "entity_id": "media_player.office",
            "is_volume_muted": True,
        }

        _, total, steps = await browser.async_page("media_player.office", items[6].child, 0)
        assert total == 11 and steps[3].name == "* 30%" and steps[0].name == "0%"
        call = call_for("media_player.office", steps[7])
        assert (call.service, call.data["volume_level"]) == ("volume_set", 0.7)

        # Muted: offers Unmute
        hass.states.async_set(
            "media_player.office",
            "playing",
            {"friendly_name": "Office", "volume_level": 0.34, "is_volume_muted": True},
        )
        title, _, items = await browser.async_page("media_player.office", 0, 0)
        assert title == "Office mute" and items[5].name == "Unmute"

        # Step only (no set): up/down, no Set volume folder
        player.supported_features = F.BROWSE_MEDIA | F.VOLUME_STEP
        _, _, items = await browser.async_page("media_player.office", 0, 0)
        names = [i.name for i in items]
        assert "Volume up" in names and "Mute" not in names
        assert not any(n.startswith("Set volume") for n in names)

    run_in_hass(body)
