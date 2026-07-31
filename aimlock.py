"""
aimlock.py -- bearing/pitch camera-lock: keeps the merc's reticle pointed at
a live target (the spy, or a fixed point for calibration) via the right
stick. Camera-tracking only - no button/trigger input, no auto-fire.

Resumes the aimbot planning paused in memory.md part 23 ("bearing/pitch-to-
target math, decoupling camera-lock from movement... resume once the user
wants it"), now that spy_tracker.py has non-cooperatively identified a real
spy pointer to aim at.

Two error terms, both relative to the merc's OWN live yaw/pitch
(merc_locator.read_orientation_degrees):
  - yaw_err: desired_yaw = atan2(dy, dx) - the SAME convention
    rvo.velocity_to_stick_input already uses for movement (standard math
    atan2(y,x), zero sign flips, validated against 716 real recorded
    movement steps, movement.md). Trusted as-is, and cross-checked again
    live this session (merc_yaw tracked the correct direction as turn_x
    changed sign during a real aim-lock run).
  - pitch_err: desired_pitch = atan2(dz, horizontal_dist). Pitch's sign
    convention was WRONG in the first version of this module - see
    "control law" below and controller.py's turn()/set_move_strafe_look
    docstrings for the correction story. Now live-verified (this session):
    positive turn_y -> pitch increases -> looks up, confirmed both via
    memory-read delta AND direct user visual confirmation ("camera went
    up"). pitch_err's own sign (positive = need to look up more, i.e.
    desired_pitch > current_pitch) is unaffected by that correction - only
    the stick-command mapping was wrong, not the error math.

=== Control law: bang-bang with a deadband, NOT proportional ===
The first version of this module used a smooth proportional map
(turn_x/turn_y = err/gain). Live testing this session (deadzone_probe.py,
pitch_probe.py - see memory.md) found the right stick's actual response is
NOT smooth: turn_x below ~0.33 produces ZERO yaw change no matter how long
held (a real deadzone, not just a slow rate - confirmed via phase-unwrapped
continuous sampling, ruling out a measurement artifact), while turn_x
around 0.36-0.38 turns slowly (~8-10deg/s) and turn_x >= ~0.6 saturates at
a MUCH faster, roughly constant ~200-205deg/s (going all the way to 1.0
measured no faster than 0.6). A smooth low-gain proportional map spends
almost all its useful range inside that narrow, inconsistent low band -
which is exactly what produced the ~20s of invisible "no response despite
nonzero turn_x" behavor seen in this session's first live test. Given that
shape, a fixed "definitely past the deadzone, definitely in the fast
saturated regime" magnitude (ENGAGE_MAG) combined with a deadband (don't
bother correcting errors too small to be worth a ~200deg/s snap) is a
better match to how this game's control actually responds than trying to
finely meter a mushy, barely-reproducible low band. Pitch's exact deg/s at
ENGAGE_MAG is less certain than yaw's (only measured over short 0.4s bursts
to avoid slamming into its own +-72deg clamp, and yaw's own turn-rate
measurements are separately documented to show ramp-up artifacts over
sub-1s windows - movement.md) but direction and "does it actually engage"
are both confirmed.

CLI usage (merc held stationary - forward/strafe always 0 - so the aim
convention can be checked in isolation before ever combining with movement
steering):
    # Fixed-point calibration mode - point at a known landmark with an
    # obvious up/down offset, watch the screen for correct tilt direction.
    python aimlock.py --merc-ptr 0x0139e1b0 --target-x 100 --target-y 200 --target-z 300

    # Live spy-tracking mode - re-reads the spy's position every tick.
    python aimlock.py --merc-ptr 0x0139e1b0 --spy-ptr 0x013c9170

--merc-ptr is optional (falls back to merc_locator.identify_merc_auto() via
a short controller-driven move burst, same auto-identify pattern roam.py
and spy_tracker.py already use) - supply it when known to skip that burst
and keep the merc from moving at all during a pure camera-lock test.
"""
import argparse
import math
import time

from pine_client import connect_auto
from merc_locator import (
    RegistryChain, scan_all_positions, find_pool_regions, active_entities_in_region,
    identify_merc_auto, ENTITY_POS_OFFSET, read_orientation_degrees,
)

TICK_S = 0.15

# Bang-bang control constants - see module docstring's "Control law" section.
# TWO-TIER as of this session's second live fix: a single fast-only magnitude
# overshot wildly on yaw ("tries to center on the spy... overshoots left to
# right, then overshoots correction right to left" - user, live, roam.py
# integration test) because one engaged tick at the fast/saturated rate swings
# ~30deg (200deg/s * TICK_S=0.15) - far coarser than the errors it was trying
# to null out. Fix: a slower-but-still-real magnitude (deadzone_probe.py
# already measured turn_x=0.36-0.38 as ~8-10deg/s, NOT deadzone-dead) for
# small errors, reserving the fast/saturated magnitude for errors big enough
# that a coarse snap is still an improvement.
YAW_DEADBAND_DEG = 3.0
YAW_FINE_MAG = 0.37          # ~8-10deg/s measured (deadzone_probe.py) - ~1.2-1.5deg/tick
                              # at TICK_S=0.15, far less overshoot-prone than the fast tier.
YAW_FINE_THRESHOLD_DEG = 20.0  # errors at/below this use the fine magnitude
YAW_FAST_MAG = 0.75          # ~200-205deg/s saturated regime - only for errors large
                              # enough that a fast catch-up is worth the overshoot risk.

PITCH_DEADBAND_DEG = 3.0
PITCH_FINE_MAG = 0.37        # NOT independently measured for pitch (only yaw's fine tier
                              # was) - assumed symmetric since it's the same stick axis
                              # pair; re-verify live if pitch still overshoots.
PITCH_FINE_THRESHOLD_DEG = 15.0
PITCH_FAST_MAG = 0.75        # directly tested for pitch (pitch_probe.py) - confirmed
                              # real, sign-correct engagement.



# Found live this session: when the spy went upstairs and ended up almost
# directly over the merc's head, the merc "didn't know to turn around" (user's
# report) - horizontal distance near zero makes atan2(dy,dx)'s bearing
# numerically unstable (tiny position noise swings the "correct" direction
# wildly), so the bang-bang controller couldn't commit to a turn direction.
# Separately, and NOT fixable in software: merc_locator.py's confirmed pitch
# clamp (~-71.8..+72.6deg) means the camera physically cannot tilt to a true
# 90deg straight up - a target truly directly overhead can never be exactly
# faced no matter what this code does. Below this threshold, freeze yaw
# (hold current heading) rather than feed the controller a noisy bearing -
# untuned starting guess, revisit if still unstable at this distance or if it
# gives up on yaw too early for genuinely trackable close-range targets.
MIN_HORIZONTAL_DIST_FOR_YAW = 150.0


def compute_aim_error(merc_pos, merc_yaw_deg, merc_pitch_deg, target_pos):
    """Returns (yaw_err_deg, pitch_err_deg) - signed angle FROM the merc's
    current facing/pitch TO the bearing/elevation of target_pos. yaw_err is
    wrapped to (-180, 180]; pitch_err is not wrapped (pitch is clamped, not
    circular - see module docstring). yaw_err is forced to 0 (hold current
    heading) when horizontal distance is too small for a stable bearing -
    see MIN_HORIZONTAL_DIST_FOR_YAW."""
    mx, my, mz = merc_pos
    tx, ty, tz = target_pos
    dx, dy, dz = tx - mx, ty - my, tz - mz
    horiz = math.hypot(dx, dy)

    if horiz < MIN_HORIZONTAL_DIST_FOR_YAW:
        yaw_err = 0.0
    else:
        desired_yaw = math.degrees(math.atan2(dy, dx))
        yaw_err = desired_yaw - merc_yaw_deg
        while yaw_err > 180:
            yaw_err -= 360
        while yaw_err <= -180:
            yaw_err += 360

    if horiz < 1e-6:
        desired_pitch = 90.0 if dz > 0 else -90.0
    else:
        desired_pitch = math.degrees(math.atan2(dz, horiz))
    pitch_err = desired_pitch - merc_pitch_deg

    return yaw_err, pitch_err


def _tiered_stick(err_deg, deadband, fine_threshold, fine_mag, fast_mag):
    """Zero inside the deadband; the slower fine_mag for errors up to
    fine_threshold; fast_mag beyond that. See module docstring's "Control
    law" section for why this needs two tiers, not one."""
    a = abs(err_deg)
    if a < deadband:
        return 0.0
    mag = fine_mag if a <= fine_threshold else fast_mag
    return math.copysign(mag, err_deg)


def error_to_stick(yaw_err_deg, pitch_err_deg, yaw_deadband=YAW_DEADBAND_DEG,
                    pitch_deadband=PITCH_DEADBAND_DEG):
    """Returns (turn_x, turn_y) in [-1, 1]. Bang-bang, not proportional, and
    two-tier (fine/fast) as of this session's second live fix - see module
    docstring's "Control law" section. turn_y is SAME-SIGNED with pitch_err
    (positive pitch_err = need to look up more = positive turn_y = looks up)
    - CORRECTED 2026-07-31, see controller.py's turn()/set_move_strafe_look
    docstrings; the first version of this function had this negated, based
    on a sign convention later found to be backwards."""
    turn_x = _tiered_stick(yaw_err_deg, yaw_deadband, YAW_FINE_THRESHOLD_DEG, YAW_FINE_MAG, YAW_FAST_MAG)
    turn_y = _tiered_stick(pitch_err_deg, pitch_deadband, PITCH_FINE_THRESHOLD_DEG, PITCH_FINE_MAG,
                            PITCH_FAST_MAG)
    return turn_x, turn_y


def identify_merc(reader, controller):
    """Same registry-walk + pool-detection + auto-move-burst pattern as
    roam.py's identify() / spy_tracker.py's identify_merc_ptrs() - inlined
    here (not imported from roam.py) so this module stays usable without
    pulling in the navmesh/A*/RVO pipeline for what is otherwise a pure
    camera-lock tool."""
    chain = RegistryChain(reader)
    chain.walk()
    entity_ptrs = chain.dump_array()
    positions = scan_all_positions(reader, entity_ptrs)
    regions, default_values = find_pool_regions(entity_ptrs, positions)
    all_active = []
    for lo, hi in regions:
        all_active.extend(active_entities_in_region(entity_ptrs, positions, lo, hi, default_values))
    merc = identify_merc_auto(reader, all_active, controller=controller)
    return merc["ptr"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--merc-ptr", default=None, help="Hex entity pointer, e.g. 0x0139e1b0. "
                     "If omitted, auto-identifies via a short controller move burst.")
    ap.add_argument("--spy-ptr", default=None, help="Hex entity pointer to track live (re-read every tick).")
    ap.add_argument("--target-x", type=float, default=None)
    ap.add_argument("--target-y", type=float, default=None)
    ap.add_argument("--target-z", type=float, default=None)
    ap.add_argument("--duration", type=float, default=30.0, help="Seconds to run the aim-lock loop.")
    ap.add_argument("--interval", type=float, default=TICK_S)
    ap.add_argument("--yaw-deadband", type=float, default=YAW_DEADBAND_DEG)
    ap.add_argument("--pitch-deadband", type=float, default=PITCH_DEADBAND_DEG)
    args = ap.parse_args()

    fixed_target = None
    if args.spy_ptr is not None:
        if args.target_x is not None or args.target_y is not None or args.target_z is not None:
            ap.error("--spy-ptr and --target-x/y/z are mutually exclusive - pick one target source.")
        spy_ptr = int(args.spy_ptr, 16)
    else:
        if None in (args.target_x, args.target_y, args.target_z):
            ap.error("Provide either --spy-ptr, or all three of --target-x/--target-y/--target-z.")
        spy_ptr = None
        fixed_target = (args.target_x, args.target_y, args.target_z)

    from controller import MercController
    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    controller = MercController()
    try:
        if args.merc_ptr is not None:
            merc_ptr = int(args.merc_ptr, 16)
        else:
            print("No --merc-ptr given - identifying the merc via a short move burst...")
            merc_ptr = identify_merc(reader, controller)
        print(f"[merc-ptr] 0x{merc_ptr:08x}")
        if spy_ptr is not None:
            print(f"[spy-ptr]  0x{spy_ptr:08x} (re-read live every tick)")
        else:
            print(f"[target]   fixed point {fixed_target}")

        print(f"Aim-locking for {args.duration}s (merc held stationary - forward/strafe always 0, "
              f"only camera moves)...")
        t_start = time.time()
        while time.time() - t_start < args.duration:
            mx, my, mz = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
            yaw_deg, pitch_deg = read_orientation_degrees(reader, merc_ptr)
            if spy_ptr is not None:
                target_pos = reader.read_f32_vec(spy_ptr + ENTITY_POS_OFFSET, 3)
            else:
                target_pos = fixed_target

            yaw_err, pitch_err = compute_aim_error((mx, my, mz), yaw_deg, pitch_deg, target_pos)
            turn_x, turn_y = error_to_stick(yaw_err, pitch_err, args.yaw_deadband, args.pitch_deadband)
            controller.set_move_strafe_look(0.0, 0.0, turn_x, turn_y)

            print(f"  yaw_err={yaw_err:+7.2f}  pitch_err={pitch_err:+7.2f}  "
                  f"turn_x={turn_x:+.2f}  turn_y={turn_y:+.2f}  "
                  f"merc_yaw={yaw_deg:+7.2f}  merc_pitch={pitch_deg:+7.2f}  "
                  f"target=({target_pos[0]:.0f},{target_pos[1]:.0f},{target_pos[2]:.0f})")
            time.sleep(args.interval)
    finally:
        controller.stop()
        controller.close()
        reader.close()


if __name__ == "__main__":
    main()
