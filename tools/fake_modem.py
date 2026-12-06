#!/usr/bin/env python3
"""Minimal Hayes-style modem simulator to sit between VICE and the bridge.

VICE's ip232 RS-232 device connects straight to a TCP port, so the C64 normally
talks to the bridge with no modem in the path. A real modem (or the C64
Ultimate's modem emulation) behaves differently:
  - In command mode it echoes what it receives (ATE1).
  - `ATDT host:port` takes a moment to connect, and bytes sent meanwhile are
    echoed or dropped rather than forwarded.
  - Only after CONNECT does it pass data through.
Run this, point VICE's -rsdev1 at it, and the C64 sees those conditions.

    python tools/fake_modem.py --listen 8081 --dial-delay 1.5
    x64sc ... -rsdev1 127.0.0.1:8081 ...   (PRG must dial the real bridge)
"""
import argparse
import asyncio


def log(msg: str) -> None:
    print(f"[MODEM] {msg}", flush=True)


async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while data := await src.read(4096):
            dst.write(data)
            await dst.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        dst.close()


async def session(c64_r, c64_w, args) -> None:
    log("C64 attached (command mode)")
    line = bytearray()
    while True:
        b = await c64_r.read(1)
        if not b:
            return
        if args.echo:
            c64_w.write(b)
        if b in (b"\r", b"\n"):
            cmd = bytes(line).decode("latin-1").strip().upper()
            line.clear()
            if not cmd.startswith("AT"):
                continue
            if cmd.startswith("ATD"):
                target = cmd[3:].lstrip("TP ").strip()
                host, _, port = target.rpartition(":")
                log(f"dialing {host}:{port} ({args.dial_delay}s)")
                # During the dial the modem keeps echoing but forwards nothing.
                dial = asyncio.create_task(asyncio.sleep(args.dial_delay))
                while not dial.done():
                    try:
                        b = await asyncio.wait_for(c64_r.read(256), 0.05)
                        if b and args.echo:
                            c64_w.write(b)
                    except asyncio.TimeoutError:
                        pass
                try:
                    br, bw = await asyncio.open_connection(host, int(port))
                except (OSError, ValueError) as e:
                    log(f"NO CARRIER ({e})")
                    c64_w.write(b"\r\nNO CARRIER\r\n")
                    continue
                log("CONNECT (data mode)")
                c64_w.write(b"\r\nCONNECT\r\n")
                await asyncio.gather(pipe(c64_r, bw), pipe(br, c64_w))
                log("NO CARRIER")
                return
            c64_w.write(b"\r\nOK\r\n")
        else:
            line.extend(b)
            del line[:-80]


async def main() -> None:
    p = argparse.ArgumentParser(description="Hayes modem simulator for VICE ip232")
    p.add_argument("--listen", type=int, default=8081)
    p.add_argument("--dial-delay", type=float, default=1.5)
    p.add_argument("--no-echo", dest="echo", action="store_false")
    args = p.parse_args()
    server = await asyncio.start_server(
        lambda r, w: session(r, w, args), "127.0.0.1", args.listen)
    log(f"listening on 127.0.0.1:{args.listen} "
        f"(echo={'on' if args.echo else 'off'}, dial delay {args.dial_delay}s)")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
