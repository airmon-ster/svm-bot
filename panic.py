"""panic.py -- reactive close-range combat combo ("panic," user's own term)
that fires when the spy enters the merc's ~3ft "bubble." Item 4/5 territory
from memory.md part 30, built once teleport_spy.py (part 37) made bubble-entry
testable on demand instead of needing the spy manually walked into range.

Camera aim-lock (aimlock.py's compute_aim_error/error_to_stick, parts 25-27)
runs EVERY tick regardless of bubble state - per the user, this is what's
meant to keep the spy from getting behind the merc in the first place.

Per-tick priority order:
  1. Flanked check (highest priority, overrides everything else below):
     if the spy's bearing is more than BEHIND_ANGLE_DEG off the merc's
     current facing, spam crouch() ("crouching and standing... over and
     over," user's own words) every tick until the spy is back in front.
     Camera aim-lock keeps running underneath - crouch-spam doesn't itself
     turn the merc, it's the user's requested reaction, not assumed to be
     a fix mechanism on its own.
  2. Else if within PANIC_BUBBLE_UNITS: run the panic combo - charge
     (hold forward + melee simultaneously - "press forward all the way
     and press melee at the same time to do a charge"), then select+fire
     taser, then jump - REPEATING continuously (not once-and-cooldown,
     per the user's explicit choice) for as long as the spy stays close.
     Re-checks the flanked condition after each combo cycle and does a
     quick_turn_180() if the spy ended up behind.
  3. Else: idle - camera keeps tracking, no combat action.

UNTESTED LIVE as of this version - see memory.md for the plan this was
built under and what to watch for on the first real run (CHARGE_HOLD_S,
BEHIND_ANGLE_DEG, and combo pacing are all untuned first-pass guesses).

Usage:
    python panic.py --merc-ptr 0x0139e1b0 --spy-ptr 0x013c9170 --duration 30
"""
import argparse
import math
import time

from pine_client import connect_auto
from merc_locator import ENTITY_POS_OFFSET, read_orientation_degrees
from controller import MercController
from aimlock import compute_aim_error, error_to_stick

TICK_S = 0.15

# Live-calibrated 2026-07-31 (memory.md part 38): teleported the spy to several
# distances directly in front of the merc and asked the user which looked like
# about 3ft - 200 units was confirmed correct on the first try.
PANIC_BUBBLE_UNITS = 200.0

# Untuned first-pass guess - spy's bearing beyond this many degrees off the
# merc's current facing counts as "behind."
BEHIND_ANGLE_DEG = 90.0

# Untuned first-pass guess - how long to hold forward during the charge/melee
# opener before recentering the left stick and moving on to taser/jump.
CHARGE_HOLD_S = 0.6

# Untuned first-pass guess - brief settle gaps between combo steps, same
# reasoning as controller.py's select_gadget() settle_s. RAISED 2026-07-31
# after a live test where only the charge (forward+melee) visibly landed and
# nothing after it did - user's hypothesis: the game likely has a short
# action-cooldown/animation-lock that a 0.1s gap didn't clear.
STEP_GAP_S = 0.5


def read_merc_state(reader, merc_ptr):
    x, y, z = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
    yaw, pitch = read_orientation_degrees(reader, merc_ptr)
    return x, y, z, yaw, pitch


def aim_at_spy(reader, controller, merc_ptr, spy_ptr, forward=0.0, strafe=0.0):
    """Reads fresh merc/spy state, drives the camera one tick via
    aimlock's bearing/pitch math, and returns (yaw_err, dist) so callers
    can make bubble/flanked decisions off the same fresh read."""
    mx, my, mz, myaw, mpitch = read_merc_state(reader, merc_ptr)
    sx, sy, sz = reader.read_f32_vec(spy_ptr + ENTITY_POS_OFFSET, 3)
    yaw_err, pitch_err = compute_aim_error((mx, my, mz), myaw, mpitch, (sx, sy, sz))
    turn_x, turn_y = error_to_stick(yaw_err, pitch_err)
    controller.set_move_strafe_look(forward, strafe, turn_x, turn_y)
    dist = math.hypot(sx - mx, sy - my)
    return yaw_err, turn_x, turn_y, dist


def panic_combo(reader, controller, merc_ptr, spy_ptr):
    """Taser -> charge (forward + melee) -> jump -> re-check flanked and
    quick_turn_180() if so. REORDERED 2026-07-31 per the user, live, after
    confirming the original charge-first order worked end to end - "order
    of effectiveness": taser (ranged/stun) first, then close the gap with a
    melee charge, then jump. Runs to completion once started - does NOT
    interrupt mid-combo if the spy circles behind partway through (known
    rough-draft limitation, see memory.md)."""
    print("    [panic] taser")
    controller.select_gadget("taser")
    controller.use_gadget()
    time.sleep(STEP_GAP_S)

    print("    [panic] charge (forward + melee)")
    _yaw_err, turn_x, turn_y, _dist = aim_at_spy(reader, controller, merc_ptr, spy_ptr, forward=1.0)
    controller.melee()
    time.sleep(CHARGE_HOLD_S)
    controller.set_move_strafe_look(0.0, 0.0, turn_x, turn_y)
    time.sleep(STEP_GAP_S)

    print("    [panic] jump")
    controller.jump()
    time.sleep(STEP_GAP_S)

    yaw_err, _turn_x, _turn_y, _dist = aim_at_spy(reader, controller, merc_ptr, spy_ptr)
    if abs(yaw_err) > BEHIND_ANGLE_DEG:
        print("    [panic] ended up flanked after the combo - quick_turn_180()")
        controller.quick_turn_180()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--merc-ptr", required=True, help="Hex entity pointer, e.g. 0x0139e1b0")
    ap.add_argument("--spy-ptr", required=True, help="Hex entity pointer, e.g. 0x013c9170")
    ap.add_argument("--duration", type=float, default=60.0, help="Seconds to run before stopping.")
    args = ap.parse_args()

    merc_ptr = int(args.merc_ptr, 16)
    spy_ptr = int(args.spy_ptr, 16)

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    # warm_up_s=7.0: fresh-connection input can be silently dropped/ignored
    # otherwise - see memory.md part 35.
    controller = MercController(warm_up_s=7.0)
    try:
        t_start = time.time()
        while time.time() - t_start < args.duration:
            yaw_err, turn_x, turn_y, dist = aim_at_spy(reader, controller, merc_ptr, spy_ptr)

            if abs(yaw_err) > BEHIND_ANGLE_DEG:
                print(f"  flanked (yaw_err={yaw_err:+.0f}) - crouch-spam")
                controller.crouch()
            elif dist <= PANIC_BUBBLE_UNITS:
                print(f"  spy in bubble (dist={dist:.0f}) - panic combo")
                panic_combo(reader, controller, merc_ptr, spy_ptr)
            time.sleep(TICK_S)
    finally:
        controller.stop()
        controller.close()
        reader.close()


if __name__ == "__main__":
    main()
