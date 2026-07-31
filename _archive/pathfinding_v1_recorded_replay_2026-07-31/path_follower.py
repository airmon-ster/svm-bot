"""
path_follower.py -- drive the merc autonomously along a sequence of (x, y)
waypoints derived from a recorded human trajectory (record_trajectory.py's
CSV output), using merc_locator.py for live position/yaw reads and
controller.py's virtual gamepad for movement.

Built + experimentally compared 2026-07-30 (path-following session). See
memory.md for the full writeup of what was tried and the results - this
docstring covers the pieces that shipped.

=== atan2 -> game-yaw calibration (CONFIRMED, offline, from recorded data) ===
Worked out by comparing consecutive-sample position deltas against the
recorded yaw in maps/Station/session_20260730T194238Z.csv (716 usable
steps, >=15 units each) across all 8 sign/axis-order atan2 conventions.
Winner, by a wide margin (mean abs error 24.4 deg / median 16.1 deg /
54% of steps within 20 deg; every other convention's mean error was
>70 deg):

    desired_yaw_deg = degrees(atan2(dy, dx))      # dx = tx-x, dy = ty-y

i.e. this game's yaw uses the SAME axis convention as standard math
atan2(y, x) - no sign flip, no axis swap, no offset. The ~24 deg mean
residual is expected, not a calibration error: real recorded movement
includes strafing, backpedaling, and mid-step turning that the
straight-line facing-vs-movement assumption doesn't capture, plus up to
one full 0.25s sample interval of turn lag. Re-run
`calibrate_yaw` logic against a new recording if this ever needs
re-verification (see git history / scratch script used this session -
not checked into the repo, trivial to recreate: bucket consecutive-sample
steps by candidate atan2 form, compare against recorded yaw, take the
argmin of mean circular error).

=== Turn rate calibration (measured live this session, ⚠ context-dependent) ===
Live-measured via controller.py's turn("right", ...) against the merc
entity, reading yaw before/after each hold:
  - Three back-to-back holds of DIFFERENT durations (0.5s/1.0s/2.0s) gave
    wildly inconsistent rates: 29.1 / 152.0 / 19.5 deg/s. Looked like noise
    at first.
  - Five repeated 1.0s holds (same duration, so no wraparound-length
    ambiguity - see next paragraph) told the real story: the FIRST hold
    measured 99.6 deg/s (likely a ramp-up-from-rest artifact), the next
    FOUR were tightly consistent: 147.9, 148.2, 148.2, 148.1 deg/s.
    **Steady-state estimate this session: ~148 deg/s.**
  - A single sustained 3.0s continuous hold (no stop/restart) then measured
    a NEGATIVE apparent rate (-29.8 deg/s) using the same before/after
    diff method - this is very likely a measurement artifact, not a real
    reversal: at ~148 deg/s, 3s of turning covers ~444 degrees, MORE than
    one full revolution, and a naive shortest-path before/after diff
    cannot distinguish "+270 deg the long way" from "-90 deg the short
    way" without continuous sampling to count wraps (exactly the technique
    heading_decode.py used in memory.md part 7 to get its ~220 deg/s
    figure the rigorous way). **Lesson: never trust a before/after yaw
    diff for a hold that might exceed ~150-160 degrees of real rotation -
    either keep holds short enough to stay unambiguous, or sample
    continuously and phase-unwrap like heading_decode.py does.**
  - This module's turn_to() only ever issues bursts capped at
    MAX_TURN_BURST_S (see below), specifically to stay inside the safe,
    unambiguous zone and re-measure between bursts rather than trusting
    one long open-loop turn computed from a fixed deg/s constant.

=== Stuck detection - rolling-window fix (2026-07-30, part 10) ===
The original `_is_stuck()` (still present, see its docstring) only ever
compared ONE tick's before/after position delta against a threshold. Part
9 found a real blind spot in this: it logged ZERO stuck events during a
sparse-spacing run where two waypoints each burned their full 25s timeout
making no real progress. The leading theory - "wall-hugging jitter" - is
that a per-tick delta can look nonzero (small back-and-forth, or sliding
along an obstacle surface) while net progress toward the actual target
stays near zero over many consecutive ticks, so no single tick ever trips
a same-tick threshold.

Fix: `_progress_stalled()` tracks (timestamp, distance-to-current-target)
pairs across a whole goto_* attempt and fires if distance hasn't shrunk by
more than STUCK_MIN_PROGRESS_UNITS over the trailing STUCK_WINDOW_S
seconds, regardless of what any individual tick's raw position delta
looked like. Both checks now run every tick (`_is_stuck() or
_progress_stalled(...)`) - the old one stays as a cheap, immediate signal
for a genuine full wall block (useful because it can fire before the
window even fills), the new one is what actually catches the jitter case.
See the constants' own comments for why STUCK_WINDOW_S=3.0 and
STUCK_MIN_PROGRESS_UNITS=40.0 were chosen, and `_progress_stalled()`'s
docstring for the windowing implementation detail (why it doesn't just
truncate to "the last N samples").

=== Jump-assisted stuck recovery (2026-07-30, part 11) ===
Part 10's pure-pursuit test hit a genuine geometry wedge that the plain
`_unstick()` (back up, turn) could not clear - it kept re-triggering for
the entire 60s per-waypoint timeout with no progress. A manual recovery
script (back up, `controller.jump()`, turn, walk forward) freed the merc
in a single attempt. `_unstick()` now escalates to that exact sequence
once the SAME stuck episode survives `UNSTICK_ESCALATE_AFTER` (2)
consecutive calls without measured real progress in between; earlier
attempts still use the cheap plain maneuver, which part 10's
full-trajectory run showed resolves ordinary wall-hugging jitter 9/9 times
on its own.

"Same episode" is tracked by comparing distance-to-target across
consecutive `_unstick()` calls (`_dist_at_last_unstick`), NOT by a
per-tick "not currently flagged stuck" signal - an earlier version of this
tried the latter and a live batch run caught it never escalating at all
(two waypoints each burned 5 straight `_unstick()` calls, 0 jump-
escalated): `_progress_stalled()` deliberately returns False for a grace
period right after every window reset (see its docstring), and those
silent grace-period ticks were being misread as "healthy," resetting the
counter before it could ever reach 2. See UNSTICK_ESCALATE_AFTER's own
comment and `_unstick()`'s docstring for the full reasoning, and
memory.md part 11 for the live validation results (bug found and fixed).

=== Recorded-input replay (2026-07-31, part 15) ===
Every strategy above derives the right stick (aim/camera) purely from a
live position-vs-target heading error - none of them can reproduce a
moment where the human aimed somewhere that wasn't just "facing the next
waypoint" (e.g. looking down a side corridor while still walking forward).
`goto_replay()` takes a different approach entirely: instead of computing
steering, it plays back the human's ACTUAL recorded stick input (both
left/movement and right/aim, captured by record_trajectory.py via
gamepad_reader.py's PhysicalGamepadReader) through controller.py's new
set_raw_sticks(), advancing through the recording on a 1:1 wall-clock
schedule matched to the recording's own elapsed_s timeline. This
reproduces the recorded point of aim exactly (mirroring, not deriving) at
the cost of being entirely open-loop with respect to position during
normal playback - there is no course-correction toward "the target" the
way every other strategy has, because there IS no target, just a stick
trace.

The existing rolling-window stuck check + two-tier jump-escalated
recovery (parts 10-11) still runs underneath as a safety net, checked
against the recording's FINAL (x,y) only - same reasoning as
goto_pure_pursuit: the "current recorded position" a naive check might
compare against is itself constantly advancing, which would make a
progress check meaningless. If the safety net fires, playback pauses for
the recovery maneuver, then resumes from wherever the wall clock has
moved the playback index to by the time it's done - the paused seconds
are effectively skipped in the recording, not replayed at reduced speed.
Not yet tuned; see memory.md part 15 for open follow-ups (not yet
live-tested at all as of this writing, including the sign-convention
assumption documented in controller.py's set_raw_sticks()).
"""
import csv
import math
import time

from pine_client import connect_auto
from merc_locator import ENTITY_POS_OFFSET, read_orientation_degrees

# ============================================================
# Calibration constants - this session's measurements, re-verify if this
# ever looks wrong (see module docstring for how each was derived).
# ============================================================
TURN_RATE_DEG_PER_S = 148.0
MAX_TURN_BURST_S = 0.8          # keeps a single burst's rotation well under
                                 # 148*0.8=118 deg, safely inside the
                                 # before/after-diff-safe zone documented above
FORWARD_SPEED_UNITS_PER_S = 300.0  # measured 272.2 and 338.4 units/s across
                                    # two live 1s/2s forward holds - noisy,
                                    # treat as a rough estimate, not exact

DEFAULT_ARRIVAL_TOL = 80.0      # units - "close enough" to a waypoint
DEFAULT_STUCK_DELTA = 15.0      # units - less movement than this despite a
                                 # forward hold = probably wall-blocked (see
                                 # _is_stuck() - this is the FAST/single-tick
                                 # check; it has a known blind spot, see
                                 # STUCK_WINDOW_S/STUCK_MIN_PROGRESS_UNITS below)

# Rolling-window "net progress toward target" stuck check - added part 10
# (2026-07-30) to fix the single-tick blind spot documented in the module
# docstring and memory.md part 9 ("wall-hugging jitter").
STUCK_WINDOW_S = 3.0            # How much trailing wall-clock time the progress
                                 # check looks back over. At the continuous
                                 # strategy's 0.35s tick (~0.38s per loop
                                 # iteration incl. the read-pose overhead), that's
                                 # roughly 8 ticks - enough for small per-tick
                                 # back-and-forth jitter to average out, while still
                                 # short enough to get several independent
                                 # stuck/recover attempts inside a single 25s
                                 # max_time budget (a longer window would mean
                                 # fewer, slower recovery cycles per waypoint).
STUCK_MIN_PROGRESS_UNITS = 40.0 # units - if distance-to-target hasn't shrunk by at
                                 # least this much over STUCK_WINDOW_S, treat it as
                                 # stalled even though no single tick looked stuck.
                                 # Deliberately low relative to unobstructed travel
                                 # (FORWARD_SPEED_UNITS_PER_S * STUCK_WINDOW_S =
                                 # ~900 units/3s at full speed, and even a merc
                                 # that's mostly turning rather than walking should
                                 # still close more than 40 units in 3s once roughly
                                 # facing the target) - this is meant to catch "truly
                                 # not going anywhere," not to nag about normal
                                 # imperfect approach lines, so false positives on a
                                 # healthy run should be rare.

# Jump-assisted recovery escalation - added part 11 (2026-07-30), closing the
# gap part 10 diagnosed but ran out of time to fix: a plain backup+turn
# _unstick() left the merc frozen for the rest of a 60s timeout against a
# genuine geometry wedge, while a manual backup+jump()+turn+forward sequence
# freed it in one try. See _unstick()'s docstring for the full escalation
# design.
# Graph-replay edge blacklisting threshold (part 16) - a hop is only blacklisted if it
# made LESS than this much real progress toward its target, not merely for missing
# arrival_tol. Edges in a stick-annotated graph are naturally short (roughly
# cluster_radius, ~100-300 units for typical settings) and replay-mode hops are
# open-loop bursts with no mid-hop self-correction, so overshooting/undershooting the
# strict 80-unit arrival_tol by a hundred-plus units after closing most of the gap is
# normal, not a sign the edge is bad - using r["ok"] as the blacklist trigger burned
# through 3 blacklisted edges in 4 live hops and ran the route out of options entirely
# (memory.md part 16). 30.0 is deliberately lower than STUCK_MIN_PROGRESS_UNITS (40.0,
# a per-tick rolling-window check over several seconds) since this is a one-shot
# judgment over a much shorter, single open-loop hop.
MIN_HOP_PROGRESS_UNITS = 30.0

UNSTICK_ESCALATE_AFTER = 2      # consecutive _unstick() calls against the SAME
                                 # stuck episode (no healthy tick in between)
                                 # before switching from backup+turn to
                                 # backup+jump+turn+forward. Not 1: part 10's
                                 # full-trajectory run hit 9 real stuck events
                                 # and plain backup+turn alone resolved every
                                 # one of them, so jumping on the very first
                                 # stuck tick would add jump's own risks
                                 # (launching off a ledge, into a hazard,
                                 # interrupting the walk cycle) for cases the
                                 # cheap maneuver already handles fine. Not
                                 # higher than 2: the wedge case that motivated
                                 # this kept re-triggering _unstick() with
                                 # backup+turn alone for the entire 60s
                                 # timeout with no sign it would ever work -
                                 # there's no evidence a 3rd or 4th plain
                                 # attempt does better than the 1st, so
                                 # escalating after just one confirmed failure
                                 # wastes the least amount of max_time before
                                 # trying the maneuver actually known to work.


def desired_yaw_deg(cur_x, cur_y, tgt_x, tgt_y):
    """CONFIRMED convention (see module docstring): atan2(dy, dx), no flips."""
    return math.degrees(math.atan2(tgt_y - cur_y, tgt_x - cur_x))


def yaw_error(desired, current):
    """Shortest signed angular gap, desired - current, wrapped to (-180, 180]."""
    d = desired - current
    while d > 180:
        d -= 360
    while d <= -180:
        d += 360
    return d


# ============================================================
# Step 1: down-sample a recorded CSV trajectory into waypoints
# ============================================================

def load_csv_trajectory(path):
    """Returns a list of (x, y, z) tuples, one per recorded sample, in order."""
    pts = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            pts.append((float(row["x"]), float(row["y"]), float(row["z"])))
    return pts


def downsample_by_distance(points, min_spacing):
    """Keep a point every >=min_spacing units of straight-line travel from
    the last KEPT point (not the last raw sample - this is deliberately
    cumulative-since-kept, not cumulative-since-start, so it doesn't drift
    away from the actual path on a long, winding recording)."""
    if not points:
        return []
    out = [points[0]]
    for p in points[1:]:
        last = out[-1]
        if math.hypot(p[0] - last[0], p[1] - last[1]) >= min_spacing:
            out.append(p)
    if out[-1] != points[-1]:
        out.append(points[-1])
    return out


def downsample_by_angle(points, angle_threshold_deg=20.0, pre_spacing=30.0):
    """
    Distance pre-filter (pre_spacing, small) to kill near-duplicate-sample
    noise, THEN keep only points where the path's direction changes by
    more than angle_threshold_deg (a corner/turn) - straight stretches
    between corners collapse to just their endpoints. Complements
    downsample_by_distance: distance-based keeps spacing uniform (good for
    "faithfully retrace the recorded path" and frequent recheck points on
    long straight walks); angle-based keeps corners crisp with very few
    points on straightaways (good for "take the direct/sparse route,
    cutting corners between recorded points" - see module docstring's
    strategy-comparison note on why sparse spacing risks cutting through
    unwalked/possibly-unwalkable space).
    """
    pre = downsample_by_distance(points, pre_spacing)
    if len(pre) < 3:
        return pre
    out = [pre[0]]
    for i in range(1, len(pre) - 1):
        a, b, c = out[-1], pre[i], pre[i + 1]
        ang1 = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
        ang2 = math.degrees(math.atan2(c[1] - b[1], c[0] - b[0]))
        if abs(yaw_error(ang2, ang1)) >= angle_threshold_deg:
            out.append(b)
    out.append(pre[-1])
    return out


def load_recorded_input(path):
    """Loads a stick-enabled recording (record_trajectory.py's extended CSV
    format: elapsed_s,x,y,z,yaw_deg,pitch_deg,lstick_x,lstick_y,rstick_x,
    rstick_y). Returns a list of dicts (keys t/x/y/z/yaw/lx/ly/rx/ry), sorted
    by elapsed_s ascending and re-based so the first usable row's t is 0.0 -
    goto_replay's wall-clock playback schedule is relative to this list, not
    to the CSV's original elapsed_s values.

    Requires BOTH stick data and yaw_deg to be present on a row (skips rows
    missing either) - yaw is needed to re-orient the merc to the recording's
    original facing before replaying a segment (see
    WaypointGraph.add_trajectory_with_input / PathFollower.goto_edge_replay's
    docstrings, memory.md part 16): the left stick's forward/strafe is
    relative to CURRENT facing, so replaying the exact recorded deflections
    only reproduces the same world-space movement if playback starts at
    roughly the same yaw the recording had at that moment - otherwise
    "forward" pushes toward a different world direction entirely. The very
    first few disambiguation-phase rows of a fresh recording have sticks but
    no yaw yet (identity not confirmed) and are naturally excluded by this.

    Raises ValueError if the CSV predates stick capture (missing columns) or
    has no rows with real (non-blank) stick+yaw data - goto_replay has
    nothing to play back without it. Rows with blank values (capture
    unavailable for that one tick, e.g. a momentary controller drop) are
    skipped rather than treated as zero/neutral input, since a silent
    neutral-stick gap would read back as "the human let go of both sticks,"
    which usually isn't what actually happened.
    """
    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or "lstick_x" not in reader.fieldnames:
            raise ValueError(
                f"{path} has no stick-input columns (lstick_x/lstick_y/rstick_x/rstick_y) - "
                f"it predates stick capture (see record_trajectory.py) or was recorded with "
                f"--no-sticks. goto_replay needs a stick-enabled recording."
            )
        for row in reader:
            if not row["lstick_x"] or not row["yaw_deg"]:
                continue
            rows.append({
                "t": float(row["elapsed_s"]),
                "x": float(row["x"]), "y": float(row["y"]), "z": float(row["z"]),
                "yaw": float(row["yaw_deg"]),
                "lx": float(row["lstick_x"]), "ly": float(row["lstick_y"]),
                "rx": float(row["rstick_x"]), "ry": float(row["rstick_y"]),
            })
    if not rows:
        raise ValueError(f"{path}: no rows with real stick+yaw data found (all blank).")
    rows.sort(key=lambda r: r["t"])
    t0 = rows[0]["t"]
    for r in rows:
        r["t"] -= t0
    return rows


def path_length(points):
    return sum(math.hypot(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1])
               for i in range(len(points) - 1))


# ============================================================
# Step 2/3: go-to-waypoint primitives + control strategies
# ============================================================

class PathFollower:
    """
    Wraps a live MemoryReader + MercController + a known-live entity
    pointer. Two control strategies (goto_discrete / goto_continuous) plus
    shared plumbing: pose reads (logged for later deviation analysis),
    closed-loop turning, and stuck detection/recovery.

    Does NOT do its own entity identification - caller is responsible for
    re-deriving merc_ptr fresh each session/after a map change (see
    merc_locator.py's identify_merc_auto or a known-good --merc-ptr), per
    the project's standing gotcha that heap pointers don't survive those
    events.
    """

    def __init__(self, reader, controller, merc_ptr,
                 arrival_tol=DEFAULT_ARRIVAL_TOL, stuck_delta=DEFAULT_STUCK_DELTA):
        self.reader = reader
        self.controller = controller
        self.merc_ptr = merc_ptr
        self.arrival_tol = arrival_tol
        self.stuck_delta = stuck_delta
        self.pose_log = []       # (t, x, y, z, yaw) for every read_pose() call
        self.unstick_events = 0
        self.hard_stuck_triggers = 0       # _is_stuck() fired (single-tick, see docstring)
        self.progress_stalled_triggers = 0 # _progress_stalled() fired (rolling window, see docstring)
        self.turn_bursts = 0
        self.move_actions = 0
        self.jump_unstick_events = 0       # _unstick() escalated to backup+jump+turn (see UNSTICK_ESCALATE_AFTER)
        self._t0 = time.time()
        self._progress_window = []   # (timestamp, dist_to_target) - see _progress_stalled
        self._consecutive_unsticks = 0  # consecutive _unstick() calls w/o real intervening progress - see _unstick()
        self._dist_at_last_unstick = None  # dist_to_target at the previous _unstick() call - see _unstick()

    def read_pose(self):
        x, y, z = self.reader.read_f32_vec(self.merc_ptr + ENTITY_POS_OFFSET, 3)
        yaw, _pitch = read_orientation_degrees(self.reader, self.merc_ptr)
        self.pose_log.append((time.time() - self._t0, x, y, z, yaw))
        return x, y, z, yaw

    def turn_to(self, target_yaw, tolerance=12.0, max_bursts=8):
        """Closed-loop turning: short bursts (<=MAX_TURN_BURST_S), re-measure
        between each, stop once within `tolerance` degrees. See module
        docstring for why this is a burst loop and not one open-loop hold
        computed from a fixed deg/s constant."""
        for _ in range(max_bursts):
            _, _, _, cur_yaw = self.read_pose()
            err = yaw_error(target_yaw, cur_yaw)
            if abs(err) <= tolerance:
                return True
            direction = "right" if err > 0 else "left"
            burst = min(MAX_TURN_BURST_S, max(0.12, abs(err) / TURN_RATE_DEG_PER_S))
            self.controller.turn(direction, burst)
            self.turn_bursts += 1
            time.sleep(0.05)
        return False

    def _is_stuck(self, before_xy, after_xy, expected_move):
        """FAST/hard stuck signal: near-zero movement in a SINGLE tick despite
        a forward hold that should have produced much more. Cheap, and can
        fire before a rolling window even fills - kept as a complementary
        check, not replaced. Known blind spot (see _progress_stalled, and
        memory.md part 9): a per-tick delta can clear this threshold (small
        back-and-forth, or sliding along a wall) while producing ~zero NET
        progress toward the target over many consecutive ticks in a row -
        "wall-hugging jitter". That case silently burned two full 25s
        timeouts in part 9's sparse-spacing run with 0 stuck events logged;
        _progress_stalled() below is the fix for it."""
        actual = math.hypot(after_xy[0] - before_xy[0], after_xy[1] - before_xy[1])
        return actual < self.stuck_delta and expected_move > self.stuck_delta * 2

    def _reset_progress_window(self):
        """Clear the rolling progress-window history. Called at the start of
        every goto_* attempt (a new target means old distance history is
        meaningless) and again after every _unstick() (a recovery maneuver
        changes heading/position out from under the in-progress approach, so
        the pre-recovery history shouldn't be allowed to immediately
        re-trigger the same check against post-recovery ticks)."""
        self._progress_window = []

    def _progress_stalled(self, dist_to_target):
        """Rolling-window net-progress-toward-target check - see
        STUCK_WINDOW_S/STUCK_MIN_PROGRESS_UNITS at module level for the
        constants' reasoning, and the module docstring's "Stuck detection"
        section for why this exists. Call once per tick with the CURRENT
        distance to the active target; returns True once the trailing
        STUCK_WINDOW_S seconds of history show less than
        STUCK_MIN_PROGRESS_UNITS of net improvement.

        Implementation note: this does NOT just keep "the last N samples" -
        tick duration varies a bit (controller hold time + PINE round trips +
        occasional turn_to() bursts folded into the gap between two
        appended points), so a fixed sample COUNT would represent a
        variable amount of real time. Instead it trims from the front only
        while doing so still leaves the window covering >= STUCK_WINDOW_S
        seconds, which keeps the comparison anchored to "distance
        approximately STUCK_WINDOW_S ago" regardless of tick-rate jitter.
        Returns False (never stuck) until enough real time has actually
        elapsed since the last reset - a fresh target or a fresh recovery
        attempt gets a full STUCK_WINDOW_S of grace before this check can
        fire again.
        """
        now = time.time()
        self._progress_window.append((now, dist_to_target))
        while len(self._progress_window) > 1 and now - self._progress_window[1][0] >= STUCK_WINDOW_S:
            self._progress_window.pop(0)
        oldest_t, oldest_dist = self._progress_window[0]
        if now - oldest_t < STUCK_WINDOW_S:
            return False
        return (oldest_dist - dist_to_target) < STUCK_MIN_PROGRESS_UNITS

    def _unstick(self, dist_to_target=None):
        """Recovery per the task brief: near-zero delta despite held forward
        input = wall/obstacle. Two-tier escalation (added part 11,
        2026-07-30 - see UNSTICK_ESCALATE_AFTER for the threshold reasoning
        and memory.md part 10 for the diagnosis that motivated it):

        - Attempts 1..UNSTICK_ESCALATE_AFTER-1 (the common case - part 10's
          full-trajectory run resolved 9/9 real stuck events this way): back
          up briefly, then nudge to a different heading before the caller's
          next attempt. Cheap, no risk of e.g. launching the merc off a
          ledge, and empirically sufficient for ordinary wall-hugging/
          jitter stalls.
        - Attempt UNSTICK_ESCALATE_AFTER+ against the SAME stuck episode:
          the plain maneuver already failed once against whatever this is,
          so escalate to back up + JUMP + turn + walk forward - part 10
          manually confirmed this exact combination frees the merc from a
          genuine geometry wedge that repeated plain backup+turn could not,
          within a single attempt. Turn direction alternates between
          escalated attempts (right, then left, then right, ...) in case
          the wedge is asymmetric and one side is a dead end.

        "Same stuck episode" tracking (self._consecutive_unsticks) - NOTE,
        part 11 live-validation bug fix: this was originally reset by a
        per-tick "not currently flagged stuck" signal, which turned out to
        be WRONG and never escalated in practice - a live batch run showed
        two waypoints each burning 5 straight _unstick() calls with
        jump-escalated=0 the entire time. Root cause: _progress_stalled()
        has a mandatory ~STUCK_WINDOW_S grace period after every window
        reset during which it always returns False by design (see its
        docstring) - those grace-period ticks aren't evidence of real
        recovery, just the check being unable to speak yet, but the old
        per-tick reset couldn't tell the difference and zeroed the counter
        during every single grace period, so consecutive count never made
        it past 1. Fixed by comparing `dist_to_target` (pass the CURRENT
        distance-to-target every time a stuck check fires) against the
        distance recorded at the previous _unstick() call: only treat this
        as a NEW episode (reset to tier 1) if real ground was gained
        (>= STUCK_MIN_PROGRESS_UNITS, the same bar _progress_stalled()
        itself uses to define "real progress") since that previous attempt.
        This directly measures outcome instead of inferring it from
        single-tick noise.

        Either tier also resets the progress window (see
        _reset_progress_window) so the stalled history that triggered this
        recovery can't immediately re-trigger _progress_stalled() before the
        recovery has had a chance to work."""
        self.unstick_events += 1
        if (self._dist_at_last_unstick is not None and dist_to_target is not None
                and (self._dist_at_last_unstick - dist_to_target) >= STUCK_MIN_PROGRESS_UNITS):
            self._consecutive_unsticks = 0
        self._consecutive_unsticks += 1
        self._dist_at_last_unstick = dist_to_target
        if self._consecutive_unsticks < UNSTICK_ESCALATE_AFTER:
            self.controller.move_backward(0.5)
            time.sleep(0.1)
            self.controller.turn("right", 0.35)
            time.sleep(0.1)
        else:
            self.jump_unstick_events += 1
            direction = "right" if self._consecutive_unsticks % 2 == 0 else "left"
            self.controller.move_backward(0.3)
            time.sleep(0.05)
            self.controller.jump()
            time.sleep(0.1)
            self.controller.turn(direction, 0.35)
            self.controller.move_forward(0.3)
            time.sleep(0.1)
        self._reset_progress_window()

    # -- Strategy A: discrete stop-turn-then-walk phases ------------------

    def goto_discrete(self, tx, ty, max_time=25.0, walk_chunk=0.6):
        """Simple, easy to reason about: fully face the target (closed-loop
        turn_to), THEN walk forward in fixed chunks, re-checking heading
        (and re-issuing turn_to if it's drifted) between chunks. Stuck
        detection: both the fast single-tick check AND the rolling-window
        net-progress check run every tick (see _is_stuck/_progress_stalled
        docstrings) - either one can trigger recovery."""
        t_start = time.time()
        dist = None
        self._reset_progress_window()
        self._consecutive_unsticks = 0
        self._dist_at_last_unstick = None
        while time.time() - t_start < max_time:
            x, y, z, yaw = self.read_pose()
            dist = math.hypot(tx - x, ty - y)
            if dist <= self.arrival_tol:
                return self._result(True, t_start, dist)
            target_yaw = desired_yaw_deg(x, y, tx, ty)
            err = yaw_error(target_yaw, yaw)
            if abs(err) > 15.0:
                self.turn_to(target_yaw)
            before_xy = (x, y)
            self.controller.move_forward(walk_chunk)
            self.move_actions += 1
            time.sleep(0.05)
            x2, y2, _z2, _yaw2 = self.read_pose()
            dist2 = math.hypot(tx - x2, ty - y2)
            hard_stuck = self._is_stuck(before_xy, (x2, y2), FORWARD_SPEED_UNITS_PER_S * walk_chunk * 0.3)
            stalled = self._progress_stalled(dist2)
            if hard_stuck:
                self.hard_stuck_triggers += 1
            if stalled:
                self.progress_stalled_triggers += 1
            if hard_stuck or stalled:
                self._unstick(dist2)
        return self._result(False, t_start, dist)

    # -- Strategy B: continuous correction while moving --------------------

    def goto_continuous(self, tx, ty, max_time=25.0, tick=0.35):
        """Strafe-based: every tick, move toward the target using
        forward+strafe composed from the CURRENT heading (controller.py's
        set_move_strafe_turn), and only touch the camera (right stick) when
        the target is far enough off-axis (> TURN_ENGAGE_DEG) that strafing
        alone can't reasonably cover it.

        REPLACED a turn-everything approach (2026-07-30, same session) that
        expressed every course correction - including tiny ones between
        closely-spaced graph nodes - purely as a camera turn while the left
        stick only ever pushed straight forward. Live-observed by the user
        as constant left/right camera whipping ("relying only on
        left/right looking to navigate"). Since strafing was already
        confirmed working (controller.py's strafe_right, memory.md part 5),
        fixed by decomposing the desired direction into the merc's local
        frame: `forward = cos(err)`, `strafe = sin(err)` (err = signed
        angle from current facing to the target bearing) - at err=0 that's
        pure forward, at err=+-90 pure strafe, beyond TURN_ENGAGE_DEG the
        camera also turns (proportional, same law as before) since
        sustained strafing/backpedaling past ~90-180 degrees off-axis is
        both slow and looks wrong. Strafe sign assumed to share the same
        "+1 = right" convention as turn()'s right/left (both already
        confirmed independently) - not yet independently re-verified as
        its own claim, flag if it ever looks mirrored.

        The stick is held CONTINUOUSLY across ticks (set_move_strafe_turn
        only updates deflection values, never recenters) - only released
        via controller.stop() right before a recovery maneuver takes over,
        or on this function's own return (see part 12's jitter-fix
        writeup for why persistent-hold matters).

        Stuck detection: both the fast single-tick check AND the
        rolling-window net-progress check run every tick (see
        _is_stuck/_progress_stalled docstrings) - either one can trigger
        recovery."""
        t_start = time.time()
        dist = None
        self._reset_progress_window()
        self._consecutive_unsticks = 0
        self._dist_at_last_unstick = None
        while time.time() - t_start < max_time:
            x, y, z, yaw = self.read_pose()
            dist = math.hypot(tx - x, ty - y)
            if dist <= self.arrival_tol:
                self.controller.stop()
                return self._result(True, t_start, dist)
            target_yaw = desired_yaw_deg(x, y, tx, ty)
            err = yaw_error(target_yaw, yaw)
            err_rad = math.radians(err)
            forward = math.cos(err_rad)
            strafe = math.sin(err_rad)
            # ALWAYS-ON gentle turn (not a hard on/off gate past some threshold) - a first cut used
            # a hard gate at 70 deg, which meant near-perpendicular targets (err ~ 90) got both near-
            # zero forward AND zero camera turn, so nothing pulled the merc out of that regime once
            # it landed there. Live-tested: got stuck 5/5 replans at the same node, ~110 units short,
            # heavy stalled/jump-unstick activity, never resolving (found 2026-07-30). A soft,
            # always-active proportional turn (much weaker gain than the old turn-everything law's
            # err/45) lets the camera continuously drift back toward the target bearing - restoring
            # forward thrust over a few ticks - without the constant hard whipping that motivated
            # switching to strafing in the first place.
            turn_x = max(-1.0, min(1.0, err / 120.0))
            before_xy = (x, y)
            self.controller.set_move_strafe_turn(forward, strafe, turn_x)
            self.move_actions += 1
            time.sleep(tick)
            x2, y2, _z2, _yaw2 = self.read_pose()
            dist2 = math.hypot(tx - x2, ty - y2)
            hard_stuck = self._is_stuck(before_xy, (x2, y2), FORWARD_SPEED_UNITS_PER_S * tick * abs(forward) * 0.25)
            stalled = self._progress_stalled(dist2)
            if hard_stuck:
                self.hard_stuck_triggers += 1
            if stalled:
                self.progress_stalled_triggers += 1
            if hard_stuck or stalled:
                self.controller.stop()
                self._unstick(dist2)
        self.controller.stop()
        return self._result(False, t_start, dist)

    # -- Strategy C: pure-pursuit lookahead (optional, part 10) ------------

    def goto_pure_pursuit(self, waypoints, lookahead=250.0, max_time=60.0, tick=0.35):
        """Suggested by part 9 as the natural next evolution of
        goto_continuous: instead of steering at the next single waypoint
        (which, right after passing near a sharp bend, can mean steering at
        a point behind-and-to-the-side, producing a hard corner-cut), steer
        at a point `lookahead` units further along the WAYPOINT POLYLINE
        than wherever the merc currently projects onto it - classic pure
        pursuit. Re-projects fresh every tick (not just once at the start),
        so it re-centers automatically if the merc drifts off-line. Reuses
        goto_continuous's exact move_and_turn control law (proportional
        turn, reduced-not-zeroed forward speed) - only the steering TARGET
        selection differs.

        Arrival and the rolling-window stuck/progress check are measured
        against the polyline's FINAL point, not the lookahead point -
        deliberately, because the lookahead point itself constantly slides
        forward as the merc advances, which would make a distance-to-
        lookahead progress check meaningless (it could read as "no
        progress" during a perfectly clean fast run, since the target keeps
        retreating at roughly the same rate the merc closes on it).

        `waypoints` should be a list of (x, y[, ...]) - typically a
        downsampled CSV subset, same as follow_waypoints() would use, but
        passed as ONE continuous polyline rather than driven one goto_*
        call per point."""
        polyline = [(p[0], p[1]) for p in waypoints]
        if len(polyline) < 2:
            raise ValueError("goto_pure_pursuit needs at least 2 points")
        cum = polyline_cumulative_lengths(polyline)
        final_x, final_y = polyline[-1]
        t_start = time.time()
        dist = None
        self._reset_progress_window()
        self._consecutive_unsticks = 0
        self._dist_at_last_unstick = None
        while time.time() - t_start < max_time:
            x, y, z, yaw = self.read_pose()
            dist = math.hypot(final_x - x, final_y - y)
            if dist <= self.arrival_tol:
                self.controller.stop()
                return self._result(True, t_start, dist)
            s0, _perp = project_to_polyline_arclength(x, y, polyline, cum)
            lx, ly = point_at_arclength(polyline, cum, s0 + lookahead)
            target_yaw = desired_yaw_deg(x, y, lx, ly)
            err = yaw_error(target_yaw, yaw)
            turn_x = max(-1.0, min(1.0, err / 45.0))
            forward = 1.0 if abs(err) < 90 else 0.3
            before_xy = (x, y)
            self.controller.set_move_and_turn(forward, turn_x)
            self.move_actions += 1
            time.sleep(tick)
            x2, y2, _z2, _yaw2 = self.read_pose()
            dist2 = math.hypot(final_x - x2, final_y - y2)
            hard_stuck = self._is_stuck(before_xy, (x2, y2), FORWARD_SPEED_UNITS_PER_S * tick * forward * 0.25)
            stalled = self._progress_stalled(dist2)
            if hard_stuck:
                self.hard_stuck_triggers += 1
            if stalled:
                self.progress_stalled_triggers += 1
            if hard_stuck or stalled:
                self.controller.stop()
                self._unstick(dist2)
        self.controller.stop()
        return self._result(False, t_start, dist)

    # -- Strategy D: recorded-input replay (part 15) ----------------------

    def goto_replay(self, recording, max_time=None, check_interval=0.2):
        """Plays back a recorded human demonstration's exact stick input
        (controller.set_raw_sticks) on a matched wall-clock timeline, instead
        of deriving movement from any position-based control law - see
        module docstring's "Recorded-input replay" section. `recording` is
        load_recorded_input()'s output (elapsed-time-rebased list of dicts
        with t/x/y/z/lx/ly/rx/ry).

        Reproduces both the recorded movement/strafe stick AND the recorded
        aim/camera stick, unlike every other goto_* strategy (all of which
        only ever derive the right stick from a live position-vs-target
        heading error and can't reproduce a specific point of aim).

        Playback advances a monotonic index into `recording` as wall-clock
        time elapses, assuming real-time 1:1 playback against the
        recording's own timeline. Stuck detection/recovery (the same
        rolling-window + two-tier jump escalation every other strategy uses)
        still runs, checked every `check_interval` seconds against the
        recording's FINAL point only (same reasoning as goto_pure_pursuit: a
        constantly-advancing "current recorded position" would make a
        progress check meaningless) - if it fires, playback pauses for the
        recovery maneuver and then resumes from whatever index the wall
        clock has advanced to (the paused seconds are skipped in the
        recording, not replayed at reduced speed - accepted, untuned
        trade-off, see memory.md part 15).

        `max_time`: hard wall-clock ceiling; defaults to the recording's own
        duration plus a 30s grace margin, since healthy playback should
        roughly track the recording's real duration.

        Turns to `recording[0]["yaw"]` FIRST, same reasoning as
        goto_edge_replay: the left stick's forward/strafe is relative to
        CURRENT facing, not an absolute world direction, so this only
        reproduces the original world-space movement if playback starts at
        roughly the yaw the recording had at its own start (see memory.md
        part 16 for the live diagnosis that motivated this, found via
        goto_edge_replay first).
        """
        final_x, final_y = recording[-1]["x"], recording[-1]["y"]
        duration = recording[-1]["t"]
        if max_time is None:
            max_time = duration + 30.0
        self.turn_to(recording[0]["yaw"])
        t_start = time.time()
        dist = None
        self._reset_progress_window()
        self._consecutive_unsticks = 0
        self._dist_at_last_unstick = None
        idx = 0
        n = len(recording)
        prev_xy = None
        prev_check_t = 0.0
        while True:
            elapsed = time.time() - t_start
            if elapsed >= max_time:
                break
            while idx + 1 < n and recording[idx + 1]["t"] <= elapsed:
                idx += 1
            sample = recording[idx]
            self.controller.set_raw_sticks(sample["lx"], sample["ly"], sample["rx"], sample["ry"])
            self.move_actions += 1
            time.sleep(0.02)
            if elapsed - prev_check_t >= check_interval:
                x, y, z, yaw = self.read_pose()
                dist = math.hypot(final_x - x, final_y - y)
                if prev_xy is not None:
                    expected_move = FORWARD_SPEED_UNITS_PER_S * check_interval * 0.25
                    hard_stuck = self._is_stuck(prev_xy, (x, y), expected_move)
                    stalled = self._progress_stalled(dist)
                    if hard_stuck:
                        self.hard_stuck_triggers += 1
                    if stalled:
                        self.progress_stalled_triggers += 1
                    if hard_stuck or stalled:
                        self.controller.stop()
                        self._unstick(dist)
                prev_xy = (x, y)
                prev_check_t = elapsed
            if idx >= n - 1 and elapsed >= duration:
                break
        self.controller.stop()
        if dist is None:
            x, y, z, yaw = self.read_pose()
            dist = math.hypot(final_x - x, final_y - y)
        return self._result(dist <= self.arrival_tol, t_start, dist)

    def goto_edge_replay(self, edge, target_xy, max_time=None, check_interval=0.15):
        """Like goto_replay, but scoped to ONE graph edge's recorded stick
        sub-trace (`edge`: {"start_yaw": deg, "trace": [(dt, lx, ly, rx, ry),
        ...]}, dt rebased to start at 0.0 - see
        WaypointGraph.add_trajectory_with_input) instead of a whole
        recording. Used by drive_graph_to_goal_replay() to drive a single
        replanned hop with the human's actual recorded movement+aim for that
        specific edge, instead of goto_continuous's position-derived control
        law - added 2026-07-31 (memory.md part 16) after a plain whole-clip
        goto_replay() failed badly live (0/1 reached, 1562 units off) because
        pure wall-clock playback from t=0 never checked where the merc
        actually started, so it immediately played back input that assumed a
        completely different position.

        Turns to `edge["start_yaw"]` FIRST (closed-loop turn_to(), same as
        every other strategy) before playing back the trace - a second live
        bug found the same session: the left stick's forward/strafe is
        relative to CURRENT facing, not an absolute world direction, so
        replaying the exact recorded deflections only reproduces the
        original world-space movement if playback starts at roughly the
        yaw the recording had at that moment. Without this, a replanned hop
        starting at an arbitrary leftover yaw (from whatever the merc was
        doing before this hop) gave wildly inconsistent results live -
        sometimes real progress, sometimes moving further from the target
        (see WaypointGraph.add_trajectory_with_input's docstring for the
        full diagnosis).

        Arrival/stuck-progress checks are against `target_xy` (the edge's
        destination GRAPH NODE position - the same replanning-stable target
        every hop in drive_graph_to_goal/drive_graph_to_goal_replay already
        uses), not the trace's own recorded endpoint - the graph node is
        shared/stable across replans, while the trace's raw endpoint is just
        wherever that one historical traversal happened to end up.
        """
        tx, ty = target_xy
        trace = edge["trace"]
        self.turn_to(edge["start_yaw"])
        duration = trace[-1][0] if trace else 0.0
        if max_time is None:
            max_time = duration + 5.0
        t_start = time.time()
        dist = None
        self._reset_progress_window()
        self._consecutive_unsticks = 0
        self._dist_at_last_unstick = None
        idx = 0
        n = len(trace)
        prev_xy = None
        prev_check_t = 0.0
        while True:
            elapsed = time.time() - t_start
            if elapsed >= max_time:
                break
            while idx + 1 < n and trace[idx + 1][0] <= elapsed:
                idx += 1
            _dt, lx, ly, rx, ry = trace[idx]
            self.controller.set_raw_sticks(lx, ly, rx, ry)
            self.move_actions += 1
            time.sleep(0.02)
            if elapsed - prev_check_t >= check_interval:
                x, y, z, yaw = self.read_pose()
                dist = math.hypot(tx - x, ty - y)
                if dist <= self.arrival_tol:
                    self.controller.stop()
                    return self._result(True, t_start, dist)
                if prev_xy is not None:
                    expected_move = FORWARD_SPEED_UNITS_PER_S * check_interval * 0.25
                    hard_stuck = self._is_stuck(prev_xy, (x, y), expected_move)
                    stalled = self._progress_stalled(dist)
                    if hard_stuck:
                        self.hard_stuck_triggers += 1
                    if stalled:
                        self.progress_stalled_triggers += 1
                    if hard_stuck or stalled:
                        self.controller.stop()
                        self._unstick(dist)
                prev_xy = (x, y)
                prev_check_t = elapsed
            if idx >= n - 1 and elapsed >= duration:
                break
        self.controller.stop()
        if dist is None:
            x, y, z, yaw = self.read_pose()
            dist = math.hypot(tx - x, ty - y)
        return self._result(dist <= self.arrival_tol, t_start, dist)

    def _result(self, ok, t_start, final_dist):
        return {"ok": ok, "elapsed": time.time() - t_start, "final_dist": final_dist}


# ============================================================
# Step 4: run a strategy over a waypoint list + collect comparison metrics
# ============================================================

def point_to_polyline_dist(px, py, polyline):
    """Min perpendicular distance from (px,py) to any segment of polyline
    (list of (x,y[,z])). Used to score how closely an actual run tracked
    the reference path, not just whether waypoints were individually
    reached."""
    best = float("inf")
    for i in range(len(polyline) - 1):
        ax, ay = polyline[i][0], polyline[i][1]
        bx, by = polyline[i + 1][0], polyline[i + 1][1]
        dx, dy = bx - ax, by - ay
        seg_len2 = dx * dx + dy * dy
        if seg_len2 == 0:
            t = 0.0
        else:
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len2))
        cx, cy = ax + t * dx, ay + t * dy
        d = math.hypot(px - cx, py - cy)
        if d < best:
            best = d
    return best


def polyline_cumulative_lengths(polyline):
    """Cumulative arc-length at each vertex of `polyline` (list of (x,y[,...])),
    len(result) == len(polyline), result[0] == 0.0. Shared helper for pure-
    pursuit lookahead math below."""
    lengths = [0.0]
    for i in range(len(polyline) - 1):
        d = math.hypot(polyline[i + 1][0] - polyline[i][0], polyline[i + 1][1] - polyline[i][1])
        lengths.append(lengths[-1] + d)
    return lengths


def project_to_polyline_arclength(px, py, polyline, cum_lengths):
    """Like point_to_polyline_dist, but returns (arc_length_of_closest_point,
    perpendicular_dist) instead of just the distance - the arc-length value
    is what lets goto_pure_pursuit walk a fixed distance further ALONG the
    path from wherever the merc currently projects onto it, not just toward
    a fixed vertex."""
    best_s, best_d = 0.0, float("inf")
    for i in range(len(polyline) - 1):
        ax, ay = polyline[i][0], polyline[i][1]
        bx, by = polyline[i + 1][0], polyline[i + 1][1]
        dx, dy = bx - ax, by - ay
        seg_len = math.hypot(dx, dy)
        seg_len2 = dx * dx + dy * dy
        t = 0.0 if seg_len2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len2))
        cx, cy = ax + t * dx, ay + t * dy
        d = math.hypot(px - cx, py - cy)
        if d < best_d:
            best_d = d
            best_s = cum_lengths[i] + t * seg_len
    return best_s, best_d


def point_at_arclength(polyline, cum_lengths, s):
    """Inverse of the above: the (x,y) point `s` units along `polyline` by
    arc length, clamped to [0, total length]."""
    s = max(0.0, min(cum_lengths[-1], s))
    for i in range(len(polyline) - 1):
        if cum_lengths[i] <= s <= cum_lengths[i + 1]:
            seg_len = cum_lengths[i + 1] - cum_lengths[i]
            t = 0.0 if seg_len == 0 else (s - cum_lengths[i]) / seg_len
            ax, ay = polyline[i][0], polyline[i][1]
            bx, by = polyline[i + 1][0], polyline[i + 1][1]
            return ax + t * (bx - ax), ay + t * (by - ay)
    return polyline[-1][0], polyline[-1][1]


def follow_waypoints(follower, waypoints, strategy="discrete", reference_polyline=None,
                      verbose=False, **kwargs):
    """Drives `follower` through `waypoints` in order with the named
    strategy ("discrete" or "continuous"). Returns a metrics dict:
    per-waypoint results, total wall-clock time, stuck/unstick count (split
    into hard-single-tick vs. rolling-window-progress TRIGGERS - see
    PathFollower._is_stuck/_progress_stalled - plus jump_unstick_events,
    how many of the unstick_events ESCALATED to the backup+jump+turn
    recovery per UNSTICK_ESCALATE_AFTER/_unstick()), turn-burst and
    move-action counts, and (if reference_polyline given, e.g. the
    full-resolution recorded CSV points) mean/max perpendicular deviation
    of every sampled pose from the reference path - the "faithfulness to
    the recorded route" metric from the task brief.

    `verbose=True` prints a one-line progress update after every waypoint
    (added part 10, for monitoring long/full-trajectory runs live instead
    of waiting until the end for a result summary - a full ~170-waypoint
    Station run can take several minutes and stuck/recovery events are
    exactly the moments worth watching in real time)."""
    goto = follower.goto_discrete if strategy == "discrete" else follower.goto_continuous
    t0 = time.time()
    log_start_idx = len(follower.pose_log)
    unstick_before = follower.unstick_events
    turns_before = follower.turn_bursts
    moves_before = follower.move_actions
    hard_before = follower.hard_stuck_triggers
    stalled_before = follower.progress_stalled_triggers
    jump_before = follower.jump_unstick_events

    results = []
    for i, wp in enumerate(waypoints):
        hs_before_wp = follower.hard_stuck_triggers
        ps_before_wp = follower.progress_stalled_triggers
        us_before_wp = follower.unstick_events
        jp_before_wp = follower.jump_unstick_events
        wp_t0 = time.time()
        r = goto(wp[0], wp[1], **kwargs)
        r["waypoint_index"] = i
        r["target"] = (wp[0], wp[1])
        results.append(r)
        if verbose:
            print(f"  [{i + 1}/{len(waypoints)}] target=({wp[0]:.0f},{wp[1]:.0f}) "
                  f"ok={r['ok']} elapsed={r['elapsed']:.1f}s final_dist={r['final_dist']:.1f} "
                  f"unstick={follower.unstick_events - us_before_wp} "
                  f"(hard={follower.hard_stuck_triggers - hs_before_wp} "
                  f"stalled={follower.progress_stalled_triggers - ps_before_wp} "
                  f"jump={follower.jump_unstick_events - jp_before_wp}) "
                  f"[wall {time.time() - wp_t0:.1f}s]")

    metrics = {
        "strategy": strategy,
        "total_time_s": time.time() - t0,
        "waypoints_attempted": len(waypoints),
        "waypoints_reached": sum(1 for r in results if r["ok"]),
        "unstick_events": follower.unstick_events - unstick_before,
        "hard_stuck_triggers": follower.hard_stuck_triggers - hard_before,
        "progress_stalled_triggers": follower.progress_stalled_triggers - stalled_before,
        "jump_unstick_events": follower.jump_unstick_events - jump_before,
        "turn_bursts": follower.turn_bursts - turns_before,
        "move_actions": follower.move_actions - moves_before,
        "waypoint_results": results,
    }

    if reference_polyline:
        devs = [point_to_polyline_dist(p[1], p[2], reference_polyline)
                for p in follower.pose_log[log_start_idx:]]
        if devs:
            metrics["deviation_mean"] = sum(devs) / len(devs)
            metrics["deviation_max"] = max(devs)

    return metrics


def drive_graph_to_goal(follower, graph, goal_xy, reference_polyline=None,
                         max_hops=60, hop_time=15.0, max_total_time=150.0, verbose=False):
    """Drive `follower` toward goal_xy via `graph` (waypoint_graph.WaypointGraph),
    RE-PLANNING from the merc's actual live position before every single hop -
    added 2026-07-30 (graph round 2) after round 1's "compute the whole route
    once, then blindly execute every waypoint in the original order" approach
    wasted 5+ minutes: an early hop (from the merc's live position, which
    isn't itself part of the graph - see WaypointGraph.nearest_node, a
    straight-line guess, not a validated edge) hit real resistance and the
    loop just kept marching on to the ORIGINALLY planned next node regardless
    of where the merc actually ended up, compounding the error over 12
    straight waypoint timeouts before the merc happened to break free.

    Re-querying graph.shortest_path from the CURRENT position before every
    hop means each hop's outcome (full success, partial progress, or
    outright failure) is immediately absorbed into the NEXT hop's target
    instead of the plan going stale. `hop_time` is deliberately shorter
    than goto_continuous's own 25s default for the same reason: replanning
    is now cheap, so there's no benefit to grinding a single bad hop for a
    long timeout - better to reassess sooner from wherever the merc
    actually is.

    Returns a list of per-hop result dicts (each with 'target' and
    'waypoint_index' added, matching follow_waypoints' shape closely
    enough to reuse the same CLI printing code).

    Node-granularity gotcha (found 2026-07-30, live, at cluster_radius=40
    with the default arrival_tol=80): when a graph's cluster_radius is
    SMALLER than PathFollower.arrival_tol, two adjacent nodes can end up
    closer together than "arrived" tolerance. If node_path[1] happens to
    already be within arrival_tol of the merc's CURRENT (unmoved)
    position, goto_continuous correctly reports instant success (0
    elapsed, 0 move actions) without the merc actually moving at all -
    and since it never moved, the NEXT replan snaps to the exact same
    start node and returns the exact same node_path[1] again. Live-tested:
    80/80 hops "succeeded" against the identical target in 0.1s total,
    zero real progress. Fixed by walking forward through node_path past
    any node that's ALREADY within arrival_tol before picking the actual
    drive target, so a single replan consumes as many trivially-satisfied
    nodes as needed instead of looping on one of them forever.

    Edge-blacklisting + overall time budget (found 2026-07-30, live): a
    graph edge only proves a human walked SOME (possibly curved) path
    between two node centers - driving always aims straight at the target,
    so a curved real edge can produce an un-drivable straight chord.
    Confirmed this was a genuine geometry/chord issue, not a control-law
    bug: re-tested the exact failing hop with the OLD, previously-reliable
    goto_discrete (pure turn+forward, no strafe) and it failed identically
    (114 -> 121 units, i.e. worse). Without a fix, replanning alone doesn't
    help - Dijkstra keeps proposing the same "nearest" edge every time -
    so this run ground on ONE edge for 138 failed jump-recovery attempts,
    17+ minutes, never reaching the goal. Fixed two ways: (1) any hop that
    doesn't reach `ok=True` blacklists the specific edge it used for the
    REST of this call, forcing subsequent replans to route around it; (2)
    `max_total_time` is a hard wall-clock cap independent of `max_hops`,
    since `max_hops` alone didn't bound the disaster above (80 hops still
    meant 80 * 15.2s)."""
    results = []
    blocked_edges = set()
    t_start_all = time.time()
    for hop in range(max_hops):
        if time.time() - t_start_all > max_total_time:
            if verbose:
                print(f"  [hop {hop}] hit overall time budget ({max_total_time:.0f}s) - stopping.")
            break
        x, y, z, yaw = follower.read_pose()
        dist_to_goal = math.hypot(goal_xy[0] - x, goal_xy[1] - y)
        if dist_to_goal <= follower.arrival_tol:
            break
        node_indices = graph.shortest_path_indices((x, y), goal_xy, blocked_edges=blocked_edges)
        if node_indices is None or len(node_indices) < 2:
            if verbose:
                print(f"  [hop {hop}] no graph path from current position to goal "
                      f"(avoiding {len(blocked_edges)} blocked edge(s)) - stopping.")
            break
        target_i = 1
        while (target_i < len(node_indices) - 1
               and math.hypot(graph.nodes[node_indices[target_i]][0] - x,
                               graph.nodes[node_indices[target_i]][1] - y) <= follower.arrival_tol):
            target_i += 1
        from_idx, to_idx = node_indices[target_i - 1], node_indices[target_i]
        target = (graph.nodes[to_idx][0], graph.nodes[to_idx][1])
        r = follower.goto_continuous(target[0], target[1], max_time=hop_time)
        r["waypoint_index"] = hop
        r["target"] = target
        results.append(r)
        blocked_note = ""
        if not r["ok"]:
            blocked_edges.add(frozenset((from_idx, to_idx)))
            blocked_note = f" [edge blocked, {len(blocked_edges)} total]"
        if verbose:
            print(f"  [hop {hop}] -> ({target[0]:.0f},{target[1]:.0f}) ok={r['ok']} "
                  f"elapsed={r['elapsed']:.1f}s final_dist={r['final_dist']:.1f} "
                  f"dist_to_goal_before_hop={dist_to_goal:.0f}{blocked_note}")
    return results


def drive_graph_to_goal_replay(follower, graph, goal_xy, reference_polyline=None,
                                max_hops=60, hop_time_fallback=15.0, edge_hop_grace=5.0,
                                max_total_time=150.0, verbose=False):
    """Like drive_graph_to_goal, but drives each hop with the human's ACTUAL
    recorded stick input for that specific graph edge (goto_edge_replay, via
    graph.edge_input - see WaypointGraph.add_trajectory_with_input) instead
    of goto_continuous's position-derived control law. Added 2026-07-31
    (memory.md part 16), this is what reproduces the recorded point of aim
    (not just the recorded position) while keeping every robustness property
    drive_graph_to_goal already earned live: replanning from the ACTUAL live
    position before every hop (so a run can start from ANYWHERE already on
    or near the graph, not just the recording's own start), edge
    blacklisting on failure, and an overall time budget.

    Falls back to goto_continuous (same call drive_graph_to_goal uses) for
    any hop with NO recorded stick trace for that edge - this always
    includes at least the very first hop (the merc's live position is a
    straight-line nearest-node GUESS, per WaypointGraph.nearest_node, not
    itself a recorded edge), and possibly others if the recording has gaps
    in stick coverage (e.g. a merged CSV that predates stick capture).

    Blacklists on PROGRESS, not on r["ok"] (found live, memory.md part 16):
    a replay-mode hop is a short (often <1s) OPEN-LOOP burst with no chance
    to self-correct mid-hop, so missing the node's arrival_tol by, say, 100
    units after closing most of the gap is normal and expected, not a sign
    the edge is bad - the very next hop replans from wherever the merc
    actually landed anyway. Using strict r["ok"] as the blacklist trigger
    burned through 3 blacklisted edges in 4 hops live and ran the route out
    of options entirely. Instead, a hop is only blacklisted if it made LESS
    than MIN_HOP_PROGRESS_UNITS of real progress toward its target - i.e.
    genuinely stuck/blocked, not just imprecise."""
    results = []
    blocked_edges = set()
    t_start_all = time.time()
    for hop in range(max_hops):
        if time.time() - t_start_all > max_total_time:
            if verbose:
                print(f"  [hop {hop}] hit overall time budget ({max_total_time:.0f}s) - stopping.")
            break
        x, y, z, yaw = follower.read_pose()
        dist_to_goal = math.hypot(goal_xy[0] - x, goal_xy[1] - y)
        if dist_to_goal <= follower.arrival_tol:
            break
        node_indices = graph.shortest_path_indices((x, y), goal_xy, blocked_edges=blocked_edges)
        if node_indices is None or len(node_indices) < 2:
            if verbose:
                print(f"  [hop {hop}] no graph path from current position to goal "
                      f"(avoiding {len(blocked_edges)} blocked edge(s)) - stopping.")
            break
        target_i = 1
        while (target_i < len(node_indices) - 1
               and math.hypot(graph.nodes[node_indices[target_i]][0] - x,
                               graph.nodes[node_indices[target_i]][1] - y) <= follower.arrival_tol):
            target_i += 1
        from_idx, to_idx = node_indices[target_i - 1], node_indices[target_i]
        target = (graph.nodes[to_idx][0], graph.nodes[to_idx][1])
        start_dist_to_target = math.hypot(target[0] - x, target[1] - y)
        # Directional lookup - see WaypointGraph.add_trajectory_with_input's docstring for why this
        # must be the exact (from_idx, to_idx) order, not a frozenset: replaying a trace recorded in
        # the OPPOSITE direction would drive the merc roughly the wrong way (found live, memory.md
        # part 16). If this edge was only ever recorded walking to_idx->from_idx, there's no trace
        # for this direction and it correctly falls through to the continuous-control fallback below.
        edge = graph.edge_input.get((from_idx, to_idx))
        if edge:
            r = follower.goto_edge_replay(edge, target, max_time=edge["trace"][-1][0] + edge_hop_grace)
            mode = "replay"
        else:
            r = follower.goto_continuous(target[0], target[1], max_time=hop_time_fallback)
            mode = "fallback"
        r["waypoint_index"] = hop
        r["target"] = target
        r["mode"] = mode
        results.append(r)
        progress = start_dist_to_target - r["final_dist"]
        blocked_note = ""
        if progress < MIN_HOP_PROGRESS_UNITS:
            blocked_edges.add(frozenset((from_idx, to_idx)))
            blocked_note = f" [edge blocked, progress={progress:.0f}, {len(blocked_edges)} total]"
        if verbose:
            print(f"  [hop {hop}] ({mode}) -> ({target[0]:.0f},{target[1]:.0f}) ok={r['ok']} "
                  f"elapsed={r['elapsed']:.1f}s final_dist={r['final_dist']:.1f} "
                  f"progress={progress:.0f} "
                  f"dist_to_goal_before_hop={dist_to_goal:.0f}{blocked_note}")
    return results


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--merc-ptr", type=lambda s: int(s, 16), default=None,
                     help="Known-live merc entity pointer (hex). If omitted, auto-identifies via "
                          "merc_locator.py's registry-chain + auto-move disambiguation (heap pointers "
                          "don't survive restarts/map changes, so this is the default/recommended path, "
                          "not just a fallback).")
    ap.add_argument("--csv", default="maps/Station/session_20260730T194238Z.csv")
    ap.add_argument("--strategy",
                     choices=["discrete", "continuous", "pure_pursuit", "graph", "replay", "graph_replay"],
                     default="continuous")
    ap.add_argument("--goal", type=float, nargs=2, metavar=("X", "Y"),
                     help="graph/graph_replay strategy only: (x,y) to pathfind to via the empirical "
                          "waypoint graph (waypoint_graph.py) built from --csv, starting from the "
                          "merc's CURRENT live position - not the CSV's chronological order. "
                          "graph_replay defaults to the recording's own final point if omitted.")
    ap.add_argument("--cluster-radius", type=float, default=100.0,
                     help="graph strategy only: radius (units) for merging nearby recorded samples "
                          "into one graph node.")
    ap.add_argument("--max-hops", type=int, default=60,
                     help="graph strategy only: cap on replanned hops before giving up on the goal.")
    ap.add_argument("--lookahead", type=float, default=250.0,
                     help="pure_pursuit only: how far ahead along the recorded polyline to steer "
                          "at (units). Smaller hugs the recorded line more tightly but turns more "
                          "sharply; larger cuts corners more.")
    ap.add_argument("--spacing", type=float, default=300.0, help="Distance-based waypoint spacing (units).")
    ap.add_argument("--count", type=int, default=6,
                     help="How many downsampled waypoints to attempt. 0 or negative = ALL remaining "
                          "waypoints in the (possibly --start-near-current-trimmed) CSV - use this for "
                          "a full end-to-end trajectory run.")
    ap.add_argument("--start-near-current", action="store_true",
                     help="Start the waypoint subset at the recorded sample nearest the merc's CURRENT position, "
                          "instead of the start of the CSV.")
    ap.add_argument("--verbose", action="store_true", help="Print a line per waypoint as the run progresses.")
    ap.add_argument("--arrival-tol", type=float, default=DEFAULT_ARRIVAL_TOL,
                     help=f"Distance (units) counted as 'arrived' at a target (default {DEFAULT_ARRIVAL_TOL}). "
                          "Graph-based strategies compare against a graph NODE's averaged position, which can "
                          "be coarser than a raw recorded point at low graph resolution - loosen this if a run "
                          "consistently lands close-but-not-within-tolerance rather than genuinely stuck.")
    args = ap.parse_args()

    reader = connect_auto()
    from controller import MercController
    controller = MercController()

    merc_ptr = args.merc_ptr
    if merc_ptr is None:
        # No known-good pointer given - re-derive fresh via the registry chain, exactly
        # as merc_locator.py's own __main__ does. Required whenever the game may have
        # restarted or changed maps since any previous session (heap pointers don't
        # survive either event - see memory.md/CLAUDE.md).
        from merc_locator import (RegistryChain, scan_all_positions, find_pool_regions,
                                   active_entities_in_region, identify_merc_auto)
        print("[merc-ptr] none given - auto-identifying via registry chain + auto-move...")
        chain = RegistryChain(reader)
        chain.walk()
        entity_ptrs = chain.dump_array()
        positions = scan_all_positions(reader, entity_ptrs)
        regions, default_values = find_pool_regions(entity_ptrs, positions)
        all_active = []
        for lo, hi in regions:
            all_active.extend(active_entities_in_region(entity_ptrs, positions, lo, hi, default_values))
        merc = identify_merc_auto(reader, all_active, controller=controller)
        merc_ptr = merc["ptr"]
        print(f"[merc-ptr] identified: index={merc['index']} ptr=0x{merc_ptr:08x}")

    follower = PathFollower(reader, controller, merc_ptr, arrival_tol=args.arrival_tol)

    raw = load_csv_trajectory(args.csv)

    drive_strategy = args.strategy
    graph = None
    if args.strategy == "graph":
        # Route via waypoint_graph.py instead of replaying the CSV's chronological order -
        # see that module's docstring for why (94% of Station's recorded points have a
        # non-adjacent revisit within 100 units, which broke pure_pursuit's nearest-point
        # projection - live-observed 2026-07-30, merc stayed stuck circling one room).
        # Actual driving happens via drive_graph_to_goal() below (REPLANS every hop from
        # live position - see its docstring for why a one-shot static plan wasted 5+
        # minutes in round 1's live test), not a precomputed waypoint list here.
        if args.goal is None:
            ap.error("--strategy graph requires --goal X Y")
        from waypoint_graph import WaypointGraph
        graph = WaypointGraph(cluster_radius=args.cluster_radius)
        graph.add_trajectory(raw)
        n_edges = sum(len(v) for v in graph.edges.values()) // 2
        print(f"Graph: {len(raw)} raw points -> {len(graph.nodes)} nodes, {n_edges} edges "
              f"(cluster_radius={args.cluster_radius}).")
        waypoints = None  # unused for graph strategy - see drive_graph_to_goal branch below
        graph_replay_goal = None
    elif args.strategy == "replay":
        # No downsampled waypoints for this strategy - goto_replay reads --csv directly
        # via load_recorded_input() (needs the stick columns, not just x/y/z) in the
        # try block below. --start-near-current/--spacing/--count don't apply here.
        waypoints = None
        graph_replay_goal = None
    elif args.strategy == "graph_replay":
        # Like "graph", but built from the stick-annotated recording so each edge can
        # carry its own recorded stick trace (WaypointGraph.add_trajectory_with_input) -
        # see drive_graph_to_goal_replay's docstring for why this reproduces point of
        # aim while keeping the graph's replan-from-anywhere robustness.
        from waypoint_graph import WaypointGraph
        graph_replay_recording = load_recorded_input(args.csv)
        graph = WaypointGraph(cluster_radius=args.cluster_radius)
        graph.add_trajectory_with_input(graph_replay_recording)
        n_edges = sum(len(v) for v in graph.edges.values()) // 2
        print(f"Graph (recorded input): {len(graph_replay_recording)} stick-samples -> "
              f"{len(graph.nodes)} nodes, {n_edges} undirected edges, {len(graph.edge_input)} "
              f"DIRECTED edge-traces recorded (a hop needing the un-recorded reverse direction of an "
              f"edge falls back to continuous control - see drive_graph_to_goal_replay) "
              f"(cluster_radius={args.cluster_radius}).")
        graph_replay_goal = tuple(args.goal) if args.goal is not None else (
            graph_replay_recording[-1]["x"], graph_replay_recording[-1]["y"])
        waypoints = None
    else:
        if args.start_near_current:
            x, y, _z, _yaw = follower.read_pose()
            start_idx = min(range(len(raw)), key=lambda i: math.hypot(raw[i][0] - x, raw[i][1] - y))
            raw = raw[start_idx:]
            print(f"Starting from CSV sample {start_idx} (closest to current position).")

        ds = downsample_by_distance(raw, args.spacing)[1:]  # [1:] drops the starting point itself
        waypoints = ds if args.count <= 0 else ds[:args.count]
        print(f"Downsampled to {len(ds)} waypoints total (spacing={args.spacing}); "
              f"attempting {len(waypoints)} with {args.strategy} strategy.")

    try:
        if args.strategy == "graph":
            t0 = time.time()
            unstick_before, hard_before, stalled_before = (follower.unstick_events,
                                                             follower.hard_stuck_triggers,
                                                             follower.progress_stalled_triggers)
            jump_before, turns_before, moves_before = (follower.jump_unstick_events,
                                                         follower.turn_bursts, follower.move_actions)
            log_start_idx = len(follower.pose_log)
            results = drive_graph_to_goal(follower, graph, tuple(args.goal), max_hops=args.max_hops,
                                           reference_polyline=raw, verbose=args.verbose)
            fx, fy, _fz, _fyaw = follower.read_pose()
            final_dist = math.hypot(args.goal[0] - fx, args.goal[1] - fy)
            reached_goal = final_dist <= follower.arrival_tol
            metrics = {
                "strategy": args.strategy,
                "total_time_s": time.time() - t0,
                "waypoints_attempted": len(results),
                "waypoints_reached": 1 if reached_goal else 0,
                "unstick_events": follower.unstick_events - unstick_before,
                "hard_stuck_triggers": follower.hard_stuck_triggers - hard_before,
                "progress_stalled_triggers": follower.progress_stalled_triggers - stalled_before,
                "jump_unstick_events": follower.jump_unstick_events - jump_before,
                "turn_bursts": follower.turn_bursts - turns_before,
                "move_actions": follower.move_actions - moves_before,
                "waypoint_results": results,
                "final_dist_to_goal": final_dist,
            }
            devs = [point_to_polyline_dist(p[1], p[2], raw) for p in follower.pose_log[log_start_idx:]]
            if devs:
                metrics["deviation_mean"] = sum(devs) / len(devs)
                metrics["deviation_max"] = max(devs)
        elif args.strategy == "replay":
            # Reload --csv via load_recorded_input() (needs the stick columns
            # record_trajectory.py's stick-capture writes) rather than reusing `raw`
            # (loaded via load_csv_trajectory(), which only reads x/y/z and doesn't
            # validate/require stick data at all).
            recording = load_recorded_input(args.csv)
            final_x, final_y = recording[-1]["x"], recording[-1]["y"]
            print(f"Replay: {len(recording)} stick-samples, {recording[-1]['t']:.1f}s recorded "
                  f"duration, from {args.csv}")
            log_start_idx = len(follower.pose_log)
            r = follower.goto_replay(recording)
            devs = [point_to_polyline_dist(p[1], p[2], raw) for p in follower.pose_log[log_start_idx:]]
            metrics = {
                "strategy": args.strategy,
                "total_time_s": r["elapsed"],
                "waypoints_attempted": 1,
                "waypoints_reached": 1 if r["ok"] else 0,
                "unstick_events": follower.unstick_events,
                "hard_stuck_triggers": follower.hard_stuck_triggers,
                "progress_stalled_triggers": follower.progress_stalled_triggers,
                "jump_unstick_events": follower.jump_unstick_events,
                "turn_bursts": follower.turn_bursts,
                "move_actions": follower.move_actions,
                "waypoint_results": [dict(r, waypoint_index=0, target=(final_x, final_y))],
            }
            if devs:
                metrics["deviation_mean"] = sum(devs) / len(devs)
                metrics["deviation_max"] = max(devs)
        elif args.strategy == "graph_replay":
            t0 = time.time()
            unstick_before, hard_before, stalled_before = (follower.unstick_events,
                                                             follower.hard_stuck_triggers,
                                                             follower.progress_stalled_triggers)
            jump_before, turns_before, moves_before = (follower.jump_unstick_events,
                                                         follower.turn_bursts, follower.move_actions)
            log_start_idx = len(follower.pose_log)
            results = drive_graph_to_goal_replay(follower, graph, graph_replay_goal,
                                                  max_hops=args.max_hops, verbose=args.verbose)
            fx, fy, _fz, _fyaw = follower.read_pose()
            final_dist = math.hypot(graph_replay_goal[0] - fx, graph_replay_goal[1] - fy)
            reached_goal = final_dist <= follower.arrival_tol
            replay_hop_count = sum(1 for r in results if r.get("mode") == "replay")
            metrics = {
                "strategy": args.strategy,
                "total_time_s": time.time() - t0,
                "waypoints_attempted": len(results),
                "waypoints_reached": 1 if reached_goal else 0,
                "unstick_events": follower.unstick_events - unstick_before,
                "hard_stuck_triggers": follower.hard_stuck_triggers - hard_before,
                "progress_stalled_triggers": follower.progress_stalled_triggers - stalled_before,
                "jump_unstick_events": follower.jump_unstick_events - jump_before,
                "turn_bursts": follower.turn_bursts - turns_before,
                "move_actions": follower.move_actions - moves_before,
                "waypoint_results": results,
                "final_dist_to_goal": final_dist,
                "replay_hops": replay_hop_count,
                "fallback_hops": len(results) - replay_hop_count,
            }
            devs = [point_to_polyline_dist(p[1], p[2], raw) for p in follower.pose_log[log_start_idx:]]
            if devs:
                metrics["deviation_mean"] = sum(devs) / len(devs)
                metrics["deviation_max"] = max(devs)
        elif not waypoints:
            metrics = {"strategy": args.strategy, "total_time_s": 0.0, "waypoints_attempted": 0,
                       "waypoints_reached": 0, "unstick_events": 0, "hard_stuck_triggers": 0,
                       "progress_stalled_triggers": 0, "jump_unstick_events": 0, "turn_bursts": 0,
                       "move_actions": 0, "waypoint_results": []}
        elif drive_strategy == "pure_pursuit":
            # Different call shape from discrete/continuous: goto_pure_pursuit takes
            # ONE polyline for the whole run rather than being driven per-waypoint by
            # follow_waypoints. Reuse the FULL-RESOLUTION recorded points (raw), not
            # the sparse downsampled `waypoints`, as the polyline - that's the whole
            # point of this strategy (steer at a point ahead along the actual
            # recorded line instead of beelining sparse waypoint-to-waypoint), and
            # truncate it to end at the same final target `--count` implies, so
            # results are comparable to a discrete/continuous run over the same span.
            final_x, final_y = waypoints[-1][0], waypoints[-1][1]
            end_idx = min(range(len(raw)), key=lambda i: math.hypot(raw[i][0] - final_x, raw[i][1] - final_y))
            polyline = raw[:end_idx + 1] if end_idx >= 1 else raw[:2]
            max_time = max(30.0, path_length(polyline) / FORWARD_SPEED_UNITS_PER_S * 2.5)
            print(f"Pure-pursuit polyline: {len(polyline)} raw points, {path_length(polyline):.0f} units, "
                  f"lookahead={args.lookahead}, max_time={max_time:.0f}s")
            log_start_idx = len(follower.pose_log)
            r = follower.goto_pure_pursuit(polyline, lookahead=args.lookahead, max_time=max_time)
            devs = [point_to_polyline_dist(p[1], p[2], raw) for p in follower.pose_log[log_start_idx:]]
            metrics = {
                "strategy": args.strategy,
                "total_time_s": r["elapsed"],
                "waypoints_attempted": 1,
                "waypoints_reached": 1 if r["ok"] else 0,
                "unstick_events": follower.unstick_events,
                "hard_stuck_triggers": follower.hard_stuck_triggers,
                "progress_stalled_triggers": follower.progress_stalled_triggers,
                "jump_unstick_events": follower.jump_unstick_events,
                "turn_bursts": follower.turn_bursts,
                "move_actions": follower.move_actions,
                "waypoint_results": [dict(r, waypoint_index=0, target=(final_x, final_y))],
            }
            if devs:
                metrics["deviation_mean"] = sum(devs) / len(devs)
                metrics["deviation_max"] = max(devs)
        else:
            metrics = follow_waypoints(follower, waypoints, strategy=drive_strategy,
                                        reference_polyline=raw, verbose=args.verbose)
    finally:
        controller.stop()
        controller.close()
        reader.close()

    print(f"\n=== {args.strategy} strategy results ===")
    if args.strategy in ("graph", "graph_replay"):
        status = "REACHED GOAL" if metrics["waypoints_reached"] else "DID NOT REACH GOAL"
        replay_note = ""
        if "replay_hops" in metrics:
            replay_note = f", {metrics['replay_hops']} hop(s) used recorded replay / {metrics['fallback_hops']} fell back to continuous"
        print(f"{status} - {metrics['waypoints_attempted']} hops (replanned each time){replay_note}, "
              f"final_dist_to_goal={metrics['final_dist_to_goal']:.1f}, "
              f"{metrics['total_time_s']:.1f}s total, {metrics['unstick_events']} stuck events "
              f"(hard={metrics['hard_stuck_triggers']} stalled={metrics['progress_stalled_triggers']} "
              f"jump-escalated={metrics['jump_unstick_events']}), "
              f"{metrics['turn_bursts']} turn bursts, {metrics['move_actions']} move actions.")
    else:
        print(f"Reached {metrics['waypoints_reached']}/{metrics['waypoints_attempted']} waypoints "
              f"in {metrics['total_time_s']:.1f}s, {metrics['unstick_events']} stuck events "
              f"(hard={metrics['hard_stuck_triggers']} stalled={metrics['progress_stalled_triggers']} "
              f"jump-escalated={metrics['jump_unstick_events']}), "
              f"{metrics['turn_bursts']} turn bursts, {metrics['move_actions']} move actions.")
    if "deviation_mean" in metrics:
        print(f"Path deviation: mean={metrics['deviation_mean']:.1f} units, max={metrics['deviation_max']:.1f} units")
    for r in metrics["waypoint_results"]:
        mode_note = f" mode={r['mode']}" if "mode" in r else ""
        print(f"  wp{r['waypoint_index']}: ok={r['ok']} elapsed={r['elapsed']:.1f}s "
              f"final_dist={r['final_dist']:.1f}{mode_note}")
