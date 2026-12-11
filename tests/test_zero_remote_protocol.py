"""Zero Remote's Python protocol against the Flipper app's own C protocol code.

flipper_app/ha_remote/zr_proto.c is compiled into a small program that
stands in for the Flipper (tests/host_flipper.c), so both sides of every
message are the real code. Skipped without a C compiler.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess

import pytest

from custom_components.zero_remote.protocol import (
    AlreadyPairedError,
    AuthError,
    InvalidPinError,
    NotPairedError,
    Session,
    UpdateError,
    clean,
    mac,
)

from .conftest import ROOT

APP = ROOT / "flipper_app" / "ha_remote"
CC = shutil.which("cc") or shutil.which("gcc")
pytestmark = pytest.mark.skipif(CC is None, reason="no C compiler")

TOKEN = bytes(range(16))


@pytest.fixture(scope="module")
def host_flipper(tmp_path_factory) -> str:
    exe = tmp_path_factory.mktemp("zr") / "host_flipper"
    subprocess.run(
        [
            CC,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-o",
            str(exe),
            str(APP / "tests" / "host_flipper.c"),
            str(APP / "zr_proto.c"),
            str(APP / "zr_sha256.c"),
        ],
        check=True,
    )
    return str(exe)


class FakeFlipper:
    """The C program, with notifications fed back in 20 byte pieces."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.session: Session | None = None
        self.test_lines: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[str] = []
        self.writes: list[bytes] = []
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        while line := await self.proc.stdout.readline():
            text = line.decode()
            if text.startswith("#"):
                self.test_lines.put_nowait(text.strip())
                continue
            self.sent.append(text.strip())
            data = text.encode()
            for i in range(0, len(data), 20):
                self.session.feed(data[i : i + 20])

    async def write(self, data: bytes) -> None:
        self.writes.append(data)
        self.proc.stdin.write(data)
        await self.proc.stdin.drain()

    async def test_command(self, line: str) -> None:
        self.proc.stdin.write(f"{line}\n".encode())
        await self.proc.stdin.drain()

    async def expect(self, prefix: str) -> str:
        async with asyncio.timeout(5):
            while True:
                line = await self.test_lines.get()
                if line.startswith(prefix):
                    return line

    async def dump(self) -> list[str]:
        await self.test_command("#DUMP")
        lines = [await self.expect("#STATE")]
        while (line := await self.expect("#")) != "#END":
            lines.append(line)
        return lines

    async def dump_browser(self) -> list[str]:
        await self.test_command("#BDUMP")
        lines = [await self.expect("#BSTATE")]
        while (line := await self.expect("#")) != "#END":
            lines.append(line)
        return lines

    async def note(self) -> str:
        await self.test_command("#NOTE")
        return await self.expect("#NOTE ")

    async def update_state(self) -> str:
        await self.test_command("#UDUMP")
        return await self.expect("#USTATE")

    async def close(self) -> None:
        self.proc.stdin.close()
        await self.proc.wait()
        self._reader.cancel()


def run(host_flipper: str, body, token: bytes | None = None, chunk: int = 20):
    async def main():
        proc = await asyncio.create_subprocess_exec(
            host_flipper,
            token.hex() if token else "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        flipper = FakeFlipper(proc)
        flipper.session = Session(flipper.write, chunk_size=chunk, timeout=3)
        pin = (await flipper.expect("#PIN")).split()[1]
        try:
            return await body(flipper, flipper.session, pin)
        finally:
            await flipper.close()

    return asyncio.run(main())


def test_mac_matches_known_value():
    # HMAC-SHA256(00..0f, "Fabc"), first 16 bytes
    import hashlib
    import hmac

    expected = hmac.new(TOKEN, b"Fabc", hashlib.sha256).hexdigest()[:32]
    assert mac(TOKEN, "F", "abc") == expected


def test_pair_then_authenticate(host_flipper):
    async def body(flipper, session, pin):
        await session.pair(pin, TOKEN)
        assert await flipper.expect("#TOKEN") == f"#TOKEN {TOKEN.hex()}"
        await session.authenticate(TOKEN)
        assert session.ready
        state = (await flipper.dump())[0]
        assert "session=2" in state and "paired=1" in state

    run(host_flipper, body)


def test_wrong_pin_three_times_gives_a_new_pin(host_flipper):
    async def body(flipper, session, pin):
        wrong = "000000" if pin != "000000" else "111111"
        for _ in range(3):
            with pytest.raises(InvalidPinError):
                await session.pair(wrong, TOKEN)
        new_pin = (await flipper.dump())[0].split("pin=")[1]
        assert new_pin != pin
        with pytest.raises(InvalidPinError):
            await session.pair(pin, TOKEN)  # the old PIN no longer works
        await session.pair(new_pin, TOKEN)

    run(host_flipper, body)


def test_paired_flipper_refuses_a_second_pairing(host_flipper):
    async def body(flipper, session, pin):
        with pytest.raises(AlreadyPairedError):
            await session.pair(pin, bytes(16))

    run(host_flipper, body, token=TOKEN)


def test_unpaired_flipper_raises_not_paired(host_flipper):
    async def body(flipper, session, pin):
        with pytest.raises(NotPairedError):
            await session.authenticate(TOKEN)

    run(host_flipper, body)


def test_wrong_token_fails_both_ways(host_flipper):
    async def body(flipper, session, pin):
        with pytest.raises(AuthError):
            await session.authenticate(bytes(16))
        assert not session.ready
        # A list sent without a finished handshake is ignored by the Flipper
        await session.send_list(1, [("light", "on", "Lamp")])
        assert "count=0" in (await flipper.dump())[0]

    run(host_flipper, body, token=TOKEN)


def test_flipper_rejects_a_forged_auth(host_flipper):
    async def body(flipper, session, pin):
        await session.send("HELLO|1|0011223344556677")
        await session._expect("HELLO")
        await session.send("AUTH|" + "0" * 32)
        assert (await session._expect("OK", "AUTHFAIL"))[0] == "AUTHFAIL"

    run(host_flipper, body, token=TOKEN)


@pytest.mark.parametrize("chunk", [20, 64])
def test_list_states_and_commands(host_flipper, chunk):
    async def body(flipper, session, pin):
        await session.authenticate(TOKEN)
        commands = []
        session.on_command = lambda gen, idx, action: commands.append((gen, idx, action))
        items = [
            ("light", "45%", "Living room lamp"),
            ("switch", "off", "Coffee | maker"),
            ("sensor", "21.5°C", "A very long name that does not fit on the Flipper"),
        ]
        await session.send_list(7, items)
        dump = await flipper.dump()
        assert "gen=7 count=3 complete=1" in dump[0]
        assert dump[1] == "#E 0|light|45%|Living room lamp|0"
        assert dump[2] == "#E 1|switch|off|Coffee maker|0"
        assert dump[3] == f"#E 2|sensor|21.5C|{clean(items[2][2], 31)}|0"
        assert len(dump[3].split("|")[3]) == 31

        await flipper.test_command("#CMD 1 ok")
        await flipper.test_command("#CMD 0 right")
        async with asyncio.timeout(3):
            while len(commands) < 2:
                await asyncio.sleep(0.01)
        assert commands == [(7, 1, "ok"), (7, 0, "right")]
        assert (await flipper.dump())[2].endswith("|1")  # pending

        await session.send_state(1, "on")
        assert (await flipper.dump())[2] == "#E 1|switch|on|Coffee maker|0"

        await flipper.test_command("#CMD 9 ok")  # past the end
        assert await flipper.expect("#CMDFAIL")

        assert all(len(w) <= chunk for w in flipper.writes)
        longest = max(len(w) for w in flipper.writes)
        assert longest == 20 if chunk == 20 else longest > 20

    run(host_flipper, body, token=TOKEN, chunk=chunk)


def test_disconnect_needs_a_new_handshake(host_flipper):
    async def body(flipper, session, pin):
        await session.authenticate(TOKEN)
        await session.send_list(3, [("light", "on", "Lamp")])
        await flipper.test_command("#DISCONNECT")
        await session.send_list(4, [("light", "on", "Lamp")])
        assert "session=0" in (await flipper.dump())[0]
        assert "count=0" in (await flipper.dump())[0]
        await session.authenticate(TOKEN)
        await session.send_list(5, [("light", "on", "Lamp")])
        assert "gen=5 count=1 complete=1" in (await flipper.dump())[0]

    run(host_flipper, body, token=TOKEN)


def test_empty_list(host_flipper):
    async def body(flipper, session, pin):
        await session.authenticate(TOKEN)
        await session.send_list(2, [])
        assert "count=0 complete=1" in (await flipper.dump())[0]

    run(host_flipper, body, token=TOKEN)


def test_unpair_on_the_flipper(host_flipper):
    async def body(flipper, session, pin):
        await flipper.test_command("#UNPAIR")
        assert await flipper.expect("#TOKEN") == "#TOKEN none"
        new_pin = (await flipper.expect("#PIN")).split()[1]
        with pytest.raises(NotPairedError):
            await session.authenticate(TOKEN)
        await session.pair(new_pin, TOKEN)
        await session.authenticate(TOKEN)

    run(host_flipper, body, token=TOKEN)


def test_clean():
    assert clean("Café | Bar\nnext", 31) == "Cafe Bar next"
    assert clean("x" * 40, 10) == "xxxxxxxxx~"
    assert clean("21.5 °C", 15) == "21.5 C"


def test_media_browser(host_flipper):
    async def body(flipper, session, pin):
        await session.authenticate(TOKEN)
        requests = []
        plays = []
        session.on_browse = lambda *args: requests.append(args)
        session.on_browse_play = lambda *args: plays.append(args)
        await session.send_list(4, [("media_player", "idle", "Office"), ("light", "on", "Lamp")])

        async def wait_for(lst, n):
            async with asyncio.timeout(3):
                while len(lst) < n:
                    await asyncio.sleep(0.01)
            return lst[-1]

        await flipper.test_command("#BOPEN 1")  # the app only offers this on media players
        assert await wait_for(requests, 1) == (4, 1, 0, 0)
        await flipper.test_command("#BBACK")
        assert await flipper.expect("#BBACK") == "#BBACK 0"  # top level: closes

        await flipper.test_command("#BOPEN 0")
        assert await wait_for(requests, 2) == (4, 0, 0, 0)
        await session.send_browse_page(
            0,
            0,
            4,
            "Office",
            [(0, "c", "Play / pause"), (0, "c", "Next"), (7, "e", "Playlists"), (8, "e", "Artists")],
        )
        dump = await flipper.dump_browser()
        assert "active=1 loading=0 node=0 offset=0 total=4 count=4 depth=0 title=Office" in dump[0]
        assert dump[1:] == ["#BI 0|0|4|Play / pause", "#BI 1|0|4|Next", "#BI 2|7|2|Playlists", "#BI 3|8|2|Artists"]

        await flipper.test_command("#BPLAY 0")
        assert await wait_for(plays, 1) == (4, 0, 0, 0)
        await flipper.test_command("#BPLAY 2")  # a folder can't be played
        assert await flipper.expect("#BFAIL")

        await flipper.test_command("#BENTER 2")
        assert await wait_for(requests, 3) == (4, 0, 7, 0)
        names = [(0, "p", f"Playlist {i}") for i in range(20)]
        await session.send_browse_page(7, 0, 45, "Playlists", names)
        await flipper.test_command("#BPAGE 20")
        assert await wait_for(requests, 4) == (4, 0, 7, 20)
        # A late answer for the first page is ignored; the right one is taken
        await session.send_browse_page(7, 0, 45, "Playlists", names)
        await session.send_browse_page(7, 20, 45, "Playlists", [(0, "pe", "Mix | 1"), (12, "pe", "Mix 2")])
        dump = await flipper.dump_browser()
        assert "node=7 offset=20 total=45 count=2 depth=1" in dump[0]
        assert dump[1:] == ["#BI 0|0|1|Mix 1", "#BI 1|12|3|Mix 2"]  # no child: not expandable

        await flipper.test_command("#BPLAY 1")
        assert await wait_for(plays, 2) == (4, 0, 7, 21)

        await flipper.test_command("#BENTER 1")
        assert await wait_for(requests, 5) == (4, 0, 12, 0)
        await session.send_browse_error(12, 0, "Can't open this")
        assert "loading=0 node=12 offset=0 total=0 count=0 depth=2" in (await flipper.dump_browser())[0]
        assert "error=Can't open this" in (await flipper.dump_browser())[0]

        await flipper.test_command("#BBACK")
        assert await flipper.expect("#BBACK") == "#BBACK 1"
        assert await wait_for(requests, 6) == (4, 0, 7, 20)  # back to the page it came from

        # A new entity list (options changed) closes the browser
        await session.send_list(5, [("light", "on", "Lamp")])
        assert "active=0" in (await flipper.dump_browser())[0]

    run(host_flipper, body, token=TOKEN)


def test_battery_and_notifications(host_flipper):
    async def body(flipper, session, pin):
        reports = []
        session.on_battery = lambda pct, chg: reports.append((pct, chg))
        await flipper.test_command("#BAT 80 0")  # before the handshake: not sent
        assert await flipper.expect("#BATFAIL")
        await session.authenticate(TOKEN)
        await flipper.test_command("#BAT 76 1")
        async with asyncio.timeout(3):
            while not reports:
                await asyncio.sleep(0.01)
        assert reports == [(76, True)]

        await session.send_notification("Washer", "Done | come get it " + "x" * 200)
        note = await flipper.note()
        assert "active=1 find=0 serial=1 title=Washer text=Done come get it xx" in note
        assert len(note.split("text=")[1]) == 119

        await session.send_notification("Find my Flipper", "Here I am", find=True)
        assert "active=1 find=1 serial=2 title=Find my Flipper text=Here I am" in await flipper.note()

    run(host_flipper, body, token=TOKEN)


def test_app_update(host_flipper):
    import hashlib
    import os

    async def body(flipper, session, pin):
        await session.authenticate(TOKEN)
        versions, requests = [], []
        session.on_version = lambda *args: versions.append(args)
        session.on_update_request = requests.append

        await flipper.test_command("#VER 0.5")
        async with asyncio.timeout(3):
            while not versions:
                await asyncio.sleep(0.01)
        assert versions == [("0.5", "Unleashed", 88, 30)]

        # Offered, declined: the same version isn't offered again this session
        await session.send_update_offer("0.6", 3000)
        assert "state=1 version=0.6 size=3000" in await flipper.update_state()
        await flipper.test_command("#UDECLINE")
        await session.send_update_offer("0.6", 3000)
        assert "state=0" in await flipper.update_state()

        # A newer one, accepted on the Flipper: it asks, and the transfer installs
        await session.send_update_offer("0.7", 2500)
        await flipper.test_command("#UACCEPT")
        async with asyncio.timeout(3):
            while not requests:
                await asyncio.sleep(0.01)
        assert requests == ["0.7"]

        data = os.urandom(2500)
        progress = []
        await session.send_update("0.7", data, install=False, progress=progress.append)
        finish = await flipper.expect("#UFINISH")
        assert finish == f"#UFINISH ok=1 version=0.7 len=2500 sha={hashlib.sha256(data).hexdigest()}"
        assert progress[-1] == 100 and len(progress) >= 2
        # Requested on the Flipper, so it installs even though the flag wasn't set
        assert "state=4 version=0.7 size=2500 received=2500 install=1" in await flipper.update_state()

        # Pushed from Home Assistant without asking, then a corrupted one
        await session.send_update("0.8", b"x" * 300, install=True)
        await flipper.expect("#UFINISH ok=1")
        assert "install=1" in await flipper.update_state()

        original = session.send

        async def corrupt(line):
            if line.startswith("UB|"):
                parts = line.split("|")
                parts[3] = "0" * 64  # wrong checksum
                line = "|".join(parts)
            await original(line)

        session.send = corrupt
        with pytest.raises(UpdateError, match="Checksum mismatch"):
            await session.send_update("0.9", b"y" * 500, install=True)
        assert (await flipper.expect("#UFINISH")).startswith("#UFINISH ok=0")
        assert "state=5" in await flipper.update_state()
        session.send = original

        await flipper.test_command("#UNOSD")
        with pytest.raises(UpdateError, match="SD card"):
            await session.send_update("1.0", b"z" * 10, install=True)

    run(host_flipper, body, token=TOKEN)


def test_reports_during_the_handshake_are_kept():
    """VER and BAT can arrive right behind OK, before authenticate() resumes."""

    async def main():
        async def write(data):
            pass

        session = Session(write)
        versions, battery = [], []
        session.feed(b"VER|0.5|Unleashed|88|30\nBAT|85|0\n")
        assert session._early  # held, not dropped
        session.ready = True
        session.on_version = lambda *a: versions.append(a)
        session.on_battery = lambda *a: battery.append(a)
        session.handle_early_reports()
        assert versions == [("0.5", "Unleashed", 88, 30)] and battery == [(85, False)]
        session.handle_early_reports()  # only once
        assert len(versions) == 1

    asyncio.run(main())
