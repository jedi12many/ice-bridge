import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from ice_bridge import CMD_PING, SYNC, crc8, pack_frame


class TestProtocol(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
