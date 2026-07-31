# Movement & Control Reference

Consolidated reference for driving the merc via the virtual gamepad - current
best-known facts, not a chronological log (see memory.md for session-by-session
narrative). Extracted and consolidated from memory.md parts 1-14
(2026-07-29/2026-07-30 sessions) during a 2026-07-31 cleanup pass. Re-verify
empirically before trusting any of this if the game build, controller setup, or
PCSX2 version changes - this project's own repeated experience is that sign
conventions and calibration numbers look obvious right up until they're tested
live and turn out backwards or off.

---

## Virtual gamepad setup (`controller.py`)

- **ViGEmBus** (the kernel driver `vgamepad` talks to) was already installed on
  this machine - confirmed via `Get-PnpDevice` (`Nefarius Virtual Gamepad
  Emulation Bus`, class System, status OK). No install needed unless setting up
  a new machine.
- **`vgamepad`'s own `get_index()` is UNRELIABLE** for figuring out which real
  XInput slot PCSX2 will actually see - it reported slot 1 in one session while
  the real XInput API (`XInputGetState`, queried directly via `ctypes` against
  `xinput1_4.dll`) showed the device on slot 0. **Always query `XInputGetState`
  directly if a binding issue needs diagnosing - never trust `get_index()`.**
  Slot also reads "empty" immediately after device creation, before the first
  real `update()` with actual stick data - a `reset()`+`update()` in quick
  succession is enough to register it.
- **A freshly-created device is not guaranteed to land on the same XInput slot
  every run.** Any long-running/one-off automation script should verify its
  device is actually on the expected slot (via `XInputGetState`) right after
  creation and abort with a clear warning if not, rather than silently
  collecting meaningless all-flat input.

### PCSX2 binding requirements (what actually made movement work)
Several fixes had to be stacked together before the virtual pad reached the
game at all (memory.md part 5 - can't fully isolate which were strictly
necessary vs. incidental since they happened together):
1. **Physical controller unplugged** - removes any device-conflict ambiguity.
   Confirmed at the OS level via `Get-PnpDevice -PresentOnly` (no Xbox-VID
   device present once unplugged).
2. **PCSX2 fully restarted** with the game freshly relaunched, after the input
   source/binding changes below - a live SDL/XInput device list is typically
   built once at process/subsystem startup, so a virtual pad created after
   PCSX2 already started may never be seen without a restart.
3. **PCSX2 `[InputSources]`** changed from SDL-only to `SDL = true, XInput =
   true, DInput = true, SDLRawInput = true` (all enabled) - done live in
   Settings; did NOT require a further restart to take effect once already
   restarted per step 2.
4. **`[Pad1]` explicitly rebound from `SDL-0/...` to `XInput-0/...`** for every
   control, done via PCSX2's Settings > Controllers > Port 1 GUI while the
   virtual pad was live (confirmed via a `PCSX2.ini` diff: `LUp =
   XInput-0/-LeftY` etc., every control switched from `SDL-0` to `XInput-0`).

**Gotcha: disconnecting a virtual pad mid-input leaves PCSX2 stuck on the last
value.** PCSX2 does NOT reset to neutral when the virtual device disconnects -
it keeps acting on the last input it received (confirmed live: an interrupted
script left the merc spinning, requiring the user to grab the physical
controller to counter-steer). **Any script that holds stick deflection must
explicitly re-zero both sticks and call `reset()`+`update()` before exiting**
- never rely on device teardown alone to neutral out input. This project's
practice since: always call `controller.stop()` (possibly more than once) both
in a `finally` block and defensively after any hard-killed/background process.

---

## Sign conventions (all empirically confirmed, not derived from PCSX2.ini labels)

**The ini's naive label reading is not trustworthy - every convention below was
corrected or confirmed by watching the actual game, not by reading the binding
name.**

- **`move_forward` = left stick `y = +1.0`.** The ini's `LUp = -LeftY` label
  naively suggests `-Y = forward`; this was tried first and was **empirically
  wrong** (live-tested: `y=-1.0` moved the merc backward, confirmed by the user
  watching the screen). Swapped based on direct observation.
- **`strafe_right` = left stick `x = +1.0`.** Confirmed correct as originally
  coded ("moved to my right"). `strafe_left` (`x=-1.0`) was never
  independently re-tested - presumed correct by symmetry, not directly
  confirmed the same rigorous way.
- **`strafe_right` moves in world direction `yaw + 90 degrees`** (verified by
  comparing a real position delta from a `strafe_right` burst against the
  merc's recorded yaw: displacement bearing 17.2 deg vs. predicted `yaw+90` =
  14.5 deg, close enough to confirm the relationship). This is what makes the
  `forward = cos(err), strafe = sin(err)` steering decomposition below correct.
- **World-to-yaw convention: `desired_yaw_deg = atan2(dy, dx)`** (dx = target_x
  - current_x, dy = target_y - current_y), **standard math atan2(y, x), zero
  sign flips, zero axis swap.** Confirmed offline against 716 real recorded
  movement steps across all 8 possible sign/axis-order conventions - this one
  won by a wide margin (mean abs error 24.4 deg vs. >70 deg for every other
  candidate). The residual ~24 deg error is expected slop (strafing,
  backpedaling, mid-step turning, sample-interval turn lag), not miscalibration.
- **Steering decomposition** (used by every continuous-correction strategy this
  project has built): given `err` = signed angle from current facing to the
  desired bearing (wrapped to (-180, 180]), `forward = cos(err_rad)`,
  `strafe = sin(err_rad)`. At `err=0` this is pure forward; at `err=+-90` pure
  strafe. A camera/turn component is layered on top (see below) for angles
  strafing alone can't reasonably cover.
- **`turn()` (right stick, positive = right):** confirmed via the yaw-encoding
  decode work (below) - positive raw yaw change = turning right, matches
  pushing the right stick right.
- **Button bindings remain best-effort guesses, only `jump` (Cross) has ever
  been used/relied on in practice:** Circle=crouch, Square=action,
  Triangle=gadget were never independently verified.

---

## Turn rate and forward speed (measured, noisy, treat as estimates)

- **Turn rate: ~148 deg/s for short (<1s) bursts** (measured via 5 repeated
  1.0s holds: first came back low at 99.6 deg/s - likely a ramp-up artifact -
  the next four were tightly consistent at 147.9-148.2 deg/s).
- **A separate measurement (continuous, phase-unwrapped sampling during a full
  slow rotation) got ~220 deg/s** - this discrepancy with the ~148 deg/s figure
  above was never reconciled. Possible explanations noted at the time:
  context-dependent turn rate (e.g. camera-only-turn vs. turning-while-moving),
  or different measurement rigor between the two sessions. **Not resolved -
  flag if precise turn timing ever becomes load-bearing.**
- **Gotcha: a naive before/after yaw-diff is only trustworthy for a hold
  staying under ~150-160 degrees of real rotation.** At ~148 deg/s, a 3-second
  hold covers ~444 degrees - more than a full revolution - and a naive
  shortest-path diff can't tell "+270 the long way" from "-90 the short way"
  (one measurement session got a nonsensical NEGATIVE rate this way). Either
  keep holds short and unambiguous, or sample continuously and phase-unwrap.
  This project's closed-loop turn helpers (`turn_to()`-style functions, used in
  every strategy since) sidestep this entirely by using short bursts (capped
  well under the ambiguous zone) and re-measuring between each, rather than
  trusting one long open-loop turn computed from a fixed deg/s constant.
- **Forward speed: ~272-338 units/s**, measured via 1s/2s full-forward holds -
  noisy, used only as a rough estimate for stuck-detection thresholds and
  rough timing, never for precise movement.

---

## Stuck detection & recovery (the pattern reused across every driving strategy)

Two independent checks, both needed - this project found the single-tick
check alone has a real blind spot, and built the rolling-window check
specifically to close it:

1. **Single-tick check**: near-zero position delta in ONE tick despite a
   forward hold that should have produced much more movement. Cheap, fires
   immediately, but has a known blind spot: "wall-hugging jitter" (small
   back-and-forth or sliding-along-a-wall movement) can clear this threshold
   on every individual tick while producing ~zero NET progress over many
   ticks in a row - this silently ate two full timeout budgets in one real
   test before the rolling-window check below was added.
2. **Rolling-window progress check**: tracks (timestamp, distance-to-target)
   pairs over a trailing window (this project settled on ~3.0s of real
   wall-clock time, trimmed by TIME not by a fixed sample count since tick
   duration varies); flags stalled if distance hasn't shrunk by more than a
   minimum threshold (this project used ~40 units) over that window. Given a
   grace period right after every reset (so a fresh target or fresh recovery
   attempt isn't immediately re-flagged before it's had a chance to work).

**Two-tier recovery escalation**, validated live:
- Tier 1 (first 1-2 stuck events in the same episode): plain backup + turn.
  Resolved essentially all ordinary wall-hugging/jitter stalls on its own in
  full-trajectory testing.
- Tier 2 (same episode persists): backup + a stronger escape maneuver +
  forward, for a genuine geometry wedge that plain backup+turn could not
  clear even after a full timeout's worth of attempts.
  **CORRECTION (2026-07-31):** every session up to this point called this
  escalation "jump-assisted" and attributed its success to
  `controller.py`'s Cross-button method - the user watched it live and
  identified that button as **melee, not jump** (SC:CT's default binding was
  guessed wrong from the start, and never independently verified until now -
  see `controller.py`'s module docstring). So the "jump-assisted recovery"
  that resolved a real stuck wedge in earlier live testing was actually
  **melee-assisted** - whether the melee animation's root motion was what
  broke the wedge, or it was really the surrounding backup/turn/forward doing
  the work and melee was incidental, was never isolated. **The real escape
  input for this game, per the user directly: double-tap the left stick
  fully left, quickly, from center (`controller.quick_turn_180()`) - a
  quick-180-turn maneuver, not a button at all** - followed by a forward
  hold to walk away. Not yet re-validated live with the same rigor the old
  (wrongly-attributed) version had - re-confirm before fully trusting it.
- **"Same episode" must be tracked by comparing distance-to-target across
  consecutive recovery attempts (has real progress been made since the last
  attempt?), NOT by a per-tick "currently stuck" signal.** An earlier version
  used the per-tick signal and a live test caught it never escalating at all -
  the rolling-window check has a mandatory grace period after every reset
  during which it always reports "not stalled" by design, and those
  grace-period ticks were being misread as "recovered," resetting the episode
  counter before it could ever reach the escalation threshold.
- Not too eager to escalate: escalate only after the cheap maneuver has
  demonstrably failed at least once against this specific stuck episode, not
  on the very first stuck tick.

**A related, more architectural failure mode** (not a stuck-recovery problem,
a routing one): a graph/navmesh edge only ever proves that SOME path was
walked between two points at some point (possibly curved, possibly only
walkable from one approach angle) - it does NOT prove a straight-line chord
between the two points is walkable. Driving always aims in a straight line, so
a curved real connection can produce an undrivable chord that no amount of
stuck-recovery can walk through. This has bitten this project's routing/driving
layer at least twice (archived graph-based driving, and again in the current
navmesh+A*-based `roam.py`) and needs the SAME fix each time: replan from the
live position before every hop, and blacklist the specific edge that failed
(persistently, if the same edge might be encountered again later) so the next
replan routes around it instead of retrying the identical doomed path.

---

## Movement primitive design notes

- **Continuous/persistent-hold primitives, not fixed-duration bursts, for any
  strategy that corrects every tick.** An early version held a stick
  deflection for one tick then recentered to zero before the next tick's call
  - reported live as visibly jerky "on/off stick jitter." Fixed by holding
  deflection continuously across ticks (the caller updates deflection values
  without ever releasing the stick, and only calls a `stop()`-equivalent at
  arrival/timeout/handoff to a discrete recovery maneuver).
- **Strafe+forward decomposition beats camera-only steering** for frequent
  small corrections. An earlier design expressed every course correction as a
  right-stick camera turn (left stick only ever pushed straight forward) -
  reported live as constant camera whipping. Fixed by decomposing into
  forward+strafe relative to current heading (see the steering decomposition
  above), reserving camera turning for when the target is far enough off-axis
  that strafing alone can't reasonably cover it (a hard on/off gate at a fixed
  angle threshold was tried first and failed live - near-perpendicular targets
  got both near-zero forward AND zero turn under a hard gate, so nothing
  pulled the merc out of that regime; a soft, ALWAYS-ON proportional turn gain
  fixed it, letting the camera continuously drift back toward the target
  bearing without the whipping that motivated switching to strafing in the
  first place).
