#!/usr/bin/env python3
"""Compare the C64's raw receive snapshot with what the bridge actually sent.

selftest.prg captures the 256 raw bytes around the first frame that failed its
CRC and sends them as "snap ..." + 8 hex lines on its report channel. This tool
finds that stretch in the bridge's --trace output (host -> C64 bytes) and shows
how the bytes the C64 received differ from the bytes the bridge sent:
dropped bytes, changed bytes (with the bits that flipped) and inserted bytes.

    python tools/snapdiff.py build/c64u-trace.log testserver-output.txt
The second file is anything containing the REPORT lines (a test server log,
or the lines pasted into a text file); it may also be the same trace file.
"""
import argparse
import difflib
import re
import sys
from pathlib import Path

TX = re.compile(r"\[ICE-BRIDGE\]\s+[\d.]+ TX\s+\d+B ([0-9a-f ]+)$")
HEX = re.compile(r"REPORT ([0-9a-f]{64})\s*$", re.M)


def sent_stream(trace: Path) -> bytes:
    """Every host -> C64 byte in the trace, all sessions (the match finds the right one)."""
    out = bytearray()
    for line in trace.read_text(errors="replace").splitlines():
        m = TX.search(line)
        if m:
            out += bytes.fromhex(m[1])
    return bytes(out)


def snapshot(report: Path) -> bytes:
    lines = HEX.findall(report.read_text(errors="replace"))
    if len(lines) < 8:
        sys.exit(f"{report}: found {len(lines)} of 8 snapshot hex lines")
    return bytes.fromhex("".join(lines[-8:]))


def hexs(b: bytes) -> str:
    return " ".join(f"{x:02x}" for x in b)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("trace", type=Path, help="bridge --trace output")
    ap.add_argument("report", type=Path, help="file with the REPORT snap lines")
    a = ap.parse_args()

    sent, got = sent_stream(a.trace), snapshot(a.report)
    if not sent:
        sys.exit("no TX lines in the trace (was the bridge run with --trace?)")

    # Anchor: the sent position matching the most 12-byte pieces of the snapshot.
    votes: dict[int, int] = {}
    for i in range(0, len(got) - 12, 4):
        piece = got[i:i + 12]
        start = 0
        while (j := sent.find(piece, start)) >= 0:
            votes[j - i] = votes.get(j - i, 0) + 1
            start = j + 1
    if not votes:
        sys.exit("snapshot not found in the trace (different session?)")
    base = max(votes, key=votes.get)
    lo, hi = max(0, base - 32), min(len(sent), base + len(got) + 32)
    ref = sent[lo:hi]

    sm = difflib.SequenceMatcher(None, ref, got, autojunk=False)
    blocks = sm.get_matching_blocks()
    first, last = blocks[0], blocks[-2] if len(blocks) > 1 else blocks[0]
    print(f"snapshot: 256 bytes, matched at bridge TX offset {lo + first.a} "
          f"({sum(b.size for b in blocks)} bytes identical)")
    problems = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        # Ignore the unmatched edges: the snapshot starts/ends mid-stream.
        if (i1 < first.a and j1 == 0) or (j2 == len(got) and i2 >= last.a + last.size):
            continue
        problems += 1
        ctx = hexs(ref[max(0, i1 - 6):i1])
        at = lo + i1
        if tag == "delete":
            print(f"  TX offset {at}: {i2 - i1} byte(s) sent but never received: "
                  f"[{hexs(ref[i1:i2])}] after ...{ctx}")
        elif tag == "insert":
            print(f"  TX offset {at}: {j2 - j1} byte(s) received that were never sent: "
                  f"[{hexs(got[j1:j2])}] after ...{ctx}")
        else:
            flips = " ".join(f"{x ^ y:08b}" for x, y in zip(ref[i1:i2], got[j1:j2]))
            print(f"  TX offset {at}: sent [{hexs(ref[i1:i2])}] received [{hexs(got[j1:j2])}]"
                  f" after ...{ctx}" + (f"  (xor {flips})" if i2 - i1 == j2 - j1 else ""))
    if not problems:
        print("  no difference inside the snapshot (the damage may be outside it)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
