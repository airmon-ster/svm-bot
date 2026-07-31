"""
controller.py -- reusable virtual-gamepad input module for the SC:CT merc bot.

Emulates an Xbox 360 controller via `vgamepad` (which talks to the ViGEmBus
kernel driver) and exposes simple movement/camera/button helpers. PCSX2's
Pad1 must be bound to the resulting virtual device for any of this to
actually move the in-game character.

STATUS (2026-07-30): end-to-end movement CONFIRMED WORKING - live-verified
via memory read (real ~400-600 unit position delta) and visual confirmation
by the user. It took several fixes stacked together to get here (see
memory.md "Session 2026-07-30 (part 5..." for the full story):
  1. Physical controller unplugged (removes device-conflict ambiguity).
  2. PCSX2 InputSources: XInput/DInput/SDLRawInput enabled (previously only
     SDL was on).
  3. Pad1 explicitly rebound (via PCSX2's GUI, while the virtual pad was
     live) from `SDL-0/...` to `XInput-0/...`.
  4. `vgamepad`'s own `get_index()` is UNRELIABLE - it reported index 1 for
     this project's virtual pad, but the real XInput API
     (`XInputGetState`, what PCSX2 actually queries) showed it on slot 0.
     Don't trust `get_index()` for diagnosing binding issues - query
     XInputGetState directly instead if this ever needs re-diagnosing.
  5. The left-stick Y sign was inverted from what the ini's `LUp = -LeftY`
     label would naively suggest - see move_forward()'s docstring.

Requirements:
    pip install vgamepad
    ViGEmBus driver installed (https://github.com/nefarius/ViGEmBus/releases)
    -- confirmed present on this machine as of 2026-07-29 (PnP device
    "Nefarius Virtual Gamepad Emulation Bus", class System, status OK).

Coordinate/axis conventions (DualShock2-style, per PCSX2 Pad1 mapping in
PCSX2.ini) - Y sign CORRECTED from empirical testing, see move_forward():
    Left stick  -> movement (LUp/LDown/LLeft/LRight -> +Y/-Y/-X/+X)
    Right stick -> camera/aim
    Cross  (A / FaceSouth) -> MELEE, not jump - CORRECTED 2026-07-31 by the user
                                     after live-watching autonomous stuck-recovery
                                     use this button: it was assumed to be jump
                                     (SC:CT default binding guess, previously
                                     flagged "NOT independently verified") and every
                                     "jump-assisted recovery" in this project's
                                     history (memory.md parts 10/11, movement.md) was
                                     actually melee-assisted the whole time. See
                                     melee()'s docstring - the real jump/escape input
                                     for this game is a quick_turn_180(), not a button.
    Circle (B / FaceEast)  -> crouch/toggle-stance (best-effort guess, NOT verified)
    Square (X / FaceWest)  -> action/interact (best-effort guess, NOT verified)
    Triangle (Y / FaceNorth) -> weapon/gadget select (best-effort guess, NOT verified)
"""

import time

try:
    import vgamepad as vg
except ImportError as e:
    raise ImportError(
        "vgamepad is not installed. Run: pip install vgamepad\n"
        "Also requires the ViGEmBus kernel driver: "
        "https://github.com/nefarius/ViGEmBus/releases"
    ) from e


class MercController:
    """Thin wrapper around a virtual Xbox 360 pad for driving the merc."""

    def __init__(self):
        try:
            self.gamepad = vg.VX360Gamepad()
        except Exception as e:
            raise RuntimeError(
                "Failed to create virtual gamepad. This usually means the "
                "ViGEmBus driver is not installed or not running. Install it "
                "from https://github.com/nefarius/ViGEmBus/releases and "
                "retry."
            ) from e
        self.stop()

    # -- low-level helpers ---------------------------------------------

    def _hold_left_stick(self, x, y, seconds):
        """x, y in [-1.0, 1.0]. Holds for `seconds`, then recenters."""
        self.gamepad.left_joystick_float(x_value_float=x, y_value_float=y)
        self.gamepad.update()
        time.sleep(seconds)
        self.gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
        self.gamepad.update()

    def _hold_right_stick(self, x, y, seconds):
        self.gamepad.right_joystick_float(x_value_float=x, y_value_float=y)
        self.gamepad.update()
        time.sleep(seconds)
        self.gamepad.right_joystick_float(x_value_float=0.0, y_value_float=0.0)
        self.gamepad.update()

    def _tap_button(self, button, hold_seconds=0.1):
        self.gamepad.press_button(button=button)
        self.gamepad.update()
        time.sleep(hold_seconds)
        self.gamepad.release_button(button=button)
        self.gamepad.update()

    # -- movement (left stick) ------------------------------------------

    def move_forward(self, seconds=1.0):
        """
        y = +1.0. CORRECTED 2026-07-30 after live confirmation: the naive
        ini-label mapping (LUp = -LeftY, assumed "-Y = forward") was
        empirically WRONG - a user watching the screen saw y=-1.0 move the
        merc BACKWARD. Swapped based on direct observation, not re-derived
        from PCSX2.ini labels. If this ever looks wrong again, re-verify
        empirically rather than trusting the binding names.
        """
        self._hold_left_stick(0.0, 1.0, seconds)

    def move_backward(self, seconds=1.0):
        self._hold_left_stick(0.0, -1.0, seconds)

    def strafe_left(self, seconds=1.0):
        self._hold_left_stick(-1.0, 0.0, seconds)

    def strafe_right(self, seconds=1.0):
        self._hold_left_stick(1.0, 0.0, seconds)

    def move(self, x, y, seconds=1.0):
        """Raw left-stick move. x/y in [-1.0, 1.0]."""
        self._hold_left_stick(x, y, seconds)

    # -- camera (right stick) --------------------------------------------

    def turn(self, direction, seconds=0.5):
        """direction: 'left' | 'right' | 'up' | 'down'.

        CORRECTED 2026-07-31 (aimlock.py live testing session): the pitch
        (up/down) mapping below was flipped. memory.md part 7 had documented
        y=-1.0 -> look up via heading_decode.py; a live re-check this session
        (pitch_probe.py + direct user visual confirmation: "camera went up")
        found the OPPOSITE - y=+1.0 -> pitch increases -> looks up - under
        this exact code path (right_joystick_float). Whether part 7's
        original measurement was itself wrong, or some camera-invert setting
        changed between sessions, is unresolved - what matters is this
        mapping is now re-verified live and should be trusted over the old
        note. Left/right (yaw) was cross-checked against the same live run
        and still matches its own long-confirmed convention - only pitch was
        wrong."""
        vec = {
            "left": (-1.0, 0.0),
            "right": (1.0, 0.0),
            "up": (0.0, 1.0),
            "down": (0.0, -1.0),
        }
        if direction not in vec:
            raise ValueError(f"direction must be one of {list(vec)}")
        x, y = vec[direction]
        self._hold_right_stick(x, y, seconds)

    def set_move_and_turn(self, forward, turn_x):
        """
        Persistent-hold variant: sets left-stick forward/back (`forward` in
        [-1, 1], same sign convention as move_forward/move_backward) AND
        right-stick horizontal (`turn_x` in [-1, 1], same convention as
        turn()), then returns immediately - NO sleep, NO recenter. The
        caller (path_follower.py's goto_continuous/goto_pure_pursuit tick
        loop) is responsible for calling stop() when it's done steering
        (arrival, timeout, or handing off to a discrete recovery maneuver).

        REPLACED the original move_and_turn() (2026-07-30 path-following
        session), which held for a fixed `seconds` burst and then
        recentered BOTH sticks to zero before returning. Calling that once
        per ~0.35s tick meant the stick was genuinely going
        deflected -> zero -> deflected -> zero every cycle - visible
        in-game as jerky on/off stick jitter (reported live by the user
        watching the screen). This version holds continuously across
        ticks; the tick loop just updates the deflection values, so the
        stick never lets go until the caller explicitly stops it.
        """
        self.gamepad.left_joystick_float(x_value_float=0.0, y_value_float=forward)
        self.gamepad.right_joystick_float(x_value_float=turn_x, y_value_float=0.0)
        self.gamepad.update()

    def set_move_strafe_turn(self, forward, strafe, turn_x):
        """
        Persistent-hold, like set_move_and_turn, but also drives left-stick
        X (`strafe`, same sign convention as strafe_left/strafe_right - see
        those docstrings) alongside forward/back and camera turn. Added
        2026-07-30 (graph-hop navigation round) after the user watched a
        goto_continuous run and reported it looked bad: with only
        set_move_and_turn available, EVERY course correction - including
        tiny ones between closely-spaced graph nodes - was expressed purely
        as a camera turn, so the screen was constantly whipping left/right
        while the left stick only ever pushed straight forward. Since
        strafing was already confirmed working (controller.py's
        strafe_right, movement.md), the fix is to reach for it: move
        toward a target using forward+strafe composed from the CURRENT
        heading, and reserve camera turning for when the target is far
        enough off-axis that strafing alone can't reasonably cover it
        (see path_follower.py's goto_continuous for the actual angle
        decomposition/threshold).
        """
        self.gamepad.left_joystick_float(x_value_float=strafe, y_value_float=forward)
        self.gamepad.right_joystick_float(x_value_float=turn_x, y_value_float=0.0)
        self.gamepad.update()

    def set_move_strafe_look(self, forward, strafe, turn_x, turn_y):
        """
        Persistent-hold, like set_move_strafe_turn, but also drives right-stick
        Y (`turn_y`) for pitch/up-down aim - no other persistent-hold method
        exposes this axis today, only the fixed-duration turn(direction,
        seconds) does. Added for aimlock.py's camera-lock (bearing/pitch to a
        tracked target), which needs full right-stick control every tick
        rather than a one-shot timed burst.

        turn_y sign convention: same as turn()'s "up": (0.0, +1.0) - i.e.
        y=+1.0 increases pitch (looks up), y=-1.0 decreases it (looks down).
        CORRECTED 2026-07-31: originally documented here as the opposite
        (matching memory.md part 7's y=-1.0=up finding) until a live
        aimlock.py test this session, cross-checked with direct user visual
        confirmation, found part 7's mapping was backwards under this exact
        code path - see turn()'s docstring for the full story.
        """
        self.gamepad.left_joystick_float(x_value_float=strafe, y_value_float=forward)
        self.gamepad.right_joystick_float(x_value_float=turn_x, y_value_float=turn_y)
        self.gamepad.update()

    # -- buttons (best-effort SC:CT bindings, unverified -- see docstring) --

    def melee(self):
        """Cross/A - CORRECTED 2026-07-31: this button is melee, not jump (see
        module docstring). Was called `jump()` and used for stuck-recovery
        throughout this project's history under that wrong assumption -
        renamed so the name matches what it actually does. Not currently used
        for stuck-recovery anywhere (see quick_turn_180() for the real escape
        maneuver) - kept in case melee itself is ever separately useful."""
        self._tap_button(vg.XUSB_BUTTON.XUSB_GAMEPAD_A)

    def quick_turn_180(self, tap_s=0.02, gap_s=0.05):
        """Double-tap the left stick fully left, quickly, from center -
        triggers the game's quick-180-turn maneuver (per the user, live,
        2026-07-31, after watching autonomous stuck-recovery use the WRONG
        button - see module docstring). This is the real "get me out of here"
        input for this game, not a jump/melee button. Caller is responsible
        for following up with a forward hold to actually walk away - this
        method only performs the turn.

        Timing confirmed live by the user watching the screen with these
        defaults (tap_s=0.02, gap_s=0.05) - an initial agent-side attempt at
        this same timing measured zero yaw change via memory read
        immediately afterward and was wrongly treated as "didn't work," but
        the user confirmed visually that the turn DID happen - there is
        apparently a lag between the input and the position/yaw fields
        updating in memory (or the turn animation itself takes a moment to
        complete) that a quick same-tick read doesn't account for. **Any
        caller that wants to verify this landed should wait a bit (a few
        hundred ms at least) before reading yaw, not check immediately.**
        Other timings tried live (0.08/0.02, 0.05/0.15) produced partial
        turns (~85-90 degrees, not a clean 180) - this specific timing is
        the one the user confirmed actually visually worked, not just
        "produced some yaw change."""
        self.gamepad.left_joystick_float(x_value_float=-1.0, y_value_float=0.0)
        self.gamepad.update()
        time.sleep(tap_s)
        self.gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
        self.gamepad.update()
        time.sleep(gap_s)
        self.gamepad.left_joystick_float(x_value_float=-1.0, y_value_float=0.0)
        self.gamepad.update()
        time.sleep(tap_s)
        self.gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
        self.gamepad.update()

    def crouch(self):
        self._tap_button(vg.XUSB_BUTTON.XUSB_GAMEPAD_B)

    def action(self):
        self._tap_button(vg.XUSB_BUTTON.XUSB_GAMEPAD_X)

    def gadget(self):
        self._tap_button(vg.XUSB_BUTTON.XUSB_GAMEPAD_Y)

    # -- misc -------------------------------------------------------------

    def stop(self):
        """Recenter both sticks and release all buttons."""
        self.gamepad.reset()
        self.gamepad.update()

    def close(self):
        self.stop()


if __name__ == "__main__":
    # Minimal smoke test: creates the virtual pad, nudges forward briefly.
    # Only run this manually with PCSX2 focused/running and Pad1 bound to
    # the virtual device -- it WILL move the character if wired up correctly.
    c = MercController()
    print("Virtual gamepad created. Sending 1s forward nudge in 2s...")
    time.sleep(2)
    c.move_forward(1.0)
    print("Done.")
