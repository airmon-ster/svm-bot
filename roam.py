"""
roam.py -- first live end-to-end integration of the full pipeline: navmesh
(navmesh_explorer.py's grid) + hierarchical A* (hierarchical_astar.py) + RVO
(rvo.py) + controller.py's movement primitives. Repeatedly picks a random
reachable navmesh node as a goal, plans a route with hierarchical_astar,
and drives it with continuous steering toward the next waypoint -
decomposed into forward/strafe/turn via rvo.py's velocity_to_stick_input
(the same forward=cos(err)/strafe=sin(err) construction goto_continuous
validated live in the now-archived path_follower.py, memory.md part 12).

RVO's compute_avoidance_velocity() is called every tick with WHATEVER
dynamic agents are known about - currently always an empty list, since this
project has no live second-agent tracking yet (memory.md part 20 - spy
position tracking is still CLAUDE.md's original open goal). With an empty
agent list it's a pure passthrough (returns the preferred velocity
unchanged), so this run exercises the full pipeline's plumbing end-to-end
for the first time, without yet exercising real avoidance behavior. That's
deliberate: get the integration wired and validated live before real
avoidance logic ever has anything to react to.

Stuck detection/recovery is a lightweight reimplementation of the same
rolling-window-progress + two-tier escalation pattern validated in the
archived path_follower.py (parts 10-11) - restated here since that file is
retired, not revived from it.

Usage:
    python roam.py --map Station --duration 600
"""
import argparse
import json
import math
import os
import random
import time

from pine_client import connect_auto
from merc_locator import (
    RegistryChain, scan_all_positions, find_pool_regions, active_entities_in_region,
    identify_merc_auto, ENTITY_POS_OFFSET, read_orientation_degrees,
)
from controller import MercController
from hierarchical_astar import load_grid, hierarchical_astar, nearest_node, path_length
from rvo import compute_avoidance_velocity, velocity_to_stick_input, recommended_avoidance_radius
from aimlock import compute_aim_error, error_to_stick

FORWARD_SPEED_UNITS_PER_S = 300.0  # rough estimate, see movement.md
ARRIVAL_TOL = 80.0
TICK_S = 0.15
TRUE_COLLISION_RADIUS = 80.0  # placeholder single-agent "personal space" - no second
                              # agent tracked yet, see module docstring
STUCK_WINDOW_S = 3.0
STUCK_MIN_PROGRESS = 40.0
UNSTICK_ESCALATE_AFTER = 2
SWIVEL_AMPLITUDE = 0.4   # extra right-stick deflection layered onto normal steering
SWIVEL_PERIOD_S = 4.0    # one full left-right sweep every N seconds

HOTSPOT_GIVEUP_DIST = 1500.0  # units - untuned first-pass guess (memory.md part 36): if the spy is
                               # farther than this from its OWN nearest hotspot, treat it as not
                               # threatening any objective right now and fall back to normal
                               # patrol/random roaming instead of computing an intercept point that
                               # would still just pull toward wherever the spy happens to be. Re-tune
                               # live if this triggers too eagerly (gives up while the spy is still
                               # meaningfully close to something) or too rarely (never gives up).


def swivel_offset(t):
    """A slow side-to-side camera sweep layered onto normal steering, so the
    merc visually scans its surroundings while moving instead of only ever
    looking exactly toward its next waypoint - matches its intended live use
    case (CLAUDE.md's original goal: watching for the spy). Safe to just add
    to the corrective turn_x from velocity_to_stick_input rather than
    replacing it: forward/strafe are recomputed fresh every tick relative to
    whatever the CURRENT yaw actually is (see drive_one_hop), so the merc
    keeps making real progress toward its target regardless of which way
    the added sweep has the camera pointed at any given instant - it just
    means the path taken involves a bit more strafing to compensate, which
    is an acceptable trade for actually looking around."""
    return SWIVEL_AMPLITUDE * math.sin(2 * math.pi * t / SWIVEL_PERIOD_S)


def read_pose(reader, merc_ptr, pose_log=None):
    """`pose_log`, if given, is a list this appends (elapsed_wallclock,
    x, y, z, yaw) to on every read - added 2026-07-31 (memory.md part 21) so
    a live run's actual trajectory can be analyzed afterward for dwell-time
    hotspots (repeatedly-visited/stuck-in-place areas), instead of trying to
    infer that from scrollback."""
    x, y, z = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
    yaw, _pitch = read_orientation_degrees(reader, merc_ptr)
    if pose_log is not None:
        pose_log.append((time.time(), x, y, z, yaw))
    return x, y, z, yaw


def identify(reader, controller):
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


class Unstick:
    """Rolling-window progress check + two-tier (plain backup+turn, then
    quick-turn-180+forward) recovery - see module docstring for why this is a
    lightweight restatement of the archived path_follower.py's validated
    pattern, not a revival of that module.

    Tier 2 was originally "backup + jump + turn + forward" - CORRECTED
    2026-07-31 after the user watched this live and pointed out the button
    this project had been calling jump() is actually melee (see
    controller.py's module docstring) - every "jump-assisted recovery" this
    project ever documented (memory.md parts 10/11, movement.md) was actually
    melee-assisted the whole time. Replaced with the user's real escape
    technique: `controller.quick_turn_180()` (double-tap left stick fully
    left) then a forward hold. UNVERIFIED BY THIS AGENT as of this change -
    re-confirm live before trusting it the way the old (wrong) melee version
    had been empirically trusted."""

    def __init__(self):
        self.window = []
        self.consecutive = 0
        self.dist_at_last = None

    def reset_window(self):
        self.window = []

    def progress_stalled(self, dist):
        now = time.time()
        self.window.append((now, dist))
        while len(self.window) > 1 and now - self.window[1][0] >= STUCK_WINDOW_S:
            self.window.pop(0)
        oldest_t, oldest_dist = self.window[0]
        if now - oldest_t < STUCK_WINDOW_S:
            return False
        return (oldest_dist - dist) < STUCK_MIN_PROGRESS

    def recover(self, controller, dist):
        if self.dist_at_last is not None and (self.dist_at_last - dist) >= STUCK_MIN_PROGRESS:
            self.consecutive = 0
        self.consecutive += 1
        self.dist_at_last = dist
        controller.stop()
        if self.consecutive < UNSTICK_ESCALATE_AFTER:
            controller.move_backward(0.4)
            time.sleep(0.1)
            controller.turn("right", 0.3)
        else:
            controller.move_backward(0.3)
            time.sleep(0.05)
            controller.quick_turn_180()
            time.sleep(0.1)
            controller.move_forward(0.6)
        time.sleep(0.1)
        controller.stop()
        self.reset_window()


def drive_one_hop(reader, controller, merc_ptr, tx, ty, avoidance_radius, hop_time, verbose=True,
                   pose_log=None, spy_ptr=None):
    """Continuous RVO-steered movement toward ONE target point (2D -
    horizontal-plane only, matching every other steering law in this
    project; vertical movement across stairs happens as a side effect of
    walking into them, not a separate control axis). Returns (ok, unstick)
    - ok is True if arrival_tol was reached within hop_time.

    `spy_ptr`, if given, hands camera ownership to aimlock.py's bearing/
    pitch-to-target math instead of velocity_to_stick_input's own
    heading-error turn_x + the swivel sweep - see roam.py module docstring
    and the plan this was built under (memory.md part 23's paused aimbot
    note). forward/strafe are UNCHANGED either way: both are already
    computed relative to the CURRENT yaw regardless of what the camera is
    doing, so movement doesn't care whether the camera is chasing the path
    heading or locked onto the spy. UNVERIFIED LIVE until aimlock.py's own
    standalone (merc-stationary) pitch check has been watched on screen -
    see aimlock.py's module docstring for why pitch specifically still
    needs that check."""
    unstick = Unstick()
    t_start = time.time()
    while time.time() - t_start < hop_time:
        x, y, z, yaw = read_pose(reader, merc_ptr, pose_log)
        dist = math.hypot(tx - x, ty - y)
        if dist <= ARRIVAL_TOL:
            controller.stop()
            return True, unstick
        pref_vel = ((tx - x) / dist * FORWARD_SPEED_UNITS_PER_S,
                    (ty - y) / dist * FORWARD_SPEED_UNITS_PER_S)
        adjusted = compute_avoidance_velocity(pref_vel, (x, y), [], avoidance_radius,
                                               FORWARD_SPEED_UNITS_PER_S)
        forward, strafe, turn_x = velocity_to_stick_input(adjusted, yaw)
        if spy_ptr is not None:
            _yaw, pitch = read_orientation_degrees(reader, merc_ptr)
            spy_pos = reader.read_f32_vec(spy_ptr + ENTITY_POS_OFFSET, 3)
            yaw_err, pitch_err = compute_aim_error((x, y, z), yaw, pitch, spy_pos)
            turn_x, turn_y = error_to_stick(yaw_err, pitch_err)
            controller.set_move_strafe_look(forward, strafe, turn_x, turn_y)
        else:
            turn_x = max(-1.0, min(1.0, turn_x + swivel_offset(time.time())))
            controller.set_move_strafe_turn(forward, strafe, turn_x)
        time.sleep(TICK_S)
        x2, y2, _z2, _yaw2 = read_pose(reader, merc_ptr, pose_log)
        dist2 = math.hypot(tx - x2, ty - y2)
        if unstick.progress_stalled(dist2):
            if verbose:
                print(f"      stalled at ({x2:.0f},{y2:.0f}), dist={dist2:.0f} - recovering "
                      f"(tier {min(unstick.consecutive + 1, 2)})")
            unstick.recover(controller, dist2)
    controller.stop()
    return False, unstick


def load_hotspots(map_name):
    """Returns the list of {"name","x","y","z"} dicts logged by log_hotspot.py
    for this map, or [] if none exist yet (hotspot-biasing is then a no-op -
    see main())."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", map_name, "hotspots.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def nearest_hotspot(hotspots, pos):
    """Returns the hotspot dict closest (2D, X/Y - matches every other
    goal/steering computation in this project) to `pos`, or None if
    `hotspots` is empty."""
    if not hotspots:
        return None
    x, y, _z = pos
    return min(hotspots, key=lambda h: math.hypot(h["x"] - x, h["y"] - y))


def intercept_point(spy_pos, hotspot_pos, t=0.5):
    """Rough first-draft "guard the objective" point: a fraction `t` of the
    way from the spy toward its nearest hotspot (0=at the spy, 1=at the
    hotspot; default 0.5=straight midpoint) - per the user's own framing,
    2026-07-31: "the merc should probably try to be between them and the
    closest hotspot," not chase the spy directly or camp the hotspot.
    2D (X/Y) only, matching every other goal computation here; Z is carried
    from hotspot_pos purely because nearest_node() wants SOME Z and the
    hotspot's own logged Z is as reasonable a guess as any for a rough
    draft - not derived from real terrain height at the intercept point."""
    sx, sy, _sz = spy_pos
    hx, hy, hz = hotspot_pos
    return (sx + (hx - sx) * t, sy + (hy - sy) * t, hz)


def pick_goal(nodes, edges, node_ids, start_id, cluster_size, blocked_edges, spy_target_node=None):
    """Returns (goal_id, path), or (None, None) if no route was found after
    retries. When `spy_target_node` is given (the navmesh node nearest
    whatever the current priority target is - the spy's live position, or
    (part 32/36) a hotspot-intercept point between the spy and its nearest
    hotspot - see main()), tries routing there FIRST instead of picking
    uniformly at random; falls back to the existing random-retry loop if
    that route doesn't exist (e.g. blacklisted edges nearby) so a
    temporarily-unreachable target doesn't stall the whole run - the merc
    just resumes normal random roaming until a route opens back up."""
    if spy_target_node is not None and spy_target_node != start_id:
        path = hierarchical_astar(nodes, edges, start_id, spy_target_node, cluster_size=cluster_size,
                                   blocked_edges=blocked_edges)
        if path is not None and len(path) >= 2:
            return spy_target_node, path
    for _attempt in range(20):
        goal_id = random.choice(node_ids)
        if goal_id == start_id:
            continue
        path = hierarchical_astar(nodes, edges, start_id, goal_id, cluster_size=cluster_size,
                                   blocked_edges=blocked_edges)
        if path is not None and len(path) >= 2:
            return goal_id, path
    return None, None


def load_persistent_blacklist(path):
    if not os.path.exists(path):
        return set()
    with open(path) as f:
        data = json.load(f)
    return {frozenset(pair) for pair in data}


def save_persistent_blacklist(path, blocked_edges):
    with open(path, "w") as f:
        json.dump([list(e) for e in blocked_edges], f, indent=1)


def drive_to_goal(reader, controller, merc_ptr, nodes, edges, goal_id, cluster_size,
                   avoidance_radius, hop_time=8.0, max_total_time=60.0, verbose=True, pose_log=None,
                   blocked_edges=None, blacklist_path=None, spy_ptr=None):
    """Replans from the ACTUAL live position before every single hop and
    blacklists an edge if driving it fails, instead of blindly walking a
    path computed once - same fix, same reasoning, as the archived
    path_follower.py's drive_graph_to_goal (memory.md part 14): a navmesh
    edge only proves connectivity was found (possibly via a wiggled
    approach angle during exploration), not that a straight-line chord
    between the two points is walkable. Found live this session
    (memory.md part 21) after roam.py's first version drove a single
    precomputed path's waypoints blindly and walked into the same wall
    repeatedly, because the failing hop's straight-line steering wasn't
    the same route the wiggle-retry probe originally succeeded with.

    Also guards against a SECOND real bug found live the same session,
    identical to one the archived path_follower.py's drive_graph_to_goal
    already hit and fixed (memory.md part 14): two navmesh nodes can end up
    closer together than ARRIVAL_TOL (real recorded/probed positions
    cluster tightly in some spots, e.g. near a stairwell) - if the plan's
    very next node is already trivially "arrived at" from the current
    position, drive_one_hop reports instant success without the merc
    moving at all, and since nothing moved, the next replan proposes the
    EXACT same trivial hop again - an infinite loop that looks live like
    the merc just stopped dead ("3 steps forward and stopped", the user's
    exact live report). Fixed the same way: walk forward through the
    computed path past every node already within ARRIVAL_TOL before
    picking the real drive target, so one replan consumes as many
    trivially-satisfied nodes as needed instead of looping on one forever.

    `blocked_edges` (a set, mutated in place) is now caller-owned and shared
    across the WHOLE run (all legs), not recreated fresh per call - a THIRD
    real bug found live this session (memory.md part 21) via dwell-time
    analysis of an actual 5-minute run: a genuinely bad edge blacklisted
    during one leg was forgotten the instant the next leg started (each
    call used to create its own local `blocked_edges = set()`), so a later
    leg that happened to route through the same bad spot had to rediscover
    it from scratch. If `blacklist_path` is given, every newly-blacklisted
    edge is saved there immediately, so the lesson also survives across
    separate `python roam.py` invocations, not just within one run.

    Also detects OSCILLATION - immediately re-traversing the reverse of the
    last hop (A->B then B->A) - as a stuck condition even though each
    individual hop technically reached arrival_tol. Found live the same
    session: nodes 445/446 were only ~156 units apart and the planner kept
    alternating between them for a large chunk of a leg's time budget
    without any net progress toward the real goal, because `drive_one_hop`
    only ever asks "did THIS hop's own target get reached", which say yes
    every single time - the failure is only visible one level up, in the
    sequence of hops itself.

    Returns True if goal_id's position was reached."""
    if blocked_edges is None:
        blocked_edges = set()
    last_hop = None
    t_start_all = time.time()
    while time.time() - t_start_all < max_total_time:
        x, y, z, _yaw = read_pose(reader, merc_ptr, pose_log)
        gx, gy, _gz, _a, _b, _c = nodes[goal_id]
        if math.hypot(gx - x, gy - y) <= ARRIVAL_TOL:
            return True
        start_id = nearest_node(nodes, x, y, z)
        path = hierarchical_astar(nodes, edges, start_id, goal_id, cluster_size=cluster_size,
                                   blocked_edges=blocked_edges)
        if path is None or len(path) < 2:
            if verbose:
                print(f"    no route to goal avoiding {len(blocked_edges)} blocked edge(s) - giving up")
            return False
        target_i = 1
        while (target_i < len(path) - 1
               and math.hypot(nodes[path[target_i]][0] - x, nodes[path[target_i]][1] - y) <= ARRIVAL_TOL):
            target_i += 1
        from_id, target_id = path[target_i - 1], path[target_i]
        tx, ty, _tz = nodes[target_id][:3]
        if verbose:
            hop_dist = math.hypot(tx - x, ty - y)
            skipped = target_i - 1
            skip_note = f", skipped {skipped} trivially-arrived node(s)" if skipped else ""
            print(f"    hop {from_id}->{target_id} ({hop_dist:.0f} units, "
                  f"{len(path) - target_i} hops remain in current plan{skip_note})")
        ok, _unstick = drive_one_hop(reader, controller, merc_ptr, tx, ty, avoidance_radius,
                                      hop_time, verbose=verbose, pose_log=pose_log, spy_ptr=spy_ptr)
        oscillating = ok and last_hop == (target_id, from_id)
        last_hop = (from_id, target_id)
        if not ok or oscillating:
            blocked_edges.add(frozenset((from_id, target_id)))
            if blacklist_path:
                save_persistent_blacklist(blacklist_path, blocked_edges)
            if verbose:
                reason = "oscillating (reversed the previous hop)" if oscillating else f"failed after {hop_time:.0f}s"
                print(f"    hop {from_id}->{target_id} {reason} - blacklisted "
                      f"({len(blocked_edges)} total), replanning")
    return False


def write_pose_log(path, pose_log):
    import csv
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "x", "y", "z", "yaw"])
        for t, x, y, z, yaw in pose_log:
            w.writerow([f"{t:.3f}", f"{x:.3f}", f"{y:.3f}", f"{z:.3f}", f"{yaw:.2f}"])


def analyze_dwell_time(pose_log, cell_size=100.0, min_dwell_s=15.0, top_n=10):
    """Buckets logged positions into `cell_size`-unit grid cells and sums how
    much wall-clock time was spent in each - added 2026-07-31 (memory.md part
    21) to empirically find "stuck in the same spot" hotspots from a live
    run's actual trajectory, instead of guessing from scrollback. Prints the
    top `top_n` cells by dwell time and flags any exceeding `min_dwell_s` as
    likely stuck/problematic areas worth cross-referencing against nearby
    navmesh edges for blacklisting. Returns the flagged hotspots as a list of
    (x, y, seconds) tuples."""
    if len(pose_log) < 2:
        print("Not enough samples to analyze dwell time.")
        return []
    dwell = {}
    cell_pos_sum = {}
    cell_count = {}
    for i in range(len(pose_log) - 1):
        t0, x0, y0, _z0, _yaw0 = pose_log[i]
        t1, _x1, _y1, _z1, _yaw1 = pose_log[i + 1]
        dt = t1 - t0
        if dt <= 0 or dt > 5.0:
            continue  # skip anomalous gaps so they don't inflate one cell's dwell time
        key = (round(x0 / cell_size), round(y0 / cell_size))
        dwell[key] = dwell.get(key, 0.0) + dt
        px, py = cell_pos_sum.get(key, (0.0, 0.0))
        cell_pos_sum[key] = (px + x0, py + y0)
        cell_count[key] = cell_count.get(key, 0) + 1

    ranked = sorted(dwell.items(), key=lambda kv: kv[1], reverse=True)
    print(f"\n=== Dwell-time analysis ({cell_size:.0f}-unit cells) ===")
    hotspots = []
    for key, seconds in ranked[:top_n]:
        n = cell_count[key]
        avg_x = cell_pos_sum[key][0] / n
        avg_y = cell_pos_sum[key][1] / n
        flag = " <-- HOTSPOT" if seconds >= min_dwell_s else ""
        print(f"  cell {key} @ ~({avg_x:.0f},{avg_y:.0f}): {seconds:.1f}s ({n} samples){flag}")
        if seconds >= min_dwell_s:
            hotspots.append((avg_x, avg_y, seconds))
    if not hotspots:
        print(f"  No cell exceeded {min_dwell_s:.0f}s dwell time - no clear stuck hotspot found.")
    return hotspots


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", required=True)
    ap.add_argument("--duration", type=float, default=600.0, help="Total roam duration in seconds.")
    ap.add_argument("--cluster-size", type=int, default=4)
    ap.add_argument("--leg-max-time", type=float, default=60.0,
                     help="Max seconds to spend trying to reach any one randomly-picked goal "
                          "before giving up and picking a new one.")
    ap.add_argument("--log-csv", default=None,
                     help="Path to write a timestamped (x,y,z,yaw) log of every pose read this run "
                          "(default: pose_log_<timestamp>.csv next to this script) - used for "
                          "post-run dwell-time analysis, see analyze_dwell_time().")
    ap.add_argument("--track-spy-ptr", default=None,
                     help="Hex entity pointer (e.g. from spy_tracker.py) to (1) camera-lock onto via "
                          "aimlock.py while roaming - hands turn_x/turn_y over to bearing/pitch-to-"
                          "target math instead of path-heading + swivel - and (2) bias goal selection "
                          "toward the spy's live position instead of picking randomly, see "
                          "pick_goal(). forward/strafe (actual navigation) are unaffected by (1) "
                          "either way. Live-confirmed 2026-07-31 (memory.md parts 26-27): camera "
                          "tracking held on target through a full autonomous roam, including passing "
                          "directly over the spy.")
    args = ap.parse_args()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    controller = MercController()
    merc_ptr = identify(reader, controller)
    print(f"[merc-ptr] 0x{merc_ptr:08x}")

    grid_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", args.map, "grid.json")
    nodes, edges = load_grid(grid_path)
    print(f"Loaded {len(nodes)} nodes, {len(edges)} edges from {grid_path}")

    blacklist_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", args.map,
                                   "blacklist.json")
    blocked_edges = load_persistent_blacklist(blacklist_path)
    print(f"Loaded {len(blocked_edges)} persistently-blacklisted edge(s) from {blacklist_path}")

    avoidance_radius = recommended_avoidance_radius(TRUE_COLLISION_RADIUS, FORWARD_SPEED_UNITS_PER_S, TICK_S)
    node_ids = list(nodes.keys())
    pose_log = []
    spy_ptr = int(args.track_spy_ptr, 16) if args.track_spy_ptr else None
    if spy_ptr is not None:
        print(f"[track-spy] camera-locking onto 0x{spy_ptr:08x} while roaming (aimlock.py) - "
              f"UNVERIFIED LIVE, see aimlock.py's module docstring")
    hotspots = load_hotspots(args.map) if spy_ptr is not None else []
    if hotspots:
        print(f"[hotspot-intercept] {len(hotspots)} hotspot(s) loaded for map '{args.map}' - "
              f"ROUGH DRAFT: merc will try to sit between the spy and its nearest hotspot instead of "
              f"chasing the spy directly, see intercept_point()")

    t_start = time.time()
    legs_attempted = 0
    legs_reached = 0
    try:
        while time.time() - t_start < args.duration:
            # Pick a random goal with a real route, WITHOUT calling read_pose (and
            # appending to pose_log) on every rejected attempt - a real bug found live
            # this session (memory.md part 21): as the persistent blacklist grows, more
            # random picks have no valid route, and the old code re-read pose and
            # `continue`d with NO sleep at all on each rejection - a busy loop that (once
            # the blacklist was large enough) spun fast enough to flood the pose log with
            # tens of thousands of near-duplicate samples in a single tick's worth of
            # real wall-clock time, which then showed up as a fake "86 second dwell"
            # hotspot in the analysis - an artifact of this bug, not a real stuck spot.
            x, y, z, _yaw = read_pose(reader, merc_ptr)
            start_id = nearest_node(nodes, x, y, z)

            spy_target_node = None
            if spy_ptr is not None:
                spy_pos = reader.read_f32_vec(spy_ptr + ENTITY_POS_OFFSET, 3)
                sx, sy, sz = spy_pos
                tx_bias = ty_bias = tz_bias = None
                target_label = None
                if hotspots:
                    hs = nearest_hotspot(hotspots, spy_pos)
                    spy_to_hotspot_dist = math.hypot(hs["x"] - sx, hs["y"] - sy)
                    if spy_to_hotspot_dist > HOTSPOT_GIVEUP_DIST:
                        print(f"  spy is {spy_to_hotspot_dist:.0f} units from its nearest hotspot "
                              f"('{hs['name']}') - beyond the {HOTSPOT_GIVEUP_DIST:.0f} give-up "
                              f"threshold, not intercepting this leg (normal patrol instead)")
                    else:
                        tx_bias, ty_bias, tz_bias = intercept_point(spy_pos, (hs["x"], hs["y"], hs["z"]))
                        target_label = f"intercept point toward '{hs['name']}'"
                else:
                    tx_bias, ty_bias, tz_bias = sx, sy, sz
                    target_label = "spy"

                if tx_bias is not None:
                    dist_to_bias = math.hypot(tx_bias - x, ty_bias - y)
                    if dist_to_bias <= ARRIVAL_TOL:
                        # Already at/near the priority target - hold here (aimlock.py's camera-lock
                        # keeps tracking the SPY regardless of what's being chased) instead of
                        # picking a fresh goal, random or otherwise, which would just walk away again.
                        print(f"  already near {target_label} (dist={dist_to_bias:.0f}) - holding")
                        time.sleep(1.0)
                        continue
                    spy_target_node = nearest_node(nodes, tx_bias, ty_bias, tz_bias)

            goal_id, path = pick_goal(nodes, edges, node_ids, start_id, args.cluster_size, blocked_edges,
                                       spy_target_node)
            if path is None:
                print("  20 consecutive goal picks had no valid route - blacklist may be "
                      "over-fragmenting the graph; pausing 2s before retrying.")
                time.sleep(2.0)
                continue
            read_pose(reader, merc_ptr, pose_log)  # log the sample that actually starts this leg
            legs_attempted += 1
            if goal_id != spy_target_node:
                chase_note = ""
            elif hotspots:
                chase_note = " [intercepting spy<->hotspot]"
            else:
                chase_note = " [chasing spy]"
            print(f"[leg {legs_attempted}] -> node {goal_id} @ ({nodes[goal_id][0]:.0f},"
                  f"{nodes[goal_id][1]:.0f},{nodes[goal_id][2]:.0f}){chase_note} - initial plan {len(path)} "
                  f"waypoints, {path_length(path, nodes):.0f} units (replanned every hop, see "
                  f"drive_to_goal)")
            remaining = args.duration - (time.time() - t_start)
            ok = drive_to_goal(reader, controller, merc_ptr, nodes, edges, goal_id, args.cluster_size,
                                avoidance_radius, hop_time=8.0,
                                max_total_time=min(args.leg_max_time, max(1.0, remaining)),
                                pose_log=pose_log, blocked_edges=blocked_edges,
                                blacklist_path=blacklist_path, spy_ptr=spy_ptr)
            legs_reached += int(ok)
            print(f"  {'reached' if ok else 'gave up on this leg (time budget or no route)'}")
    finally:
        controller.stop()
        controller.close()
        reader.close()
        log_path = args.log_csv or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), f"pose_log_{int(time.time())}.csv")
        write_pose_log(log_path, pose_log)
        print(f"\n{len(pose_log)} pose samples logged to {log_path}")
        analyze_dwell_time(pose_log)
        print(f"{len(blocked_edges)} edge(s) persistently blacklisted -> {blacklist_path}")

    print(f"\nDone. {legs_reached}/{legs_attempted} legs reached in {time.time() - t_start:.0f}s.")


if __name__ == "__main__":
    main()
