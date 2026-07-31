"""
merc_locator.py - find and read the merc's live position + mine count in a
running Chaos Theory session with NO prior knowledge, no manual debugger
work, and no hardcoded heap addresses.

Implements the registry pointer-chain documented in memory.md
("Session 2026-07-30 (movement re-test + pointer-chain SOLVED)"):

    1. read32(STATIC_REGISTRY_ROOT)   -> object registry pointer (heap, changes every boot)
    2. read32(registry + 0x30)        -> entity/object array base
    3. read32(registry + 0x34)        -> element count (~600-1000, varies as objects spawn/despawn)
    4. scan array[0..count) for the entity of interest
    5. entity + 0x90/0x94/0x98        -> X/Y/Z position (+0x9C = W, constant 1.0)

STATIC_REGISTRY_ROOT (0x004EC98C) is a static/.data address, not heap -
CONFIRMED restart-persistent (memory.md "Session 2026-07-30 (part 4 -
RESTART VALIDATION)"): the user did a full PCSX2 restart + game relaunch,
and this root still resolved to a valid registry with zero prior
knowledge, zero breakpoints, zero pattern searches.

The hard part - "which entity in the array is actually the merc" - is
solved for the *unattended* case now too. See identify_merc()'s docstring
for the interactive (human move-test) version, and identify_merc_auto()
for the fully automated version that uses controller.py's virtual gamepad
to move the merc itself (memory.md "Session 2026-07-30 (part 5)" confirmed
the movement pipeline actually works end-to-end). There is still no known
static flag that means "this is the locally-controlled player" - the
discriminator field CLAUDE.md/memory.md documented at +0x2DC turned out
NOT to be distinctive - so both identification paths rely on the same
fully general signal: an entity's position changes exactly when the merc
moves, whether that move was a human or the script itself.

Also reads yaw + pitch orientation via read_orientation_degrees() - both
DECODED to real degrees (memory.md "Session 2026-07-30 (part 7)"): a
16-bit BAM encoding confirmed via an automated continuous turn (yaw wraps
cleanly every 65536 raw units = 360 deg; pitch is clamped, not wrapping,
same scale applied by inference - see ENTITY_PITCH_OFFSET's comment for
the confidence caveat).

Run directly for a self-test / demo:
    python merc_locator.py                  # interactive human move-test
    python merc_locator.py --auto-move       # fully automated, no human
Optional, for cross-checking THIS session only (NOT required, NOT a
general solution - see --verify-merc/--verify-mine below):
    python merc_locator.py --verify-merc 0x008BE400 --verify-mine 0x008BDC40
"""
import argparse
import math
import struct
import sys
import time

from pine_client import connect_auto
from spy_scanner import is_sane

# ============================================================
# Static root - see module docstring for the persistence caveat.
# ============================================================
STATIC_REGISTRY_ROOT = 0x004EC98C

REGISTRY_ARRAY_PTR_OFFSET = 0x30
REGISTRY_ARRAY_COUNT_OFFSET = 0x34

ENTITY_POS_OFFSET = 0x90          # X,Y,Z,W as 4x float32
ENTITY_DISCRIMINATOR_OFFSET = 0x2DC  # documented by CLAUDE.md/memory.md - see caveat below
ENTITY_THROWABLE_COUNT_OFFSET = 0x34C  # grenade count (CLAUDE.md) / mine count (this session)
ENTITY_NEARBY_ARRAY_PTR_OFFSET = 0x230
ENTITY_NEARBY_ARRAY_COUNT_OFFSET = 0x234

# Facing/heading direction - DECODED (memory.md "Session 2026-07-30 (part 7
# - heading decode)"). Both fields are INT16, not one int32 - the earlier
# "+0x114 as a 32-bit value" reading was an artifact: the upper 16 bits
# (+0x116/0x117) are just a sign-extension echo of the lower 16 bits, not a
# separate field, and +0x112/0x113 ("gap") is the same echo for +0x110.
#
# YAW (+0x114, int16) - confirmed via an automated continuous right-stick
# turn (controller.py) sampled every 0.2s: climbs/wraps cleanly at the
# 16-bit boundary, ~65536 raw units per full revolution, zero
# irregularities across 10+ full rotations. This is a standard 16-bit BAM
# (Binary Angle Measurement) encoding:
#     yaw_degrees = raw_int16 * (360.0 / 65536.0)
# Positive raw = clockwise turn (right stick pushed right = increasing
# raw = confirmed visually "turned right" by the user).
#
# PITCH (+0x110, int16) - same automated-turn technique, right-stick
# vertical this time. Unlike yaw, it does NOT wrap - it's clamped at
# hard limits (held rock-steady at the same value for 5+ seconds once
# maxed out, this session: -13069 to +13219). Applying the SAME
# 65536=360deg scale as yaw (reasonable - almost certainly the same
# angle-encoding subsystem, not independently proven the way yaw's wrap
# period proved it) gives an on-screen-confirmed-plausible camera limit
# of roughly -71.8deg to +72.6deg. Positive raw = confirmed visually
# "camera tilted toward the sky" (looking up) by the user; negative = down.
# The exact clamp values are THIS SESSION's measurement, not asserted as
# an exact game constant - re-measure if this ever looks off.
ENTITY_PITCH_OFFSET = 0x110    # int16, confirmed = pitch (camera up/down), clamped not wrapping
ENTITY_YAW_OFFSET = 0x114      # int16, confirmed = yaw (facing left/right), wraps every 65536

BAM16_DEGREES_PER_UNIT = 360.0 / 65536.0

# Fields confirmed to change even at rest (free-running timers / an
# unidentified flickering flag) - NOT movement-related, don't treat changes
# here as signal: +0x164 (int16 timer), +0x1EC (int16 timer, and +0x410
# elsewhere in the struct appears to be a duplicate/derived copy of it),
# +0x30D (a flickering flag byte, purpose unknown).

# Sanity bounds for the registry - if these don't hold, STATIC_REGISTRY_ROOT
# probably didn't survive whatever happened (restart, patch, different game).
PLAUSIBLE_ARRAY_BASE = (0x00800000, 0x02000000)
PLAUSIBLE_COUNT = (10, 5000)

# Pool-region detection. FIRST ATTEMPT this session was clustering by
# ARRAY-POINTER-VALUE proximity (the idea in memory.md: character structs
# looked tightly packed in heap address space). That turned out to be a
# dead end when tried at scale: this level's heap has DOZENS of similarly
# tight, similarly sized runs (static props, triggers, effect anchors,
# etc. all get allocated from their own pools too) - tuning the distance
# threshold only traded a handful of giant merged false-positive clusters
# for many small ones, never cleanly isolating the character pool alone.
#
# What DOES cleanly isolate it: characters/pooled-but-currently-unspawned
# slots share an exact, bit-identical "parked" default position (observed
# this session: (0,0,0) for ~113 apparently-transformless slots, plus a
# couple of distinct non-zero defaults shared by 6-9 slots each - one of
# which is exactly the neighborhood containing the merc). Static level
# geometry/props never repeat a position (each was hand-placed), so any
# position value repeated across several DIFFERENT entities is a strong,
# general signal of a dynamic object pool, not level geometry. This does
# require reading every entity's position once (a few hundred single
# reads - not free, but cheap enough to do once at the start of a
# session, and something PINE could batch into one round trip if/when
# it's working - see pine_client.py).
# Tuned empirically against this session's live array (see merc_locator
# tuning notes in memory.md): a loose merge gap (originally tried 15)
# chains together many DIFFERENT small repeat-groups scattered throughout
# the array into one giant false-positive region. A tight gap keeps each
# real pool separate - this session that cleanly isolated the ~24-index
# character-pool region from a much bigger (113-entry) "no live transform"
# (0,0,0) pool sitting nearby, which a looser gap merged them into one.
MIN_POOL_REPEAT = 4      # a position must repeat at least this many times to count as a "parked default"
REGION_MERGE_GAP = 3     # array-index gap allowed between two "parked" slots to treat them as one region
REGION_MARGIN = 6        # widen each detected region by this many indices each side, to catch active (moved) members

Z_RANGE = (-2000, 2000)
XY_RANGE = (-10000, 10000)


# ============================================================
# Step 1-3: static root -> registry -> array
# ============================================================

class RegistryChain:
    def __init__(self, reader):
        self.reader = reader
        self.registry_ptr = None
        self.array_base = None
        self.count = None

    def walk(self):
        self.registry_ptr = self.reader.read_u32(STATIC_REGISTRY_ROOT)
        self.array_base = self.reader.read_u32(self.registry_ptr + REGISTRY_ARRAY_PTR_OFFSET)
        self.count = self.reader.read_u32(self.registry_ptr + REGISTRY_ARRAY_COUNT_OFFSET)

        lo, hi = PLAUSIBLE_ARRAY_BASE
        if not (lo <= self.array_base <= hi):
            raise RuntimeError(
                f"Sanity check failed: array_base=0x{self.array_base:08x} outside "
                f"plausible heap range 0x{lo:08x}-0x{hi:08x}. STATIC_REGISTRY_ROOT "
                f"(0x{STATIC_REGISTRY_ROOT:08x}) may not have survived a restart, "
                f"or the game build/version has changed."
            )
        clo, chi = PLAUSIBLE_COUNT
        if not (clo <= self.count <= chi):
            raise RuntimeError(
                f"Sanity check failed: count={self.count} outside plausible range "
                f"{clo}-{chi}. Same caveat as above."
            )
        return self.registry_ptr, self.array_base, self.count

    def dump_array(self):
        """Returns list of entity pointers, array[0..count). One read per
        <=1024-entry chunk (4KB) to stay well under typical read-size caps."""
        if self.array_base is None:
            self.walk()
        ptrs = []
        CHUNK_ENTRIES = 1024
        for start in range(0, self.count, CHUNK_ENTRIES):
            n = min(CHUNK_ENTRIES, self.count - start)
            raw = self.reader.read_bytes(self.array_base + start * 4, n * 4)
            ptrs.extend(struct.unpack(f"<{n}I", raw))
        return ptrs


# ============================================================
# Step 4a: find dynamic-object pool regions by repeated ("parked") position
# ============================================================

def scan_all_positions(reader, entity_ptrs):
    """One +0x90/+0x94/+0x98 read per entity. The expensive-ish step (a few
    hundred round trips), but it's the only way to see the repeated-default
    signal - and it's a one-time cost per session/reconnect."""
    return [reader.read_f32_vec(ptr + ENTITY_POS_OFFSET, 3) for ptr in entity_ptrs]


def find_pool_regions(entity_ptrs, positions):
    """
    Returns (regions, default_values):
      regions        - list of (lo_index, hi_index) inclusive index ranges,
                        each a candidate dynamic-object pool (character
                        sub-pool or similar), widened by REGION_MARGIN.
      default_values - the set of exact position tuples treated as
                        "parked/inactive" defaults (repeated >= MIN_POOL_REPEAT
                        times across the whole array).
    """
    from collections import Counter
    counts = Counter(positions)
    default_values = {p for p, n in counts.items() if n >= MIN_POOL_REPEAT}
    default_idx = sorted(i for i, p in enumerate(positions) if p in default_values)
    if not default_idx:
        return [], default_values

    runs = []
    run_start = prev = default_idx[0]
    for i in default_idx[1:]:
        if i - prev <= REGION_MERGE_GAP:
            prev = i
        else:
            runs.append((run_start, prev))
            run_start = prev = i
    runs.append((run_start, prev))

    n = len(entity_ptrs)
    widened = sorted((max(0, lo - REGION_MARGIN), min(n - 1, hi + REGION_MARGIN)) for lo, hi in runs)
    merged = []
    for lo, hi in widened:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged, default_values


def active_entities_in_region(entity_ptrs, positions, lo, hi, default_values):
    """Entities in [lo, hi] whose position is NOT one of the parked
    defaults and looks like a plausible real coordinate. Note: (0,0,0) is
    excluded via is_sane()'s near-zero rule even without being counted as
    a formal "default" - most (0,0,0) slots turned out to be entities with
    no real transform at all (~113 of 627 this session), not "parked
    characters", so this is deliberate, not redundant."""
    out = []
    for i in range(lo, hi + 1):
        pos = positions[i]
        if pos in default_values:
            continue
        if is_sane(pos[0], *XY_RANGE) and is_sane(pos[1], *XY_RANGE) and is_sane(pos[2], *Z_RANGE):
            out.append({"index": i, "ptr": entity_ptrs[i], "pos": pos})
    return out


# ============================================================
# Step 4b: identify which active entity is the merc
# ============================================================

XY_LOCKSTEP_TOL = 2.0  # units - see _xy_all_agree()

MOVED_TOL = 10.0  # units - see _moved()


def _moved(before_pos, after_pos, tol=MOVED_TOL):
    """True if `after_pos` is more than `tol` units (X/Y only, same convention
    as _xy_all_agree) away from `before_pos`.

    Found live 2026-07-31 (first session with a real second player in the
    match): identify_merc_auto's original before/after check was exact tuple
    inequality (`before != after`), which correctly ignored a genuinely-still
    entity but ALSO flagged entity index 608 (a non-merc, non-companion
    object observed both this session and in an earlier ad hoc scan) as
    "moved" on sub-1-unit X/Y jitter (e.g. 1641.408->1641.409) every time -
    harmless while there was nothing else live in the pool (608 was simply
    ignored as an unrelated single mover), but once a real second player
    existed to legitimately trigger the ">1 survivor" ambiguity path, 608's
    jitter combined with it to produce "2 candidates that do NOT agree on
    X/Y" and crashed identify_merc_auto entirely. 10.0 units is far below any
    real 2-second forward/strafe hold (observed this project: 150-500+
    units) but comfortably above float32 jitter noise on coordinates in the
    thousands."""
    x0, y0 = before_pos[0], before_pos[1]
    x1, y1 = after_pos[0], after_pos[1]
    return math.hypot(x1 - x0, y1 - y0) > tol


def _xy_all_agree(positions, tol=XY_LOCKSTEP_TOL):
    """True if every (x, y) in `positions` is within `tol` units of the first one.

    Found live 2026-07-30 (graph-navigation session): a genuine X/Y-lockstep
    duplicate group failed identify_merc_auto's exact-tuple set() check even
    though the printed X/Y values matched to 6+ significant digits - the
    underlying float32 bits weren't bit-identical (the duplicate/companion
    entities each get their position synced through a slightly different
    code path - see the class comment below on why duplicates exist at
    all), so `{(x,y), (x,y)}` still had 2 elements. Use a small real-world
    tolerance instead of exact equality - 2.0 units is far below any real
    movement this project cares about, but comfortably above float32
    rounding noise on coordinates in the thousands."""
    if len(positions) <= 1:
        return True
    x0, y0 = positions[0]
    return all(math.hypot(x - x0, y - y0) <= tol for x, y in positions[1:])


def identify_merc(reader, active_candidates, interactive=True, verify_ptr=None):
    """
    What was tried this session to identify "the merc" WITHOUT a live
    differential test, and why each was rejected as a general signal:

      - Discriminator field at entity+0x2DC (documented by CLAUDE.md /
        memory.md as "confirms the entity is a player"): checked across
        the whole character-sub-pool neighborhood this session. Merc's
        value was 0x0 - but so was 9 of the other 10 neighbors' (only one
        unrelated neighbor differed, at 0x228, and it was NOT the merc).
        NOT a usable per-session signal - do not rely on this.

      - A direct "local/current entity" pointer stored on the registry
        object itself (checked every u32-aligned field for ~0x270 bytes
        around the registry base, plus a literal byte-pattern search for
        the merc's own pointer value anywhere within +/-0x1000 of the
        registry): none found. The registry does not appear to expose a
        "who is me" shortcut.

      - Entity+0x230/+0x234 ("nearby entity array", per CLAUDE.md)
        being populated as a proxy for "this is a live/controllable
        character": actively MISLEADING - the merc's own array was empty
        (0/0, consistent with every prior session, solo/practice context)
        while a DIFFERENT, non-merc neighbor in the same cluster had a
        populated array (ptr + count=2). Do not use this as an
        is-the-player signal.

    What DOES work, generally, with no assumptions: the merc's position
    changes exactly when a human moves the merc. If more than one
    "active" (non-default-position) candidate survives the cheap cluster
    filter - which is expected any time other live-updating entities
    (AI, a real second player, camera-follow helpers, etc.) are also in
    the pool - this function asks a human to hold still, then move, and
    keeps only the candidate(s) whose position actually changed. This is
    the exact same technique find_merc_position.py already used for a
    full-RAM scan, just scoped down to a handful of candidates instead of
    all of RAM (much faster, and much less likely to false-positive on
    an unrelated moving object).

    Returns the single identified candidate dict, or raises if it can't
    narrow to exactly one (e.g. non-interactive stdin with >1 candidate).
    """
    if len(active_candidates) == 1:
        return active_candidates[0]
    if len(active_candidates) == 0:
        raise RuntimeError(
            "No active (non-default-position) entities found in any cluster - "
            "either the character pool wasn't detected, or nobody has moved "
            "since spawn. Try again after moving."
        )

    print(f"\n{len(active_candidates)} active candidates - can't tell which is the merc "
          f"without a live move test:")
    for c in active_candidates:
        print(f"  index={c['index']:4d}  ptr=0x{c['ptr']:08x}  pos={c['pos']}")

    def verify_fallback(reason):
        if verify_ptr is not None:
            hit = next((c for c in active_candidates if c["ptr"] == verify_ptr), None)
            if hit is not None:
                print(f"  [TEST-MODE ONLY, not the general path] {reason}, but "
                      f"--verify-merc was given -> selecting 0x{verify_ptr:08x} directly. "
                      f"A real fresh session with no prior ground truth MUST use the "
                      f"interactive move test instead.")
                return hit
        raise RuntimeError(
            f"{len(active_candidates)} active candidates ({reason}) - "
            f"cannot disambiguate automatically. Re-run interactively, or pass "
            f"--verify-merc if you already know the answer for this session."
        )

    if not interactive:
        return verify_fallback("stdin is not interactive")

    try:
        input("\nHold the merc still, then press Enter...")
        before = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in active_candidates}
        input("Now move the merc for a couple seconds, then press Enter...")
        after = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in active_candidates}
    except EOFError:
        return verify_fallback("stdin closed mid-prompt (non-interactive environment)")

    survivors = [c for c in active_candidates if _moved(before[c["ptr"]], after[c["ptr"]])]
    if len(survivors) == 0:
        raise RuntimeError(
            "Move test left 0 candidates - the merc didn't actually move (or moved too "
            "little to register). Try again with a bigger, clearer movement."
        )
    if len(survivors) > 1:
        # Confirmed empirically (memory.md "Session 2026-07-30 (part 4)"): the merc can
        # appear as MULTIPLE distinct heap-allocated entities kept position-synced - not
        # a bug, a real duplicate-registration pattern CLAUDE.md flagged from the start.
        # Grouped by X/Y ONLY (not full X/Y/Z): the same session found a second, related
        # pattern - a "companion" object (camera anchor / collision capsule?) that shares
        # the primary entity's X/Y exactly but sits at a fixed, different Z (observed
        # offset: -55.5). It moves in perfect horizontal lockstep with the real entity, so
        # for movement-based identification purposes X/Y agreement is the right bar - Z
        # can legitimately differ between "real duplicates" this game produces.
        xy_positions = [(after[c["ptr"]][0], after[c["ptr"]][1]) for c in survivors]
        if _xy_all_agree(xy_positions):
            print(f"  Note: {len(survivors)} candidates moved in perfect X/Y lockstep "
                  f"(duplicate registrations and/or a fixed-Z-offset companion object, "
                  f"not real ambiguity). Using index={survivors[0]['index']}.")
            return survivors[0]
        raise RuntimeError(
            f"Move test left {len(survivors)} candidates that do NOT agree on X/Y "
            f"(expected either 1, or several moving in lockstep): {survivors}. "
            f"Either the merc didn't actually move, or something else in the pool moved too."
        )
    return survivors[0]


# Directions tried in order by identify_merc_auto(). More than one exists
# because a single direction can be blocked by a wall/obstacle (confirmed
# real - the user got the merc stuck against a wall during manual testing
# this session), which would otherwise look identical to "the move test
# didn't work at all." Method names match MercController in controller.py.
AUTO_MOVE_SEQUENCE = [
    ("forward", "move_forward"),
    ("strafe_right", "strafe_right"),
    ("backward", "move_backward"),
    ("strafe_left", "strafe_left"),
]


def identify_merc_auto(reader, active_candidates, controller=None, hold_seconds=2.0, settle_seconds=0.3):
    """
    Fully automated version of identify_merc() - no human required. Uses
    controller.py's MercController (a virtual gamepad, confirmed working
    end-to-end as of memory.md "Session 2026-07-30 (part 5)") to actually
    move the merc, then applies the exact same before/after position-diff
    and lockstep-duplicate logic as the interactive version above.

    Tries AUTO_MOVE_SEQUENCE in order, stopping at the first direction that
    produces a clean result. A direction that moves NOTHING (all candidates
    unchanged) is treated as "possibly blocked by geometry," not a hard
    failure - the game genuinely can wall-block the merc, so this tries up
    to 4 different directions before giving up. Requires `vgamepad` +
    ViGEmBus (see controller.py) - imported lazily so read-only uses of
    this module don't need that dependency installed.
    """
    if len(active_candidates) == 1:
        return active_candidates[0]
    if len(active_candidates) == 0:
        raise RuntimeError(
            "No active (non-default-position) entities found in any cluster - "
            "either the character pool wasn't detected, or nobody has moved "
            "since spawn."
        )

    owns_controller = controller is None
    if owns_controller:
        from controller import MercController
        controller = MercController()

    try:
        for label, method_name in AUTO_MOVE_SEQUENCE:
            before = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in active_candidates}
            print(f"  [auto-move] trying {label} ({hold_seconds}s)...")
            getattr(controller, method_name)(hold_seconds)
            time.sleep(settle_seconds)
            after = {c["ptr"]: reader.read_f32_vec(c["ptr"] + ENTITY_POS_OFFSET, 3) for c in active_candidates}

            survivors = [c for c in active_candidates if _moved(before[c["ptr"]], after[c["ptr"]])]
            if not survivors:
                print(f"  [auto-move] {label}: no candidate moved (possibly blocked by "
                      f"geometry) - trying next direction")
                continue

            # X/Y-only grouping, not full X/Y/Z - see identify_merc()'s comment on the
            # same check for why (duplicate registrations + a fixed-Z-offset companion
            # object are both real, confirmed patterns in this game, not bugs).
            xy_positions = [(after[c["ptr"]][0], after[c["ptr"]][1]) for c in survivors]
            if _xy_all_agree(xy_positions):
                print(f"  [auto-move] {label}: {len(survivors)} candidate(s) moved in "
                      f"X/Y lockstep - identified index={survivors[0]['index']}")
                return survivors[0]

            raise RuntimeError(
                f"[auto-move] {label} produced {len(survivors)} candidates that do NOT "
                f"agree on X/Y: {survivors}. Something else in the pool moved too (a "
                f"real second player? unrelated AI?) - can't disambiguate automatically here."
            )

        raise RuntimeError(
            f"No movement detected in any of {len(AUTO_MOVE_SEQUENCE)} tried directions "
            f"({', '.join(d for d, _ in AUTO_MOVE_SEQUENCE)}) - the merc may be fully "
            f"boxed in, or the controller pipeline isn't actually reaching the game "
            f"this session (see controller.py's status notes)."
        )
    finally:
        if owns_controller:
            controller.close()


# ============================================================
# Step 4c (heuristic, unverified beyond this session): find the mine/
# inventory struct near the merc's cluster position.
# ============================================================

def _to_i16(u16):
    return u16 - 0x10000 if u16 >= 0x8000 else u16


def read_orientation_raw(reader, entity_ptr):
    """Returns (yaw_raw_i16, pitch_raw_i16) - see ENTITY_YAW_OFFSET / ENTITY_PITCH_OFFSET."""
    yaw = _to_i16(reader.read_u16(entity_ptr + ENTITY_YAW_OFFSET))
    pitch = _to_i16(reader.read_u16(entity_ptr + ENTITY_PITCH_OFFSET))
    return yaw, pitch


def read_orientation_degrees(reader, entity_ptr):
    """
    Returns (yaw_degrees, pitch_degrees), decoded per the 16-bit BAM scale
    confirmed in memory.md "Session 2026-07-30 (part 7)". Yaw's scale is
    solidly confirmed (measured via wraparound period); pitch's scale is
    the same formula applied by inference (same encoding subsystem,
    plausible resulting clamp angles), not independently proven to the
    same rigor - see ENTITY_PITCH_OFFSET's comment.
    """
    yaw_raw, pitch_raw = read_orientation_raw(reader, entity_ptr)
    return yaw_raw * BAM16_DEGREES_PER_UNIT, pitch_raw * BAM16_DEGREES_PER_UNIT


def find_throwable_count_candidates(reader, entity_ptrs, merc_index, window=8):
    """
    CONFIDENCE: LOW / SINGLE-SESSION ONLY.

    There is no known pointer from the merc's transform struct to an
    inventory struct (checked this session: searched both directions -
    merc's struct for a literal pointer to the known mine-struct address,
    and vice versa - within ~0x500 bytes each way; found nothing). The
    only established fact is that the mine-count struct is a SEPARATE
    entity reachable through the SAME registry array, sitting near the
    merc within its character/pool region (this session: merc at array
    index 615, mine-struct at index 613 - i.e. 2 slots earlier. That
    specific offset is an N=1 observation, NOT assumed stable, and is NOT
    hardcoded here).

    This function instead scans a small window of ARRAY indices around
    the merc and reports every neighbor's value at +0x34C (the offset
    CLAUDE.md documents for grenade count, confirmed this session to also
    hold the mine count at one specific neighbor) that looks like a
    plausible small inventory count (0-99). It does NOT attempt to pick
    "the" answer - multiple neighbors can pass this filter (this session:
    3 of the ~10 nearby entries had small values at +0x34C, only one of
    which was actually the known mine-count address). Real confirmation
    requires what CLAUDE.md used for the original grenade-count field: a
    live differential (value decrements when the player actually uses a
    mine) - not implemented here since it requires in-game action this
    session didn't perform. Treat this as a shortlist, not an answer.
    """
    candidates = []
    lo = max(0, merc_index - window)
    hi = min(len(entity_ptrs) - 1, merc_index + window)
    for idx in range(lo, hi + 1):
        if idx == merc_index:
            continue
        ptr = entity_ptrs[idx]
        if ptr == 0:
            continue
        val = reader.read_i32(ptr + ENTITY_THROWABLE_COUNT_OFFSET)
        if 0 <= val <= 99:
            candidates.append({"index": idx, "ptr": ptr, "throwable_count": val,
                                "distance_from_merc": idx - merc_index})
    candidates.sort(key=lambda c: abs(c["distance_from_merc"]))
    return candidates


# ============================================================
# Self-test / demo
# ============================================================

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify-merc", type=lambda s: int(s, 16), default=None,
                     help="Known merc entity base (hex), THIS SESSION ONLY, for cross-check output. Not required.")
    ap.add_argument("--verify-mine", type=lambda s: int(s, 16), default=None,
                     help="Known mine-count struct base (hex), THIS SESSION ONLY, for cross-check output. Not required.")
    ap.add_argument("--non-interactive", action="store_true",
                     help="Never prompt with input() - report candidates and stop if ambiguous.")
    ap.add_argument("--auto-move", action="store_true",
                     help="Identify the merc with NO human required, by driving controller.py's "
                          "virtual gamepad instead of prompting for a manual move test. "
                          "Requires vgamepad + ViGEmBus (see controller.py) and will actually "
                          "move the character in-game.")
    ap.add_argument("--move-seconds", type=float, default=2.0,
                     help="Hold duration per direction for --auto-move (default 2.0s).")
    args = ap.parse_args()

    interactive = (not args.non_interactive) and sys.stdin.isatty()

    reader = connect_auto()
    print(f"Backend: {reader.backend_name}\n")

    try:
        chain = RegistryChain(reader)
        registry_ptr, array_base, count = chain.walk()
        print(f"[1] STATIC_REGISTRY_ROOT 0x{STATIC_REGISTRY_ROOT:08x} -> registry_ptr=0x{registry_ptr:08x}")
        print(f"[2] registry+0x30 -> array_base=0x{array_base:08x}")
        print(f"[3] registry+0x34 -> count={count}")

        entity_ptrs = chain.dump_array()
        print(f"[4] dumped {len(entity_ptrs)} entity pointers")

        positions = scan_all_positions(reader, entity_ptrs)
        regions, default_values = find_pool_regions(entity_ptrs, positions)
        print(f"[5] {len(default_values)} distinct 'parked pool default' position(s) found "
              f"(repeated >= {MIN_POOL_REPEAT}x); {len(regions)} dynamic-object pool region(s): "
              + ", ".join(f"[{lo}-{hi}] n={hi - lo + 1}" for lo, hi in regions))
        if not regions:
            print("No pool regions found - the repeated-position heuristic didn't fire this "
                  "session (nothing repeated >= MIN_POOL_REPEAT times). Fall back to "
                  "find_merc_position.py's full-RAM differential scan.")
            return

        all_active = []
        for lo, hi in regions:
            active = active_entities_in_region(entity_ptrs, positions, lo, hi, default_values)
            print(f"    region [{lo}-{hi}]: {len(active)} active (non-default-position) entit(y/ies)")
            for a in active:
                print(f"      index={a['index']:4d} ptr=0x{a['ptr']:08x} pos={a['pos']}")
            all_active.extend(active)

        if args.auto_move:
            merc = identify_merc_auto(reader, all_active, hold_seconds=args.move_seconds)
        else:
            merc = identify_merc(reader, all_active, interactive=interactive, verify_ptr=args.verify_merc)
        print(f"\n[6] Identified merc entity: index={merc['index']} ptr=0x{merc['ptr']:08x}")

        x, y, z, w = reader.read_f32_vec(merc["ptr"] + ENTITY_POS_OFFSET, 4)
        print(f"    Position: X={x:.3f} Y={y:.3f} Z={z:.3f} W={w:.3f}")

        yaw_deg, pitch_deg = read_orientation_degrees(reader, merc["ptr"])
        print(f"    Orientation: yaw={yaw_deg:.1f} deg  pitch={pitch_deg:.1f} deg "
              f"(pitch clamp range ~-71.8..+72.6 deg, this session's measurement)")

        if args.verify_merc is not None:
            match = (merc["ptr"] == args.verify_merc)
            print(f"    verify-merc 0x{args.verify_merc:08x}: {'MATCH' if match else 'MISMATCH'}")

        cand = find_throwable_count_candidates(reader, entity_ptrs, merc["index"])
        print(f"\n[7] Mine/throwable-count candidates near merc (heuristic, low confidence):")
        for c in cand:
            tag = ""
            if args.verify_mine is not None and c["ptr"] == args.verify_mine:
                tag = "  <-- MATCHES --verify-mine"
            print(f"      index={c['index']:4d} ptr=0x{c['ptr']:08x} "
                  f"throwable_count={c['throwable_count']} "
                  f"(distance {c['distance_from_merc']:+d}){tag}")

        if args.verify_mine is not None:
            hit = next((c for c in cand if c["ptr"] == args.verify_mine), None)
            if hit:
                print(f"    verify-mine 0x{args.verify_mine:08x}: MATCH, "
                      f"count={hit['throwable_count']}")
            else:
                direct = reader.read_i32(args.verify_mine + ENTITY_THROWABLE_COUNT_OFFSET)
                print(f"    verify-mine 0x{args.verify_mine:08x}: NOT in candidate shortlist "
                      f"(direct read of +0x34C = {direct}; window/plausibility filter excluded it)")

    finally:
        reader.close()


if __name__ == "__main__":
    main()
