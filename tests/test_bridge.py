"""Integration tests: a fake C64 talks frames to the real asyncio bridge."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
import ice_bridge  # noqa: E402
from ice_bridge import Policy, serve  # noqa: E402
from protocol import (  # noqa: E402
    CLOSE_REMOTE_EOF, CLOSE_REQUESTED, CMD_BURST_TEST, CMD_CLOSE, CMD_CREDIT,
    CMD_CRYPTO_HASH, CMD_DATA, CMD_ERROR, CMD_OPEN, CMD_PING, CMD_RNG_BYTES,
    ERR_BAD_CHAN, ERR_BAD_PAYLOAD, ERR_CHAN_BUSY, ERR_CRC, ERR_DENIED, ERR_NOT_OPEN,
    ERR_TLS, ERR_UNKNOWN_CMD, OPEN_TCP, OPEN_TLS, FrameParser, pack_frame,
)

TIMEOUT = 3.0
ice_bridge.log = lambda msg: None  # keep test output clean


def open_payload(kind: int, chunk: int, target: str) -> bytes:
    return bytes([kind, chunk]) + target.encode()


class FakeC64:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.parser = FrameParser()
        self.pending = []

    def send(self, chan, cmd, payload=b""):
        self.writer.write(pack_frame(chan, cmd, payload))

    async def recv(self, timeout=TIMEOUT):
        while not self.pending:
            data = await asyncio.wait_for(self.reader.read(4096), timeout)
            if not data:
                raise EOFError
            self.pending.extend(self.parser.feed(data))
        return self.pending.pop(0)

    async def expect_silence(self, secs=0.3):
        with self.assertRaisesTimeout():
            await self.recv(timeout=secs)

    class assertRaisesTimeout:
        def __enter__(self):
            return self

        def __exit__(self, et, ev, tb):
            if et is None:
                raise AssertionError("expected no frame, got one")
            return issubclass(et, asyncio.TimeoutError)


class BridgeTestBase(unittest.IsolatedAsyncioTestCase):
    policy = Policy()

    async def asyncSetUp(self):
        self.server = await serve("127.0.0.1", 0, self.policy)
        port = self.server.sockets[0].getsockname()[1]
        self.c64 = FakeC64(*await asyncio.open_connection("127.0.0.1", port))

    async def asyncTearDown(self):
        self.c64.writer.close()
        self.server.close()
        await self.server.wait_closed()

    async def assertError(self, chan, orig_cmd, code):
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd), (chan, CMD_ERROR), f)
        self.assertEqual(f.payload[:2], bytes([orig_cmd, code]), f)
        return f


class TestControl(BridgeTestBase):
    async def test_ping(self):
        self.c64.send(0, CMD_PING)
        f = await self.c64.recv()
        self.assertEqual(f.cmd, CMD_PING)
        self.assertTrue(f.payload.startswith(b"ICE-BRIDGE OK "))

    async def test_hash_and_rng(self):
        import hashlib
        self.c64.send(0, CMD_CRYPTO_HASH, b"abc")
        self.assertEqual((await self.c64.recv()).payload, hashlib.sha256(b"abc").digest())
        self.c64.send(0, CMD_RNG_BYTES, b"\x20")
        self.assertEqual(len((await self.c64.recv()).payload), 32)

    async def test_burst(self):
        self.c64.send(0, CMD_BURST_TEST, bytes([5, 10]))
        for seq in range(5):
            f = await self.c64.recv()
            self.assertEqual((f.cmd, f.payload[0], len(f.payload)), (CMD_BURST_TEST, seq, 10))

    async def test_bad_crc_naks_and_link_survives(self):
        bad = bytearray(pack_frame(0, CMD_PING))
        bad[-1] ^= 0x55
        self.c64.writer.write(bytes(bad))
        await self.assertError(0, CMD_PING, ERR_CRC)
        self.c64.send(0, CMD_PING)
        self.assertEqual((await self.c64.recv()).cmd, CMD_PING)

    async def test_unknown_cmd_and_bad_chan(self):
        self.c64.send(0, 0x55)
        await self.assertError(0, 0x55, ERR_UNKNOWN_CMD)
        self.c64.send(9, CMD_PING)
        await self.assertError(9, CMD_PING, ERR_BAD_CHAN)


class TestOpenPolicy(BridgeTestBase):
    """Default policy: public addresses on 80/443 only."""

    async def test_open_on_control_channel(self):
        self.c64.send(0, CMD_OPEN, open_payload(OPEN_TCP, 0, "example.com:443"))
        await self.assertError(0, CMD_OPEN, ERR_BAD_CHAN)

    async def test_private_target_denied(self):
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, "127.0.0.1:443"))
        await self.assertError(1, CMD_OPEN, ERR_DENIED)

    async def test_port_denied(self):
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, "127.0.0.1:22"))
        f = await self.assertError(1, CMD_OPEN, ERR_DENIED)
        self.assertIn(b"port 22", f.payload)

    async def test_bad_payloads(self):
        for p in (b"", b"\x09\x00x:1", bytes([OPEN_TCP, 0]) + b"nohost",
                  bytes([OPEN_TCP, 0]) + b"h:99999"):
            self.c64.send(1, CMD_OPEN, p)
            await self.assertError(1, CMD_OPEN, ERR_BAD_PAYLOAD)

    async def test_ops_on_unopened_channel(self):
        for cmd in (CMD_DATA, CMD_CLOSE):
            self.c64.send(3, cmd, b"\x01")
            await self.assertError(3, cmd, ERR_NOT_OPEN)
        self.c64.send(3, CMD_CREDIT, b"\x01")      # late credit: silently dropped
        await self.c64.expect_silence()


class TestStreams(BridgeTestBase):
    policy = Policy(allowed_ports=frozenset(), allow_private=True)

    async def asyncSetUp(self):
        await super().asyncSetUp()

        async def echo(r, w):
            try:
                while data := await r.read(1024):
                    w.write(data)
            finally:
                w.close()

        async def bye(r, w):
            w.write(b"goodbye, c64")
            await w.drain()
            w.close()

        self.echo = await asyncio.start_server(echo, "127.0.0.1", 0)
        self.bye = await asyncio.start_server(bye, "127.0.0.1", 0)
        self.echo_port = self.echo.sockets[0].getsockname()[1]
        self.bye_port = self.bye.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        await super().asyncTearDown()
        for s in (self.echo, self.bye):
            s.close()

    async def open(self, chan, port, chunk=0, kind=OPEN_TCP):
        self.c64.send(chan, CMD_OPEN, open_payload(kind, chunk, f"127.0.0.1:{port}"))
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd, f.payload), (chan, CMD_OPEN, b"\x00"), f)

    async def test_credit_gates_data_and_chunking(self):
        await self.open(1, self.echo_port, chunk=4)
        self.c64.send(1, CMD_DATA, b"hello world!")
        await self.c64.expect_silence()            # no credit yet -> nothing
        self.c64.send(1, CMD_CREDIT, b"\x01")
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd, f.payload), (1, CMD_DATA, b"hell"))
        await self.c64.expect_silence()            # credit spent
        self.c64.send(1, CMD_CREDIT, b"\x0A")
        got = b"hell"
        while len(got) < 12:
            f = await self.c64.recv()
            self.assertEqual(f.cmd, CMD_DATA)
            self.assertLessEqual(len(f.payload), 4)
            got += f.payload
        self.assertEqual(got, b"hello world!")
        self.c64.send(1, CMD_CLOSE)
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd, f.payload), (1, CMD_CLOSE, bytes([CLOSE_REQUESTED])))

    async def test_remote_eof_closes_after_data(self):
        await self.open(2, self.bye_port)
        self.c64.send(2, CMD_CREDIT, b"\x05")
        got = b""
        while True:
            f = await self.c64.recv()
            if f.cmd == CMD_CLOSE:
                self.assertEqual(f.payload, bytes([CLOSE_REMOTE_EOF]))
                break
            self.assertEqual((f.chan, f.cmd), (2, CMD_DATA))
            got += f.payload
        self.assertEqual(got, b"goodbye, c64")
        await self.open(2, self.bye_port)          # channel is reusable

    async def test_channels_are_independent(self):
        await self.open(1, self.echo_port)
        await self.open(2, self.echo_port)
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, f"127.0.0.1:{self.echo_port}"))
        await self.assertError(1, CMD_OPEN, ERR_CHAN_BUSY)
        self.c64.send(1, CMD_DATA, b"one")
        self.c64.send(2, CMD_DATA, b"two")
        self.c64.send(2, CMD_CREDIT, b"\x01")
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.payload), (2, b"two"))
        await self.c64.expect_silence()            # ch1 still has no credit
        self.c64.send(1, CMD_CREDIT, b"\x01")
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.payload), (1, b"one"))

    async def test_tls_to_plain_server_fails_cleanly(self):
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TLS, 0, f"127.0.0.1:{self.bye_port}"))
        await self.assertError(1, CMD_OPEN, ERR_TLS)
        self.c64.send(0, CMD_PING)                 # session still alive
        self.assertEqual((await self.c64.recv()).cmd, CMD_PING)


if __name__ == "__main__":
    unittest.main()
