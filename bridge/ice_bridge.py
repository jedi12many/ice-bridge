#!/usr/bin/env python3
"""ice-bridge reference host daemon: C64 $A5 frames <-> TCP/TLS streams + crypto RPC.

The C64 dials this daemon over a SwiftLink/modem link. Channel 0 carries control
RPCs (HELLO, PING, HASH, RNG, BURST_TEST); channels 1..7 can each be OPENed as
an outbound TCP or TLS stream. Streams are reliable (protocol v2, see
docs/protocol.md): sequenced DATA, ACK + window per direction, go-back-N
retransmission from the host, and windows sized by the C64 so its 256-byte RX
ring can never be overrun, regardless of RTS behaviour.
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
from collections import deque
from dataclasses import dataclass, field

from protocol import (  # noqa: F401  (re-exported for tests/tools)
    ACK_GAP, CLOSE_REMOTE_EOF, CLOSE_REMOTE_ERROR, CLOSE_REQUESTED,
    CMD_ACK, CMD_BURST_TEST, CMD_CLOSE, CMD_CRYPTO_HASH, CMD_CRYPTO_SIGN,
    CMD_DATA, CMD_ERROR, CMD_HELLO, CMD_OPEN, CMD_PING, CMD_RNG_BYTES,
    ERR_BAD_CHAN, ERR_BAD_PAYLOAD, ERR_CHAN_BUSY, ERR_CONNECT,
    ERR_DENIED, ERR_NOT_OPEN, ERR_TLS, ERR_UNKNOWN_CMD, ERR_VERSION,
    MAX_DATA, MAX_PAYLOAD, MAX_WINDOW, NUM_CHANNELS, OPEN_TCP, OPEN_TLS,
    PROTO_VERSION, SYNC,
    BadFrame, Frame, FrameParser, build_burst_stream, crc8, error_frame,
    pack_frame, seq_diff,
)

CONNECT_TIMEOUT = 10.0
HOST_RX_WINDOW = 4        # frames the C64 may have outstanding towards us
RTO_INITIAL = 1.5         # seconds; doubles per timeout
RTO_MAX = 6.0
MAX_TIMEOUTS = 8          # consecutive RTOs before giving up on a channel
RTO_TICK = 0.05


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
    rto_initial: float = RTO_INITIAL
    rto_max: float = RTO_MAX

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
    tasks: list[asyncio.Task] = field(default_factory=list)
    closed: bool = False
    connected: bool = False
    # host -> C64 sender (go-back-N)
    base: int = 0                 # oldest unacknowledged seq
    next_seq: int = 0             # seq for the next new frame
    unacked: deque = field(default_factory=deque)   # frames from base, in order
    peer_window: int = 0          # from the C64's last ACK
    fin_sent: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    rto: float = RTO_INITIAL
    timeouts: int = 0
    timer_start: float = 0.0
    last_gap_retx: float = -1e9
    retransmits: int = 0
    # C64 -> host receiver
    rx_next: int = 0
    gap_flagged: bool = False

    @property
    def outstanding(self) -> int:
        return seq_diff(self.next_seq, self.base)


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
    chunk = MAX_DATA if chunk == 0 else min(chunk, MAX_DATA)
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
        self.hello = False
        self.t0 = time.monotonic()

    def trace(self, msg: str) -> None:
        log(f"{time.monotonic() - self.t0:8.3f} {msg}")

    def send(self, frame: bytes) -> None:
        if self.policy.trace:
            self.trace(f"TX {len(frame):3}B {frame.hex(' ')}")
        if not self.writer.is_closing():
            self.writer.write(frame)

    def send_error(self, chan: int, cmd: int, code: int, detail: str = "") -> None:
        log(f"ERR ch={chan} cmd=0x{cmd:02X} code={code} {detail}")
        self.send(error_frame(chan, cmd, code, detail))

    def send_ack(self, ch: Channel, flags: int = 0) -> None:
        self.send(pack_frame(ch.chan, CMD_ACK, bytes([ch.rx_next, HOST_RX_WINDOW, flags])))

    async def run(self) -> None:
        try:
            while True:
                data = await self.reader.read(4096)
                if not data:
                    break
                if self.policy.trace:
                    self.trace(f"RX {len(data):3}B {data.hex(' ')}")
                for ev in self.parser.feed(data):
                    self.dispatch(ev)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for ch in list(self.channels.values()):
                self._teardown(ch)
            self.writer.close()
            if self.parser.crc_errors:
                log(f"link had {self.parser.crc_errors} bad frame(s)")

    # ---- dispatch -------------------------------------------------------
    def dispatch(self, ev: Frame | BadFrame) -> None:
        if isinstance(ev, BadFrame):
            # v2: no NAK; stream channels recover by retransmission.
            if self.policy.trace:
                log(f"bad frame (crc) ch={ev.chan} cmd=0x{ev.cmd:02X}")
            return
        chan, cmd, payload = ev.chan, ev.cmd, ev.payload
        if chan >= NUM_CHANNELS:
            self.send_error(chan, cmd, ERR_BAD_CHAN)
            return

        if cmd == CMD_PING:
            reply = f"ICE-BRIDGE OK {int(time.time())}".encode("ascii")
            self.send(pack_frame(chan, CMD_PING, reply))
            log(f"PING ch={chan}")
        elif cmd == CMD_HELLO:
            self._hello(chan, payload)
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
        elif cmd == CMD_ACK:
            self._ack(chan, payload)
        elif cmd == CMD_CLOSE:
            self._close(chan)
        else:
            self.send_error(chan, cmd, ERR_UNKNOWN_CMD)

    def _hello(self, chan: int, payload: bytes) -> None:
        version = payload[0] if payload else 0
        if version != PROTO_VERSION:
            self.send_error(chan, CMD_HELLO, ERR_VERSION, f"need {PROTO_VERSION}")
            return
        dropped = len(self.channels)
        for ch in list(self.channels.values()):
            self._teardown(ch)
        self.hello = True
        banner = f"ICE-BRIDGE {PROTO_VERSION} {int(time.time())}".encode("ascii")
        self.send(pack_frame(chan, CMD_HELLO, bytes([PROTO_VERSION, MAX_PAYLOAD]) + banner))
        log(f"HELLO v{version}" + (f" (reset {dropped} channel(s))" if dropped else ""))

    # ---- stream channels: open / close ---------------------------------
    def _open(self, chan: int, payload: bytes) -> None:
        if not self.hello:
            self.send_error(chan, CMD_OPEN, ERR_VERSION, f"send HELLO {PROTO_VERSION} first")
            return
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
        ch = Channel(chan, chunk, rto=self.policy.rto_initial)
        self.channels[chan] = ch
        ch.tasks.append(asyncio.create_task(self._connect_and_pump(ch, kind, host, port)))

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
        except asyncio.CancelledError:
            return

        if ch.closed:  # C64 closed (or HELLO reset) while we were connecting
            ch.writer.close()
            return
        ch.connected = True
        log(f"OPEN ch={ch.chan} {label} chunk={ch.chunk}")
        self.send(pack_frame(ch.chan, CMD_OPEN, b"\x00"))
        ch.tasks.append(asyncio.create_task(self._rto_loop(ch)))

        reason = CLOSE_REMOTE_EOF
        try:
            while True:
                await self._wait_slot(ch)
                data = await ch.reader.read(ch.chunk)
                if not data:
                    break
                self._send_seq(ch, CMD_DATA, lambda seq: bytes([seq]) + data)
        except (OSError, ssl.SSLError) as e:
            log(f"ch={ch.chan} remote error: {e}")
            reason = CLOSE_REMOTE_ERROR
        except asyncio.CancelledError:
            return
        try:
            await self._wait_slot(ch)
        except asyncio.CancelledError:
            return
        log(f"FIN ch={ch.chan} ({'eof' if reason == CLOSE_REMOTE_EOF else 'error'})")
        self._send_seq(ch, CMD_CLOSE, lambda seq: bytes([reason, seq]))
        ch.fin_sent = True

    def _open_failed(self, ch: Channel, code: int, detail: str) -> None:
        if self.channels.get(ch.chan) is ch:
            del self.channels[ch.chan]
        if not ch.closed:
            self.send_error(ch.chan, CMD_OPEN, code, detail)

    def _close(self, chan: int) -> None:
        ch = self.channels.get(chan)
        if ch is None:
            self.send_error(chan, CMD_CLOSE, ERR_NOT_OPEN)
            return
        log(f"CLOSE ch={chan} (requested)")
        self._teardown(ch)
        self.send(pack_frame(chan, CMD_CLOSE, bytes([CLOSE_REQUESTED])))

    def _teardown(self, ch: Channel) -> None:
        ch.closed = True
        ch.wake.set()
        if self.channels.get(ch.chan) is ch:
            del self.channels[ch.chan]
        current = asyncio.current_task()
        for t in ch.tasks:
            if t is not current and not t.done():
                t.cancel()
        if ch.writer is not None:
            ch.writer.close()
        if ch.retransmits:
            log(f"ch={ch.chan} retransmitted {ch.retransmits} frame(s)")

    # ---- host -> C64: sequenced sender ----------------------------------
    async def _wait_slot(self, ch: Channel) -> None:
        while ch.outstanding >= min(ch.peer_window, MAX_WINDOW):
            if ch.closed:
                raise asyncio.CancelledError
            ch.wake.clear()
            await ch.wake.wait()
        if ch.closed:
            raise asyncio.CancelledError

    def _send_seq(self, ch: Channel, cmd: int, build) -> None:
        frame = pack_frame(ch.chan, cmd, build(ch.next_seq))
        if not ch.unacked:
            ch.timer_start = asyncio.get_running_loop().time()
        ch.unacked.append(frame)
        ch.next_seq = (ch.next_seq + 1) & 0xFF
        self.send(frame)

    def _retransmit(self, ch: Channel, why: str) -> None:
        if self.policy.trace:
            log(f"ch={ch.chan} resend {len(ch.unacked)} from seq {ch.base} ({why})")
        ch.retransmits += len(ch.unacked)
        for frame in ch.unacked:
            self.send(frame)
        ch.timer_start = asyncio.get_running_loop().time()

    async def _rto_loop(self, ch: Channel) -> None:
        loop = asyncio.get_running_loop()
        try:
            while not ch.closed:
                await asyncio.sleep(RTO_TICK)
                if not ch.unacked or loop.time() - ch.timer_start < ch.rto:
                    continue
                ch.timeouts += 1
                if ch.timeouts > MAX_TIMEOUTS:
                    log(f"ch={ch.chan} no ACK after {MAX_TIMEOUTS} retries; closing")
                    self._teardown(ch)
                    return
                self._retransmit(ch, f"timeout {ch.timeouts}")
                ch.rto = min(ch.rto * 2, self.policy.rto_max)
        except asyncio.CancelledError:
            pass

    def _ack(self, chan: int, payload: bytes) -> None:
        ch = self.channels.get(chan)
        if ch is None or not ch.connected:
            return  # stale ACK (channel already closed): ignore silently
        if len(payload) < 3:
            self.send_error(chan, CMD_ACK, ERR_BAD_PAYLOAD, "ACK needs 3 bytes")
            return
        nxt, window, flags = payload[0], payload[1], payload[2]
        acked = seq_diff(nxt, ch.base)
        if acked > ch.outstanding:
            return  # acknowledges frames we never sent: stale or corrupt
        for _ in range(acked):
            ch.unacked.popleft()
        ch.base = nxt
        ch.peer_window = min(window, MAX_WINDOW)
        now = asyncio.get_running_loop().time()
        if acked:
            ch.rto = self.policy.rto_initial
            ch.timeouts = 0
            ch.timer_start = now
        elif flags & ACK_GAP and ch.unacked and now - ch.last_gap_retx >= ch.rto:
            ch.last_gap_retx = now
            self._retransmit(ch, "gap")
        ch.wake.set()
        if ch.fin_sent and not ch.unacked:
            log(f"CLOSE ch={chan} (fin acked)")
            self._teardown(ch)

    # ---- C64 -> host: sequenced receiver --------------------------------
    def _data(self, chan: int, payload: bytes) -> None:
        ch = self.channels.get(chan)
        if ch is None or ch.writer is None:
            self.send_error(chan, CMD_DATA, ERR_NOT_OPEN)
            return
        if not payload:
            self.send_error(chan, CMD_DATA, ERR_BAD_PAYLOAD, "DATA needs a seq byte")
            return
        d = seq_diff(payload[0], ch.rx_next)
        if d == 0:
            if len(payload) > 1:
                ch.writer.write(payload[1:])
            ch.rx_next = (ch.rx_next + 1) & 0xFF
            ch.gap_flagged = False
            self.send_ack(ch)
        elif d >= 128:
            self.send_ack(ch)                 # duplicate: our ACK was lost
        else:
            flags = 0 if ch.gap_flagged else ACK_GAP
            ch.gap_flagged = True
            self.send_ack(ch, flags)          # ahead: a frame was lost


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
