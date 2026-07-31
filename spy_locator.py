"""
spy_locator.py -- find the OTHER (non-merc) live entity in the registry
array's active-entity pool, using the same pool-detection machinery as
merc_locator.py (registry chain -> pool regions -> active entities),
applied one level further now that a real second player (the spy) is in
the match for the first time this project.

merc_locator.identify_merc_auto() was NOT reused for the merc/spy split:
its docstring already flagged (untested) that if some OTHER pool member
is also moving independently while the auto-move test runs, the before/
after diff sees two non-agreeing movers and raises rather than telling
you which is which - exactly the situation a live spy creates. Instead
this script uses a timing-based discriminator: drive ONLY the merc for a
short, precisely-timed burst, and compare each candidate's movement
during that burst against its movement in a following no-input window.
The entity that moves during the burst and then goes still the instant
input stops is the merc (this game has no coasting - see controller.py);
anything that keeps moving independent of our input schedule is a real
second live entity (the spy, or conceivably AI - see caveat printed
below).

Passive with respect to the spy: never touches the spy's controller
(there isn't one to touch), and only reads memory - no breakpoints, so
the emulator (and any network connection) is never paused (see
CLAUDE.md's breakpoint-disconnects-remote-spy warning).

Usage:
    python spy_locator.py [--burst-seconds 1.5] [--settle-seconds 2.0]
"""
import argparse
import math
import time

from pine_client import connect_auto
from controller import MercController
from merc_locator import (
    RegistryChain, scan_all_positions, find_pool_regions, active_entities_in_region,
    ENTITY_POS_OFFSET, read_orientation_degrees,
)

XY_LOCKSTEP_TOL = 2.0  # same tolerance merc_locator._xy_all_agree uses


def xy_matches(pos_a, pos_b, tol=XY_LOCKSTEP_TOL):
    return math.hypot(pos_a[0] - pos_b[0], pos_a[1] - pos_b[1]) <= tol


def snapshot(reader, candidates):
    return {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in candidates}


def find_active_candidates(reader):
    chain = RegistryChain(reader)
    chain.walk()
    entity_ptrs = chain.dump_array()
    positions = scan_all_positions(reader, entity_ptrs)
    regions, default_values = find_pool_regions(entity_ptrs, positions)
    all_active = []
    for lo, hi in regions:
        all_active.extend(active_entities_in_region(entity_ptrs, positions, lo, hi, default_values))
    return all_active


def scan_near_position(reader, ref_pos, radius, exclude_ptrs=()):
    """Full-array proximity scan - NOT limited to detected pool regions, since
    a stationary spy with only 2 players in the match may sit in a region
    whose 'parked default' position never repeated >= MIN_POOL_REPEAT times
    (see merc_locator.find_pool_regions) and so was never flagged as a pool
    at all. Reads every entity's position once (a few hundred round trips,
    same one-time cost merc_locator's own scan_all_positions already pays)
    and just ranks by raw distance to `ref_pos`, independent of the
    pool/default-value heuristic entirely."""
    from merc_locator import ENTITY_THROWABLE_COUNT_OFFSET
    chain = RegistryChain(reader)
    chain.walk()
    entity_ptrs = chain.dump_array()
    positions = scan_all_positions(reader, entity_ptrs)
    rx, ry, rz = ref_pos
    hits = []
    for idx, (ptr, pos) in enumerate(zip(entity_ptrs, positions)):
        if ptr in exclude_ptrs or ptr == 0:
            continue
        x, y, z = pos
        dist_xy = math.hypot(x - rx, y - ry)
        dist_3d = math.sqrt(dist_xy ** 2 + (z - rz) ** 2)
        if dist_3d <= radius:
            throwable = reader.read_i32(ptr + ENTITY_THROWABLE_COUNT_OFFSET)
            hits.append({"index": idx, "ptr": ptr, "pos": pos, "dist_xy": dist_xy,
                         "z_diff": z - rz, "dist_3d": dist_3d, "throwable_count": throwable})
    hits.sort(key=lambda h: h["dist_3d"])
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--burst-seconds", type=float, default=1.5,
                     help="How long to strafe the merc for, to mark its movement window.")
    ap.add_argument("--watch-seconds", type=float, default=12.0,
                     help="How long to passively watch (NO input) for independent movement afterward.")
    ap.add_argument("--watch-samples", type=int, default=6)
    ap.add_argument("--near-merc", action="store_true",
                     help="Instead of watching for independent movement, do a full-array proximity "
                          "scan around the merc's current position - use this when the spy is known "
                          "to be standing still near the merc (movement-diff can't find a non-mover).")
    ap.add_argument("--near-radius", type=float, default=600.0,
                     help="Radius (units) around the merc's position to scan in --near-merc mode.")
    ap.add_argument("--passive-only", action="store_true",
                     help="Never touch the controller (no burst) - use when roam.py or another script "
                          "already owns the virtual gamepad. Requires --known-merc-ptr (hex, repeatable) "
                          "since the merc can't be re-identified by movement-diff without driving it.")
    ap.add_argument("--known-merc-ptr", action="append", default=[],
                     help="Hex entity pointer already confirmed to be part of the merc's lockstep group "
                          "this session (e.g. 0x0139e1b0). Repeatable. Only meaningful with --passive-only.")
    args = ap.parse_args()
    known_merc_ptrs = {int(p, 16) for p in args.known_merc_ptr}

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")

    if args.passive_only:
        if not known_merc_ptrs:
            print("--passive-only requires at least one --known-merc-ptr. Aborting.")
            return
        candidates = find_active_candidates(reader)
        others = [c for c in candidates if c["ptr"] not in known_merc_ptrs]
        print(f"\n{len(candidates)} active entities found, {len(others)} after excluding "
              f"{len(known_merc_ptrs)} known merc ptr(s). Watching passively "
              f"{args.watch_samples}x over {args.watch_seconds}s (no controller touched)...")
        interval = args.watch_seconds / (args.watch_samples - 1)
        history = {c["ptr"]: [snapshot(reader, [c])[c["ptr"]]] for c in others}
        for _ in range(args.watch_samples - 1):
            time.sleep(interval)
            for c in others:
                history[c["ptr"]].append(snapshot(reader, [c])[c["ptr"]])
        spy_hits = []
        for c in others:
            seq = history[c["ptr"]]
            if not xy_matches(seq[0], seq[-1]):
                spy_hits.append(c)
        print(f"\n{len(spy_hits)} candidate(s) showed real independent X/Y movement.")
        for s in spy_hits:
            yaw, pitch = read_orientation_degrees(reader, s["ptr"])
            print(f"\n[spy candidate] ptr=0x{s['ptr']:08x} index={s['index']}")
            print(f"    position history: {history[s['ptr']]}")
            print(f"    yaw={yaw:.1f} deg  pitch={pitch:.1f} deg")
        if not spy_hits:
            print("  (none - spy held still, or not in a detected pool region, during this window)")
        reader.close()
        return

    controller = MercController()
    try:
        candidates = find_active_candidates(reader)
        print(f"\n{len(candidates)} active (non-parked-default) entit{'y' if len(candidates) == 1 else 'ies'} "
              f"found across all detected pool region(s):")
        for c in candidates:
            print(f"  index={c['index']:4d} ptr=0x{c['ptr']:08x} pos={c['pos']}")
        if len(candidates) < 2:
            print("\nFewer than 2 active entities - either the spy hasn't moved from spawn yet, "
                  "or isn't in a detected pool region. Re-run after the spy has moved.")
            return

        # --- Phase 1: burst-identify the merc (and any fixed-Z-offset companions
        # that move in horizontal lockstep with it - see module docstring). ---
        before = snapshot(reader, candidates)
        print(f"\n[burst] strafing merc right for {args.burst_seconds}s to mark its movement window...")
        controller.strafe_right(args.burst_seconds)
        after_burst = snapshot(reader, candidates)

        merc_group, others = [], []
        merc_xy_delta = None
        for c in candidates:
            ptr = c["ptr"]
            if before[ptr] != after_burst[ptr]:
                merc_group.append(c)
                merc_xy_delta = after_burst[ptr]  # last mover's XY as the reference trajectory
            else:
                others.append(c)

        print(f"\n{len(merc_group)} entit{'y' if len(merc_group) == 1 else 'ies'} moved during the burst "
              f"(merc + any lockstep companions):")
        for c in merc_group:
            print(f"  index={c['index']:4d} ptr=0x{c['ptr']:08x}  before={before[c['ptr']]}  "
                  f"after={after_burst[c['ptr']]}")

        if args.near_merc:
            merc_ptrs = {c["ptr"] for c in merc_group}
            merc_pos = after_burst[merc_group[0]["ptr"]] if merc_group else before[candidates[0]["ptr"]]
            print(f"\n[near-merc] full-array proximity scan within {args.near_radius:.0f} units of "
                  f"merc @ {merc_pos} (spy reported stationary near the merc - movement-diff can't "
                  f"isolate a non-mover, so ranking by raw distance instead)...")
            hits = scan_near_position(reader, merc_pos, args.near_radius, exclude_ptrs=merc_ptrs)
            if not hits:
                print(f"\nNothing found within {args.near_radius:.0f} units besides the merc itself - "
                      f"try a larger --near-radius.")
                return
            print(f"\n{len(hits)} entit{'y' if len(hits) == 1 else 'ies'} within radius (3D distance), nearest first:")
            for h in hits[:20]:
                yaw, pitch = read_orientation_degrees(reader, h["ptr"])
                print(f"  index={h['index']:4d} ptr=0x{h['ptr']:08x} dist_3d={h['dist_3d']:6.1f} "
                      f"dist_xy={h['dist_xy']:6.1f} z_diff={h['z_diff']:+7.1f} pos={h['pos']} "
                      f"throwable_count={h['throwable_count']} yaw={yaw:.1f} pitch={pitch:.1f}")
            print(f"\nCAVEAT: proximity alone doesn't prove which of these is the spy vs. static level "
                  f"geometry (props/pickups have real, unique positions too, same caveat as "
                  f"merc_locator.py's pool-region detection). A plausible small throwable_count (0-99) "
                  f"and non-degenerate yaw/pitch are weak positive signals for 'this is a character "
                  f"struct', not proof. Best real confirmation: have the spy take a single step and "
                  f"re-run this script WITHOUT --near-merc to catch it on movement-diff instead.")
            return

        if not others:
            print("\nEverything else stayed still during the burst - no other candidates to watch.")
            return

        # --- Phase 2: passive multi-sample watch over the REMAINING candidates
        # only (merc group already excluded), long enough for a live human/AI
        # spy to show real independent movement even if it happened to be
        # holding still during phase 1. ---
        print(f"\n[watch] passively sampling {len(others)} remaining candidate(s) "
              f"{args.watch_samples}x over {args.watch_seconds}s (no input sent)...")
        interval = args.watch_seconds / (args.watch_samples - 1)
        history = {c["ptr"]: [snapshot(reader, [c])[c["ptr"]]] for c in others}
        for _ in range(args.watch_samples - 1):
            time.sleep(interval)
            for c in others:
                history[c["ptr"]].append(snapshot(reader, [c])[c["ptr"]])

        spy_hits = []
        for c in others:
            seq = history[c["ptr"]]
            first, last = seq[0], seq[-1]
            xy_moved = not xy_matches(first, last)
            print(f"  index={c['index']:4d} ptr=0x{c['ptr']:08x}  first={first}  last={last}  "
                  f"xy_moved={xy_moved}")
            if xy_moved:
                spy_hits.append(c)

        print(f"\n{len(spy_hits)} candidate(s) showed real independent X/Y movement.")
        if not spy_hits:
            print("\nNo candidate moved in X/Y during the watch window - the spy may simply be "
                  "holding still (or standing exactly still-camera-panning), or isn't in a "
                  "detected pool region this pass. Re-run while the spy is actively walking around.")
        for s in spy_hits:
            yaw, pitch = read_orientation_degrees(reader, s["ptr"])
            last_pos = history[s["ptr"]][-1]
            print(f"\n[spy candidate] ptr=0x{s['ptr']:08x} index={s['index']}")
            print(f"    position history: {history[s['ptr']]}")
            print(f"    current position: {last_pos}")
            print(f"    yaw={yaw:.1f} deg  pitch={pitch:.1f} deg")
    finally:
        controller.stop()
        controller.close()
        reader.close()


if __name__ == "__main__":
    main()
