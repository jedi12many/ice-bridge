import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from protocol import (  # noqa: E402
    CMD_BURST_TEST, CMD_ERROR, CMD_PING, ERR_CRC, MAX_PAYLOAD, SYNC,
    BadFrame, Frame, FrameParser, build_burst_stream, crc8, error_frame, pack_frame,
)


class TestCrcAndPack(unittest.TestCase):
    def test_crc8_standard_vector(self):
        self.assertEqual(crc8(b"123456789"), 0xF4)

    def test_pack_ping_frame(self):
        frame = pack_frame(0, CMD_PING, b"HI")
        self.assertEqual(frame[0], SYNC)
        self.assertEqual(frame[1], 0)
        self.assertEqual(frame[2], CMD_PING)
        self.assertEqual(frame[3], 2)
        self.assertEqual(frame[4:6], b"HI")
        self.assertEqual(frame[6], crc8(frame[:6]))

    def test_pack_rejects_oversize(self):
        pack_frame(0, CMD_PING, bytes(MAX_PAYLOAD))
        with self.assertRaises(ValueError):
            pack_frame(0, CMD_PING, bytes(MAX_PAYLOAD + 1))

    def test_error_frame(self):
        (f,) = FrameParser().feed(error_frame(3, 0x01, ERR_CRC, "boom"))
        self.assertEqual(f, Frame(3, CMD_ERROR, bytes([0x01, ERR_CRC]) + b"boom"))


class TestFrameParser(unittest.TestCase):
    def test_roundtrip_byte_at_a_time(self):
        p = FrameParser()
        wire = pack_frame(2, 0x10, b"abc") + pack_frame(0, CMD_PING)
        out = []
        for b in wire:
            out.extend(p.feed(bytes([b])))
        self.assertEqual(out, [Frame(2, 0x10, b"abc"), Frame(0, CMD_PING, b"")])

    def test_skips_modem_chatter(self):
        wire = b"atdt 192.168.1.5:8080\rCONNECT\r\n" + pack_frame(0, CMD_PING)
        self.assertEqual(FrameParser().feed(wire), [Frame(0, CMD_PING, b"")])

    def test_bad_crc_reported_then_next_frame_parsed(self):
        bad = bytearray(pack_frame(1, 0x02, b"xyz"))
        bad[-1] ^= 0xFF
        p = FrameParser()
        out = p.feed(bytes(bad) + pack_frame(1, 0x02, b"ok"))
        self.assertEqual(out, [BadFrame(1, 0x02), Frame(1, 0x02, b"ok")])
        self.assertEqual(p.crc_errors, 1)

    def test_resync_finds_frame_behind_false_sync(self):
        # A stray $A5 whose "LEN" swallows the start of a real frame.
        good = pack_frame(0, CMD_PING, b"hi")
        wire = bytes([SYNC, 0x00, 0x00, 0x03]) + good
        out = FrameParser().feed(wire)
        self.assertEqual(out[-1], Frame(0, CMD_PING, b"hi"))

    def test_oversize_len_is_skipped(self):
        wire = bytes([SYNC, 0, 0, MAX_PAYLOAD + 1]) + pack_frame(0, CMD_PING)
        self.assertEqual(FrameParser().feed(wire), [Frame(0, CMD_PING, b"")])

    def test_partial_frame_waits(self):
        p = FrameParser()
        wire = pack_frame(0, CMD_PING, b"hello")
        self.assertEqual(p.feed(wire[:5]), [])
        self.assertEqual(p.feed(wire[5:]), [Frame(0, CMD_PING, b"hello")])


class TestBurstStream(unittest.TestCase):
    def test_burst_sequence_and_pattern(self):
        frames = FrameParser().feed(build_burst_stream(0, 24, 48))
        self.assertEqual(len(frames), 24)
        for seq, f in enumerate(frames):
            self.assertEqual(f.cmd, CMD_BURST_TEST)
            self.assertEqual(len(f.payload), 48)
            self.assertEqual(f.payload[0], seq)  # C64 checks byte 0 == seq
            self.assertEqual(f.payload, bytes((seq + i) & 0xFF for i in range(48)))

    def test_burst_clamps(self):
        frames = FrameParser().feed(build_burst_stream(0, 0, 999))
        self.assertEqual(len(frames), 1)
        self.assertEqual(len(frames[0].payload), MAX_PAYLOAD)


if __name__ == "__main__":
    unittest.main()
