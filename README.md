# ice-bridge

Encrypted SwiftLink (6551 ACIA) phone/host bridge for the Commodore 64, C64 Ultimate, and TeensyROM+.

## Targets
- **Burst stress PRG**: `make prg` -> `build/icebridge.prg` (PING + 24-frame NMI ring test)
- **Fetch demo PRG (m2)**: `make fetch` -> `build/icefetch.prg` (HTTPS GET over a TLS stream channel)
- **OS Shard (.80)**: `make shard` -> `build/icebridge.80` (jump table + ABI block, see `docs/protocol.md`)
- **Host Bridge**: `make bridge` / `python bridge/ice_bridge.py [--port N] [--allow-ports 80,443|*] [--allow-private]`
- **Tests**: `make test` (protocol parser + bridge integration tests)

Protocol, stream channels, credit flow control and error codes: [docs/protocol.md](docs/protocol.md).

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

## C64 Ultimate
Set `C64U_IP` in `.env`, run `make bridge`, then:

    make c64u          # burst stress test
    make c64u-fetch    # m2 fetch demo

## Fetch demo target
`FETCH_HOST`, `FETCH_PORT`, `FETCH_PATH` and `FETCH_TLS` (in `.env` or on the
make command line) pick the URL baked into `icefetch.prg`. Default:
`https://example.com/`. In Git Bash, write the path without its leading slash on
the command line (`FETCH_PATH=foo/bar`): MSYS rewrites `/foo` into a Windows path.

By default the bridge only lets `CMD_OPEN` reach public addresses on ports 80 and
443, because it listens on the LAN. Use `--allow-ports` / `--allow-private` to relax this.
