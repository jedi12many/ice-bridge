#!/usr/bin/env python3
"""ice-bridge reference host daemon (TCP -> TLS/Crypto/RPC bridge)."""
import hashlib
import os
import socket
import struct
import time

SYNC = 0xA5
CMD_PING = 0x00
CMD_OPEN = 0x01
CMD_DATA = 0x02
CMD_CLOSE = 0x03
CMD_CRYPTO_HASH = 0x10
CMD_RNG_BYTES = 0x13
CMD_BURST_TEST = 0x14


def crc8(data: bytes) -> int:
    crc = 0x00
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
    return crc


def pack_frame(chan: int, cmd: int, payload: bytes) -> bytes:
    header = bytes([SYNC, chan & 0xFF, cmd & 0xFF, len(payload) & 0xFF])
    return header + payload + bytes([crc8(header + payload)])


def build_burst_stream(chan: int, count: int, payload_len: int) -> bytes:
    count = max(1, min(count, 255))
    payload_len = max(1, min(payload_len, 240))
    stream = bytearray()
    for seq in range(count):
        body = bytes([(seq + i) & 0xFF for i in range(payload_len)])
        stream.extend(pack_frame(chan, CMD_BURST_TEST, body))
    return bytes(stream)


def recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("Client disconnected")
        buf.extend(chunk)
    return bytes(buf)


def handle_client(conn: socket.socket, addr):
    print(f"[ICE-BRIDGE] Link up from {addr[0]}:{addr[1]}")
    try:
        while True:
            b = recv_exact(conn, 1)
            if b[0] != SYNC:
                continue

            chan, cmd, length = struct.unpack("BBB", recv_exact(conn, 3))
            payload = recv_exact(conn, length) if length else b""
            rx_crc = recv_exact(conn, 1)[0]

            calc_crc = crc8(bytes([SYNC, chan, cmd, length]) + payload)
            if rx_crc != calc_crc:
                print(f"[WARN] CRC mismatch on ch={chan} cmd=0x{cmd:02X}")
                continue

            if cmd == CMD_PING:
                reply = f"ICE-BRIDGE OK {int(time.time())}".encode("ascii")
                conn.sendall(pack_frame(chan, CMD_PING, reply))
                print(f"[PING] ch={chan} -> replied")
            elif cmd == CMD_CRYPTO_HASH:
                digest = hashlib.sha256(payload).digest()
                conn.sendall(pack_frame(chan, CMD_CRYPTO_HASH, digest))
                print(f"[SHA256] {len(payload)}B -> {digest.hex()[:16]}...")
            elif cmd == CMD_RNG_BYTES:
                count = min(payload[0] if payload else 16, 240)
                conn.sendall(pack_frame(chan, CMD_RNG_BYTES, os.urandom(count)))
                print(f"[RNG] sent {count}B")
            elif cmd == CMD_BURST_TEST:
                count = payload[0] if len(payload) >= 1 else 24
                plen = payload[1] if len(payload) >= 2 else 48
                stream = build_burst_stream(chan, count, plen)
                conn.sendall(stream)
                print(f"[BURST] ch={chan} sent {count}x{plen}B ({len(stream)}B wire)")
            else:
                print(f"[RX] ch={chan} cmd=0x{cmd:02X} len={length}")
    except EOFError:
        print(f"[ICE-BRIDGE] Link closed ({addr[0]})")
    finally:
        conn.close()


def main(host="0.0.0.0", port=8080):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(4)
        print(f"[ICE-BRIDGE] Listening on {host}:{port}")
        while True:
            conn, addr = srv.accept()
            handle_client(conn, addr)


if __name__ == "__main__":
    main()
