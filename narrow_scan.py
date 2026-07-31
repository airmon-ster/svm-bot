"""
narrow_scan.py -- classic "known value, unknown address" memory search
(Cheat Engine style: unknown-initial-value scan, then re-scan after the
value changes to a new known value, repeat until candidates converge),
scripted over this project's PINE/DebugServer MemoryReader so nothing
ever pauses the emulator. General purpose - not specific to any one
field or entity.

Workflow (interactive, across separate invocations - the user changes
the in-game value between runs, e.g. by using a consumable item):

    python narrow_scan.py --value 5 --width 2          # first scan, e.g. spy has 5 flashbangs
    (user throws one flashbang)
    python narrow_scan.py --value 4 --width 2          # re-filters the saved candidate set
    (user throws another)
    python narrow_scan.py --value 3 --width 2
    ... repeat until candidates converge to a small number

Candidate set is persisted to .narrow_scan_candidates.json between runs.
Pass --reset to abandon the saved set and start a fresh full-range scan.

Usage:
    python narrow_scan.py --value 5 --width 2 [--start 0x00100000] [--end 0x02000000]
"""
import argparse
import json
import os
import struct

from pine_client import connect_auto

CANDIDATES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".narrow_scan_candidates.json")

CHUNK_SIZE = 0x10000  # 64KB per read - keep well under any single-message size cap

FMT = {1: "B", 2: "H", 4: "I"}


def read_all_values(reader, start, end, width):
    fmt = FMT[width]
    values = {}  # addr -> value
    addr = start
    while addr < end:
        n = min(CHUNK_SIZE, end - addr)
        n -= n % width  # keep chunk boundary aligned to width
        if n <= 0:
            break
        raw = reader.read_bytes(addr, n)
        count = n // width
        unpacked = struct.unpack(f"<{count}{fmt}", raw)
        for i, v in enumerate(unpacked):
            values[addr + i * width] = v
        addr += n
    return values


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--value", type=int, required=True, help="Value to search/filter for this pass.")
    ap.add_argument("--width", type=int, choices=[1, 2, 4], default=2)
    ap.add_argument("--start", type=lambda s: int(s, 0), default=0x00100000)
    ap.add_argument("--end", type=lambda s: int(s, 0), default=0x02000000)
    ap.add_argument("--reset", action="store_true", help="Start a fresh scan, ignoring any saved candidate set.")
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    try:
        if not args.reset and os.path.exists(CANDIDATES_PATH):
            with open(CANDIDATES_PATH) as f:
                saved = json.load(f)
            candidates = saved["addrs"]
            width = saved["width"]
            if width != args.width:
                print(f"WARNING: saved candidate set used width={width}, this call requested "
                      f"width={args.width} - using the SAVED width ({width}) to stay consistent.")
                args.width = width
            print(f"Loaded {len(candidates)} candidate address(es) from a previous pass "
                  f"(previous value was {saved.get('last_value')}).")
            print(f"Re-reading and filtering for value == {args.value}...")
            survivors = []
            for addr in candidates:
                raw = reader.read_bytes(addr, args.width)
                v = struct.unpack(f"<{FMT[args.width]}", raw)[0]
                if v == args.value:
                    survivors.append(addr)
            print(f"{len(survivors)}/{len(candidates)} candidate(s) survived (now == {args.value}).")
            candidates = survivors
        else:
            print(f"Fresh full-range scan 0x{args.start:08x}-0x{args.end:08x} for value == {args.value} "
                  f"(width={args.width} bytes)...")
            values = read_all_values(reader, args.start, args.end, args.width)
            candidates = [addr for addr, v in values.items() if v == args.value]
            print(f"{len(candidates)} candidate(s) found.")

        with open(CANDIDATES_PATH, "w") as f:
            json.dump({"addrs": candidates, "width": args.width, "last_value": args.value}, f)

        if len(candidates) <= 40:
            for addr in sorted(candidates):
                print(f"  0x{addr:08x}")
        else:
            print(f"  (too many to list individually - {len(candidates)} candidates, narrow further)")

        print(f"\nSaved candidate set ({len(candidates)}) to {CANDIDATES_PATH}.")
        print("Change the in-game value again (use/throw one) and re-run with the NEW --value "
              "to keep narrowing, or pass --reset to abandon this set and start over.")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
