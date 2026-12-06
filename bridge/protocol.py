"""ice-bridge $A5 frame protocol: constants, CRC-8, framing and a resyncing parser.

See docs/protocol.md for the wire format and command semantics.
"""
from __future__ import annotations

from dataclasses import dataclass

SYNC = 0xA5
MAX_PAYLOAD = 240
MAX_DATA = MAX_PAYLOAD - 1  # stream bytes per DATA frame (payload = [seq] + data)
NUM_CHANNELS = 8          # chan 0 = control, 1..7 = streams
PROTO_VERSION = 2
MAX_WINDOW = 16           # frames; keeps 8-bit sequence wrap unambiguous
ACK_GAP = 0x01            # CMD_ACK flags bit 0: frame(s) lost, resend from `next`

# Commands
CMD_PING = 0x00
CMD_OPEN = 0x01
CMD_DATA = 0x02
CMD_CLOSE = 0x03
CMD_ACK = 0x04
CMD_HELLO = 0x05
CMD_CRYPTO_HASH = 0x10
CMD_CRYPTO_SIGN = 0x11
CMD_RNG_BYTES = 0x13
CMD_BURST_TEST = 0x14
CMD_ERROR = 0x7F

# CMD_OPEN transport types
OPEN_TCP = 0x00
OPEN_TLS = 0x01

# CMD_ERROR codes (payload: [orig_cmd, code, ascii detail...])
ERR_CRC = 0x01            # protocol v1 only; v2 relies on retransmission
ERR_UNKNOWN_CMD = 0x02
ERR_BAD_CHAN = 0x03
ERR_CHAN_BUSY = 0x04
ERR_DENIED = 0x05
ERR_CONNECT = 0x06
ERR_TLS = 0x07
ERR_BAD_PAYLOAD = 0x08
ERR_NOT_OPEN = 0x09
ERR_VERSION = 0x0A

# CMD_CLOSE reasons (host -> C64 payload byte 0)
CLOSE_REQUESTED = 0x00    # ack of a C64-initiated close
CLOSE_REMOTE_EOF = 0x01
CLOSE_REMOTE_ERROR = 0x02


def seq_diff(a: int, b: int) -> int:
    """(a - b) mod 256: how far sequence number a is ahead of b."""
    return (a - b) & 0xFF


def crc8(data: bytes) -> int:
    """CRC-8, poly 0x07, init 0x00, no reflection, no xorout."""
    crc = 0x00
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
    return crc


def pack_frame(chan: int, cmd: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload {len(payload)}B exceeds {MAX_PAYLOAD}B")
    header = bytes([SYNC, chan & 0xFF, cmd & 0xFF, len(payload)])
    return header + payload + bytes([crc8(header + payload)])


def error_frame(chan: int, orig_cmd: int, code: int, detail: str = "") -> bytes:
    msg = detail.encode("ascii", "replace")[: MAX_PAYLOAD - 2]
    return pack_frame(chan, CMD_ERROR, bytes([orig_cmd & 0xFF, code]) + msg)


@dataclass(frozen=True)
class Frame:
    chan: int
    cmd: int
    payload: bytes


@dataclass(frozen=True)
class BadFrame:
    """A header that synced but whose CRC failed (chan/cmd may be garbage)."""
    chan: int
    cmd: int


class FrameParser:
    """Incremental parser. feed() bytes, get back Frame / BadFrame events.

    Non-sync bytes (e.g. modem chatter) are skipped. On a CRC failure or an
    oversized LEN only the sync byte is discarded and scanning resumes at the
    next byte, so a real frame hidden behind a false sync is still found.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.crc_errors = 0

    def feed(self, data: bytes) -> list[Frame | BadFrame]:
        self._buf.extend(data)
        out: list[Frame | BadFrame] = []
        buf = self._buf
        while True:
            start = buf.find(SYNC)
            if start < 0:
                buf.clear()
                break
            if start:
                del buf[:start]
            if len(buf) < 4:
                break
            length = buf[3]
            if length > MAX_PAYLOAD:
                del buf[:1]
                continue
            total = 4 + length + 1
            if len(buf) < total:
                break
            if crc8(bytes(buf[: total - 1])) != buf[total - 1]:
                self.crc_errors += 1
                out.append(BadFrame(buf[1], buf[2]))
                del buf[:1]
                continue
            out.append(Frame(buf[1], buf[2], bytes(buf[4 : total - 1])))
            del buf[:total]
        return out


def build_burst_stream(chan: int, count: int, payload_len: int) -> bytes:
    count = max(1, min(count, 255))
    payload_len = max(1, min(payload_len, MAX_PAYLOAD))
    stream = bytearray()
    for seq in range(count):
        body = bytes([(seq + i) & 0xFF for i in range(payload_len)])
        stream.extend(pack_frame(chan, CMD_BURST_TEST, body))
    return bytes(stream)
