"""
scan_near_index.py -- check a window of registry-array INDICES (not memory
addresses) around a known index for clean single-shot movement during a
move test, then confirm the mover stays put afterward (rules out the
erratic/continuously-moving props diff_scan_spy.py picked up).

Rationale: merc_locator.py already established that a character's transform
struct and its inventory struct can be two SEPARATE, nearby entries in the
same registry array (not offsets within one struct) - found empirically as
"index 613, 2 slots earlier" than the merc's own index. The spy's confirmed
flashbang-count entity is array index 604 - its live position may likewise
live in a different nearby index, not at +0x90 of 604 itself (which does
NOT move, per this session's testing).

Usage:
    python scan_near_index.py --center 604 --window 20 --wait 10
"""
import argparse
import math
import time

from pine_client import connect_auto
from merc_locator import RegistryChain, ENTITY_POS_OFFSET
from spy_scanner import is_sane

XY_RANGE = (-10000, 10000)
Z_RANGE = (-2000, 2000)


def snapshot(reader, ptrs, indices):
    out = {}
    for i in indices:
        ptr = ptrs[i]
        if ptr == 0:
            continue
        out[i] = (ptr, reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--center", type=int, default=604)
    ap.add_argument("--window", type=int, default=20)
    ap.add_argument("--wait", type=float, default=10.0)
    ap.add_argument("--settle-wait", type=float, default=3.0,
                     help="Extra wait after the move window, then re-check stability.")
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    try:
        chain = RegistryChain(reader)
        chain.walk()
        ptrs = chain.dump_array()
        lo = max(0, args.center - args.window)
        hi = min(len(ptrs) - 1, args.center + args.window)
        indices = list(range(lo, hi + 1))
        print(f"Watching indices [{lo}-{hi}] ({len(indices)} entries) around center {args.center}.")

        before = snapshot(reader, ptrs, indices)
        print(f"Baseline taken. Waiting {args.wait}s - MOVE THE SPY NOW.")
        time.sleep(args.wait)
        after = snapshot(reader, ptrs, indices)

        movers = []
        for i in indices:
            if i not in before or i not in after:
                continue
            ptr, bpos = before[i]
            _, apos = after[i]
            dist = math.hypot(apos[0] - bpos[0], apos[1] - bpos[1])
            if dist > 20 and is_sane(apos[0], *XY_RANGE) and is_sane(apos[1], *XY_RANGE) and is_sane(apos[2], *Z_RANGE):
                movers.append((i, ptr, bpos, apos, dist))

        print(f"\n{len(movers)} index/indices moved >20 units:")
        for i, ptr, bpos, apos, dist in movers:
            print(f"  index={i} ptr=0x{ptr:08x} before={bpos} after={apos} moved={dist:.0f}")

        if not movers:
            print("\nNo movement detected in this index window - widen --window or re-check --center.")
            return

        print(f"\nWaiting {args.settle_wait}s with the spy now held still, to check which mover(s) stay put "
              f"(rules out continuously-moving unrelated props)...")
        time.sleep(args.settle_wait)
        for i, ptr, bpos, apos, dist in movers:
            settled = reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3)
            stable = math.hypot(settled[0] - apos[0], settled[1] - apos[1]) < 5.0
            print(f"  index={i} ptr=0x{ptr:08x} after={apos} settled={settled} "
                  f"{'STABLE' if stable else 'STILL CHANGING - likely unrelated'}")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
