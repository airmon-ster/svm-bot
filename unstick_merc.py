"""
unstick_merc.py -- one-off manual recovery for a merc stranded on a fully
isolated navmesh node (every edge touching its nearest node blacklisted -
see memory.md part 22's "recurring corridor" and roam.py's known gap: "No
automatic recovery for a stranded merc"). Tries a sequence of movement
attempts (documented working techniques: quick_turn_180+forward, plain
strafe) until the merc's nearest_node changes to one with at least one
non-blacklisted edge, or the sequence is exhausted.

Usage:
    python unstick_merc.py --map Station
"""
import argparse
import time

from pine_client import connect_auto
from controller import MercController
from hierarchical_astar import load_grid, nearest_node
from merc_locator import ENTITY_POS_OFFSET
import json
import os

MERC_PTR = 0x0139e1b0  # confirmed this session (spy_locator.py runs) - re-derive if this ever fails


def read_pos(reader):
    return reader.read_f32_vec(MERC_PTR + ENTITY_POS_OFFSET, 3)


def node_has_open_edge(nid, edges, blocked):
    for e in edges:
        if nid in e and frozenset(e) not in blocked:
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", default="Station")
    args = ap.parse_args()

    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", args.map)
    nodes, edges = load_grid(os.path.join(base, "grid.json"))
    blocked = {frozenset(p) for p in json.load(open(os.path.join(base, "blacklist.json")))}

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    controller = MercController()
    try:
        x, y, z = read_pos(reader)
        nid = nearest_node(nodes, x, y, z)
        print(f"Start: pos=({x:.0f},{y:.0f},{z:.0f}) nearest_node={nid} "
              f"open_edge={node_has_open_edge(nid, edges, blocked)}")

        attempts = [
            ("strafe_right 2.5s", lambda: controller.strafe_right(2.5)),
            ("strafe_left 2.5s", lambda: controller.strafe_left(2.5)),
            ("quick_turn_180 + forward 2.5s", lambda: (controller.quick_turn_180(), time.sleep(0.2), controller.move_forward(2.5))),
            ("move_forward 2.5s", lambda: controller.move_forward(2.5)),
            ("move_backward 2.5s", lambda: controller.move_backward(2.5)),
        ]

        for label, action in attempts:
            bx, by, bz = read_pos(reader)
            print(f"\n[try] {label} (from ({bx:.0f},{by:.0f},{bz:.0f}))...")
            action()
            time.sleep(0.3)
            ax, ay, az = read_pos(reader)
            dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
            nid = nearest_node(nodes, ax, ay, az)
            open_edge = node_has_open_edge(nid, edges, blocked)
            print(f"  now=({ax:.0f},{ay:.0f},{az:.0f}) moved={dist:.0f} units, "
                  f"nearest_node={nid} open_edge={open_edge}")
            if open_edge and dist > 100:
                print(f"\nEscaped - now on node {nid} with at least one viable (non-blacklisted) edge.")
                controller.stop()
                return

        print("\nExhausted attempt sequence without confirming escape - check position manually.")
    finally:
        controller.stop()
        controller.close()
        reader.close()


if __name__ == "__main__":
    main()
