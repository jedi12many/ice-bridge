# ice-bridge

Encrypted SwiftLink (6551 ACIA) phone/host bridge for the Commodore 64, C64 Ultimate, and TeensyROM+.

## Targets
- **Burst stress PRG**: `make prg` -> `build/icebridge.prg` (PING + 24-frame NMI ring test)
- **Fetch PRG**: `make fetch` -> `build/icefetch.prg` (HTTPS GET over a TLS stream, in C on the ice library)
- **Selftest PRG**: `make selftest` -> `build/selftest.prg` (4 KB each way through an echo server, every byte checked)
- **Terminal PRG**: `make iceterm` -> `build/iceterm.prg` (telnet-style terminal over TCP or TLS)
- **OS Shard (.80)**: `make shard` -> `build/icebridge.80` (jump table + ABI block, see `docs/protocol.md`)
- **Host Bridge**: `make bridge` / `python bridge/ice_bridge.py [--port N] [--allow-ports 80,443|*] [--allow-private] [--trace]`
- **Test server**: `make testserver` (echo, report and talk endpoints for selftest and iceterm)
- **Tests**: `make test` (protocol parser + bridge integration tests); `make e2e` (VICE end to end, below)

The protocol (v2: HELLO, sequenced DATA with ACK/retransmission, link
supervision, error codes) is in [docs/protocol.md](docs/protocol.md).

## C library (cc65)
`c64/lib/ice.h` is a C API over the SwiftLink driver. It dials, does the HELLO
handshake, and keeps up to 3 stream channels reliable: lost or corrupted frames
are retransmitted in both directions, idle links get keepalive PINGs, and a dead
link (no traffic for 15 s, or the modem's `NO CARRIER`) is reported as
`ICE_ERR_LINK`, after which `ice_connect()` redials.

```c
#include "ice.h"

if (ice_connect("atdt 10.0.0.5:8080") != ICE_OK) ...
if (ice_open(1, ICE_TLS, "example.com:443") != ICE_OK) ...   /* ASCII target */
ice_write(1, req, len);
while ((n = ice_read(1, buf, sizeof buf)) >= 0) {             /* -1 = stream ended */
    ...;
    ice_poll();                                              /* call often */
}
ice_disconnect();                                            /* +++ ATH, DTR off */
```

Link these into the program: `c64/lib/ice.c`, `c64/lib/ice_glue.s`,
`c64/drv/acia.s`, `c64/drv/frame.s` (the Makefile's `ICE_OBJS`). cc65 converts
string literals to PETSCII, so convert host names and protocol text to ASCII with
`ice_p2a_str()`, and data from the network to PETSCII with `ice_a2p()` before
printing it. `c64/apps/` has three complete examples: `fetch.c`, `selftest.c`
and `iceterm.c`.

## iceterm
`make vice-iceterm` (or `make c64u-iceterm`) asks for host:port (default
`TERM_TARGET`, the talk endpoint of `make testserver`) and whether to use TLS.
F1 switches between ASCII and PETSCII mode, F7 quits. In ASCII mode RETURN sends
CR LF, and telnet option requests are answered (it accepts the server echoing,
refuses everything else).

## Python Setup
Create a virtual environment from the project root:

    python -m venv .venv

In Git Bash on Windows, activate it with:

    source .venv/Scripts/activate

On macOS/Linux, activate it with:

    source .venv/bin/activate

Install the host bridge's requirements (`certifi`, so TLS channels verify reliably on Windows):

    python -m pip install -r bridge/requirements.txt

Run the protocol tests:

    python -m unittest discover -s tests -v

## Quick Test (VICE)
Start the bridge in one terminal, then launch a PRG in VICE from another:

    make bridge
    make vice          # burst stress test
    make vice-fetch    # m2: fetch https://example.com/ to the screen

To stop the bridge, type `q` and press Enter. Ctrl-C also works in PowerShell or
cmd, but Git Bash's terminal (mintty) doesn't send it to native Windows programs.
Add `BRIDGE_ARGS=--trace` to hex-dump every byte on the link.

VICE connects straight to the bridge with no modem in the path. To test how
the program copes with a real modem (command-mode echo, dial delay), as on the
C64 Ultimate, put `tools/fake_modem.py` in between. Don't use `-warp` with it:
the C64's retry timers would run out before the simulated dial (in real time)
completes.

    python tools/fake_modem.py --listen 8081 --dial-delay 1.5
    x64sc -acia1 -acia1base 56832 -acia1mode 1 -myaciadev 0 -rsdev1 127.0.0.1:8081 +rsdev1ip232 -autostart build/icefetch.prg

`--noise P` flips a bit in each byte with probability P and `--drop P` loses
bytes, in both directions once connected (`--seed N` makes it repeatable).

## End-to-end test (VICE)
`make e2e` runs the whole chain unattended: it builds `selftest.prg`, starts the
test server, the bridge and the fake modem, runs a headless `x64sc`, and passes
only if both the C64 and the echo server saw an intact 4 KB stream. Logs and a
final screenshot go to `build/e2e/`.

    make e2e                                                    # clean line
    make e2e E2E_ARGS="--noise 0.002 --drop 0.001 --seed 7"     # bad line
    make e2e E2E_ARGS="--trace"                                 # timestamped bridge trace

Measured in VICE (38400 baud, 100-byte writes, data echoed back):

| line | result | throughput (both directions) |
|------|--------|------------------------------|
| clean | PASS, no retransmits | ~1440 B/s |
| `--noise 0.002 --drop 0.001` (about 1 bad byte in 330) | PASS, 20-30 frames resent each way | ~230 B/s |

VICE passes serial bytes through its socket only once per video frame (20 ms),
which adds several frames of delay to each round trip, so the clean-line number
understates real hardware. The C64's sender waits for each frame's ACK before
sending the next, so on a link with high latency, larger writes (up to 239
bytes per frame) help.

On a C64 Ultimate over Wi-Fi the same selftest runs at about 1190 B/s: the
round trip is longer (median ~140 ms), so the stop-and-wait sender sets the
pace there.

## Diagnosing link errors
The selftest's report ends in counters that say where bytes go wrong:

- `crc`: frames the C64 dropped because their CRC failed (damaged in transit);
- `hwerr`: bytes the 6551 itself flagged (overrun, framing, parity), i.e. the
  C64 read them too late;
- `ovr`: bytes dropped because the receive ring was full;
- `peak`, `rts`: the ring's highest fill level and how often RTS paused the modem.

When a frame fails its CRC, selftest also sends the 256 raw bytes around it as
`snap` lines. With the bridge run with `--trace` (save its output with
`2>&1 | tee build/trace.log`, and the test server's with `| tee build/report.log`):

    python tools/tracestat.py build/trace.log           # losses, resends, round trips
    python tools/snapdiff.py build/trace.log build/report.log   # what exactly was damaged

That is how the C64U's byte losses were found: the driver used to poll the
6551 status register while sending, and on the C64U a status read at the moment
a byte arrives can swallow that byte's interrupt. The driver now times its
writes instead (see `acia_putc` in `c64/drv/acia.s`).

## C64 Ultimate
Set `C64U_IP` in `.env`, run `make bridge`, then:

    make c64u          # burst stress test
    make c64u-fetch    # fetch demo
    make c64u-iceterm  # terminal
    make c64u-selftest # reliability selftest (result on screen and in the testserver log)

`selftest` and `iceterm`'s default target talk to `make testserver` on the PC
that runs the bridge, so for those start the bridge with private addresses and
any port allowed, and the test server alongside it:

    make bridge BRIDGE_ARGS="--allow-private --allow-ports '*'"
    make testserver

## Fetch demo target
`FETCH_HOST`, `FETCH_PORT`, `FETCH_PATH` and `FETCH_TLS` (in `.env` or on the
make command line) pick the URL baked into `icefetch.prg`. Default:
`https://example.com/`. In Git Bash, write the path without its leading slash on
the command line (`FETCH_PATH=foo/bar`): MSYS rewrites `/foo` into a Windows path.

By default the bridge only lets `CMD_OPEN` reach public addresses on ports 80 and
443, because it listens on the LAN. Use `--allow-ports` / `--allow-private` to relax this.
