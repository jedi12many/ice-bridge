# ice-bridge

Encrypted SwiftLink (6551 ACIA) phone/host bridge for the Commodore 64, C64 Ultimate, and TeensyROM+.

## Targets
- **Standalone PRG**: `make prg` -> `build/icebridge.prg`
- **OS Shard (.80)**: `make shard` -> `build/icebridge.80`
- **Host Bridge**: `python bridge/ice_bridge.py`
- **Protocol Tests**: `python -m unittest discover -s tests -v`

## Python Setup
Create a virtual environment from the project root:

    python -m venv .venv

In Git Bash on Windows, activate it with:

    source .venv/Scripts/activate

On macOS/Linux, activate it with:

    source .venv/bin/activate

Install the host bridge's requirements (currently no packages are required):

    python -m pip install -r bridge/requirements.txt

Run the protocol tests:

    python -m unittest discover -s tests -v

## Quick Test (VICE)
    python bridge/ice_bridge.py
    x64sc -acia1 -acia1base 0xDE00 -acia1mode 1 -rsdev1 127.0.0.1:8080 build/icebridge.prg
