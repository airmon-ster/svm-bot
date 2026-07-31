"""
gamepad_reader.py -- read the PHYSICAL Xbox-compatible controller's live
thumbstick state via the Windows XInput API, for recording a human's real
input (not just the resulting position) during record_trajectory.py.

Deliberately separate from controller.py's MercController: that module only
ever WRITES to a virtual pad (via vgamepad/ViGEmBus) for autonomous playback.
This module only READS a real, physically-plugged-in controller - no
vgamepad/ViGEmBus involvement, so a recording session (human playing) and a
playback session (script driving the virtual pad) can never be confused with
each other.

Uses ctypes directly against xinput1_4.dll (falling back to older DLL names)
rather than a third-party package - XInputGetState is a stable, documented
Win32 API, and this project already has XInputGetState precedent
(controller.py's docstring, part 5: used to diagnose which slot the virtual
pad actually landed on, since vgamepad's own get_index() was unreliable).

Usage:
    reader = PhysicalGamepadReader()
    idx = reader.find_connected_index()      # first connected XInput slot, or None
    lx, ly, rx, ry = reader.read_sticks(idx)  # each in [-1.0, 1.0], deadzone-corrected
"""
import ctypes
from ctypes import wintypes

_DLL_NAMES = ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll")

# Standard Xbox-controller deadzone constants (Microsoft-published). Applied per-axis
# independently (simpler than XInput's official per-stick vector-magnitude deadzone) -
# this is capturing human intent for later replay, not doing precision input analysis.
LEFT_THUMB_DEADZONE = 7849
RIGHT_THUMB_DEADZONE = 8689
THUMB_MAX = 32767


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", wintypes.DWORD),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


def _load_xinput():
    last_err = None
    for name in _DLL_NAMES:
        try:
            return ctypes.WinDLL(name)
        except OSError as e:
            last_err = e
    raise RuntimeError(f"Could not load any XInput DLL {_DLL_NAMES}: {last_err}")


def _apply_deadzone(raw, deadzone):
    """Rescales so values just past the deadzone start near 0, not jump straight to
    deadzone/THUMB_MAX - avoids a discontinuity in recorded stick magnitude right at
    the deadzone edge."""
    if abs(raw) < deadzone:
        return 0.0
    sign = 1.0 if raw > 0 else -1.0
    scaled = (abs(raw) - deadzone) / (THUMB_MAX - deadzone)
    return sign * max(0.0, min(1.0, scaled))


class PhysicalGamepadReader:
    """Reads a real, physically-connected XInput controller. Independent of
    controller.py's virtual pad - see module docstring."""

    def __init__(self):
        self._dll = _load_xinput()

    def is_connected(self, user_index):
        state = _XINPUT_STATE()
        result = self._dll.XInputGetState(wintypes.DWORD(user_index), ctypes.byref(state))
        return result == 0

    def find_connected_index(self):
        """Returns the first connected XInput user index (0-3), or None if
        nothing is connected. Recording sessions are assumed single-controller
        (the human playing) - if more than one pad is ever connected at once,
        this just takes the lowest slot; pass an explicit user_index to
        read_sticks() instead if that's ever not correct."""
        for i in range(4):
            if self.is_connected(i):
                return i
        return None

    def read_sticks(self, user_index):
        """Returns (lx, ly, rx, ry), each in [-1.0, 1.0], deadzone-corrected.
        Raises RuntimeError if `user_index` is not currently connected -
        callers should re-resolve via find_connected_index() rather than
        assume a slot stays connected forever (battery death, unplug mid-
        session, etc.)."""
        state = _XINPUT_STATE()
        result = self._dll.XInputGetState(wintypes.DWORD(user_index), ctypes.byref(state))
        if result != 0:
            raise RuntimeError(f"XInput user index {user_index} is not connected (error {result}).")
        pad = state.Gamepad
        lx = _apply_deadzone(pad.sThumbLX, LEFT_THUMB_DEADZONE)
        ly = _apply_deadzone(pad.sThumbLY, LEFT_THUMB_DEADZONE)
        rx = _apply_deadzone(pad.sThumbRX, RIGHT_THUMB_DEADZONE)
        ry = _apply_deadzone(pad.sThumbRY, RIGHT_THUMB_DEADZONE)
        return lx, ly, rx, ry


if __name__ == "__main__":
    # Smoke test: prints live stick values for a few seconds so a human can confirm
    # this is actually reading their physical controller before trusting it in a
    # real recording session.
    import time
    reader = PhysicalGamepadReader()
    idx = reader.find_connected_index()
    if idx is None:
        print("No XInput controller detected. Plug one in and try again.")
    else:
        print(f"Reading physical controller at XInput index {idx} for 5s - move both sticks...")
        t0 = time.time()
        while time.time() - t0 < 5.0:
            lx, ly, rx, ry = reader.read_sticks(idx)
            print(f"  L=({lx:+.2f},{ly:+.2f})  R=({rx:+.2f},{ry:+.2f})")
            time.sleep(0.2)
