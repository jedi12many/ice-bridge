#!/usr/bin/env python3
"""End-to-end reliability test in VICE.

Starts tools/testserver.py, the bridge and tools/fake_modem.py (optionally
injecting line noise), builds build/selftest.prg to dial through the modem, runs
it in a headless x64sc at real speed, and passes only if:
  - the test server saw the full outbound pattern, uncorrupted, and
  - the C64 reported PASS (it verified the echoed stream itself).

    python tools/e2e.py                       # clean line
    python tools/e2e.py --noise 0.002 --drop 0.001 --seed 7
Logs land in build/e2e/.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "e2e"
PY = sys.executable


def start(name: str, args: list[str]) -> tuple[subprocess.Popen, Path]:
    log = OUT / f"{name}.log"
    f = open(log, "w")
    p = subprocess.Popen(args, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL)
    return p, log


def wait_for(log: Path, pattern: str, timeout: float) -> re.Match | None:
    end = time.time() + timeout
    while time.time() < end:
        m = re.search(pattern, log.read_text(errors="replace"))
        if m:
            return m
        time.sleep(0.2)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--noise", type=float, default=0.0)
    ap.add_argument("--drop", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--bridge-port", type=int, default=8093)
    ap.add_argument("--modem-port", type=int, default=8083)
    ap.add_argument("--test-port", type=int, default=7787,
                    help="echo port; report is +1, talk +2 (apart from a manual `make testserver`)")
    ap.add_argument("--trace", action="store_true", help="run the bridge with --trace")
    ap.add_argument("--x64sc", default=os.environ.get("X64SC", "x64sc"))
    ap.add_argument("--no-build", action="store_true",
                    help="use build/selftest.prg as is (built for --bridge-port and --test-port)")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    make = ["make", "selftest", f"BRIDGE_HOST=127.0.0.1:{a.bridge_port}",
            f"TEST_ECHO=127.0.0.1:{a.test_port}", f"TEST_REPORT=127.0.0.1:{a.test_port + 1}"]
    if not a.no_build:
        # make here compares whole-second file times: a selftest.o built in the
        # same second as the config change would count as up to date.
        (ROOT / "build" / "obj" / "selftest.o").unlink(missing_ok=True)
    if not a.no_build and subprocess.run(make, cwd=ROOT, stdout=subprocess.DEVNULL).returncode:
        print("e2e: build failed")
        return 2

    procs = []
    report = echo = None
    elapsed = 0.0
    try:
        ts, ts_log = start("testserver", [PY, "tools/testserver.py",
                                              "--echo-port", str(a.test_port),
                                              "--report-port", str(a.test_port + 1),
                                              "--talk-port", str(a.test_port + 2)])
        br, br_log = start("bridge", [PY, "bridge/ice_bridge.py", "--port", str(a.bridge_port),
                                      "--allow-private", "--allow-ports", "*"]
                              + (["--trace"] if a.trace else []))
        mo, mo_log = start("modem", [PY, "tools/fake_modem.py", "--listen", str(a.modem_port),
                                     "--noise", str(a.noise), "--drop", str(a.drop),
                                     "--seed", str(a.seed)])
        procs += [ts, br, mo]
        for log, ready in ((ts_log, r"echo on"), (br_log, r"Listening"), (mo_log, r"listening")):
            if not wait_for(log, ready, 10):
                print(f"e2e: {log.name} did not start")
                return 2

        shot = OUT / "screen.png"
        shot.unlink(missing_ok=True)
        max_cycles = int(a.timeout * 985248)            # PAL cycles per second
        vice = subprocess.Popen(
            [a.x64sc, "-default", "-sounddev", "dummy",
             "-autostartprgmode", "1",
             "-acia1", "-acia1base", "56832", "-acia1mode", "1", "-myaciadev", "0",
             "-rsdev1", f"127.0.0.1:{a.modem_port}", "+rsdev1ip232",
             "-limitcycles", str(max_cycles), "-exitscreenshot", str(shot),
             "-autostart", str(ROOT / "build" / "selftest.prg")],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(vice)
        print(f"e2e: running selftest (noise={a.noise}, drop={a.drop}, seed={a.seed}) ...")
        t0 = time.time()
        report = wait_for(ts_log, r"REPORT (selftest .*)", a.timeout + 30)
        elapsed = time.time() - t0
        echo = wait_for(ts_log, r"ECHO closed: (\d+) bytes received, (.*)", 10)
        if report:
            wait_for(br_log, r"CLOSE ch=2", 30)   # lets any snapshot lines through
    finally:
        # VICE first, so the modem sees the link drop and logs its noise tally.
        for p in reversed(procs):
            p.terminate()
            if p is procs[-1]:
                time.sleep(1.5)
        for p in procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()

    noise = re.search(r"line noise: (.*)", mo_log.read_text(errors="replace"))
    retx = re.findall(r"retransmitted (\d+) frame", br_log.read_text(errors="replace"))
    print(f"  modem : {noise.group(1) if noise else 'no noise injected'}")
    print(f"  bridge: {sum(map(int, retx))} frame(s) retransmitted to the C64")
    print(f"  server: {echo.group(0) if echo else 'no echo verdict'}")
    print(f"  c64   : {report.group(1) if report else 'no report (see build/e2e/screen.png)'}")
    print(f"  time  : {elapsed:.1f} s wall clock")
    snap = re.findall(r"REPORT ((?:snap .*)|[0-9a-f]{64})$", ts_log.read_text(errors="replace"), re.M)
    if snap:
        print(f"  snap  : {snap[0]} + {len(snap) - 1} hex line(s) in {ts_log}")

    ok = bool(report and "PASS" in report.group(1) and echo and echo.group(2) == "pattern OK")
    print("e2e: PASS" if ok else "e2e: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
