"""
spy_tracker.py -- non-cooperative spy locator, for use against a REAL
opponent who won't hold still or move on command the way this session's
manual verification tests did (see memory.md part 23 and its addenda -
diff_scan_spy.py/scan_near_index.py both relied on the user staging a
clean "move now / hold still now" window, which only works for our own
testing, not live play).

Strategy (passive - no cooperation required, no controller input sent to
anyone but optionally the merc during identification):
  1. Identify the merc's own entity group (either supplied via
     --known-merc-ptr from a prior session/run, or freshly via a short
     controller-driven move burst, same technique as merc_locator.py) so
     it can be excluded.
  2. Get the character-pool "active" candidate set via
     spy_locator.find_active_candidates() (merc_locator's pool-region
     detection - entities that have moved off a repeated parked-default
     position since spawn). This is a much smaller set (dozens, not
     hundreds) than the full registry array, so polling it repeatedly is
     cheap.
  3. Poll ONLY that candidate set's positions at a fixed interval over a
     natural observation window (no staged movement - just real gameplay
     happening in the background) and build a per-entity trajectory.
  4. Classify each candidate's trajectory, since we can no longer isolate
     a single clean mover with a before/after diff:
       - reject anything whose per-tick speed ever exceeds a calibrated
         cap (character sprint speed with a safety margin) - almost
         certainly a bogus/garbage read or an unrelated fast-changing
         value, not real player movement
       - reject anything whose total path length over the window is
         negligible (static prop / jitter only)
       - flag (not reject) anything that revisits near-identical
         positions often, as a soft "looks cyclic/AI-like, lower
         confidence" signal - patrol AI and moving platforms tend to
         repeat a fixed loop, a free-roaming human generally doesn't
     What survives, ranked by total path length, is the best candidate
     list for "the spy" - in a real 1v1 match this should usually
     converge to exactly one entry, but this is a HEURISTIC ranking, not
     a proof - see CONFIDENCE notes in the output.

Does not pause the emulator (no breakpoints) and does not require the
spy to do anything - it only needs to be a normal, actively-played match
for long enough that the spy's natural movement shows up in the window.

Usage:
    python spy_tracker.py --duration 60 --interval 1.0
    python spy_tracker.py --duration 60 --known-merc-ptr 0x0139e1b0 --known-merc-ptr 0x013cc8e0 \\
                          --known-merc-ptr 0x013d0390 --known-merc-ptr 0x01420d80
"""
import argparse
import math
import time

from pine_client import connect_auto
from merc_locator import RegistryChain, ENTITY_POS_OFFSET, scan_all_positions, find_pool_regions, active_entities_in_region
from spy_scanner import is_sane

XY_RANGE = (-10000, 10000)
Z_RANGE = (-2000, 2000)

# Calibrated from roam.py's own steering model (FORWARD_SPEED_UNITS_PER_S = 300,
# "rough estimate, see movement.md"). A generous safety margin since sprint speed
# isn't independently confirmed to this exact number - see roam.py's own caveat.
CHARACTER_SPEED_CAP_UNITS_PER_S = 300.0
SPEED_MARGIN = 1.6

MIN_PATH_LENGTH = 150.0  # units - below this over the whole window, treat as static/jitter
REPEAT_TOL = 60.0        # units - "close enough to an earlier sample" for the cyclic-motion flag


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


def identify_merc_ptrs(reader):
    """Short controller-driven move burst to identify the merc's own
    lockstep entity group, so it can be excluded from tracking - same
    technique as merc_locator.identify_merc_auto(), inlined here so this
    script has no hard dependency on vgamepad/ViGEmBus unless actually
    needed (pass --known-merc-ptr to skip this entirely)."""
    from controller import MercController
    candidates = find_active_candidates(reader)
    controller = MercController()
    try:
        before = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in candidates}
        controller.strafe_right(1.5)
        time.sleep(0.3)
        after = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in candidates}
    finally:
        controller.stop()
        controller.close()
    moved = []
    for c in candidates:
        ptr = c["ptr"]
        dx = after[ptr][0] - before[ptr][0]
        dy = after[ptr][1] - before[ptr][1]
        if math.hypot(dx, dy) > 20.0:
            moved.append(ptr)
    return moved


def poll_positions(reader, candidates, duration, interval):
    """Returns {ptr: [(t, x, y, z), ...]} for every candidate, sampled at
    `interval` seconds over `duration` seconds. No controller input sent -
    purely passive reads."""
    trajectories = {c["ptr"]: [] for c in candidates}
    t_start = time.time()
    n_samples = 0
    while time.time() - t_start < duration:
        t = time.time() - t_start
        for c in candidates:
            pos = reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3)
            trajectories[c["ptr"]].append((t, *pos))
        n_samples += 1
        elapsed = time.time() - t_start
        next_tick = n_samples * interval
        if next_tick > elapsed:
            time.sleep(next_tick - elapsed)
    return trajectories


def classify(trajectory):
    """Returns a dict of summary stats + a verdict for one entity's
    trajectory (list of (t,x,y,z))."""
    if len(trajectory) < 2:
        return None
    path_length = 0.0
    max_speed = 0.0
    repeats = 0
    checks = 0
    seen = []
    for i in range(1, len(trajectory)):
        t0, x0, y0, z0 = trajectory[i - 1]
        t1, x1, y1, z1 = trajectory[i]
        dt = t1 - t0
        dist = math.hypot(x1 - x0, y1 - y0)
        path_length += dist
        if dt > 0:
            speed = dist / dt
            max_speed = max(max_speed, speed)
        # cyclic-motion check: does this sample sit close to any sample from
        # more than 2 steps ago? (skip immediate neighbors - those are always
        # "close" for slow/normal movement, not a sign of repetition)
        for t_prev, xp, yp, _zp in seen[:-2] if len(seen) > 2 else []:
            checks += 1
            if math.hypot(x1 - xp, y1 - yp) <= REPEAT_TOL:
                repeats += 1
                break
        seen.append((t1, x1, y1, z1))

    start, end = trajectory[0], trajectory[-1]
    net_dist = math.hypot(end[1] - start[1], end[2] - start[2])
    speed_cap = CHARACTER_SPEED_CAP_UNITS_PER_S * SPEED_MARGIN
    return {
        "path_length": path_length,
        "net_displacement": net_dist,
        "max_speed": max_speed,
        "repeat_fraction": (repeats / checks) if checks else 0.0,
        "exceeds_speed_cap": max_speed > speed_cap,
        "last_pos": (end[1], end[2], end[3]),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--duration", type=float, default=60.0, help="Observation window in seconds.")
    ap.add_argument("--interval", type=float, default=1.0, help="Seconds between samples.")
    ap.add_argument("--known-merc-ptr", action="append", default=[],
                     help="Hex entity pointer already known to be part of the merc's group this "
                          "session. Repeatable. If none given, a short controller-driven move burst "
                          "identifies the merc automatically (moves the merc briefly).")
    ap.add_argument("--top-n", type=int, default=10)
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    try:
        if args.known_merc_ptr:
            merc_ptrs = {int(p, 16) for p in args.known_merc_ptr}
            print(f"Using {len(merc_ptrs)} supplied merc ptr(s), no controller input sent.")
        else:
            print("No --known-merc-ptr given - identifying the merc via a short move burst...")
            merc_ptrs = set(identify_merc_ptrs(reader))
            print(f"Identified {len(merc_ptrs)} merc entity ptr(s): "
                  + ", ".join(f"0x{p:08x}" for p in merc_ptrs))

        candidates = [c for c in find_active_candidates(reader) if c["ptr"] not in merc_ptrs]
        print(f"\n{len(candidates)} non-merc active candidate(s) to track "
              f"(character-pool regions, excluding the merc's own group).")
        print(f"Polling every {args.interval}s for {args.duration}s - just let the match play out "
              f"normally, no staged movement needed...")

        trajectories = poll_positions(reader, candidates, args.duration, args.interval)

        results = []
        for c in candidates:
            stats = classify(trajectories[c["ptr"]])
            if stats is None:
                continue
            results.append((c, stats))

        survivors = [(c, s) for c, s in results
                     if not s["exceeds_speed_cap"] and s["path_length"] >= MIN_PATH_LENGTH]
        survivors.sort(key=lambda cs: -cs[1]["path_length"])

        print(f"\n{len(results)} candidate(s) had usable trajectories, "
              f"{len(survivors)} survived the speed-cap + min-path-length filters:\n")
        for c, s in survivors[:args.top_n]:
            cyclic_flag = "  <-- looks cyclic/AI-like, lower confidence" if s["repeat_fraction"] > 0.3 else ""
            print(f"  index={c['index']:4d} ptr=0x{c['ptr']:08x}  path_length={s['path_length']:.0f}  "
                  f"net_displacement={s['net_displacement']:.0f}  max_speed={s['max_speed']:.0f}/s  "
                  f"last_pos={s['last_pos']}{cyclic_flag}")

        if not survivors:
            print("  (none - either nothing moved enough during this window, or everything that moved "
                  "exceeded the speed cap. Try a longer --duration, or check the speed cap is calibrated "
                  "reasonably for this game.)")
        elif len(survivors) == 1:
            print(f"\nExactly one survivor - high confidence this is the spy: "
                  f"0x{survivors[0][0]['ptr']:08x}")
        else:
            print(f"\n{len(survivors)} survivors - top of the list (by path length) is the best guess, "
                  f"but this needs a secondary signal to fully disambiguate if there's other live AI "
                  f"in this game mode.")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
