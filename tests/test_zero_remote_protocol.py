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
