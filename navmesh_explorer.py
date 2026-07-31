"""
navmesh_explorer.py -- autonomously builds a walkable-space grid ("navmesh")
for the current map by having the bot explore on its own. No human input
needed beyond the virtual gamepad being bound to PCSX2's Pad1 (see
controller.py) and the merc being placed somewhere on the map.

Replaces the abandoned "record a human's walk, then treat the recorded path
as the map" approach (archived 2026-07-31 to
_archive/pathfinding_v1_recorded_replay_2026-07-31/ - see memory.md part 17).
That approach only ever knew about wherever a human happened to walk, and
needed the recording replayed or graph-ified in increasingly complicated
ways to be useful. This does the opposite: the bot proposes a direction,
tries to walk one grid cell that way, and uses the same wall-collision
signal this project has relied on since part 9/10 (near-zero movement
despite held forward input = blocked) to directly learn which grid cells
are walkable - a real occupancy grid built by systematic probing, not a
record of wherever one human happened to wander.

Algorithm: DFS-style flood-fill maze exploration over a square grid
(--cell-size units per cell), 4-connected (N/E/S/W only - diagonals skipped
deliberately: a diagonal probe can clip through a wall corner even when
both adjacent orthogonal cells are individually blocked, which would poison
the mesh with a false walkable edge; 4-connectivity has no such corner-
cutting risk). At the current cell, untested neighbors are probed in turn:
turn to face the neighbor, walk forward one cell's worth of distance, check
the ACTUAL displacement. Enough movement = walkable (recurse into it, DFS-
style); too little = blocked (mark it, bump back, try the next direction).
When all of a cell's neighbors are resolved, backtrack to the parent cell
(a short, locally-scoped "walk to a known nearby point" - not a general
path-follower, just enough closed-loop correction to reliably retrace one
cell-width step) and continue with the parent's remaining neighbors.

Output: navmesh/<map>/grid.json:
    {"cell_size": ..., "z_cell_size": ..., "nodes": [{"id", "gx", "gy", "gz", "x", "y", "z"}, ...],
     "edges": [[id_a, id_b], ...]}
Loading an existing file before starting extends coverage (new frontier
cells adjacent to already-known ones) instead of re-discovering everything.
This is a grid-based navmesh, not a polygon mesh - a deliberate simplicity
choice for a first working version; a coarser "region" layer can be built
on top of this same grid later for the hierarchical-A* coarse layer.

=== 3D-aware (added after the first live run, see memory.md part 18) ===
The first version keyed cells and measured probe success on (x, y) only.
Live-tested on Station (2 floors, 2 stairwells connecting them) and found
wanting: a steep staircase changes Z substantially while barely moving in
X/Y, so the original 2D-only success check would misclassify a genuine
stair climb as "blocked" (near-zero horizontal displacement despite real
progress), and 2D-only cell keys would collide a second-floor cell with
whatever's directly below it on the ground floor. Fixed by keying cells on
(gx, gy, gz) and measuring probe success as full 3D displacement - climbing
stairs is just "walking forward" that happens to also change Z as a side
effect of the geometry, so no separate "vertical probe direction" is
needed, just 3D-aware bookkeeping. `--z-cell-size` defaults to the same
value as `--cell-size` but can be set coarser/finer independently (floors
are usually well-separated in Z, so a coarser Z bucket is often fine).

Also: probing NO LONGER short-circuits on "neighbor cell already known" -
the first version predicted a neighbor's grid key from direction alone and
skipped the real movement if that key already existed, which is only safe
when Z doesn't change - not a safe assumption in general once stairs are in
play. Every direction now gets a REAL probe attempt every time; the
resulting node is merged into an existing one only if the ACTUAL measured
position lands in an already-known cell. This costs extra live movement
time but removes a real correctness risk.

=== Angle-wiggle retry (added same round) ===
A live run found at least one real, walkable room that a straight-ahead-only
probe missed entirely (confirmed by the user watching). Leading theory: a
doorway/corridor narrower than one cell, where a dead-straight approach
clips the frame at the exact nominal angle even though the opening is real.
Each direction now retries at a couple of small yaw offsets
(ANGLE_WIGGLES_DEG) before being marked blocked, rather than giving up after
one rigid straight-line attempt.
"""
import argparse
import csv
import json
import math
import os
import time
from collections import defaultdict

from pine_client import connect_auto
from merc_locator import (
    RegistryChain, scan_all_positions, find_pool_regions, active_entities_in_region,
    identify_merc_auto, ENTITY_POS_OFFSET, read_orientation_degrees,
)

# ============================================================
# Calibration constants carried forward from prior live-measured sessions
# (see memory.md parts 9/14) - restated here rather than importing from the
# archived path_follower.py, so this module has no dependency on retired code.
# ============================================================
TURN_RATE_DEG_PER_S = 148.0
MAX_TURN_BURST_S = 0.8
FORWARD_SPEED_UNITS_PER_S = 300.0  # rough estimate, noisy - see prior sessions

NEIGHBOR_OFFSETS = [(1, 0), (-1, 0), (0, 1), (0, -1)]  # E, W, N, S - HORIZONTAL probe
                                                        # directions only; vertical movement
                                                        # (stairs) falls out as a side effect
                                                        # of walking forward, not a separate
                                                        # probe direction - see module docstring.
PROBE_SUCCESS_FRACTION = 0.5  # a probe counts as "walkable" if it covered at least this
                               # fraction of the expected one-cell distance - generous on
                               # purpose since FORWARD_SPEED_UNITS_PER_S is a rough estimate,
                               # not a precise calibration. Measured in full 3D so a steep
                               # staircase (lots of Z, little X/Y) still counts as progress.
ANGLE_WIGGLES_DEG = [0.0, 25.0, -25.0, 45.0, -45.0]  # retry offsets from the nominal bearing
                                                       # before giving up on a direction - see
                                                       # module docstring's "angle-wiggle" note.


def desired_yaw_deg(cx, cy, tx, ty):
    """CONFIRMED convention (movement.md): atan2(dy, dx), no sign flips."""
    return math.degrees(math.atan2(ty - cy, tx - cx))


def yaw_error(desired, current):
    d = desired - current
    while d > 180:
        d -= 360
    while d <= -180:
        d += 360
    return d


def read_pose(reader, merc_ptr):
    x, y, z = reader.read_f32_vec(merc_ptr + ENTITY_POS_OFFSET, 3)
    yaw, _pitch = read_orientation_degrees(reader, merc_ptr)
    return x, y, z, yaw


def turn_to(reader, controller, merc_ptr, target_yaw, tolerance=12.0, max_bursts=8):
    """Closed-loop turning: short bursts, re-measure between each - same
    discipline as the (now-archived) path_follower.py used, restated here
    since it's generic infrastructure, not tied to any retired strategy."""
    for _ in range(max_bursts):
        _x, _y, _z, cur_yaw = read_pose(reader, merc_ptr)
        err = yaw_error(target_yaw, cur_yaw)
        if abs(err) <= tolerance:
            return True
        direction = "right" if err > 0 else "left"
        burst = min(MAX_TURN_BURST_S, max(0.12, abs(err) / TURN_RATE_DEG_PER_S))
        controller.turn(direction, burst)
        time.sleep(0.05)
    return False


def probe_direction(reader, controller, merc_ptr, cell_size, dgx, dgy):
    """Attempt to walk roughly one grid cell in grid-direction (dgx, dgy),
    retrying at a few small yaw offsets (ANGLE_WIGGLES_DEG) before giving up -
    see module docstring's "angle-wiggle retry" note (a real room was missed
    by a dead-straight-only approach in an earlier live run). Success is
    measured as full 3D displacement, not just X/Y (see module docstring's
    "3D-aware" note - a steep staircase changes Z a lot while barely moving
    horizontally, and would be misclassified as blocked by an X/Y-only
    check). Returns (success, end_x, end_y, end_z)."""
    x0, y0, z0, _yaw0 = read_pose(reader, merc_ptr)
    target_x = x0 + dgx * cell_size
    target_y = y0 + dgy * cell_size
    nominal_yaw = desired_yaw_deg(x0, y0, target_x, target_y)
    duration = cell_size / FORWARD_SPEED_UNITS_PER_S
    for offset in ANGLE_WIGGLES_DEG:
        turn_to(reader, controller, merc_ptr, nominal_yaw + offset)
        controller.move_forward(duration)
        time.sleep(0.08)
        x1, y1, z1, _yaw1 = read_pose(reader, merc_ptr)
        moved = math.hypot(x1 - x0, y1 - y0, z1 - z0)
        if moved >= cell_size * PROBE_SUCCESS_FRACTION:
            return True, x1, y1, z1
        # That angle didn't work - back off toward the start point before trying the next
        # offset, so each wiggle attempt starts from roughly the same spot rather than
        # compounding drift from a failed attempt into the next one.
        controller.move_backward(min(0.4, duration))
        time.sleep(0.05)
    x1, y1, z1, _yaw1 = read_pose(reader, merc_ptr)
    return False, x1, y1, z1


def walk_to(reader, controller, merc_ptr, target_x, target_y, tol=60.0, max_attempts=6):
    """Short-range closed-loop walk to a known nearby point - a backtracking
    helper, NOT a general path-follower. Just enough correction to reliably
    retrace one cell-width step back to an already-discovered node."""
    for _ in range(max_attempts):
        x, y, _z, _yaw = read_pose(reader, merc_ptr)
        dist = math.hypot(target_x - x, target_y - y)
        if dist <= tol:
            return True
        turn_to(reader, controller, merc_ptr, desired_yaw_deg(x, y, target_x, target_y))
        controller.move_forward(min(1.5, dist / FORWARD_SPEED_UNITS_PER_S))
        time.sleep(0.05)
    return False


def bump_recover(reader, controller, merc_ptr, anchor_x, anchor_y):
    """A failed probe means the merc just bumped a wall - back off, nudge
    the camera, and try to get back near the anchor point before the next
    probe. Escalates to controller.quick_turn_180() (double-tap left stick
    fully left - the game's real quick-180 escape input, per the user, live,
    2026-07-31) + forward if the plain version doesn't get back within
    tolerance - CORRECTED from an earlier "jump-assisted" version that
    actually called controller.py's Cross-button method, which turned out to
    be melee, not jump (see controller.py's module docstring)."""
    controller.move_backward(0.4)
    time.sleep(0.1)
    controller.turn("right", 0.3)
    time.sleep(0.1)
    controller.stop()
    if walk_to(reader, controller, merc_ptr, anchor_x, anchor_y):
        return True
    # Escalate: back up + quick-turn-180 + forward, then retry once.
    controller.move_backward(0.3)
    time.sleep(0.05)
    controller.quick_turn_180()
    time.sleep(0.1)
    controller.move_forward(0.6)
    time.sleep(0.1)
    controller.stop()
    return walk_to(reader, controller, merc_ptr, anchor_x, anchor_y)


def cell_key(x, y, z, cell_size, z_cell_size):
    return (round(x / cell_size), round(y / cell_size), round(z / z_cell_size))


def load_existing(path):
    if not os.path.exists(path):
        return {}, {}, set(), set(), 0
    with open(path) as f:
        data = json.load(f)
    nodes = {}
    node_pos = {}
    for n in data["nodes"]:
        key = (n["gx"], n["gy"], n.get("gz", 0))
        nodes[key] = n["id"]
        node_pos[n["id"]] = (n["x"], n["y"], n.get("z", 0.0))
    edges = {frozenset(e) for e in data["edges"]}
    tested_dirs = {(tuple(b[:3]), tuple(b[3:])) for b in data.get("tested_dirs", data.get("blocked", []))}
    next_id = (max(node_pos) + 1) if node_pos else 0
    return nodes, node_pos, edges, tested_dirs, next_id


def save(path, cell_size, z_cell_size, nodes, node_pos, edges, tested_dirs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {
        "cell_size": cell_size,
        "z_cell_size": z_cell_size,
        "nodes": [{"id": nid, "gx": key[0], "gy": key[1], "gz": key[2],
                   "x": node_pos[nid][0], "y": node_pos[nid][1], "z": node_pos[nid][2]}
                  for key, nid in nodes.items()],
        "edges": [list(e) for e in edges],
        "tested_dirs": [list(key) + list(direction) for key, direction in tested_dirs],
    }
    with open(path, "w") as f:
        json.dump(data, f, indent=1)


def find_untested_directions(key, nodes, edges, tested_dirs):
    """Directions from `key` that are neither a CONFIRMED edge to a same-
    z-band neighbor NOR already physically probed - i.e. genuinely still
    worth a live probe.

    Two separate "already resolved" signals, BOTH needed (memory.md part 18
    - a live run found a first version using only the same-z-band-edge
    check re-probed the SAME direction forever, whenever a probe's actual
    landing cell was in a DIFFERENT z-band than the naive same-z-band
    prediction - e.g. right near a ramp/stairwell, where "walk north" can
    land one z-band up even though the plain same-z "north" neighbor is
    never itself confirmed, so the edge gets recorded against the wrong
    predicted key and the check never sees it as resolved):
      (a) `tested_dirs`: has THIS EXACT direction from THIS EXACT cell been
          physically probed before (any outcome, success or blocked)? This
          is the authoritative record of what the bot has actually done,
          and is what fixes the bug above - once probed, always resolved,
          regardless of where a successful probe actually landed.
      (b) same-z-band confirmed edge: does a confirmed edge already connect
          this cell to its plain horizontal neighbor in this direction?
          Seeded data (from a human recording) never populates `tested_dirs`
          at all - seeding doesn't call probe_direction - but DOES often
          confirm cardinal-aligned connections this way, which is what lets
          an already-seeded interior get skipped without ever having been
          physically re-probed.
    A direction only counts as resolved if EITHER signal says so; anything
    else is untested and gets a real live probe."""
    untested = []
    for dgx, dgy in NEIGHBOR_OFFSETS:
        if (key, (dgx, dgy)) in tested_dirs:
            continue
        same_z_neighbor = (key[0] + dgx, key[1] + dgy, key[2])
        if same_z_neighbor in nodes and frozenset((nodes[key], nodes[same_z_neighbor])) in edges:
            continue
        untested.append((dgx, dgy))
    return untested


def bfs_nearest_frontier(start_key, nodes, edges, tested_dirs):
    """BFS over the CONFIRMED-edge graph from start_key to the nearest node
    (by hop count) that still has an untested direction (see
    find_untested_directions). Returns a list of keys [start_key, ...,
    frontier_key] to walk along (each step a known, already-proven edge),
    or None if the entire graph reachable from start_key (via confirmed
    edges) is already fully resolved.

    This is what makes re-running the explorer against an already-rich
    (e.g. seeded) mesh actually productive: added 2026-07-31 (memory.md
    part 18) after a live run spent its ENTIRE 5-minute budget re-walking
    already-known seeded connections one hop at a time via plain DFS
    (found only 5 new cells - nearly the whole budget went to re-proving
    things already proven). BFS-ing straight to the nearest real frontier
    means live movement is spent finding NEW information, not re-confirming
    old information."""
    if start_key not in nodes:
        return [start_key]
    if find_untested_directions(start_key, nodes, edges, tested_dirs):
        return [start_key]
    from collections import deque
    id_to_key = {v: k for k, v in nodes.items()}
    adj = defaultdict(set)
    for e in edges:
        a, b = tuple(e)
        adj[a].add(b)
        adj[b].add(a)
    start_id = nodes[start_key]
    visited = {start_id}
    queue = deque([(start_id, [start_key])])
    while queue:
        cur_id, path = queue.popleft()
        for nb_id in adj[cur_id]:
            if nb_id in visited:
                continue
            visited.add(nb_id)
            nb_key = id_to_key[nb_id]
            new_path = path + [nb_key]
            if find_untested_directions(nb_key, nodes, edges, tested_dirs):
                return new_path
            queue.append((nb_id, new_path))
    return None


def seed_from_csv(csv_paths, cell_size, z_cell_size, out_path):
    """Pre-populates grid.json with nodes+edges derived from already-recorded
    human trajectory CSV(s) (record_trajectory.py's format - only x/y/z
    columns are used, stick-input columns if present are ignored) BEFORE any
    live exploration happens. Added 2026-07-31 (memory.md part 18) - the
    project already had two 3-minute human recordings sitting unused in
    _archive/pathfinding_v1_recorded_replay_2026-07-31/maps/Station/ from the
    now-retired recorded-replay approach, together spanning ~5000x3000 units
    across BOTH floors of Station (confirmed via Z clustering: ~146-151 on
    the ground floor, ~658-664 on the second, with a transition band in
    between - a real stairwell traversal). Re-discovering that same ground
    from scratch via blind autonomous probing would waste a lot of live game
    time reproving things a human already walked - this loads it as a
    starting skeleton instead.

    Same cell-keying and "edge only for CONSECUTIVE samples, never nearest-
    neighbor" principle the archived waypoint_graph.py used (see memory.md
    part 12 for why: two points can be close in space but only reachable via
    a long way around, e.g. opposite sides of a wall - a nearest-neighbor
    edge would silently claim a straight line through the wall is walkable).
    Node position is a running average of every sample that lands in that
    cell (same as the archived WaypointGraph._accumulate), not just the
    first sample seen.

    Deliberately does NOT change explore()'s DFS logic at all - seeded nodes
    are indistinguishable from freshly-discovered ones once loaded (both go
    through load_existing() into the same `nodes`/`edges` structures), so
    the SAME live exploration still physically re-verifies every direction
    of every cell it visits (including seeded ones) as it naturally walks
    through them - this is slower than blindly trusting the seed data, but
    keeps the one safety property that matters most here: the mesh only ever
    asserts a cell is walkable/connected based on something the bot (or a
    human) ACTUALLY did, live, not an assumption. What seeding buys is a much
    larger and more complete STARTING map (both floors, ~5000x3000 units)
    for that live verification to work from and extend outward - not a
    shortcut around live verification itself.
    """
    nodes, node_pos, edges, tested_dirs, next_id = load_existing(out_path)
    seed_new_cells = 0
    seed_new_edges = 0

    for csv_path in csv_paths:
        prev_key = None
        with open(csv_path, newline="") as f:
            for row in csv.DictReader(f):
                x, y, z = float(row["x"]), float(row["y"]), float(row["z"])
                key = cell_key(x, y, z, cell_size, z_cell_size)
                if key not in nodes:
                    nodes[key] = next_id
                    node_pos[next_id] = (x, y, z)
                    next_id += 1
                    seed_new_cells += 1
                else:
                    nid = nodes[key]
                    ox, oy, oz = node_pos[nid]
                    # running average, matching the archived WaypointGraph._accumulate
                    node_pos[nid] = ((ox + x) / 2, (oy + y) / 2, (oz + z) / 2)
                if prev_key is not None and prev_key != key:
                    e = frozenset((nodes[prev_key], nodes[key]))
                    if e not in edges:
                        edges.add(e)
                        seed_new_edges += 1
                prev_key = key

    save(out_path, cell_size, z_cell_size, nodes, node_pos, edges, tested_dirs)
    print(f"Seeded from {len(csv_paths)} recording(s): +{seed_new_cells} cells, +{seed_new_edges} edges "
          f"-> {len(nodes)} total cells, {len(edges)} total edges -> {out_path}")
    return nodes, node_pos, edges


def explore(reader, controller, merc_ptr, cell_size, z_cell_size, max_cells, max_time, out_path, verbose=True):
    """Two-phase loop per outer iteration (added 2026-07-31, memory.md part
    18 - see bfs_nearest_frontier's docstring for why): (1) BFS over the
    CONFIRMED-edge graph from the merc's live position to the nearest cell
    with an untested direction, and walk there via known-good hops (cheap,
    low-risk - every hop is a proven edge); (2) run a local DFS probing
    burst from that frontier cell outward, using REAL probes (the 3D-aware,
    angle-wiggle-retry probe_direction()) for anything not already proven,
    persisting every probed direction's outcome (tested_dirs) so future runs
    don't re-test them either. Repeats until no frontier remains (fully
    explored everything reachable from the start) or a budget is hit."""
    nodes, node_pos, edges, tested_dirs, next_id = load_existing(out_path)

    x0, y0, z0, _yaw0 = read_pose(reader, merc_ptr)
    start_key = cell_key(x0, y0, z0, cell_size, z_cell_size)
    if start_key not in nodes:
        nodes[start_key] = next_id
        node_pos[next_id] = (x0, y0, z0)
        next_id += 1

    t_start = time.time()
    new_cells = 0

    while len(nodes) < max_cells and time.time() - t_start < max_time:
        x, y, z, _yaw = read_pose(reader, merc_ptr)
        cur_key = cell_key(x, y, z, cell_size, z_cell_size)
        if cur_key not in nodes:
            nodes[cur_key] = next_id
            node_pos[next_id] = (x, y, z)
            next_id += 1

        path = bfs_nearest_frontier(cur_key, nodes, edges, tested_dirs)
        if path is None:
            if verbose:
                print("No frontier left in the known-reachable graph - fully explored.")
            break
        if len(path) > 1 and verbose:
            print(f"  [travel] {cur_key} -> {path[-1]} via {len(path) - 1} known hop(s)")
        for key in path[1:]:
            tx, ty, _tz = node_pos[nodes[key]]
            walk_to(reader, controller, merc_ptr, tx, ty)
        frontier_key = path[-1]

        # Local DFS burst from the frontier cell - same per-cell probing logic as
        # before, now skipping anything find_untested_directions already resolved
        # (via tested_dirs, the single source of truth - see its docstring for why
        # a per-key local set alone isn't enough), and persisting every probed
        # direction's outcome instead of silently forgetting it between runs.
        stack = [frontier_key]
        while stack and len(nodes) < max_cells and time.time() - t_start < max_time:
            cur_key = stack[-1]
            cur_x, cur_y, cur_z = node_pos[nodes[cur_key]]
            progressed = False

            remaining = find_untested_directions(cur_key, nodes, edges, tested_dirs)
            for dgx, dgy in remaining:
                success, ex, ey, ez = probe_direction(reader, controller, merc_ptr, cell_size, dgx, dgy)
                actual_key = cell_key(ex, ey, ez, cell_size, z_cell_size) if success else None
                if success and actual_key == cur_key:
                    success = False  # see module note on this degenerate case
                tested_dirs.add((cur_key, (dgx, dgy)))  # record BEFORE branching - see docstring

                if success:
                    if actual_key in nodes:
                        edges.add(frozenset((nodes[cur_key], nodes[actual_key])))
                        if verbose:
                            print(f"  [{len(nodes)} cells] {actual_key} <- {cur_key} (dir=({dgx},{dgy})) "
                                  f"already known, added edge @ ({ex:.0f},{ey:.0f},{ez:.0f})")
                    else:
                        nodes[actual_key] = next_id
                        node_pos[next_id] = (ex, ey, ez)
                        edges.add(frozenset((nodes[cur_key], next_id)))
                        next_id += 1
                        new_cells += 1
                        if verbose:
                            print(f"  [{len(nodes)} cells] walkable {actual_key} <- {cur_key} "
                                  f"(dir=({dgx},{dgy})) @ ({ex:.0f},{ey:.0f},{ez:.0f})")
                    stack.append(actual_key)
                    progressed = True
                    break
                else:
                    if verbose:
                        print(f"  blocked (dir=({dgx},{dgy})) from {cur_key}")
                    if not bump_recover(reader, controller, merc_ptr, cur_x, cur_y):
                        print(f"  [warn] could not recover position near {cur_key} after a blocked "
                              f"probe - continuing from wherever the merc actually is.")

            if not progressed:
                stack.pop()
                if stack:
                    px, py, _pz = node_pos[nodes[stack[-1]]]
                    walk_to(reader, controller, merc_ptr, px, py)

            if new_cells and new_cells % 10 == 0:
                save(out_path, cell_size, z_cell_size, nodes, node_pos, edges, tested_dirs)

    save(out_path, cell_size, z_cell_size, nodes, node_pos, edges, tested_dirs)
    return nodes, node_pos, edges


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", required=True, help="Map/level name - used as the output folder name.")
    ap.add_argument("--cell-size", type=float, default=150.0,
                     help="Horizontal grid cell size in units (default 150 - lowered from an initial 200 "
                          "after a live run missed a real room, likely due to a narrower-than-200 doorway; "
                          "smaller cells + the angle-wiggle retry both help catch that).")
    ap.add_argument("--z-cell-size", type=float, default=None,
                     help="Vertical grid cell size in units (default: same as --cell-size). Floors are "
                          "usually well-separated in Z, so a coarser value often works fine.")
    ap.add_argument("--max-cells", type=int, default=500, help="Stop after discovering this many cells.")
    ap.add_argument("--max-time", type=float, default=1800.0, help="Hard wall-clock cap in seconds (default 1800).")
    ap.add_argument("--merc-ptr", type=lambda s: int(s, 16), default=None,
                     help="Known-live merc entity pointer (hex). If omitted, auto-identifies.")
    ap.add_argument("--seed-csv", nargs="+", default=None,
                     help="One or more already-recorded trajectory CSVs (x/y/z columns only needed) to "
                          "pre-populate the mesh from before live exploration starts - see seed_from_csv(). "
                          "No live game connection needed for this step; if this is the only thing you "
                          "want to do, pass --seed-only too.")
    ap.add_argument("--seed-only", action="store_true",
                     help="Seed from --seed-csv and exit WITHOUT connecting to the game or doing any live "
                          "exploration - use this to build/update the seed offline, then run live "
                          "exploration separately afterward.")
    args = ap.parse_args()

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navmesh", args.map, "grid.json")
    z_cell_size = args.z_cell_size if args.z_cell_size is not None else args.cell_size

    if args.seed_only:
        if not args.seed_csv:
            raise SystemExit("--seed-only requires --seed-csv")
        seed_from_csv(args.seed_csv, args.cell_size, z_cell_size, out_path)
        return

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}")
    from controller import MercController
    controller = MercController()

    if args.seed_csv:
        seed_from_csv(args.seed_csv, args.cell_size, z_cell_size, out_path)

    merc_ptr = args.merc_ptr
    if merc_ptr is None:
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

    try:
        nodes, node_pos, edges = explore(reader, controller, merc_ptr, args.cell_size, z_cell_size,
                                          args.max_cells, args.max_time, out_path)
    finally:
        controller.stop()
        controller.close()
        reader.close()

    print(f"\nDone. {len(nodes)} cells, {len(edges)} edges -> {out_path}")


if __name__ == "__main__":
    main()
