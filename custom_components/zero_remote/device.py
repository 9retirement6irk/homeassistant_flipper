"""The BLE link to one Flipper running the HA Remote app.

Home Assistant connects whenever the Flipper advertises (the app is open),
through whichever adapter or Bluetooth proxy hears it best, and keeps the
connection while the app stays open.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import random
import time
from typing import Any

from bleak.exc import BleakError
from bluetooth_data_tools import monotonic_time_coarse
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
)

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from .actions import Call, command_for, display_state
from .browse import BrowseFailed, MediaBrowser, call_for
from .const import (
    CONF_ENTITIES,
    CONF_TOKEN,
    MAX_ENTITIES,
    RX_CHAR_UUID,
    SIGNAL_CONNECTION,
    TX_CHAR_UUID,
)
from .protocol import (
    AlreadyPairedError,
    AuthError,
    NotPairedError,
    Session,
    ZeroRemoteError,
)
from .updater import AppUpdates, Build, best_build, version_key

_LOGGER = logging.getLogger(__name__)

RETRY_AFTER_ERROR = 5.0  # seconds before trying a Flipper that failed again
RETRY_AFTER_AUTH = 300.0  # longer when it needs pairing again

# Home Assistant only calls advertisement callbacks when an advertisement
# changes, and the Flipper's never does: reopening the app sends exactly what it
# sent last time. So also check now and then whether it was heard recently.
POLL_INTERVAL = timedelta(seconds=5)
SEEN_WITHIN = 10.0  # seconds

# HA Remote 0.4 and older don't report a version (and can't update over
# Bluetooth); say so when nothing has come this long after connecting
VERSION_WAIT = 10.0
OLD_APP = "0.4 or older"


async def _async_open(
    hass: HomeAssistant, address: str, name: str, disconnected=None
) -> tuple[BleakClientWithServiceCache, Session]:
    """Connect, subscribe to TX and return the client and a fresh session."""
    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is None:
        raise ZeroRemoteError(
            "No adapter or Bluetooth proxy that can connect sees the Flipper. "
            "Is the HA Remote app open, and is a proxy in active mode nearby?"
        )
    client = await establish_connection(
        BleakClientWithServiceCache,
        ble_device,
        name,
        disconnected_callback=disconnected,
        max_attempts=3,
    )
    try:

        async def write(data: bytes) -> None:
            await client.write_gatt_char(RX_CHAR_UUID, data, response=True)

        session = Session(write, chunk_size=(client.mtu_size or 23) - 3)

        def on_notify(_sender: Any, data: bytearray) -> None:
            session.feed(bytes(data))

        await client.start_notify(TX_CHAR_UUID, on_notify)
    except BaseException:
        await client.disconnect()
        raise
    return client, session


async def async_pair(hass: HomeAssistant, address: str, pin: str, token: bytes) -> None:
    """Pair with a Flipper that shows a PIN: used by the config flow."""
    await close_stale_connections_by_address(address)
    client, session = await _async_open(hass, address, "Zero Remote pairing")
    try:
        await session.pair(pin, token)
        await session.authenticate(token)  # check it took
    finally:
        await client.disconnect()


class ZeroRemoteDevice:
    """Keeps one Flipper connected and in sync with the chosen entities."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.address: str = entry.data[CONF_ADDRESS]
        self._token = bytes.fromhex(entry.data[CONF_TOKEN])
        self.entity_ids: list[str] = list(entry.options.get(CONF_ENTITIES, []))[:MAX_ENTITIES]

        self._client: BleakClientWithServiceCache | None = None
        self._session: Session | None = None
        self._connect_task: asyncio.Task | None = None
        self._retry_at = 0.0
        self._generation = random.randint(1, 1_000_000)
        self._stopping = False
        self._unsub_states: CALLBACK_TYPE | None = None
        self._unsub_bluetooth: CALLBACK_TYPE | None = None
        self._unsub_poll: CALLBACK_TYPE | None = None
        self._browser = MediaBrowser(hass)
        self.connected = False
        self.battery: int | None = None
        self.charging: bool | None = None

        # HA Remote updates
        self.updates = AppUpdates(hass)
        self.app_version: str | None = None
        self.firmware: tuple[str, int, int] | None = None  # origin, API major, minor
        self.latest: Build | None = None
        self.update_progress: int | None = None
        self._version_from: Session | None = None  # the connection that last reported
        self._update_lock = asyncio.Lock()

    # ----- lifecycle -----

    async def async_start(self) -> None:
        self._unsub_bluetooth = bluetooth.async_register_callback(
            self.hass,
            self._async_on_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
        self._unsub_poll = async_track_time_interval(
            self.hass, self._async_poll, POLL_INTERVAL, name="zero_remote poll"
        )
        self._track_states()
        if bluetooth.async_address_present(self.hass, self.address, connectable=True):
            self._schedule_connect()

    async def async_stop(self) -> None:
        self._stopping = True
        if self._unsub_bluetooth:
            self._unsub_bluetooth()
            self._unsub_bluetooth = None
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None
        if self._connect_task and not self._connect_task.done():
            self._connect_task.cancel()
        await self._async_disconnect()

    async def async_update_entities(self, entity_ids: list[str]) -> None:
        """The options changed: follow the new entities and resend the list."""
        self.entity_ids = list(entity_ids)[:MAX_ENTITIES]
        self._track_states()
        if self._session and self._session.ready:
            await self._async_send_list()

    # ----- connecting -----

    @callback
    def _async_on_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if self._can_try_now():
            self._schedule_connect()

    @callback
    def _async_poll(self, _now: Any = None) -> None:
        """Connect if the Flipper was heard lately, whether or not its
        advertisement changed."""
        if not self._can_try_now():
            return
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        if info is not None and monotonic_time_coarse() - info.time < SEEN_WITHIN:
            self._schedule_connect()

    def _can_try_now(self) -> bool:
        if self.connected or self._stopping:
            return False
        if self._connect_task and not self._connect_task.done():
            return False
        return time.monotonic() >= self._retry_at

    @callback
    def _schedule_connect(self) -> None:
        self._connect_task = self.entry.async_create_background_task(
            self.hass, self._async_connect(), f"zero_remote connect {self.address}"
        )

    async def _async_connect(self) -> None:
        try:
            client, session = await _async_open(
                self.hass, self.address, self.entry.title, self._on_disconnected
            )
        except (BleakError, TimeoutError, ZeroRemoteError) as err:
            _LOGGER.debug("Can't connect to %s: %s", self.address, err)
            self._retry_at = time.monotonic() + RETRY_AFTER_ERROR
            return

        self._client = client
        try:
            await session.authenticate(self._token)
        except (NotPairedError, AuthError, AlreadyPairedError) as err:
            _LOGGER.warning(
                "%s is no longer paired with Home Assistant (%s); "
                "re-pair it from the integration",
                self.entry.title,
                err.__class__.__name__,
            )
            self._retry_at = time.monotonic() + RETRY_AFTER_AUTH
            await self._async_disconnect()
            self.entry.async_start_reauth(self.hass)
            return
        except (BleakError, TimeoutError, ZeroRemoteError) as err:
            _LOGGER.debug("Handshake with %s failed: %s", self.address, err)
            self._retry_at = time.monotonic() + RETRY_AFTER_ERROR
            await self._async_disconnect()
            return

        session.on_command = self._on_command
        session.on_browse = self._on_browse
        session.on_browse_play = self._on_browse_play
        session.on_battery = self._on_battery
        session.on_version = self._on_version
        session.on_update_request = self._on_update_request
        self._browser = MediaBrowser(self.hass)
        self._session = session
        session.handle_early_reports()
        try:
            await self._async_send_list()
        except (BleakError, TimeoutError, ZeroRemoteError) as err:
            _LOGGER.debug("Sending the list to %s failed: %s", self.address, err)
            await self._async_disconnect()
            return
        _LOGGER.info("%s connected", self.entry.title)
        self._set_connected(True)
        self.entry.async_create_background_task(
            self.hass, self._async_expect_version(session), "zero_remote version"
        )

    async def _async_expect_version(self, session: Session) -> None:
        await asyncio.sleep(VERSION_WAIT)
        if self._session is session and self._version_from is not session:
            _LOGGER.info(
                "HA Remote on the Flipper didn't report a version: it's 0.4 or older and "
                "can't update over Bluetooth. Copy 0.5 or newer once with qFlipper"
            )
            self.app_version = OLD_APP
            await self.async_check_update()

    @callback
    def _on_disconnected(self, _client: Any) -> None:
        _LOGGER.debug("%s disconnected", self.address)
        self._client = None
        self._session = None
        self._set_connected(False)

    async def _async_disconnect(self) -> None:
        client, self._client = self._client, None
        self._session = None
        if client is not None:
            try:
                await client.disconnect()
            except BleakError:
                pass
        self._set_connected(False)

    @callback
    def _set_connected(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION.format(self.entry.entry_id))

    # ----- entities -----

    def _items(self) -> list[tuple[str, str, str]]:
        items = []
        for entity_id in self.entity_ids:
            state = self.hass.states.get(entity_id)
            name = entity_id
            if state is not None:
                name = state.attributes.get("friendly_name") or entity_id
            items.append((entity_id.split(".", 1)[0], display_state(state), name))
        return items

    async def _async_send_list(self) -> None:
        session = self._session
        if session is None:
            return
        self._generation = self._generation % 0xFFFFFF + 1
        await session.send_list(self._generation, self._items())

    @callback
    def _track_states(self) -> None:
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None
        if self.entity_ids:
            self._unsub_states = async_track_state_change_event(
                self.hass, self.entity_ids, self._on_state_changed
            )

    @callback
    def _on_state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        if entity_id not in self.entity_ids:
            return
        self._send_state_soon(self.entity_ids.index(entity_id))

    @callback
    def _send_state_soon(self, idx: int) -> None:
        session = self._session
        if session is None or not session.ready:
            return
        entity_id = self.entity_ids[idx]
        state_text = display_state(self.hass.states.get(entity_id))

        async def send() -> None:
            try:
                await session.send_state(idx, state_text)
            except (BleakError, TimeoutError, ZeroRemoteError) as err:
                _LOGGER.debug("Sending a state to %s failed: %s", self.address, err)

        self.entry.async_create_background_task(self.hass, send(), "zero_remote state")

    # ----- updating the HA Remote app -----

    @property
    def old_app(self) -> bool:
        return self.app_version == OLD_APP

    @property
    def newest_known(self) -> Build | None:
        """For an app that can't say which firmware it's on: the newest build."""
        builds = self.updates.builds
        return max(builds, key=lambda b: version_key(b.version)) if builds else None

    @property
    def update_available(self) -> bool:
        if self.old_app:
            return self.newest_known is not None
        return bool(
            self.latest
            and self.app_version
            and version_key(self.latest.version) > version_key(self.app_version)
        )

    @callback
    def _on_version(self, app_version: str, origin: str, major: int, minor: int) -> None:
        self.app_version = app_version
        self.firmware = (origin, major, minor)
        self._version_from = self._session
        self._signal()
        self.entry.async_create_background_task(
            self.hass, self.async_check_update(offer=True), "zero_remote update check"
        )

    async def async_check_update(self, offer: bool = False, force: bool = False) -> None:
        await self.updates.async_refresh(force=force)
        if self.firmware:
            self.latest = best_build(self.updates.builds, *self.firmware)
        self._signal()
        session = self._session
        if offer and self.update_available and session and session.ready:
            try:
                await session.send_update_offer(self.latest.version, self.latest.size)
            except (BleakError, TimeoutError, ZeroRemoteError) as err:
                _LOGGER.debug("Offering the update failed: %s", err)

    @callback
    def _on_update_request(self, version: str) -> None:
        async def install() -> None:
            try:
                await self.async_install_update()
            except HomeAssistantError as err:
                _LOGGER.warning("Updating HA Remote failed: %s", err)

        self.entry.async_create_background_task(self.hass, install(), "zero_remote update")

    async def async_install_update(self) -> None:
        """Download the newest fitting build and send it; the Flipper installs it."""
        if self._update_lock.locked():
            raise HomeAssistantError("An update is already being sent")
        async with self._update_lock:
            session = self._session
            if session is None or not session.ready:
                raise HomeAssistantError(
                    "The Flipper isn't connected. Open HA Remote on it to update."
                )
            if self.old_app:
                raise HomeAssistantError(
                    "HA Remote on the Flipper is 0.4 or older, which can't update over "
                    "Bluetooth. Copy the .fap for your firmware from the latest GitHub "
                    "release to apps/Bluetooth with qFlipper once; later updates then "
                    "work from here."
                )
            await self.async_check_update()
            build = self.latest
            if build is None:
                raise HomeAssistantError("There's no HA Remote build for this Flipper's firmware")
            self.update_progress = 0
            self._signal()
            try:
                data = await self.updates.async_download(build)
                await session.send_update(build.version, data, True, self._on_progress)
            except (BleakError, TimeoutError, ZeroRemoteError, OSError, ValueError) as err:
                raise HomeAssistantError(f"Couldn't update HA Remote: {err}") from err
            finally:
                self.update_progress = None
                self._signal()
            _LOGGER.info("Sent HA Remote %s; the Flipper restarts the app to install it", build.version)

    @callback
    def _on_progress(self, percent: int) -> None:
        self.update_progress = percent
        self._signal()

    @callback
    def _signal(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION.format(self.entry.entry_id))

    # ----- battery and notifications -----

    @callback
    def _on_battery(self, percent: int, charging: bool) -> None:
        self.battery = percent
        self.charging = charging
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION.format(self.entry.entry_id))

    async def async_notify(self, title: str, text: str, find: bool = False) -> None:
        session = self._session
        if session is None or not session.ready:
            raise HomeAssistantError(
                "The Flipper isn't connected. Notifications reach it only while the "
                "HA Remote app is open."
            )
        try:
            await session.send_notification(title, text, find)
        except (BleakError, TimeoutError, ZeroRemoteError) as err:
            raise HomeAssistantError(f"Couldn't send to the Flipper: {err}") from err

    # ----- commands from the Flipper -----

    def _entity_for(self, generation: int, idx: int) -> str | None:
        if generation != self._generation or not 0 <= idx < len(self.entity_ids):
            _LOGGER.debug("Ignoring a request for an old list")
            return None
        return self.entity_ids[idx]

    def _run(self, call: Call, idx: int | None) -> None:
        async def run() -> None:
            try:
                await self.hass.services.async_call(
                    call.domain, call.service, call.data, blocking=True
                )
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.warning("Zero Remote: %s.%s failed: %s", call.domain, call.service, err)
            finally:
                if idx is not None:
                    # Scenes and buttons don't change state, so always answer
                    self._send_state_soon(idx)

        self.entry.async_create_background_task(self.hass, run(), "zero_remote command")

    @callback
    def _on_browse(self, generation: int, idx: int, node: int, offset: int) -> None:
        entity_id = self._entity_for(generation, idx)
        session = self._session
        if entity_id is None or session is None:
            return
        browser = self._browser

        async def send() -> None:
            try:
                try:
                    title, total, items = await browser.async_page(entity_id, node, offset)
                except BrowseFailed as err:
                    await session.send_browse_error(node, offset, str(err))
                    return
                await session.send_browse_page(
                    node,
                    offset,
                    total,
                    title,
                    [(item.child, item.flags, item.name) for item in items],
                )
            except (BleakError, TimeoutError, ZeroRemoteError) as err:
                _LOGGER.debug("Sending a page to %s failed: %s", self.address, err)

        self.entry.async_create_background_task(self.hass, send(), "zero_remote browse")

    @callback
    def _on_browse_play(self, generation: int, idx: int, node: int, position: int) -> None:
        entity_id = self._entity_for(generation, idx)
        if entity_id is None:
            return
        item = self._browser.item(entity_id, node, position)
        call = call_for(entity_id, item) if item else None
        if call is None:
            _LOGGER.debug("Nothing to play at %s/%s", node, position)
            return
        _LOGGER.debug("%s: playing %s", entity_id, item.name)
        self._run(call, idx)

    @callback
    def _on_command(self, generation: int, idx: int, action: str) -> None:
        if generation != self._generation or not 0 <= idx < len(self.entity_ids):
            _LOGGER.debug("Ignoring a command for an old list")
            return
        entity_id = self.entity_ids[idx]
        call = command_for(entity_id, self.hass.states.get(entity_id), action)
        if call is None:
            self._send_state_soon(idx)  # clears the "..." on the Flipper
            return
        _LOGGER.debug("%s: %s -> %s.%s", entity_id, action, call.domain, call.service)
        self._run(call, idx)
