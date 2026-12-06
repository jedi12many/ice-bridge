"""Integration tests: a fake C64 speaks protocol v2 to the real asyncio bridge."""
import asyncio
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
import ice_bridge  # noqa: E402
from ice_bridge import Policy, serve  # noqa: E402
from protocol import (  # noqa: E402
    ACK_GAP, CLOSE_REMOTE_EOF, CLOSE_REQUESTED, CMD_ACK, CMD_BURST_TEST, CMD_CLOSE,
    CMD_CRYPTO_HASH, CMD_DATA, CMD_ERROR, CMD_HELLO, CMD_OPEN, CMD_PING,
    CMD_RNG_BYTES, ERR_BAD_CHAN, ERR_BAD_PAYLOAD, ERR_CHAN_BUSY, ERR_DENIED,
    ERR_NOT_OPEN, ERR_TLS, ERR_UNKNOWN_CMD, ERR_VERSION, OPEN_TCP, OPEN_TLS,
    FrameParser, pack_frame,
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

    def ack(self, chan, nxt, window, flags=0):
        self.send(chan, CMD_ACK, bytes([nxt, window, flags]))

    async def recv(self, timeout=TIMEOUT):
        while not self.pending:
            data = await asyncio.wait_for(self.reader.read(4096), timeout)
            if not data:
                raise EOFError
            self.pending.extend(self.parser.feed(data))
        return self.pending.pop(0)

    async def expect_silence(self, secs=0.3):
        try:
            f = await self.recv(timeout=secs)
        except asyncio.TimeoutError:
            return
        raise AssertionError(f"expected no frame, got {f}")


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

    async def hello(self):
        self.c64.send(0, CMD_HELLO, b"\x02")
        f = await self.c64.recv()
        self.assertEqual(f.cmd, CMD_HELLO, f)
        self.assertGreaterEqual(len(f.payload), 2)   # echo-safe: our HELLO is 1 byte
        self.assertEqual(f.payload[:2], bytes([2, 240]))
        return f


class TestControl(BridgeTestBase):
    async def test_ping(self):
        self.c64.send(0, CMD_PING)
        f = await self.c64.recv()
        self.assertEqual(f.cmd, CMD_PING)
        self.assertTrue(f.payload.startswith(b"ICE-BRIDGE OK "))

    async def test_hello(self):
        f = await self.hello()
        self.assertTrue(f.payload[2:].startswith(b"ICE-BRIDGE 2 "))

    async def test_hello_wrong_version(self):
        self.c64.send(0, CMD_HELLO, b"\x01")
        await self.assertError(0, CMD_HELLO, ERR_VERSION)

    async def test_hash_and_rng(self):
        self.c64.send(0, CMD_CRYPTO_HASH, b"abc")
        self.assertEqual((await self.c64.recv()).payload, hashlib.sha256(b"abc").digest())
        self.c64.send(0, CMD_RNG_BYTES, b"\x20")
        self.assertEqual(len((await self.c64.recv()).payload), 32)

    async def test_burst(self):
        self.c64.send(0, CMD_BURST_TEST, bytes([5, 10]))
        for seq in range(5):
            f = await self.c64.recv()
            self.assertEqual((f.cmd, f.payload[0], len(f.payload)), (CMD_BURST_TEST, seq, 10))

    async def test_bad_crc_is_silent_and_link_survives(self):
        bad = bytearray(pack_frame(0, CMD_PING))
        bad[-1] ^= 0x55
        self.c64.writer.write(bytes(bad))
        await self.c64.expect_silence()               # v2: no ERR_CRC NAK
        self.c64.send(0, CMD_PING)
        self.assertEqual((await self.c64.recv()).cmd, CMD_PING)

    async def test_unknown_cmd_and_bad_chan(self):
        self.c64.send(0, 0x55)
        await self.assertError(0, 0x55, ERR_UNKNOWN_CMD)
        self.c64.send(9, CMD_PING)
        await self.assertError(9, CMD_PING, ERR_BAD_CHAN)


class TestOpenPolicy(BridgeTestBase):
    """Default policy: public addresses on 80/443 only."""

    async def test_open_before_hello(self):
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, "example.com:443"))
        await self.assertError(1, CMD_OPEN, ERR_VERSION)

    async def test_open_on_control_channel(self):
        await self.hello()
        self.c64.send(0, CMD_OPEN, open_payload(OPEN_TCP, 0, "example.com:443"))
        await self.assertError(0, CMD_OPEN, ERR_BAD_CHAN)

    async def test_private_target_denied(self):
        await self.hello()
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, "127.0.0.1:443"))
        await self.assertError(1, CMD_OPEN, ERR_DENIED)

    async def test_port_denied(self):
        await self.hello()
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, "127.0.0.1:22"))
        f = await self.assertError(1, CMD_OPEN, ERR_DENIED)
        self.assertIn(b"port 22", f.payload)

    async def test_bad_payloads(self):
        await self.hello()
        for p in (b"", b"\x09\x00x:1", bytes([OPEN_TCP, 0]) + b"nohost",
                  bytes([OPEN_TCP, 0]) + b"h:99999"):
            self.c64.send(1, CMD_OPEN, p)
            await self.assertError(1, CMD_OPEN, ERR_BAD_PAYLOAD)

    async def test_ops_on_unopened_channel(self):
        await self.hello()
        for cmd in (CMD_DATA, CMD_CLOSE):
            self.c64.send(3, cmd, b"\x00")
            await self.assertError(3, cmd, ERR_NOT_OPEN)
        self.c64.ack(3, 0, 1)                          # stale ACK: silently dropped
        await self.c64.expect_silence()


class TestStreams(BridgeTestBase):
    policy = Policy(allowed_ports=frozenset(), allow_private=True,
                    rto_initial=0.3, rto_max=0.6)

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
        await self.hello()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        for s in (self.echo, self.bye):
            s.close()

    async def open(self, chan, port, chunk=0, kind=OPEN_TCP):
        self.c64.send(chan, CMD_OPEN, open_payload(kind, chunk, f"127.0.0.1:{port}"))
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd, f.payload), (chan, CMD_OPEN, b"\x00"), f)

    async def expect(self, chan, cmd):
        f = await self.c64.recv()
        self.assertEqual((f.chan, f.cmd), (chan, cmd), f)
        return f

    async def expect_ack(self, chan, nxt, flags=0):
        f = await self.expect(chan, CMD_ACK)
        self.assertEqual((f.payload[0], f.payload[2]), (nxt, flags), f)

    async def collect(self, chan, until_fin=False, nbytes=None, window=4, start=0):
        """Receive DATA (acking in order) until FIN or nbytes; return (bytes, fin)."""
        got, expected = b"", start
        while True:
            f = await self.c64.recv()
            if f.cmd == CMD_ACK:
                continue
            self.assertEqual(f.chan, chan, f)
            if f.cmd == CMD_CLOSE:
                self.assertEqual(f.payload[1], expected, f)
                self.c64.ack(chan, (expected + 1) & 0xFF, 0)
                return got, f
            self.assertEqual(f.cmd, CMD_DATA, f)
            self.assertEqual(f.payload[0], expected, f)
            got += f.payload[1:]
            expected = (expected + 1) & 0xFF
            self.c64.ack(chan, expected, window)
            if nbytes is not None and len(got) >= nbytes and not until_fin:
                return got, None

    # -- host -> C64 ------------------------------------------------------
    async def test_window_gates_data_and_chunking(self):
        await self.open(1, self.echo_port, chunk=4)
        self.c64.send(1, CMD_DATA, b"\x00hello world!")
        await self.expect_ack(1, 1)                 # C64's frame acknowledged
        await self.c64.expect_silence()             # window 0: nothing sent yet
        self.c64.ack(1, 0, 1)
        f = await self.expect(1, CMD_DATA)
        self.assertEqual(f.payload, b"\x00hell")
        await self.c64.expect_silence(0.2)          # window full (1 outstanding)
        self.c64.ack(1, 1, 8)
        got, _ = await self.collect(1, nbytes=8, start=1)
        self.assertEqual(b"hell" + got, b"hello world!")

    async def test_timeout_retransmits_unacked(self):
        await self.open(1, self.bye_port, chunk=4)
        self.c64.ack(1, 0, 2)
        a = await self.expect(1, CMD_DATA)
        b = await self.expect(1, CMD_DATA)
        self.assertEqual((a.payload[0], b.payload[0]), (0, 1))
        # Don't ACK: both come back after the RTO, byte for byte.
        a2 = await self.expect(1, CMD_DATA)
        b2 = await self.expect(1, CMD_DATA)
        self.assertEqual((a2, b2), (a, b))
        self.c64.ack(1, 2, 4)
        got, fin = await self.collect(1, until_fin=True, start=2)
        self.assertEqual(a.payload[1:] + b.payload[1:] + got, b"goodbye, c64")

    async def test_gap_triggers_immediate_resend(self):
        await self.open(1, self.bye_port, chunk=4)
        self.c64.ack(1, 0, 2)
        a = await self.expect(1, CMD_DATA)
        await self.expect(1, CMD_DATA)
        self.c64.ack(1, 0, 2, ACK_GAP)              # "seq 0 lost"
        a2 = await self.c64.recv(timeout=0.2)       # well before the 0.3 s RTO
        self.assertEqual(a2, a)

    async def test_fin_is_sequenced_and_retransmitted(self):
        await self.open(2, self.bye_port)
        self.c64.ack(2, 0, 4)
        d = await self.expect(2, CMD_DATA)
        self.assertEqual(d.payload, b"\x00goodbye, c64")
        fin = await self.expect(2, CMD_CLOSE)
        self.assertEqual(fin.payload, bytes([CLOSE_REMOTE_EOF, 1]))
        self.c64.ack(2, 1, 4)                       # ack DATA but not the FIN
        fin2 = await self.expect(2, CMD_CLOSE)      # FIN resent after RTO
        self.assertEqual(fin2, fin)
        self.c64.ack(2, 2, 0)                       # FIN acked -> channel freed
        await self.c64.expect_silence()
        await self.open(2, self.bye_port)           # reusable

    async def test_gives_up_after_max_timeouts(self):
        await self.open(1, self.bye_port)
        self.c64.ack(1, 0, 4)
        await self.expect(1, CMD_DATA)
        n = 0
        try:
            while True:
                await self.c64.recv(timeout=2.0)
                n += 1
        except asyncio.TimeoutError:
            pass
        self.assertGreaterEqual(n, ice_bridge.MAX_TIMEOUTS)
        await self.open(1, self.bye_port)           # channel was torn down

    # -- C64 -> host ------------------------------------------------------
    async def test_c64_data_dedup_and_gap(self):
        await self.open(1, self.echo_port)
        self.c64.send(1, CMD_DATA, b"\x00ab")
        await self.expect_ack(1, 1)
        self.c64.send(1, CMD_DATA, b"\x00ab")       # duplicate (our ACK "lost")
        await self.expect_ack(1, 1)
        self.c64.send(1, CMD_DATA, b"\x02ef")       # seq 1 lost on the way
        await self.expect_ack(1, 1, ACK_GAP)
        self.c64.send(1, CMD_DATA, b"\x03gh")
        await self.expect_ack(1, 1, 0)              # GAP only once per gap
        self.c64.send(1, CMD_DATA, b"\x01cd")
        await self.expect_ack(1, 2)
        self.c64.send(1, CMD_DATA, b"\x02ef")
        await self.expect_ack(1, 3)
        self.c64.ack(1, 0, 8)
        got, _ = await self.collect(1, nbytes=6)
        self.assertEqual(got, b"abcdef")            # each byte exactly once

    async def test_c64_close_and_retry(self):
        await self.open(1, self.echo_port)
        self.c64.send(1, CMD_CLOSE)
        f = await self.expect(1, CMD_CLOSE)
        self.assertEqual(f.payload, bytes([CLOSE_REQUESTED]))
        self.c64.send(1, CMD_CLOSE)                 # retry after a "lost" reply
        await self.assertError(1, CMD_CLOSE, ERR_NOT_OPEN)

    async def test_hello_resets_channels(self):
        await self.open(1, self.echo_port)
        await self.open(2, self.echo_port)
        await self.hello()
        await self.open(1, self.echo_port)          # not ERR_CHAN_BUSY
        self.c64.ack(2, 0, 1)                       # ch 2 is gone: ignored
        await self.c64.expect_silence()

    async def test_channels_are_independent(self):
        await self.open(1, self.echo_port)
        await self.open(2, self.echo_port)
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TCP, 0, f"127.0.0.1:{self.echo_port}"))
        await self.assertError(1, CMD_OPEN, ERR_CHAN_BUSY)
        self.c64.send(1, CMD_DATA, b"\x00one")
        await self.expect_ack(1, 1)
        self.c64.send(2, CMD_DATA, b"\x00two")
        await self.expect_ack(2, 1)
        self.c64.ack(2, 0, 1)
        f = await self.expect(2, CMD_DATA)
        self.assertEqual(f.payload, b"\x00two")
        await self.c64.expect_silence()             # ch1 has no window yet
        self.c64.ack(1, 0, 1)
        f = await self.expect(1, CMD_DATA)
        self.assertEqual(f.payload, b"\x00one")

    async def test_tls_to_plain_server_fails_cleanly(self):
        self.c64.send(1, CMD_OPEN, open_payload(OPEN_TLS, 0, f"127.0.0.1:{self.bye_port}"))
        await self.assertError(1, CMD_OPEN, ERR_TLS)
        self.c64.send(0, CMD_PING)                  # session still alive
        self.assertEqual((await self.c64.recv()).cmd, CMD_PING)


if __name__ == "__main__":
    unittest.main()
