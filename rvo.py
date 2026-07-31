"""
rvo.py -- Reciprocal Velocity Obstacles (RVO, van den Berg et al. 2008) for
local, per-tick dynamic-obstacle avoidance. Layered UNDER
hierarchical_astar.py's waypoint routing: A* computes WHERE to go
(long-range, static-geometry-aware, from navmesh_explorer.py's grid), RVO
computes HOW to move THIS tick without colliding with another MOVING agent -
neither replaces the other. Static walls/geometry are the navmesh's job;
RVO only ever reasons about other dynamic agents (e.g. the spy, per
CLAUDE.md's original "know where the spy is" goal, or any other tracked
moving entity).

Pure math module - no live game dependency, fully offline-testable (see
rvo_selftest() at the bottom, and memory.md part 20 for validation
results). The live integration point (`velocity_to_stick_input`, converting
an RVO-adjusted world-space velocity into forward/strafe/turn stick input
via controller.py, matching goto_continuous's forward=cos(err)/
strafe=sin(err) decomposition from the archived path_follower.py) is
included but UNVERIFIED LIVE - this project has never had a live 2-player
match to track a second real agent's position/velocity in, so there is
nothing to test the live bridge against yet. Do not trust
velocity_to_stick_input() as "confirmed working" the way this project's own
discipline requires (see CLAUDE.md/memory.md's repeated "verify
empirically, don't assume" pattern) until it has been.

=== Why classic RVO, not the later ORCA refinement ===
The 2011 ORCA follow-up (Optimal Reciprocal Collision Avoidance) truncates
the collision cone by a time horizon and solves a linear program over all
agents' half-plane constraints simultaneously - built for scenes with many
simultaneous agents, where the extra complexity earns its keep. This
project will realistically only ever need to avoid ONE other agent at a
time (a 1v1 merc/spy match) plus perhaps a couple more in a future
multi-player mode - a problem this small doesn't need a full LP solver, and
implementing ORCA's more intricate truncated-cone geometry from memory
carries real risk of a subtle, hard-to-catch sign/case error. The original,
simpler RVO construction (an infinite collision cone in velocity space,
apex shifted to the AVERAGE of both agents' velocities so each takes half
the avoidance responsibility) is easier to derive from first principles,
easier to verify with straightforward geometric tests, and is exactly what
was asked for by name.

=== Known limitation, found via offline sweep testing (memory.md part 20) ===
Because this construction reacts to the CURRENT relative position (not a
predicted future one the way ORCA's time-horizon truncation does), it only
starts deflecting once an approaching agent's straight-line direction
geometrically falls inside the cone - which narrows as agents get farther
apart. At high closing speed and/or a coarse control-tick rate, two agents
can close a meaningful chunk of distance before that reaction engages at
all. A sweep across this project's realistic speed range (150-450 units/s,
matching the merc's measured ~272-338 units/s forward speed, memory.md part
9) and plausible tick rates (0.15-0.5s) found GENUINE collisions (agents
ending up closer than their true collision radius) when the avoidance
radius used for the cone geometry wasn't padded well beyond the true
collision radius - e.g. avoidance_radius=150 against a true_collision_radius
of 80 let agents get as close as 25-45 units apart in the worst tested
combinations. `recommended_avoidance_radius()` below gives an empirically-
checked (not rigorously proven) starting margin - RE-VALIDATE (see
rvo_selftest() and the sweep methodology) if real speed, tick rate, or
collision radius change meaningfully from what was tested here.

=== Algorithm summary ===
For agent A (the merc) avoiding agent B (e.g. the spy):
1. Build the collision cone: apex at (pref_vel_A + vel_B) / 2, axis along
   the direction from A to B, half-angle = asin(combined_radius / distance).
2. If A's preferred velocity falls inside that cone, clip it to the nearest
   cone boundary ray (still centered on the reciprocal apex) - otherwise
   leave it unchanged (no collision predicted, no need to react).
3. If A and B are already closer than combined_radius (overlapping),
   skip the cone and just push directly away at max speed - an agreed
   emergency case classic VO/RVO formulations special-case the same way.
Multiple agents are handled by applying this sequentially, nearest agent
first - a practical approximation, not an exact multi-agent solve (see
`compute_avoidance_velocity`'s docstring).
"""
import math


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1])


def _scale(a, s):
    return (a[0] * s, a[1] * s)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _norm(a):
    return math.hypot(a[0], a[1])


def _rotate(a, angle_rad):
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return (a[0] * c - a[1] * s, a[0] * s + a[1] * c)


def avoid_one(pref_vel, pos_a, pos_b, vel_b, combined_radius, max_speed):
    """Adjusts `pref_vel` (agent A's preferred 2D velocity, e.g. direction to
    the next hierarchical_astar waypoint times desired speed) to avoid a
    single other agent B. See module docstring for the construction.
    `combined_radius` should already include both agents' physical radii
    plus any desired safety margin. Returns an adjusted 2D velocity -
    identical to `pref_vel` if no collision is predicted."""
    rel_pos = _sub(pos_b, pos_a)
    dist = _norm(rel_pos)
    if dist < 1e-6:
        return pref_vel  # degenerate - exactly coincident, nothing sane to compute

    if dist <= combined_radius:
        # Already overlapping - emergency separation, ignore preferred velocity
        # entirely and push A directly away from B at full speed.
        away = _scale(rel_pos, -1.0 / dist)
        return _scale(away, max_speed)

    apex = _scale(_add(pref_vel, vel_b), 0.5)
    half_angle = math.asin(min(1.0, combined_radius / dist))
    axis = _scale(rel_pos, 1.0 / dist)  # unit vector from A to B

    rel_to_apex = _sub(pref_vel, apex)
    rel_to_apex_len = _norm(rel_to_apex)
    if rel_to_apex_len < 1e-9:
        # pref_vel IS the reciprocal apex (both agents share the exact same average
        # velocity) - arbitrarily break the tie by deflecting right of the collision axis.
        rel_to_apex = _rotate(axis, math.pi / 2)
        rel_to_apex_len = 1.0

    cos_angle_to_axis = max(-1.0, min(1.0, _dot(rel_to_apex, axis) / rel_to_apex_len))
    angle_to_axis = math.acos(cos_angle_to_axis)
    in_front = _dot(rel_to_apex, axis) > 0

    if not (in_front and angle_to_axis < half_angle):
        return pref_vel  # outside the cone - no collision predicted

    # Inside the cone - clip to the NEAREST boundary ray (whichever side pref_vel leans
    # toward), still centered on the reciprocal apex.
    cross = axis[0] * rel_to_apex[1] - axis[1] * rel_to_apex[0]
    boundary_angle = half_angle if cross < 0 else -half_angle
    boundary_dir = _rotate(axis, boundary_angle)  # unit length
    projected_len = max(_dot(rel_to_apex, boundary_dir), 0.0)
    adjusted = _add(apex, _scale(boundary_dir, projected_len))

    speed = _norm(adjusted)
    if speed > max_speed:
        adjusted = _scale(adjusted, max_speed / speed)
    return adjusted


def compute_avoidance_velocity(pref_vel, pos_a, agents_b, combined_radius, max_speed):
    """Applies avoid_one() sequentially against every entry in `agents_b`
    (list of (pos_b, vel_b) tuples), nearest agent first. A practical
    approximation for the small number of simultaneous agents this project
    will realistically ever need (see module docstring's "why classic RVO"
    section) - not an exact simultaneous multi-agent solve the way a full
    ORCA linear-program pass would be."""
    agents_sorted = sorted(agents_b, key=lambda ab: _norm(_sub(ab[0], pos_a)))
    v = pref_vel
    for pos_b, vel_b in agents_sorted:
        v = avoid_one(v, pos_a, pos_b, vel_b, combined_radius, max_speed)
    return v


def recommended_avoidance_radius(true_collision_radius, max_speed, tick_dt, safety_factor=2.0):
    """Empirically-derived (see module docstring's "known limitation" section
    and memory.md part 20's sweep), NOT a rigorous analytical bound: a
    starting-point avoidance radius for `compute_avoidance_velocity`'s
    `combined_radius` argument, padded well beyond the agents' true
    collision radius to compensate for classic RVO's lack of predictive
    time-horizon lookahead. `safety_factor=2.0` matched or exceeded every
    tested combination in the sweep (150-450 units/s, 0.15-0.5s tick rate,
    true_collision_radius=80) - re-run the sweep methodology instead of
    trusting this blindly if actual speed/tick-rate/collision-radius differ
    meaningfully from what was tested."""
    return true_collision_radius + safety_factor * max_speed * tick_dt


def estimate_velocity(pos_prev, pos_cur, dt):
    """Estimates a 2D velocity from consecutive position reads - the PS2
    entity struct has no stored velocity field (see CLAUDE.md's "Deferred -
    come back to this" project-checkpoint note), so any agent's velocity
    (the merc's own, or another tracked agent's) must be derived this way.
    `dt` must be the real elapsed time between the two reads, not an
    assumed tick rate - see this project's own turn-rate-measurement
    gotchas (movement.md) for why trusting an assumed interval instead
    of a measured one has bitten this project before."""
    if dt <= 0:
        return (0.0, 0.0)
    return ((pos_cur[0] - pos_prev[0]) / dt, (pos_cur[1] - pos_prev[1]) / dt)


def velocity_to_stick_input(desired_vel, cur_yaw_deg, max_turn_ratio=1.0):
    """Converts a world-space desired velocity into (forward, strafe, turn_x)
    stick deflections relative to `cur_yaw_deg` - same decomposition
    goto_continuous used in the archived path_follower.py (part 12):
    forward = cos(err), strafe = sin(err), where err is the signed angle
    from current facing to the desired velocity's bearing. Magnitude of
    `desired_vel` beyond a unit direction is not used for stick deflection
    (the virtual pad only takes -1..1 deflection, not an absolute speed) -
    only its direction matters here.

    UNVERIFIED LIVE (see module docstring) - there is no live second agent
    to test avoidance against yet, so this bridge from RVO's output to
    actual stick input has not been exercised against the real game at all.
    Flag/re-verify before trusting it, per this project's standing practice.
    """
    speed = math.hypot(desired_vel[0], desired_vel[1])
    if speed < 1e-6:
        return 0.0, 0.0, 0.0
    desired_yaw = math.degrees(math.atan2(desired_vel[1], desired_vel[0]))
    err = desired_yaw - cur_yaw_deg
    while err > 180:
        err -= 360
    while err <= -180:
        err += 360
    err_rad = math.radians(err)
    forward = math.cos(err_rad)
    strafe = math.sin(err_rad)
    turn_x = max(-1.0, min(1.0, (err / 120.0) * max_turn_ratio))
    return forward, strafe, turn_x


# ============================================================
# Offline self-test - no game needed. Run directly: python rvo.py
# ============================================================

def _simulate_head_on(dt=0.35, ticks=200, speed=450.0, avoidance_radius=None,
                       true_collision_radius=80.0, max_speed=None, start_gap=500.0):
    """Two agents starting `start_gap` units apart on a direct head-on
    collision course, each independently running RVO against the other
    every tick, at roughly this PROJECT's real scale (speed/dt matching the
    merc's measured ~300 units/s forward speed and a plausible tick rate -
    see path_follower.py's FORWARD_SPEED_UNITS_PER_S in the archived code,
    movement.md - rather than arbitrary toy units).

    `avoidance_radius` (used for the RVO cone geometry) is deliberately
    LARGER than `true_collision_radius` (each agent's real hitbox-ish
    size) - the classic (non-time-horizon-truncated) RVO cone reacts based
    on CURRENT distance, not a predicted future one, so at realistic
    closing speeds and tick rates it can still let agents graze closer
    than its own nominal radius before the geometry "notices" the
    approaching collision and reacts (see module docstring's "why classic
    RVO" section, and memory.md part 20 for how this was found: an
    earlier, tighter-margin version of this exact test failed). A safety
    margin between the avoidance radius and the true collision radius is
    the standard, well-justified mitigation for this - agents keep their
    distance well before actual contact would occur, giving the geometry
    room to react before it matters. Returns the minimum distance ever
    reached between them - should stay above `true_collision_radius` if
    avoidance is working, using the padded `avoidance_radius` for the
    RVO math itself. `avoidance_radius`/`max_speed` default to
    recommended_avoidance_radius()/`speed` respectively if not given."""
    if max_speed is None:
        max_speed = speed
    if avoidance_radius is None:
        avoidance_radius = recommended_avoidance_radius(true_collision_radius, max_speed, dt)
    pos_a, pos_b = [0.0, 0.0], [start_gap, 0.0]
    vel_a, vel_b = (speed, 0.0), (-speed, 0.0)
    min_dist = _norm(_sub(tuple(pos_b), tuple(pos_a)))
    for _ in range(ticks):
        pref_a = (speed, 0.0)  # A always "wants" to go straight at B
        pref_b = (-speed, 0.0)  # B always "wants" to go straight at A
        new_vel_a = compute_avoidance_velocity(pref_a, tuple(pos_a), [(tuple(pos_b), vel_b)],
                                                avoidance_radius, max_speed)
        new_vel_b = compute_avoidance_velocity(pref_b, tuple(pos_b), [(tuple(pos_a), vel_a)],
                                                avoidance_radius, max_speed)
        vel_a, vel_b = new_vel_a, new_vel_b
        pos_a[0] += vel_a[0] * dt
        pos_a[1] += vel_a[1] * dt
        pos_b[0] += vel_b[0] * dt
        pos_b[1] += vel_b[1] * dt
        d = _norm(_sub(tuple(pos_b), tuple(pos_a)))
        min_dist = min(min_dist, d)
    return min_dist, true_collision_radius


def rvo_selftest():
    results = []

    # 1. No collision predicted: B far away, moving perpendicular, paths don't cross.
    pref = (1.0, 0.0)
    adjusted = avoid_one(pref, (0.0, 0.0), (5.0, 50.0), (0.0, 1.0), combined_radius=1.0, max_speed=2.0)
    ok = adjusted == pref
    results.append(("no-collision case leaves velocity unchanged", ok, adjusted))

    # 2. Head-on collision predicted: velocity MUST change from the naive straight-line preference.
    pref = (1.0, 0.0)
    adjusted = avoid_one(pref, (0.0, 0.0), (5.0, 0.0), (-1.0, 0.0), combined_radius=1.0, max_speed=2.0)
    ok = adjusted != pref and _norm(adjusted) <= 2.0 + 1e-9
    results.append(("head-on case deflects away from straight-line", ok, adjusted))

    # 3. Emergency overlap: agents already closer than combined_radius -> push straight apart at max speed.
    adjusted = avoid_one((1.0, 0.0), (0.0, 0.0), (0.5, 0.0), (0.0, 0.0), combined_radius=1.0, max_speed=2.0)
    expected = (-2.0, 0.0)
    ok = abs(adjusted[0] - expected[0]) < 1e-6 and abs(adjusted[1] - expected[1]) < 1e-6
    results.append(("overlap case pushes directly away at max speed", ok, adjusted))

    # 4. Full simulation: two agents on a head-on course never actually collide, at
    #    realistic project-scale speed/distance/radius (see _simulate_head_on's docstring
    #    for why the avoidance radius is padded above the true collision radius).
    min_dist, true_radius = _simulate_head_on()
    ok = min_dist >= true_radius
    results.append((f"simulated head-on never collides (min_dist={min_dist:.1f}, "
                     f"true_collision_radius={true_radius:.1f})", ok, min_dist))

    # 5. velocity_to_stick_input sanity: facing exactly the desired direction -> pure forward.
    forward, strafe, turn_x = velocity_to_stick_input((1.0, 0.0), cur_yaw_deg=0.0)
    ok = abs(forward - 1.0) < 1e-6 and abs(strafe) < 1e-6 and abs(turn_x) < 1e-6
    results.append(("velocity_to_stick_input: aligned facing -> pure forward", ok, (forward, strafe, turn_x)))

    # 6. velocity_to_stick_input: desired direction 90 deg right of facing -> pure strafe.
    forward, strafe, turn_x = velocity_to_stick_input((0.0, 1.0), cur_yaw_deg=0.0)
    ok = abs(forward) < 1e-6 and abs(strafe - 1.0) < 1e-6
    results.append(("velocity_to_stick_input: 90deg off -> pure strafe", ok, (forward, strafe, turn_x)))

    print(f"{'PASS' if all(r[1] for r in results) else 'FAIL'} - {sum(r[1] for r in results)}/{len(results)} checks")
    for name, ok, val in results:
        print(f"  [{'OK' if ok else 'FAIL'}] {name}: {val}")
    return all(r[1] for r in results)


if __name__ == "__main__":
    rvo_selftest()
