"""Zero Remote line protocol, Home Assistant side. No Home Assistant imports,
so it can be tested against the Flipper's own C code. See PROTOCOL.md."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import hashlib
import hmac
import logging
import secrets
import unicodedata

_LOGGER = logging.getLogger(__name__)

VERSION = "1"
TOKEN_LEN = 16
NONCE_LEN = 8
MAC_HEX_LEN = 32
NAME_MAX = 31  # ZR_NAME_MAX - 1
STATE_MAX = 15
KIND_MAX = 15
LINE_MAX = 159  # ZR_LINE_MAX - 1
NOTE_MAX = 119  # ZR_NOTE_TEXT_MAX - 1; with the title it still fits LINE_MAX
DEFAULT_CHUNK = 20
MAX_CHUNK = 64  # ZR_RX_LEN_MAX in zr_profile.c
TIMEOUT = 10.0
UPDATE_CHUNK = 96  # ZR_UPDATE_CHUNK_MAX
UPDATE_WINDOW = 1024  # ZR_UPDATE_ACK_EVERY


class ZeroRemoteError(Exception):
    """Talking to the Flipper failed."""


class NotPairedError(ZeroRemoteError):
    """The Flipper isn't paired (any more): it shows a PIN."""


class AlreadyPairedError(ZeroRemoteError):
    """The Flipper is paired with something else."""


class InvalidPinError(ZeroRemoteError):
    """The PIN didn't match the one on the Flipper's screen."""


class UpdateError(ZeroRemoteError):
    """The Flipper didn't take the update."""


class AuthError(ZeroRemoteError):
    """The Flipper doesn't hold our token, or we don't hold its."""


def new_token() -> bytes:
    return secrets.token_bytes(TOKEN_LEN)


def new_nonce() -> str:
    return secrets.token_hex(NONCE_LEN)


def mac(token: bytes, role: str, nonce: str) -> str:
    """HMAC-SHA256(token, role + nonce), first 16 bytes as hex (zr_proto_mac)."""
    digest = hmac.new(token, (role + nonce).encode(), hashlib.sha256).digest()
    return digest[:16].hex()


def clean(text: str, limit: int) -> str:
    """Plain ASCII without the protocol's separators, cut to fit the Flipper."""
    text = unicodedata.normalize("NFKD", str(text))
    text = text.encode("ascii", "ignore").decode()
    text = "".join(c if c.isprintable() and c != "|" else " " for c in text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "~" if limit > 1 else text[:limit]
    return text


class LineBuffer:
    """Puts notifications back together into lines."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[str]:
        self._buf.extend(data)
        lines = []
        while (i := self._buf.find(b"\n")) >= 0:
            raw = bytes(self._buf[:i])
            del self._buf[: i + 1]
            line = raw.decode("ascii", "replace").strip("\r")
            if line:
                lines.append(line)
        if len(self._buf) > 1024:  # never ends: drop it
            self._buf.clear()
        return lines


CommandCallback = Callable[[int, int, str], None]
# (generation, entity index, node, offset or position)
BrowseCallback = Callable[[int, int, int, int], None]


class Session:
    """One BLE connection to a Flipper.

    write() sends bytes to the RX characteristic; feed() takes TX notifications.
    """

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[None]],
        chunk_size: int = DEFAULT_CHUNK,
        timeout: float = TIMEOUT,
    ) -> None:
        self._write = write
        self._chunk = max(DEFAULT_CHUNK, min(chunk_size, MAX_CHUNK))
        self._timeout = timeout
        self._buffer = LineBuffer()
        self._lines: asyncio.Queue[str] = asyncio.Queue()
        self._send_lock = asyncio.Lock()
        self.ready = False
        # Reports the Flipper sends right after OK can arrive before
        # authenticate() has resumed; they're held and handled once it has
        self._early: list[str] = []
        self.on_command: CommandCallback | None = None
        self.on_browse: BrowseCallback | None = None
        self.on_browse_play: BrowseCallback | None = None
        self.on_battery: Callable[[int, bool], None] | None = None
        # (app version, firmware origin, API major, API minor)
        self.on_version: Callable[[str, str, int, int], None] | None = None
        self.on_update_request: Callable[[str], None] | None = None

    # ----- transport -----

    def feed(self, data: bytes) -> None:
        for line in self._buffer.feed(data):
            if line.startswith("CMD|"):
                self._handle_command(line)
            elif line.startswith(("BR|", "BP|")):
                self._handle_browse(line)
            elif line.startswith(("BAT|", "VER|")) and not self.ready:
                if len(self._early) < 8:
                    self._early.append(line)
            elif line.startswith("BAT|"):
                self._handle_battery(line)
            elif line.startswith("VER|"):
                self._handle_version(line)
            elif line.startswith("UPGET|"):
                if self.ready and self.on_update_request:
                    self.on_update_request(line.split("|", 1)[1])
            elif line == "PONG":
                continue
            else:
                self._lines.put_nowait(line)

    async def send(self, line: str) -> None:
        if len(line) > LINE_MAX:
            raise ValueError(f"Line too long: {line!r}")
        data = (line + "\n").encode("ascii")
        async with self._send_lock:
            for i in range(0, len(data), self._chunk):
                await self._write(data[i : i + self._chunk])

    async def _expect(self, *commands: str) -> list[str]:
        """Wait for a line starting with one of commands, skipping others."""
        async with asyncio.timeout(self._timeout):
            while True:
                line = await self._lines.get()
                fields = line.split("|")
                if fields[0] in commands:
                    return fields
                if fields[0] == "ERR":
                    raise ZeroRemoteError(f"Flipper says: {line}")
                _LOGGER.debug("Skipping %s", line)

    async def _hello(self) -> tuple[str, str, str]:
        """Returns (our nonce, Flipper nonce, Flipper proof or UNPAIRED)."""
        nonce = new_nonce()
        await self.send(f"HELLO|{VERSION}|{nonce}")
        try:
            fields = await self._expect("HELLO")
        except TimeoutError as err:
            raise ZeroRemoteError("No answer from the Flipper; is the HA Remote app open?") from err
        if len(fields) < 4 or fields[1] != VERSION:
            raise ZeroRemoteError(f"Unsupported Flipper app version: {'|'.join(fields)}")
        return nonce, fields[2], fields[3]

    # ----- handshake -----

    async def pair(self, pin: str, token: bytes) -> None:
        """Give an unpaired Flipper our token, using the PIN on its screen."""
        _, _, proof = await self._hello()
        if proof != "UNPAIRED":
            raise AlreadyPairedError
        await self.send(f"PAIR|{pin}|{token.hex()}")
        fields = await self._expect("PAIRED", "PAIRFAIL")
        if fields[0] == "PAIRFAIL":
            reason = fields[1] if len(fields) > 1 else ""
            if reason == "paired":
                raise AlreadyPairedError
            raise InvalidPinError

    async def authenticate(self, token: bytes) -> None:
        """Prove to each other that both sides hold the token."""
        self.ready = False
        nonce, flipper_nonce, proof = await self._hello()
        if proof == "UNPAIRED":
            raise NotPairedError
        if not hmac.compare_digest(proof, mac(token, "F", nonce)):
            raise AuthError("The Flipper didn't prove it holds the pairing token")
        await self.send(f"AUTH|{mac(token, 'H', flipper_nonce)}")
        fields = await self._expect("OK", "AUTHFAIL")
        if fields[0] != "OK":
            self._early.clear()
            raise AuthError("The Flipper didn't accept our pairing token")
        self.ready = True

    def handle_early_reports(self) -> None:
        """Handle reports that came in during the handshake. Call it once the
        callbacks are set."""
        early, self._early = self._early, []
        for line in early:
            if line.startswith("BAT|"):
                self._handle_battery(line)
            else:
                self._handle_version(line)

    # ----- after the handshake -----

    async def send_list(self, generation: int, items: list[tuple[str, str, str]]) -> None:
        """items: (kind, state, name) for each entity, in order."""
        items = items[:255]
        await self.send(f"LIST|{generation}|{len(items)}")
        for idx, (kind, state, name) in enumerate(items):
            await self.send(
                f"E|{idx}|{clean(kind, KIND_MAX)}|{clean(state, STATE_MAX)}|{clean(name, NAME_MAX)}"
            )
        await self.send(f"END|{generation}")

    async def send_state(self, idx: int, state: str) -> None:
        await self.send(f"S|{idx}|{clean(state, STATE_MAX)}")

    async def send_browse_page(
        self,
        node: int,
        offset: int,
        total: int,
        title: str,
        items: list[tuple[int, str, str]],
    ) -> None:
        """items: (child node or 0, flags of p/e/c, name) for this page."""
        await self.send(f"BL|{node}|{offset}|{total}|{len(items)}|{clean(title, NAME_MAX)}")
        for idx, (child, flags, name) in enumerate(items):
            await self.send(f"BI|{idx}|{child}|{flags}|{clean(name, NAME_MAX)}")
        await self.send(f"BE|{node}|{offset}")

    async def send_browse_error(self, node: int, offset: int, message: str) -> None:
        await self.send(f"BX|{node}|{offset}|{clean(message, NAME_MAX)}")

    async def send_notification(self, title: str, text: str, find: bool = False) -> None:
        """Shown on the Flipper until a key is pressed; find keeps it alerting."""
        await self.send(
            f"N|{'f' if find else ''}|{clean(title, NAME_MAX)}|{clean(text, NOTE_MAX)}"
        )

    async def send_update_offer(self, version: str, size: int) -> None:
        await self.send(f"UPD|{clean(version, 15)}|{size}")

    async def send_update(
        self,
        version: str,
        data: bytes,
        install: bool,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Send a new .fap; the Flipper checks it and keeps it (or installs it)."""
        digest = hashlib.sha256(data).hexdigest()
        flags = "a" if install else ""
        await self.send(f"UB|{clean(version, 15)}|{len(data)}|{digest}|{flags}")
        acked = await self._update_ack()
        sent = 0
        while sent < len(data):
            chunk = data[sent : sent + UPDATE_CHUNK]
            await self.send(f"UD|{sent}|{base64.b64encode(chunk).decode()}")
            sent += len(chunk)
            if sent - acked >= UPDATE_WINDOW or sent == len(data):
                acked = await self._update_ack()
                if progress:
                    progress(acked * 100 // len(data))
        await self.send("UE")
        fields = await self._expect("UOK", "UERR")
        if fields[0] == "UERR":
            raise UpdateError(fields[1] if len(fields) > 1 else "failed")

    async def _update_ack(self) -> int:
        fields = await self._expect("UACK", "UERR")
        if fields[0] == "UERR":
            raise UpdateError(fields[1] if len(fields) > 1 else "failed")
        return int(fields[1])

    async def ping(self) -> None:
        await self.send("PING")

    def _handle_version(self, line: str) -> None:
        fields = line.split("|")
        if not self.ready or len(fields) != 5:
            return
        try:
            major, minor = int(fields[3]), int(fields[4])
        except ValueError:
            return
        if self.on_version:
            self.on_version(fields[1], fields[2], major, minor)

    def _handle_battery(self, line: str) -> None:
        fields = line.split("|")
        if not self.ready or len(fields) != 3:
            return
        try:
            percent, charging = int(fields[1]), fields[2] == "1"
        except ValueError:
            return
        if self.on_battery and 0 <= percent <= 100:
            self.on_battery(percent, charging)

    def _handle_browse(self, line: str) -> None:
        fields = line.split("|")
        if not self.ready or len(fields) != 5:
            _LOGGER.debug("Ignoring %s", line)
            return
        try:
            generation, idx, node, value = (int(x) for x in fields[1:])
        except ValueError:
            return
        callback = self.on_browse if fields[0] == "BR" else self.on_browse_play
        if callback:
            callback(generation, idx, node, value)

    def _handle_command(self, line: str) -> None:
        fields = line.split("|")
        if not self.ready or len(fields) != 4:
            _LOGGER.debug("Ignoring %s", line)
            return
        try:
            generation, idx = int(fields[1]), int(fields[2])
        except ValueError:
            return
        if self.on_command:
            self.on_command(generation, idx, fields[3])
