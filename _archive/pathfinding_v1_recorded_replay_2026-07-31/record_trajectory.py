"""
record_trajectory.py -- record the merc's live trajectory (position +
yaw/pitch) while a human walks around a level, as raw material for
building a per-map waypoint/pathfinding graph later (see memory.md
"Project status checkpoint 2026-07-30").

Since 2026-07-31 (memory.md part 15) also records the human's REAL
thumbstick input (left stick = movement/strafe, right stick = aim/camera)
via gamepad_reader.py's PhysicalGamepadReader, alongside the memory-read
position/yaw - this is what lets path_follower.py's `--strategy replay`
reproduce the human's exact point of aim later, not just where they ended
up standing. Stick capture is best-effort: if no physical XInput
controller is detected (or --no-sticks is passed), recording proceeds
position/yaw-only (old format) with a warning rather than hard-failing.

Does NOT build a graph itself - just logs a clean, timestamped CSV of
where the merc actually walked (and, now, what stick input produced it).
A separate script folds one or more of these session files into a per-map
graph (edges = consecutive samples only, never nearest-neighbor guesses -
see the project roadmap for why), or path_follower.py's replay strategy
plays the stick input back directly.

Usage:
    python record_trajectory.py --map "Station" --duration 180
    python record_trajectory.py --map "Station" --duration 180 --merc-ptr 0x017fc000
        (skips auto-identification, uses a known-good pointer from THIS
        live session directly - only valid if PCSX2 hasn't restarted
        since that pointer was confirmed)
    python record_trajectory.py --map "Station" --duration 180 --no-sticks
        (skip physical-controller capture, old position/yaw-only format)

Output: maps/<map name>/session_<UTC timestamp>.csv, columns:
    elapsed_s, x, y, z, yaw_deg, pitch_deg, lstick_x, lstick_y, rstick_x, rstick_y
Written incrementally (flushed after every sample) so a partial recording
survives an interruption instead of losing everything. The four stick
columns are blank for any row where stick capture wasn't available.
"""
import argparse
import csv
import os
import sys
import time
from datetime import datetime, timezone

from pine_client import connect_auto
from merc_locator import (
    RegistryChain, scan_all_positions, find_pool_regions, active_entities_in_region,
    ENTITY_POS_OFFSET, read_orientation_degrees, is_sane,
)


def find_candidates(reader):
    chain = RegistryChain(reader)
    chain.walk()
    entity_ptrs = chain.dump_array()
    positions = scan_all_positions(reader, entity_ptrs)
    regions, default_values = find_pool_regions(entity_ptrs, positions)
    all_active = []
    for lo, hi in regions:
        all_active.extend(active_entities_in_region(entity_ptrs, positions, lo, hi, default_values))
    return all_active


def _read_sticks_or_blank(stick_reader, stick_index):
    """Returns (lx, ly, rx, ry) as floats, or (None, None, None, None) if stick
    capture isn't available/failed this tick (e.g. controller briefly dropped) -
    callers write blanks for None so the CSV schema stays fixed either way."""
    if stick_reader is None or stick_index is None:
        return None, None, None, None
    try:
        return stick_reader.read_sticks(stick_index)
    except Exception as e:
        print(f"  [warn] stick read failed this tick: {e}", file=sys.stderr)
        return None, None, None, None


def disambiguate_while_walking(reader, candidates, sample_interval=0.3, max_wait=15.0,
                                stick_reader=None, stick_index=None):
    """
    No separate hold-still step - assumes the user starts walking right
    after the 'go' prompt. Samples all candidates repeatedly until exactly
    one X/Y-distinct group has moved away from its first recorded
    position (same lockstep-duplicate handling as merc_locator.identify_merc).
    Returns (resolved_ptr, history) where history is a list of
    (elapsed, {ptr:pos}, sticks) tuples already taken (sticks is (lx,ly,rx,ry)
    or (None,None,None,None)), so the caller can reuse them instead of
    discarding the first few seconds of the recording.
    """
    baseline = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in candidates}
    t_start = time.time()
    history = []
    print(f"  [disambiguate] watching {len(candidates)} candidates for movement...")
    while True:
        elapsed = time.time() - t_start
        if elapsed > max_wait:
            raise RuntimeError(
                f"No clear single mover after {max_wait}s - is the character actually "
                f"moving? (candidates: {[hex(c['ptr']) for c in candidates]})"
            )
        current = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in candidates}
        sticks = _read_sticks_or_blank(stick_reader, stick_index)
        history.append((elapsed, current, sticks))
        moved = [c for c in candidates if current[c["ptr"]] != baseline[c["ptr"]]]
        if moved:
            distinct_xy = {(current[c["ptr"]][0], current[c["ptr"]][1]) for c in moved}
            if len(distinct_xy) == 1:
                print(f"  [disambiguate] resolved after {elapsed:.1f}s -> ptr=0x{moved[0]['ptr']:08x}")
                return moved[0]["ptr"], history
        time.sleep(sample_interval)


def sanity_check_ptr(reader, ptr):
    x, y, z = reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3)
    if not (is_sane(x, -10000, 10000) and is_sane(y, -10000, 10000) and is_sane(z, -2000, 2000)):
        raise RuntimeError(f"--merc-ptr 0x{ptr:08x} looks stale/invalid (pos=({x},{y},{z})) - "
                            f"omit --merc-ptr to auto-identify fresh instead.")
    return x, y, z


def _setup_stick_reader(no_sticks):
    """Best-effort: returns (stick_reader, stick_index), both None if capture
    isn't available for any reason. Never raises - a recording session should
    still proceed position/yaw-only rather than be blocked by controller
    detection trouble."""
    if no_sticks:
        print("[sticks] --no-sticks given - recording position/yaw only (old format).")
        return None, None
    try:
        from gamepad_reader import PhysicalGamepadReader
        stick_reader = PhysicalGamepadReader()
        stick_index = stick_reader.find_connected_index()
        if stick_index is None:
            print("[sticks] no physical XInput controller detected - recording position/yaw "
                  "only (old format). Plug in your controller before starting if you want "
                  "stick capture for --strategy replay later.", file=sys.stderr)
            return None, None
        print(f"[sticks] physical controller found at XInput index {stick_index} - "
              f"recording stick input alongside position.")
        return stick_reader, stick_index
    except Exception as e:
        print(f"[sticks] stick capture unavailable ({e}) - recording position/yaw only.",
              file=sys.stderr)
        return None, None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", required=True, help="Map/level name - used as the output folder name.")
    ap.add_argument("--duration", type=float, default=180.0, help="Recording duration in seconds (default 180).")
    ap.add_argument("--sample-interval", type=float, default=0.25, help="Seconds between samples (default 0.25).")
    ap.add_argument("--merc-ptr", type=lambda s: int(s, 16), default=None,
                     help="Skip auto-identification, use this known-live pointer directly "
                          "(THIS SESSION ONLY - only valid if PCSX2 hasn't restarted).")
    ap.add_argument("--countdown", type=float, default=5.0,
                     help="Seconds to wait after printing 'starting' before sampling begins "
                          "(default 5.0) - gives the human time to actually start walking, "
                          "since this script has no real interactive stdin to wait on.")
    ap.add_argument("--no-sticks", action="store_true",
                     help="Skip physical-controller thumbstick capture - old position/yaw-only "
                          "CSV format. Use this strategy's recordings won't support "
                          "path_follower.py --strategy replay without stick data.")
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")

    stick_reader, stick_index = _setup_stick_reader(args.no_sticks)

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "maps", args.map)
    os.makedirs(out_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = os.path.join(out_dir, f"session_{ts}.csv")

    pre_history = []
    if args.merc_ptr is not None:
        x, y, z = sanity_check_ptr(reader, args.merc_ptr)
        merc_ptr = args.merc_ptr
        print(f"Using provided --merc-ptr 0x{merc_ptr:08x} (sanity check OK: pos=({x:.1f},{y:.1f},{z:.1f}))")
        print(f"\nRecording for {args.duration:.0f}s to {out_path}. Starting in {args.countdown:.0f}s - "
              f"start walking around '{args.map}' as soon as it begins!")
        time.sleep(args.countdown)
        t_record_start = time.time()
    else:
        print("No --merc-ptr given - will auto-identify from your first few seconds of walking.")
        candidates = find_candidates(reader)
        print(f"Found {len(candidates)} candidate entities.")
        print(f"\nRecording for {args.duration:.0f}s to {out_path}. Starting in {args.countdown:.0f}s - "
              f"start walking around '{args.map}' as soon as it begins "
              f"(the first few seconds are used to figure out which entity is you)!")
        time.sleep(args.countdown)
        t_record_start = time.time()
        merc_ptr, pre_history = disambiguate_while_walking(
            reader, candidates, args.sample_interval, stick_reader=stick_reader, stick_index=stick_index)

    print(f"Recording to {out_path} ...")
    rows_written = 0
    with open(out_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["elapsed_s", "x", "y", "z", "yaw_deg", "pitch_deg",
                          "lstick_x", "lstick_y", "rstick_x", "rstick_y"])

        # Fold in any samples collected during disambiguation (position + sticks, for
        # the entity that turned out to be the merc - re-read heading isn't available
        # retroactively for those, leave blank).
        for elapsed, positions, sticks in pre_history:
            x, y, z = positions[merc_ptr]
            lx, ly, rx, ry = sticks
            writer.writerow([f"{elapsed:.3f}", x, y, z, "", "",
                              _fmt(lx), _fmt(ly), _fmt(rx), _fmt(ry)])
            rows_written += 1
        f.flush()

        while True:
            elapsed = time.time() - t_record_start
            if elapsed >= args.duration:
                break
            try:
                x, y, z = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
                yaw, pitch = read_orientation_degrees(reader, merc_ptr)
                lx, ly, rx, ry = _read_sticks_or_blank(stick_reader, stick_index)
                writer.writerow([f"{elapsed:.3f}", x, y, z, f"{yaw:.2f}", f"{pitch:.2f}",
                                  _fmt(lx), _fmt(ly), _fmt(rx), _fmt(ry)])
                rows_written += 1
                f.flush()
            except Exception as e:
                print(f"  [warn] sample skipped at {elapsed:.1f}s: {e}", file=sys.stderr)
            time.sleep(args.sample_interval)

    print(f"\nDone. {rows_written} samples written to {out_path}")
    reader.close()


def _fmt(v):
    return "" if v is None else f"{v:.4f}"


if __name__ == "__main__":
    main()
