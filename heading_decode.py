"""
heading_decode.py -- empirically decode the merc's heading encoding at
entity+0x110..0x117, using the now-confirmed-working virtual gamepad
(controller.py) to drive a continuous right-stick turn instead of asking
a human to spin the character.

Background (memory.md "Session 2026-07-30 (part 3)"): +0x110-0x117 was
confirmed to track FACING direction (unchanged during a pure strafe,
changed during a stationary turn), but the encoding was never decoded to
real degrees/radians. All observed raw values across sessions have been
small enough to fit in 16 bits (tens of thousands, not billions) despite
being read as one 32-bit int at +0x114 - suspicious for a "full int32 =
360 degrees" BAM encoding, and suggests +0x110-0x117 might actually be
SEVERAL separate 16-bit fields rather than one 32-bit one. This script
tests that empirically: holds the right stick turning continuously and
samples all four 16-bit slices in the 8-byte window, looking for which
one(s) behave like a wrapping angle (steady per-sample delta, occasional
clean wraparound near the 16-bit boundary).

Does NOT move the merc's position - right stick only (camera/facing),
left stick untouched.
"""
import argparse
import struct
import sys
import time

import ctypes

import vgamepad as vg

from pine_client import connect_auto

_xinput = ctypes.windll.xinput1_4 if hasattr(ctypes.windll, 'xinput1_4') else ctypes.windll.xinput1_3


class _XinputState(ctypes.Structure):
    _fields_ = [('dwPacketNumber', ctypes.c_uint), ('Gamepad', ctypes.c_byte * 12)]


def _connected_xinput_slots():
    out = []
    for i in range(4):
        st = _XinputState()
        if _xinput.XInputGetState(i, ctypes.byref(st)) == 0:
            out.append(i)
    return out

ENTITY_HEADING_BLOCK_OFFSET = 0x110
BLOCK_LEN = 8  # covers +0x110 (secondary), +0x112 (gap), +0x114 (primary lo), +0x116 (primary hi)

FIELD_NAMES = ["secondary(+0x110)", "gap(+0x112)", "primary_lo(+0x114)", "primary_hi(+0x116)"]


def parse_block(raw: bytes):
    """Returns 4 signed 16-bit values from the 8-byte block, LE."""
    return struct.unpack("<4h", raw)


def unwrap_i16_sequence(values):
    """
    Classic phase-unwrap: given a sequence of int16 samples that MAY wrap
    around the 16-bit boundary between consecutive samples, reconstruct a
    continuous (non-wrapped) sequence by always picking the delta with the
    smallest absolute value (mod 65536) at each step. Returns the unwrapped
    sequence (same length, values[0] unchanged) - if this field is a clean
    wrapping angle, the unwrapped sequence should be smoothly
    monotonic (or close to it, allowing for turn-rate jitter).
    """
    out = [values[0]]
    for i in range(1, len(values)):
        raw_delta = values[i] - values[i - 1]
        # candidate deltas: raw, raw-65536, raw+65536 - pick smallest magnitude
        candidates = [raw_delta, raw_delta - 65536, raw_delta + 65536]
        best = min(candidates, key=abs)
        out.append(out[-1] + best)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--merc-ptr", type=lambda s: int(s, 16), required=True,
                     help="Known-live merc entity pointer (hex), THIS SESSION ONLY - "
                          "get it from merc_locator.py --auto-move first.")
    ap.add_argument("--seconds", type=float, default=18.0,
                     help="Total continuous turn duration (default 18s).")
    ap.add_argument("--sample-interval", type=float, default=0.2,
                     help="Seconds between samples while turning (default 0.2s).")
    ap.add_argument("--direction", choices=["left", "right", "up", "down"], default="right")
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")

    addr = args.merc_ptr + ENTITY_HEADING_BLOCK_OFFSET
    raw0 = reader.read_bytes(addr, BLOCK_LEN)
    print(f"Baseline block at 0x{addr:08x}: {raw0.hex()} -> {parse_block(raw0)}")

    gamepad = vg.VX360Gamepad()
    gamepad.reset()
    gamepad.update()
    time.sleep(0.1)
    slots = _connected_xinput_slots()
    print(f"Real XInput slots connected right now: {slots} "
          f"(PCSX2 Pad1 is bound to XInput-0 - this MUST include 0 or nothing below is trustworthy)")
    if 0 not in slots:
        print("WARNING: slot 0 not connected - this run's input will NOT reach PCSX2. Aborting.")
        gamepad.reset()
        gamepad.update()
        reader.close()
        return

    stick = {
        "right": (1.0, 0.0), "left": (-1.0, 0.0),
        "up": (0.0, -1.0), "down": (0.0, 1.0),
    }[args.direction]
    samples = []  # (elapsed_seconds, secondary, gap, primary_lo, primary_hi)
    t_start = time.time()

    try:
        gamepad.right_joystick_float(x_value_float=stick[0], y_value_float=stick[1])
        gamepad.update()
        print(f"Turning {args.direction} continuously for {args.seconds}s, "
              f"sampling every {args.sample_interval}s...")
        while True:
            elapsed = time.time() - t_start
            if elapsed >= args.seconds:
                break
            raw = reader.read_bytes(addr, BLOCK_LEN)
            vals = parse_block(raw)
            samples.append((elapsed, *vals))
            time.sleep(args.sample_interval)
    finally:
        # Belt-and-suspenders zeroing: a prior session's device disconnecting
        # mid-turn left PCSX2 latched on the last nonzero value instead of
        # resetting to neutral. Send the zero multiple times with a short
        # settle before the process (and the virtual device) goes away.
        for _ in range(5):
            gamepad.right_joystick_float(x_value_float=0.0, y_value_float=0.0)
            gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
            gamepad.reset()
            gamepad.update()
            time.sleep(0.1)
        print("Stick explicitly zeroed and held neutral for 0.5s before exit.")

    print(f"\nCollected {len(samples)} samples over {samples[-1][0]:.1f}s\n")

    for field_idx, name in enumerate(FIELD_NAMES):
        series = [s[1 + field_idx] for s in samples]
        unwrapped = unwrap_i16_sequence(series)
        total_delta = unwrapped[-1] - unwrapped[0]
        # crude monotonicity check: fraction of steps moving the "wrong" way
        steps = [unwrapped[i + 1] - unwrapped[i] for i in range(len(unwrapped) - 1)]
        if not steps:
            continue
        sign = 1 if total_delta >= 0 else -1
        wrong_way = sum(1 for d in steps if (d * sign) < 0)
        wraps = sum(1 for i in range(1, len(series))
                    if abs(series[i] - series[i - 1]) > 30000)
        print(f"{name}: raw range [{min(series)}, {max(series)}], "
              f"total unwrapped delta over {args.seconds}s = {total_delta}, "
              f"wraps detected = {wraps}, "
              f"steps moving opposite to net direction = {wrong_way}/{len(steps)}")

    print("\nFull sample table (elapsed, secondary, gap, primary_lo, primary_hi):")
    for row in samples:
        print(f"  {row[0]:6.2f}s  {row[1]:6d}  {row[2]:6d}  {row[3]:6d}  {row[4]:6d}")

    reader.close()


if __name__ == "__main__":
    main()
