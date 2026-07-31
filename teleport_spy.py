"""teleport_spy.py -- writes a new position directly to a live entity's
memory (PINE-only, see pine_client.MemoryReader.write_f32_vec).

Confirmed live 2026-07-31 (memory.md): writing the spy's position this way
actually STUCK - held exactly across a 3+ second observation window with no
network-sync snap-back, and the user confirmed the spy visibly teleported
on screen too. Lets test scenarios (e.g. the hotspot give-up threshold,
memory.md part 36; later the distance-keeping "bubble") be driven
programmatically instead of requiring the spy to be moved by hand every
time. Z is written as-given, not ground-snapped - if it's above the real
floor, gravity will pull it down over the next moment or so (observed
live: 660.6 -> settled at 605.25 after ~0.5s).

Usage:
    python teleport_spy.py --ptr 0x013c9170 --x 1703.24 --y -3118.47 --z 660.6
"""
import argparse

from pine_client import connect_auto
from merc_locator import ENTITY_POS_OFFSET


def teleport(reader, ptr, x, y, z):
    reader.write_f32_vec(ptr + ENTITY_POS_OFFSET, (x, y, z))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ptr", required=True, help="Hex entity pointer, e.g. 0x013c9170")
    ap.add_argument("--x", type=float, required=True)
    ap.add_argument("--y", type=float, required=True)
    ap.add_argument("--z", type=float, required=True)
    args = ap.parse_args()

    ptr = int(args.ptr, 16)
    reader = connect_auto()
    try:
        before = reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3)
        teleport(reader, ptr, args.x, args.y, args.z)
        after = reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3)
        print(f"before: {before}")
        print(f"after:  {after}")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
