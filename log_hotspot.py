"""log_hotspot.py -- append the merc's current live position to a per-map hotspot list
(navmesh/<map>/hotspots.json). Built for memory.md part 30 item 2 (map hotspot bias): the
user navigates to an in-game objective point ("nd133s" - user's own term for these) and
confirms out loud, then this is run once per objective to capture that position under a
short name. Read-only w.r.t. the game (only reads position, no controller input) - safe to
run anytime without disturbing anything.

This only LOGS locations. Wiring hotspot-biased goal selection into roam.py (balanced
against the existing spy-chase bias, part 28) is separate follow-up work, not done here.

Usage:
    python log_hotspot.py --map Station --merc-ptr 0x0139e1b0 --name "vault"
    python log_hotspot.py --map Station --merc-ptr 0x0139e1b0 --list
"""
import argparse
import json
import os

from pine_client import connect_auto
from merc_locator import ENTITY_POS_OFFSET


def hotspots_path(map_name):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", map_name, "hotspots.json")


def load_hotspots(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def save_hotspots(path, hotspots):
    with open(path, "w") as f:
        json.dump(hotspots, f, indent=2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", required=True)
    ap.add_argument("--merc-ptr", required=True, help="Hex entity pointer, e.g. 0x0139e1b0")
    ap.add_argument("--name", default=None, help="Short label for this hotspot, e.g. 'vault'")
    ap.add_argument("--list", action="store_true", help="Just print existing hotspots for this map and exit.")
    args = ap.parse_args()

    path = hotspots_path(args.map)
    hotspots = load_hotspots(path)

    if args.list:
        print(f"{len(hotspots)} hotspot(s) for map '{args.map}':")
        for h in hotspots:
            print(f"  {h['name']}: ({h['x']:.1f}, {h['y']:.1f}, {h['z']:.1f})")
        return

    if not args.name:
        ap.error("--name is required unless --list is given")

    merc_ptr = int(args.merc_ptr, 16)
    reader = connect_auto()
    try:
        x, y, z = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
    finally:
        reader.close()

    hotspots.append({"name": args.name, "x": x, "y": y, "z": z})
    save_hotspots(path, hotspots)
    print(f"Logged hotspot '{args.name}' at ({x:.1f}, {y:.1f}, {z:.1f}) -> {path}")
    print(f"{len(hotspots)} hotspot(s) total for map '{args.map}'")


if __name__ == "__main__":
    main()
