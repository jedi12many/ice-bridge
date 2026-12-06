#!/usr/bin/env python3
"""ice-bridge reference host daemon: C64 $A5 frames <-> TCP/TLS streams + crypto RPC.

The C64 dials this daemon over a SwiftLink/modem link. Channel 0 carries control
RPCs (PING, HASH, RNG, BURST_TEST); channels 1..7 can each be OPENed as an
outbound TCP or TLS stream. Host->C64 DATA is credit gated (CMD_CREDIT) so the
C64's 256-byte RX ring can never be overrun, regardless of RTS behaviour.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import os
import socket
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field

from protocol import (  # noqa: F401  (re-exported for tests/tools)
    CLOSE_REMOTE_EOF, CLOSE_REMOTE_ERROR, CLOSE_REQUESTED,
    CMD_BURST_TEST, CMD_CLOSE, CMD_CREDIT, CMD_CRYPTO_HASH, CMD_CRYPTO_SIGN,
    CMD_DATA, CMD_ERROR, CMD_OPEN, CMD_PING, CMD_RNG_BYTES,
    ERR_BAD_CHAN, ERR_BAD_PAYLOAD, ERR_CHAN_BUSY, ERR_CONNECT, ERR_CRC,
    ERR_DENIED, ERR_NOT_OPEN, ERR_TLS, ERR_UNKNOWN_CMD,
    MAX_PAYLOAD, NUM_CHANNELS, OPEN_TCP, OPEN_TLS, SYNC,
    BadFrame, Frame, FrameParser, build_burst_stream, crc8, error_frame, pack_frame,
)

CONNECT_TIMEOUT = 10.0
MAX_CREDIT = 255


def log(msg: str) -> None:
    print(f"[ICE-BRIDGE] {msg}", flush=True)


@dataclass
class Policy:
    """Outbound connection policy. The daemon listens on the LAN, so by default it
    only proxies to public addresses on web ports (no SSRF into the LAN)."""
    allowed_ports: frozenset[int] = frozenset({80, 443})
    allow_private: bool = False
    trace: bool = False           # hex-dump raw link bytes
    tls_context: ssl.SSLContext | None = None

    def ssl_ctx(self) -> ssl.SSLContext:
        if self.tls_context is None:
            ctx = ssl.create_default_context()
            # Windows only fetches some roots on demand (CryptoAPI), which
            # Python never triggers; add Mozilla's bundle when available.
            try:
                import certifi
                ctx.load_verify_locations(certifi.where())
            except ImportError:
                pass
            self.tls_context = ctx
        return self.tls_context

    def port_ok(self, port: int) -> bool:
        return not self.allowed_ports or port in self.allowed_ports

    def addr_ok(self, ip: str) -> bool:
        if self.allow_private:
            return True
        addr = ipaddress.ip_address(ip)
        return addr.is_global


@dataclass
class Channel:
    chan: int
    chunk: int
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    credit: int = 0
    credit_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    closed: bool = False


def parse_open(payload: bytes) -> tuple[int, int, str, int]:
    """OPEN payload: [type][chunk] "host:port" -> (type, chunk, host, port)."""
    if len(payload) < 4:
        raise ValueError("short OPEN payload")
    kind, chunk = payload[0], payload[1]
    if kind not in (OPEN_TCP, OPEN_TLS):
        raise ValueError(f"unknown transport type {kind}")
    target = payload[2:].decode("ascii")
    host, sep, port_s = target.rpartition(":")
    if not sep or not host or not port_s.isdigit():
        raise ValueError(f"bad target {target!r}")
    port = int(port_s)
    if not 0 < port < 65536:
        raise ValueError(f"bad port {port}")
    chunk = MAX_PAYLOAD if chunk == 0 else min(chunk, MAX_PAYLOAD)
    return kind, chunk, host.strip("[]"), port


class Session:
    """One C64 link."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 policy: Policy):
        self.reader = reader
        self.writer = writer
        self.policy = policy
        self.parser = FrameParser()
        self.channels: dict[int, Channel] = {}
        self._last_bad = False

    def send(self, frame: bytes) -> None:
        if self.policy.trace:
            log(f"TX {len(frame):3}B {frame.hex(' ')}")
        if not self.writer.is_closing():
            self.writer.write(frame)

    def send_error(self, chan: int, cmd: int, code: int, detail: str = "") -> None:
        log(f"ERR ch={chan} cmd=0x{cmd:02X} code={code} {detail}")
        self.send(error_frame(chan, cmd, code, detail))

    async def run(self) -> None:
        try:
            while True:
                data = await self.reader.read(4096)
                if not data:
                    break
                if self.policy.trace:
                    log(f"RX {len(data):3}B {data.hex(' ')}")
                for ev in self.parser.feed(data):
                    self.dispatch(ev)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for ch in list(self.channels.values()):
                self._teardown(ch)
            self.writer.close()

    # ---- dispatch -------------------------------------------------------
    def dispatch(self, ev: Frame | BadFrame) -> None:
        if isinstance(ev, BadFrame):
            # NAK once per run of failures, and only for a plausible header.
            if not self._last_bad and ev.chan < NUM_CHANNELS:
                self.send_error(ev.chan, ev.cmd, ERR_CRC)
            self._last_bad = True
            return
        self._last_bad = False
        chan, cmd, payload = ev.chan, ev.cmd, ev.payload
        if chan >= NUM_CHANNELS:
            self.send_error(chan, cmd, ERR_BAD_CHAN)
            return

        if cmd == CMD_PING:
            reply = f"ICE-BRIDGE OK {int(time.time())}".encode("ascii")
            self.send(pack_frame(chan, CMD_PING, reply))
            log(f"PING ch={chan}")
        elif cmd == CMD_CRYPTO_HASH:
            digest = hashlib.sha256(payload).digest()
            self.send(pack_frame(chan, CMD_CRYPTO_HASH, digest))
            log(f"SHA256 {len(payload)}B -> {digest.hex()[:16]}...")
        elif cmd == CMD_RNG_BYTES:
            count = min(payload[0] if payload else 16, MAX_PAYLOAD)
            self.send(pack_frame(chan, CMD_RNG_BYTES, os.urandom(count)))
            log(f"RNG {count}B")
        elif cmd == CMD_BURST_TEST:
            count = payload[0] if len(payload) >= 1 else 24
            plen = payload[1] if len(payload) >= 2 else 48
            stream = build_burst_stream(chan, count, plen)
            self.send(stream)
            log(f"BURST ch={chan} {count}x{plen}B ({len(stream)}B wire)")
        elif cmd == CMD_OPEN:
            self._open(chan, payload)
        elif cmd == CMD_DATA:
            self._data(chan, payload)
        elif cmd == CMD_CREDIT:
            self._credit(chan, payload)
        elif cmd == CMD_CLOSE:
            self._close(chan)
        else:
            self.send_error(chan, cmd, ERR_UNKNOWN_CMD)

    # ---- stream channels ------------------------------------------------
    def _open(self, chan: int, payload: bytes) -> None:
        if chan == 0:
            self.send_error(chan, CMD_OPEN, ERR_BAD_CHAN, "chan 0 is control")
            return
        if chan in self.channels:
            self.send_error(chan, CMD_OPEN, ERR_CHAN_BUSY)
            return
        try:
            kind, chunk, host, port = parse_open(payload)
        except (ValueError, UnicodeDecodeError) as e:
            self.send_error(chan, CMD_OPEN, ERR_BAD_PAYLOAD, str(e))
            return
        ch = Channel(chan, chunk)
        self.channels[chan] = ch
        ch.task = asyncio.create_task(self._connect_and_pump(ch, kind, host, port))

    async def _connect_and_pump(self, ch: Channel, kind: int, host: str, port: int) -> None:
        label = f"{'TLS' if kind == OPEN_TLS else 'TCP'} {host}:{port}"
        try:
            if not self.policy.port_ok(port):
                raise PermissionError(f"port {port} not allowed")
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM)
            ips = [i[4][0] for i in infos if self.policy.addr_ok(i[4][0])]
            if not ips:
                raise PermissionError(f"{host} resolves only to non-public addresses")
            ssl_args = {}
            if kind == OPEN_TLS:
                ssl_args = {"ssl": self.policy.ssl_ctx(), "server_hostname": host}
            ch.reader, ch.writer = await asyncio.wait_for(
                asyncio.open_connection(ips[0], port, **ssl_args), CONNECT_TIMEOUT)
        except PermissionError as e:
            return self._open_failed(ch, ERR_DENIED, str(e))
        except ssl.SSLError as e:
            return self._open_failed(ch, ERR_TLS, e.reason or str(e))
        except (OSError, asyncio.TimeoutError) as e:
            return self._open_failed(ch, ERR_CONNECT, str(e) or type(e).__name__)

        if ch.closed:  # C64 closed while we were connecting
            ch.writer.close()
            return
        log(f"OPEN ch={ch.chan} {label} chunk={ch.chunk}")
        self.send(pack_frame(ch.chan, CMD_OPEN, b"\x00"))

        reason = CLOSE_REMOTE_EOF
        try:
            while True:
                data = await ch.reader.read(ch.chunk)
                if not data:
                    break
                while ch.credit == 0:
                    ch.credit_event.clear()
                    await ch.credit_event.wait()
                ch.credit -= 1
                self.send(pack_frame(ch.chan, CMD_DATA, data))
        except (OSError, ssl.SSLError) as e:
            log(f"ch={ch.chan} remote error: {e}")
            reason = CLOSE_REMOTE_ERROR
        except asyncio.CancelledError:
            return
        log(f"CLOSE ch={ch.chan} ({'eof' if reason == CLOSE_REMOTE_EOF else 'error'})")
        self.send(pack_frame(ch.chan, CMD_CLOSE, bytes([reason])))
        self._teardown(ch, cancel=False)

    def _open_failed(self, ch: Channel, code: int, detail: str) -> None:
        self.channels.pop(ch.chan, None)
        if not ch.closed:
            self.send_error(ch.chan, CMD_OPEN, code, detail)

    def _data(self, chan: int, payload: bytes) -> None:
        ch = self.channels.get(chan)
        if ch is None or ch.writer is None:
            self.send_error(chan, CMD_DATA, ERR_NOT_OPEN)
            return
        ch.writer.write(payload)

    def _credit(self, chan: int, payload: bytes) -> None:
        ch = self.channels.get(chan)
        if ch is None:
            # Not an error: the C64 returns credit for DATA frames that were
            # already in flight when the host sent CLOSE. Drop it silently.
            return
        n = payload[0] if payload else 1
        ch.credit = min(ch.credit + n, MAX_CREDIT)
        ch.credit_event.set()

    def _close(self, chan: int) -> None:
        ch = self.channels.get(chan)
        if ch is None:
            self.send_error(chan, CMD_CLOSE, ERR_NOT_OPEN)
            return
        log(f"CLOSE ch={chan} (requested)")
        self._teardown(ch)
        self.send(pack_frame(chan, CMD_CLOSE, bytes([CLOSE_REQUESTED])))

    def _teardown(self, ch: Channel, cancel: bool = True) -> None:
        ch.closed = True
        if self.channels.get(ch.chan) is ch:
            del self.channels[ch.chan]
        if cancel and ch.task and not ch.task.done():
            ch.task.cancel()
        if ch.writer is not None:
            ch.writer.close()


async def serve(host: str, port: int, policy: Policy) -> asyncio.Server:
    async def on_client(reader, writer):
        peer = writer.get_extra_info("peername")
        log(f"Link up from {peer[0]}:{peer[1]}")
        await Session(reader, writer, policy).run()
        log(f"Link closed ({peer[0]})")

    return await asyncio.start_server(on_client, host, port)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=int(os.environ.get("BRIDGE_PORT", "8080")))
    p.add_argument("--allow-ports", default=os.environ.get("ICE_ALLOW_PORTS", "80,443"),
                   help="comma-separated outbound ports for CMD_OPEN ('*' = any)")
    p.add_argument("--allow-private", action="store_true",
                   help="allow CMD_OPEN to loopback/LAN/link-local addresses")
    p.add_argument("--trace", action="store_true",
                   help="hex-dump every byte received from / sent to the C64")
    args = p.parse_args()

    ports = frozenset() if args.allow_ports.strip() == "*" else frozenset(
        int(x) for x in args.allow_ports.split(",") if x.strip())
    policy = Policy(allowed_ports=ports, allow_private=args.allow_private,
                    trace=args.trace)

    async def run():
        server = await serve(args.host, args.port, policy)
        stop = asyncio.Event()
        watch_stdin_for_quit(asyncio.get_running_loop(), stop)
        log(f"Listening on {args.host}:{args.port} "
            f"(OPEN ports: {','.join(map(str, sorted(ports))) or 'any'}"
            f"{', private ok' if policy.allow_private else ''})"
            f" - type q + Enter (or Ctrl-C) to quit")
        async with server:
            # Wake periodically: on Windows, Ctrl-C is only noticed when the
            # event loop wakes up, so an idle serve_forever() never sees it.
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), 0.25)
                except asyncio.TimeoutError:
                    pass
        log("Stopped")

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log("Stopped (Ctrl-C)")


def watch_stdin_for_quit(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """Quit on a 'q' line. Git Bash's mintty often never delivers Ctrl-C to
    native Windows programs, but typed lines still arrive on stdin."""
    def reader():
        try:
            for line in sys.stdin:
                if line.strip().lower() in ("q", "quit", "exit"):
                    break
            else:
                return              # stdin closed (detached run): keep serving
        except (OSError, ValueError):
            return
        loop.call_soon_threadsafe(stop.set)

    threading.Thread(target=reader, name="stdin-quit", daemon=True).start()


if __name__ == "__main__":
    main()
