"""
diff_scan_spy.py -- one-off differential position scan for the spy's LIVE
position, since the flashbang-count-narrowed entity (0x013CED70) turned out
not to track movement at +0x90 (see memory.md part 23 addendum) - likely
because a remote/networked player's position lives in a separate
replication/interpolation buffer rather than the same local-entity slot
convention used for the merc and AI.

Reads a full baseline snapshot of the character-heap region immediately,
then AFTER A FIXED DELAY (so the user has a window to move the spy
continuously), reads it again and reports every 4-byte-aligned address
where the value changed AND both before/after 4-byte windows decode to a
plausible X (start of an X,Y,Z float32 triple). Prioritizes candidates
whose BASELINE value is close to the already-confirmed spy start position
(2594.63, 2141.33, 94.4) - if the real live-position buffer is a
synced/duplicate copy of the same entity, it should start near there.

Usage:
    python diff_scan_spy.py --wait 10
"""
import argparse
import math
import struct
import time

from pine_client import connect_auto
from spy_scanner import is_sane
from merc_locator import RegistryChain, ENTITY_POS_OFFSET

SCAN_START = 0x00800000
SCAN_END = 0x01800000
XY_RANGE = (-10000, 10000)
Z_RANGE = (-2000, 2000)
KNOWN_START = (2594.629150390625, 2141.327392578125, 94.39996337890625)
NEAR_KNOWN_TOL = 500.0  # units - loose, just to rank candidates


CHUNK_SIZE = 0x10000  # DebugServer/PINE silently cap a single read_bytes call - chunk explicitly


def read_region(reader, start, end):
    out = bytearray()
    addr = start
    while addr < end:
        n = min(CHUNK_SIZE, end - addr)
        out += reader.read_bytes(addr, n)
        addr += n
    return bytes(out)


def find_triples(raw, base_addr):
    """Yield (addr, (x,y,z)) for every 4-byte-aligned addr where addr,
    addr+4, addr+8 all decode to plausible coordinate floats."""
    n = len(raw)
    for off in range(0, n - 12, 4):
        x, y, z = struct.unpack_from("<3f", raw, off)
        if is_sane(x, *XY_RANGE) and is_sane(y, *XY_RANGE) and is_sane(z, *Z_RANGE):
            yield base_addr + off, (x, y, z)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=10.0, help="Seconds between baseline and after snapshot.")
    ap.add_argument("--start", type=lambda s: int(s, 0), default=SCAN_START)
    ap.add_argument("--end", type=lambda s: int(s, 0), default=SCAN_END)
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    try:
        chain = RegistryChain(reader)
        chain.walk()
        entity_ptrs = set(chain.dump_array())
        print(f"Registry array: {len(entity_ptrs)} entity pointer(s) loaded for cross-check.")

        print(f"Reading baseline 0x{args.start:08x}-0x{args.end:08x}...")
        t0 = time.time()
        raw_before = read_region(reader, args.start, args.end)
        print(f"Baseline read in {time.time() - t0:.1f}s. Waiting {args.wait}s - MOVE THE SPY NOW.")
        time.sleep(args.wait)
        t0 = time.time()
        raw_after = read_region(reader, args.start, args.end)
        print(f"After-snapshot read in {time.time() - t0:.1f}s. Diffing...")

        before_triples = dict(find_triples(raw_before, args.start))
        after_triples = dict(find_triples(raw_after, args.start))
        print(f"{len(before_triples)} plausible triple(s) before, {len(after_triples)} after.")

        changed = []
        for addr, before_pos in before_triples.items():
            after_pos = after_triples.get(addr)
            if after_pos is None or after_pos == before_pos:
                continue
            dist = math.hypot(after_pos[0] - before_pos[0], after_pos[1] - before_pos[1])
            if dist < 20:
                continue  # noise/jitter, not real movement
            near_known = math.hypot(before_pos[0] - KNOWN_START[0], before_pos[1] - KNOWN_START[1]) <= NEAR_KNOWN_TOL
            is_entity = (addr - ENTITY_POS_OFFSET) in entity_ptrs
            changed.append((addr, before_pos, after_pos, dist, near_known, is_entity))

        changed.sort(key=lambda c: (not c[5], not c[4], -c[3]))  # real entities first, then near-known, then distance
        entity_hits = [c for c in changed if c[5]]
        print(f"\n{len(changed)} candidate(s) changed by >20 units with plausible before/after triples "
              f"({len(entity_hits)} of which are at +0x{ENTITY_POS_OFFSET:X} of a REAL registry-array entity "
              f"- these are the ones worth trusting):")
        for addr, before_pos, after_pos, dist, near_known, is_entity in changed[:40]:
            tags = []
            if is_entity:
                tags.append("REAL ENTITY")
            if near_known:
                tags.append("near known spy start pos")
            tag = f"  <-- {', '.join(tags)}" if tags else ""
            print(f"  0x{addr:08x}  before={before_pos}  after={after_pos}  moved={dist:.0f}{tag}")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
