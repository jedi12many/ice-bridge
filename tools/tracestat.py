#!/usr/bin/env python3
"""Summarize a bridge --trace log: losses, retransmissions, round-trip times.

    python tools/tracestat.py build/c64u-trace.log [--chan 1] [--list]

Reads the timestamped "RX nB hex" / "TX nB hex" lines that
`ice_bridge.py --trace` prints, reparses both directions into frames and
reports, per direction:
  - host -> C64: DATA frames sent, resends, the GAP ACKs the C64 sent back and
    how much the bridge had sent just before each lost frame (burst size);
  - C64 -> host: frames received, CRC failures, DATA retransmits;
  - round trip: time from a DATA frame's first send to the ACK covering it.
Only the most recent link session in the log is analyzed.
"""
import argparse
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from protocol import (ACK_GAP, CMD_ACK, CMD_DATA, BadFrame, Frame,  # noqa: E402
                      FrameParser, seq_diff)

LINE = re.compile(r"\[ICE-BRIDGE\]\s+([\d.]+) (RX|TX)\s+\d+B ([0-9a-f ]+)$")


def load(path: Path) -> list[tuple[float, str, bytes]]:
    rows: list[tuple[float, str, bytes]] = []
    for line in path.read_text(errors="replace").splitlines():
        if "Link up from" in line:
            rows.clear()                # keep only the last session
        m = LINE.search(line)
        if m:
            rows.append((float(m[1]), m[2], bytes.fromhex(m[3])))
    return rows


def pct(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(p * len(values)))]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("log", type=Path)
    ap.add_argument("--chan", type=int, default=1, help="stream channel (default 1)")
    ap.add_argument("--list", action="store_true", help="list every loss event")
    a = ap.parse_args()

    rows = load(a.log)
    if not rows:
        print("no timestamped RX/TX lines (was the bridge run with --trace?)")
        return 1

    rx = FrameParser()
    tx_first: dict[int, float] = {}         # host DATA seq -> first send time
    tx_count: dict[int, int] = {}
    tx_bytes: list[tuple[float, int]] = []  # (time, wire bytes) host -> C64
    rtts: list[float] = []
    acked = None
    gaps: list[tuple[float, int]] = []
    c64_seen: dict[int, int] = {}
    rx_frames = rx_bad = rx_bytes = 0
    t_first, t_last = rows[0][0], rows[-1][0]

    for t, d, data in rows:
        if d == "TX":
            tx_bytes.append((t, len(data)))
            for f in FrameParser().feed(data):
                if isinstance(f, Frame) and f.chan == a.chan and f.cmd == CMD_DATA and f.payload:
                    s = f.payload[0]
                    if tx_count.get(s, 0) and acked is not None and seq_diff(s, acked) >= 128:
                        tx_count[s] = 0         # seq wrapped: a new frame
                    tx_count[s] = tx_count.get(s, 0) + 1
                    if tx_count[s] == 1:
                        tx_first[s] = t
            continue
        rx_bytes += len(data)
        for f in rx.feed(data):
            if isinstance(f, BadFrame):
                rx_bad += 1
                if a.list:
                    print(f"{t:9.3f}  C64->host frame failed CRC (ch={f.chan} cmd=0x{f.cmd:02X})")
                continue
            rx_frames += 1
            if f.chan != a.chan:
                continue
            if f.cmd == CMD_DATA and f.payload:
                s = f.payload[0]
                c64_seen[s] = c64_seen.get(s, 0) + 1
            elif f.cmd == CMD_ACK and len(f.payload) >= 3:
                nxt, flags = f.payload[0], f.payload[2]
                if acked is None or 0 < seq_diff(nxt, acked) < 128:
                    s = acked if acked is not None else (nxt - 1) & 0xFF
                    while s != nxt:
                        if s in tx_first and tx_count.get(s) == 1:
                            rtts.append(t - tx_first[s])   # only unambiguous samples
                        s = (s + 1) & 0xFF
                    acked = nxt
                if flags & ACK_GAP:
                    gaps.append((t, nxt))

    sent = sum(tx_count.values())
    resent = sum(c - 1 for c in tx_count.values() if c > 1)
    c64_retx = sum(c - 1 for c in c64_seen.values() if c > 1)
    span = max(t_last - t_first, 1e-3)
    print(f"session: {span:.1f} s traced, channel {a.chan}")
    print(f"host->C64: {sent} DATA frames sent, {resent} resent, {len(gaps)} GAP ACKs from the C64")
    print(f"C64->host: {rx_frames} good frames, {rx_bad} failed CRC, "
          f"{c64_retx} DATA received twice (ACK lost), {rx_bytes} bytes")
    if rtts:
        ms = [r * 1000 for r in rtts]
        print(f"round trip (DATA -> ACK, {len(ms)} samples): min {min(ms):.0f} ms, "
              f"median {statistics.median(ms):.0f} ms, p90 {pct(ms, 0.9):.0f} ms, "
              f"max {max(ms):.0f} ms")
    if gaps:
        bursts = []
        for t, nxt in gaps:
            lost_at = tx_first.get(nxt, t)
            burst = sum(n for tt, n in tx_bytes if lost_at - 0.1 <= tt <= lost_at)
            bursts.append(burst)
            if a.list:
                print(f"{t:9.3f}  GAP: C64 missing seq {nxt} "
                      f"(first sent {t - lost_at:.3f} s earlier; "
                      f"{burst} B sent in the 100 ms up to it)")
        print(f"bytes the host sent in the 100 ms before each lost frame: "
              f"median {statistics.median(bursts):.0f}, max {max(bursts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
