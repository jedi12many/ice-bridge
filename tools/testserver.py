#!/usr/bin/env python3
"""Test endpoints for the C64 selftest (c64/apps/selftest.c).

  --echo-port (7777): echoes everything back and checks that the incoming
                      bytes follow the selftest pattern; logs a verdict when
                      the connection closes.
  --report-port (7778): logs each line the C64 sends (its own verdict/stats).
  --talk-port (2323):  a tiny line-based service for iceterm: a banner, then
                       "you said: <line>" for every line; "bye" hangs up.

The bridge must be started with --allow-private --allow-ports '*' so CMD_OPEN
may reach these loopback ports.
"""
import argparse
import asyncio


def pattern(i: int) -> int:
    """Byte i of the selftest stream (must match selftest.c)."""
    return (i ^ (i >> 8) ^ 0x5A) & 0xFF


def log(msg: str) -> None:
    print(f"[TEST] {msg}", flush=True)


async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    n, bad_at = 0, None
    try:
        while data := await reader.read(4096):
            if bad_at is None:
                for k, b in enumerate(data):
                    if b != pattern(n + k):
                        bad_at = n + k
                        break
            n += len(data)
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()
    verdict = "pattern OK" if bad_at is None else f"MISMATCH at byte {bad_at}"
    log(f"ECHO closed: {n} bytes received, {verdict}")


async def report(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while line := await reader.readline():
            log("REPORT " + line.decode("ascii", "replace").rstrip())
    except ConnectionError:
        pass
    finally:
        writer.close()


async def talk(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    log("TALK connected")
    writer.write(b"Welcome to the ice-bridge talk server.\r\n"
                 b"Type a line and press RETURN; 'bye' hangs up.\r\n")
    try:
        while line := await reader.readline():
            text = line.decode("ascii", "replace").strip()
            log(f"TALK got {text!r}")
            if text.lower() == "bye":
                writer.write(b"Goodbye!\r\n")
                break
            writer.write(f"you said: {text}\r\n".encode("ascii", "replace"))
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()
    log("TALK closed")


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--echo-port", type=int, default=7777)
    p.add_argument("--report-port", type=int, default=7778)
    p.add_argument("--talk-port", type=int, default=2323)
    a = p.parse_args()
    e = await asyncio.start_server(echo, "127.0.0.1", a.echo_port)
    r = await asyncio.start_server(report, "127.0.0.1", a.report_port)
    t = await asyncio.start_server(talk, "127.0.0.1", a.talk_port)
    log(f"echo on 127.0.0.1:{a.echo_port}, report on 127.0.0.1:{a.report_port}, "
        f"talk on 127.0.0.1:{a.talk_port}")
    async with e, r, t:
        await asyncio.gather(e.serve_forever(), r.serve_forever(), t.serve_forever())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
