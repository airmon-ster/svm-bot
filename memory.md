# Memory / RE Findings Log

Living technical log of PCSX2 memory reverse-engineering sessions for the
Chaos Theory merc bot. Newest session first. Does NOT restate CLAUDE.md â€”
only new/changed/newly-verified facts. Always re-derive heap base
addresses each session; only offsets and code addresses are expected to
be stable (code addresses stable only as long as the same game build/ELF
is used).

---

## Session 2026-07-31 (part 38 - "panic" close-range combat combo built, bubble radius live-calibrated, NOT yet live-tested end to end)

**Task:** direct continuation of part 37 - the bubble/close-range behavior from part 30 items 4/5,
finally tractable now that `teleport_spy.py` can place the spy on demand instead of needing manual
movement. User named this behavior "panic." Design went through a short planning pass
(`tender-churning-mango.md`) with 3 clarifying questions resolved: combo repeats CONTINUOUSLY while
the spy stays in the bubble (not once-and-cooldown); the merc should NOT stay stationary - "press
forward all the way and press melee at the same time to do a charge, then continue to panic"; bubble
radius to be live-calibrated via `teleport_spy.py` rather than guessed.

### Bubble radius live-calibrated: 200 units = ~3ft
Placed the spy 200 units directly in front of the merc's current facing (computed via merc's live yaw,
same `atan2`-based forward-vector convention used everywhere else) using a one-off calibration script
built on `teleport_spy.teleport()`. User confirmed on the FIRST try: "that distance is perfect." No
iteration needed - `PANIC_BUBBLE_UNITS = 200.0` hardcoded in `panic.py` with this session noted.

### New `panic.py`
Deliberately a SEPARATE tick loop from `roam.py` (proximity-reactive combat, not navmesh/A*
navigation - doesn't belong in `drive_one_hop`). Takes `--merc-ptr`/`--spy-ptr` (required, no
auto-identify, same minimal-footprint reasoning as `aimlock.py`) and `--duration`. Reuses everything
already validated rather than re-deriving: `aimlock.compute_aim_error`/`error_to_stick` for
camera-lock (runs every tick, bubble or not), and `controller.py`'s `select_gadget`/`use_gadget`/
`melee`/`jump`/`crouch`/`quick_turn_180` (all individually live-confirmed already, parts 31/34/35) plus
`MercController(warm_up_s=7.0)` (part 35's fresh-connection quirk, relevant here since this runs as its
own short-lived process).

**Per-tick priority order:**
1. **Flanked check (highest priority)**: `abs(yaw_err) > BEHIND_ANGLE_DEG` (untuned guess, 90deg) -
   spam `crouch()` every tick ("crouching and standing... over and over," user's words) until the spy
   is back in front. Camera aim-lock keeps running underneath regardless - crouch-spam itself doesn't
   turn the merc, it's the user's requested reaction, not assumed to fix anything on its own.
2. **Else if within the bubble**: `panic_combo()` - hold forward (full) while tapping `melee()`
   simultaneously (the "charge"), hold for `CHARGE_HOLD_S` (untuned, 0.6s guess), recenter, then
   `select_gadget('taser')` + `use_gadget()`, then `jump()`, then re-check flanked and
   `quick_turn_180()` if the spy ended up behind after the combo. Repeats continuously (calls this
   again next tick) for as long as the spy stays in the bubble, per the user's explicit choice.
3. **Else**: idle, camera keeps tracking, no combat action.

### Known limitations, flagged not hidden
- The combo runs to completion once started - does NOT interrupt mid-sequence if the spy circles
  behind partway through (only checked at the very end, before the optional quick_turn_180). A genuine
  rough-draft gap, not something this session tried to solve.
- "Put some distance from the spy" (the user's own stated motivation for not staying stationary) is
  being treated as the STRATEGIC intent behind an erratic charging combo, not a literal separate
  "retreat" step - no explicit backing-away action was described, so none was added. Flag if this reads
  wrong once watched live.
- `CHARGE_HOLD_S`, `BEHIND_ANGLE_DEG`, and `STEP_GAP_S` are all first-pass guesses, untuned - same
  discipline as every other constant in this project (retune after watching live).

### Known follow-ups (superseded below - see RE-TESTED sections, this got fully live-validated same session)

### LIVE-TESTED (same session): idle case confirmed, root-caused a real "nothing happened" bug, then full combo confirmed working
- **Idle case** (spy 300 units away, outside the 200-unit bubble): camera tracked continuously for 15s,
  zero combat actions fired - correct, user confirmed "nothing happened" (expected here).
- **First bubble test (150 units) - TOTAL SILENCE, not even melee**: root cause found live, same class
  of issue as this project's very first controller-setup problems (movement.md): **the user's physical
  controller was still connected**, creating a device-conflict ambiguity between it and the virtual pad
  - exactly what "physical controller unplugged" was originally for. Once disconnected, retested and
  the charge (forward+melee) landed correctly, but taser/jump still didn't - user's hypothesis: a short
  in-game action-cooldown/animation-lock the original `STEP_GAP_S=0.1` gap between combo steps didn't
  clear. **Fixed: raised `STEP_GAP_S` to 0.5** - retested, all three steps (charge, taser, jump) landed.

### RE-TESTED (same session): combo reordered per the user - "order of effectiveness"
User: taser first (ranged/stun), THEN the melee charge (close the gap), THEN jump - reordered from the
original charge-first sequence. `panic_combo()` updated accordingly. Retested live: **user confirmed
"it looked like a perfect panic"** - full cycle (taser -> charge/melee -> jump) repeated correctly
across several bubble entries, and the flanked path (crouch-spam + `quick_turn_180()`) triggered
naturally and correctly multiple times during the same run, not just in an isolated test - the whole
state machine exercised itself organically during real combat, not just each path checked in isolation.

**The panic combo was effective enough to actually kill the spy in-game, causing a respawn** - a strong
real-world validation signal, not just "the inputs registered."

### New finding from the same kill: the spy's entity pointer does NOT survive a respawn
Read the same `spy_ptr` (`0x013c9170`) immediately after the kill - position looked plausible (near
the death location) but suspicious (should a respawn have moved them to a spawn point?). Confirmed via
the standard move-then-reread test (memory.md's own established verification pattern): asked the user
to move the newly-respawned spy for ~3.5s, re-read the SAME pointer - **zero movement, completely
frozen.** The pointer is stale post-respawn, same practical effect as this project's long-established
"struct base is heap-allocated, moves every match/restart" rule - respawn apparently invalidates the
entity's identity the same way a full restart does. **Practical implication for any future longer-running
bot session**: a kill/respawn needs to be detected and the spy's pointer re-acquired (`spy_tracker.py`/
`narrow_scan.py`), not assumed to remain valid - not yet built, just newly known to be necessary.

### Known follow-ups
- `panic.py`'s core combo (taser -> charge/melee -> jump, with flanked crouch-spam/quick_turn_180) is
  now considered LIVE-CONFIRMED, not just code-complete - a first for a combat behavior in this
  project.
- Respawn pointer invalidation is a NEW, real gap - nothing in the codebase currently detects a
  kill/respawn and re-acquires the spy's pointer automatically. Worth its own follow-up session.
- `CHARGE_HOLD_S` (0.6s) was never independently re-tuned this session (only `STEP_GAP_S` was) - still
  a first-pass guess, revisit if the charge distance/timing ever looks off.

---

## Session 2026-07-31 (part 37 - teleport_spy.py built + live-confirmed: position writes actually stick, unlocking automated test scenarios)

**Task:** direct continuation of part 36. User asked whether writing the spy's position directly would
let testing be automated instead of requiring manual spy movement every time (the standing blocker on
items 1, 4, 5 from part 30, and now also part 36's untested give-up threshold).

### `pine_client.py` - new `MemoryReader.write_f32`/`write_f32_vec` (PINE-only)
The low-level `PineClient` already had `write32()`; the higher-level `MemoryReader` wrapper every other
script in this project uses did not expose ANY write path. Added `write_f32`/`write_f32_vec`, raising
`NotImplementedError` on the DebugServer backend (no write support there at all) rather than silently
no-op'ing.

### LIVE-CONFIRMED: a position write to the spy's memory actually STICKS - no network snap-back
This was a real open question, not assumed either way: if the spy is a genuinely separate networked
peer, a local write could plausibly get overwritten by the next incoming sync packet almost instantly.
Tested directly: wrote the spy to `station-balcony`'s exact logged coordinates, then re-read its
position at 0.5s/1s/2s/3s. **X/Y held EXACTLY at the written value for the entire 3+ second window, no
snap-back at all.** Z drifted once (660.6 -> 605.25 after ~0.5s) then held steady - consistent with
gravity pulling the entity down to the real floor after landing mid-air, which is itself a good sign
(local physics is actively simulating this entity, not just passively mirroring a remote position).
**User independently confirmed the spy visibly teleported on their own screen too** - not just a memory
artifact. Whatever the exact underlying reason (local simulation vs. infrequent/no continuous network
correction), the practical, empirical answer is: **this technique works and can drive test automation.**
Even if it turns out NOT to work identically for some future genuinely-remote-console setup, it's
sufficient regardless for testing the merc bot's own logic, since the bot only ever acts on what it
reads from this same local memory.

### New `teleport_spy.py`
`teleport(reader, ptr, x, y, z)` + a CLI (`--ptr`, `--x`, `--y`, `--z`), prints before/after position.
Reusable for driving any future test scenario without manual spy movement.

### New test reference point: `station-spy-spawn`
User moved the spy far from every hotspot and asked to save that position for reuse - **NOT** added to
`hotspots.json` (that file feeds `nearest_hotspot()`'s intercept-bias logic directly - adding a fake
"objective" there would corrupt it), instead saved to a new, separate
`navmesh/Station/test_positions.json`:

    station-spy-spawn: (2284.8, 2123.7, 93.3) - ~5270 units from the nearest real hotspot
    (station-balcony), comfortably past HOTSPOT_GIVEUP_DIST=1500 - a good test point for part 36's
    still-untested give-up threshold.

### Known follow-ups
- `teleport_spy.py` + a saved far-away reference point together unblock automated (not just
  human-assisted) testing for parts of items 1/4/5 (part 30) that only needed "the spy is somewhere
  specific," not genuine adversarial play - worth remembering as a general testing tool going forward,
  not just for the give-up threshold.

### RE-TESTED (same session): give-up threshold LIVE-CONFIRMED, both directions
Using `teleport_spy.py` and `station-spy-spawn` (no manual spy movement needed at all this time):
- **Spy far from every hotspot** (`--track-spy-ptr` run, spy at `station-spy-spawn`): every single leg
  (6/6) correctly printed the give-up message ("spy is 5274 units from its nearest hotspot... beyond
  the 1500 give-up threshold") and fell back to pure random patrol - zero intercept attempts. 5/6 legs
  reached, no new stuck hotspots.
- **Spy teleported near a hotspot** (`teleport_spy.py --x -1934.7 --y -3264.0 --z 660.6`, `station-stairs`'
  exact coordinates): the very next `roam.py` run immediately targeted node 423 @ (-1933,-3304,661),
  correctly tagged `[intercepting spy<->hotspot]` - right next to where the spy was placed. Confirms the
  re-engage direction works too, not just disengage.

**Part 36's hotspot-vs-spy intercept bias (including the give-up threshold) is now fully live-confirmed
in both directions, not just code-complete or one-directionally tested.** This is also the first time
this project has driven a full test cycle end-to-end with ZERO manual spy movement - `teleport_spy.py`
did all the positioning.

---

## Session 2026-07-31 (part 36 - hotspot-vs-spy intercept bias: rough draft built, live-tested, and a give-up threshold added)

**Task:** direct continuation of part 35 (spy control still unavailable for items 1/4/5, but the user
had a spy positioned near an objective, enough to test hotspot-biasing) - user's own framing: "the merc
should probably try to be between them and the closest hotspot," not chase the spy directly or camp a
hotspot outright.

### New in `roam.py`: `load_hotspots()`, `nearest_hotspot()`, `intercept_point()`
- `load_hotspots(map_name)`: reads `navmesh/<map>/hotspots.json` (part 32's `log_hotspot.py` output),
  `[]` if none logged yet.
- `nearest_hotspot(hotspots, pos)`: closest hotspot (2D X/Y) to a given position.
- `intercept_point(spy_pos, hotspot_pos, t=0.5)`: rough first-draft "guard the objective" point - a
  fraction `t` of the way from the spy toward its nearest hotspot, default a straight midpoint. NOT
  derived from real terrain height at that point (Z is just carried from the hotspot's own logged Z).

In `main()`'s loop: when `--track-spy-ptr` is given AND hotspots exist for the map, the priority target
fed into `pick_goal()` (already generic - see part 28, no changes needed there) becomes the midpoint
between the spy's CURRENT position and whichever hotspot is closest to the spy right now (recomputed
fresh every leg-pick, so it automatically follows the spy toward a different objective without any
extra code - confirmed by the user's own understanding-check and this session's live test). Falls back
to plain spy-chase (part 28's original behavior) when no hotspots are loaded, so existing runs without
hotspot data are unaffected.

### LIVE-TESTED, user confirmed: "i think it did a pretty good job"
`roam.py --map Station --track-spy-ptr 0x013c9170 --duration 60 --leg-max-time 20` with a real spy near
`station-control-left`: merc repeatedly targeted node 268 @ (362,-4498,150), which lines up closely
with the actual computed midpoint between the spy's live position and that hotspot at the time. Some
legs fell back to random (pick_goal's existing `spy_target_node != start_id` guard, part 28 - not new)
when the merc was already near enough that the nearest node equaled start_id without being within
ARRIVAL_TOL - a known, accepted quirk from the original spy-chase design, not something this session
introduced.

### New: `HOTSPOT_GIVEUP_DIST = 1500.0` (untuned first-pass guess)
User's follow-up question exposed a real gap: the original version had NO distance cutoff - if the spy
ran far from every hotspot, the merc would still compute a midpoint using whichever hotspot was LEAST
far away, still effectively pulling toward the spy's general direction, never actually disengaging.
Fixed: if the spy's distance to its own nearest hotspot exceeds `HOTSPOT_GIVEUP_DIST`, skip
intercept-biasing for that leg entirely and fall back to normal random patrol instead. Prints which
hotspot and how far over the threshold when this triggers, for live visibility.

### Known follow-ups
- `HOTSPOT_GIVEUP_DIST=1500.0` and `intercept_point()`'s `t=0.5` (straight midpoint, no weighting
  toward spy vs. hotspot) are both untuned first-pass guesses - user was asked about tuning `t` and
  chose to leave it at the simple midpoint for now.
- The give-up threshold itself is CODE-ONLY as of this note - not yet live-tested (would need the spy
  moved far from every logged hotspot to exercise it).
- Still doesn't do anything smarter than "closest hotspot to the spy right now" - no prediction of
  where the spy is headed, no awareness of which objectives matter more, no handling for the spy
  already being past/behind the hotspot from the merc's perspective. All acknowledged as rough-draft
  scope per the user's own framing of this task.

---

## Session 2026-07-31 (part 35 - gadget select/use LIVE-CONFIRMED for taser; found + documented a real virtual-pad warm-up requirement)

**Task:** direct continuation of part 34, same session - live-testing `select_gadget()`/`use_gadget()`,
the first time this project has ever exercised left trigger or left shoulder.

### Real finding: fresh virtual pads need real warm-up time before PCSX2 accepts input at all
First attempts (select_gadget('taser'), then a plain left-trigger hold) produced NOTHING visible on
screen. User's diagnosis: "when the controller connects it takes pcsx2 a second to accept any input" -
retried with an explicit 5s wait after `MercController()` construction and the gadget wheel opened.
User then corrected the number: **7s, not 5s** ("remember to wait 7 seconds after you connect the
controller start before pressing any button"). With that wait, `select_gadget('taser')` correctly
opened the wheel AND selected taser specifically (confirmed by the user watching the highlight).

### Second real finding: the FIRST real button press after that wait can still be dropped
`use_gadget()` (left bumper) produced zero response even after the 7s wait, despite taser still showing
selected and the PCSX2 binding for Left Shoulder confirmed correct (checked live: bound to
`XInput-0/...`, not stale `SDL-0/...`). User asked to press left bumper 3 times in one run: **the 1st
press did nothing, the 2nd and 3rd both fired the taser.** User's own hypothesis, not independently
proven: "there may also be something in pcsx2 where it ignores the first input of any kind." Whatever
the exact mechanism, this is now empirically established and reproducible.

**Result: `select_gadget('taser')` + `use_gadget()` are both LIVE-CONFIRMED working** - correct gadget
selected, correct button fires it - given the 7s wait and accepting the first real press might not land.

### `controller.py` - new opt-in `MercController(warm_up_s=0.0)`
Default unchanged (0 = no wait) since every OTHER script in this project's history has worked fine
without an explicit wait - plausibly because they already did enough incidental setup (PINE connect,
registry walk, etc.) before their first real input to absorb both delays naturally, and left
trigger/left shoulder specifically have the least track record of any input this project uses. Callers
of `select_gadget`/`use_gadget` (or anything sending input soon after construction) should pass
`warm_up_s=7.0` explicitly. Does NOT try to silently "absorb" the dropped-first-press issue (no
evidence a neutral `update()` counts as satisfying it, only a real press was ever observed to) -
latency-critical callers hitting this should send a harmless throwaway real press first and discard
its effect.

### RE-TESTED (same session): all four gadgets now confirmed end-to-end, not just taser
Using the same pattern (`MercController(warm_up_s=7.0)`, expect the first `use_gadget()` press after a
fresh connection may be dropped, send 2 to be safe) - user confirmed live, one at a time:
  - **Grenade** (Triangle/Y select): selected correctly, threw correctly. No positioning requirement.
  - **Mine** (Circle/B select): selected correctly, placed correctly - REQUIRES the merc facing a wall
    (user's instruction, confirmed before testing - mines/spytraps are wall-mounted, unlike
    taser/grenade which have no positioning requirement).
  - **Spytrap** (Cross/A select): selected correctly, placed correctly - same wall-facing requirement.

**All four of `select_gadget()`'s options (`'taser'`, `'grenade'`, `'mine'`, `'spytrap'`) plus
`use_gadget()` are now live-confirmed working**, not just code-complete. Item 4's gadget-switching gap
(part 30) is resolved.

**Tactical note from the user, for future combat/behavior work**: mines should be placed near hotspot/
objective locations (the `nd133`/`hotspots.json` locations logged in part 32), not just anywhere along
a wall - worth remembering when any future "defend an objective" or mine-placement behavior gets
designed.

### Known follow-ups
- The "first press dropped" mechanism is still not understood, just empirically worked around by
  expecting it and not treating one failed press as proof something is broken.
- Mine/spytrap's wall-facing requirement is not yet enforced or checked anywhere in code - any future
  autonomous behavior that places these needs to first confirm the merc is actually facing a wall
  (no collision-mesh/geometry read exists yet to check this directly - see memorymapping.md's
  still-open collision-mesh search - so this would need either a heuristic or user-supervised use for
  now).

---

## Session 2026-07-31 (part 34 - gadget select/use implemented per the user's description, NOT yet live-tested)

**Task:** direct continuation of part 33, same session - item 4's gadget-switching gap (part 30: "the
gadget-switch button binding is still unverified/needs teaching to the assistant"). User described the
scheme directly rather than this being discovered via live trial-and-error like every other binding so
far: hold LEFT TRIGGER, then press Square/X=taser, Triangle/Y=grenade, Circle/B=mine, Cross/A=spytrap
to SELECT a gadget; LEFT BUMPER then USES whichever is selected.

### `controller.py` - new `select_gadget(gadget, hold_seconds=0.15, settle_s=0.05)` + `use_gadget()`
`select_gadget()` holds left trigger (`left_trigger_float`), taps the mapped face button, releases the
trigger - `gadget` one of `'taser'|'grenade'|'mine'|'spytrap'`. `use_gadget()` taps left bumper
(`XUSB_GAMEPAD_LEFT_SHOULDER`). `settle_s` gaps around the tap are a first-pass guess (no live timing
data yet, unlike e.g. `quick_turn_180()`'s carefully user-confirmed tap/gap timing).

**Real dual-purpose discovery**: since these SAME four face buttons already have PLAIN-press meanings
(`melee()`=Cross, `action()`=Square, `crouch()`=Circle, `jump()`=Triangle - the last one just corrected
last session, part 31), holding left trigger must be what temporarily overrides their meaning to
gadget-select. Updated each of those four methods' docstrings to note this - not a conflict, just two
different bindings sharing the same physical buttons depending on trigger state.

### Known follow-ups - UNTESTED, code-only
Only smoke-tested that the vgamepad API calls themselves don't raise (`left_trigger_float`,
`XUSB_GAMEPAD_LEFT_SHOULDER` both exist and accept the calls) - zero live confirmation that (a) this
actually selects the right gadget in-game, (b) the settle timing is adequate (no rushed/dropped input),
(c) use_gadget() actually deploys/fires rather than doing something else. Needs the same live
watch-the-screen discovery process used for every other control convention here (e.g. quick_turn_180's
tap/gap timing, or the melee/jump and gadget/jump corrections) before being trusted or wired into any
autonomous behavior (item 4's close-range spy-behind-merc maneuver, part 30).

---

## Session 2026-07-31 (part 33 - standalone bunny-hopping removed from roam.py, per user redirect)

**Task:** direct continuation of part 32, same session. User decided random/continuous bunny-hopping
during ordinary roaming (part 31) isn't what they actually want - hopping should be reserved
specifically for the future "spy enters the merc's bubble" close-range behavior (part 30, item 4/5
territory), not a general background annoyance.

### Removed: `JUMP_INTERVAL_S`, `bunny_hop_state`, and `--bunny-hop` from roam.py
Fully reverted - the constant, the caller-owned `bunny_hop_state` parameter threaded through
`drive_one_hop`/`drive_to_goal`, the tick-loop jump-tap logic, and the CLI flag are all gone.
`roam.py --map Station` behaves exactly as it did before part 31.

**Kept, deliberately**: `controller.py`'s `jump()` rename/correction (Triangle, not gadget - part 31)
is a real, independently-useful bug fix regardless of where hopping ends up being used, and will be
needed again for the bubble/close-range behavior later. Only the roam.py-level "hop periodically while
roaming" wiring was removed, not the underlying corrected button binding.

---

## Session 2026-07-31 (part 32 - Station map hotspots logged, 4/4, via a new log_hotspot.py; also a real bug in THIS LOG's own edit process, found and fixed)

**Task:** direct continuation of part 31, same session - map hotspot location logging (part 30, item
2's "nd133s" = objective points, per the user's clarification: "these are the objective points. i
would suggest having me navigate to them and prompt me to tell you when im there so you can log their
locations").

### New `log_hotspot.py`
Minimal, read-only (position reads only, no controller input) tool: `--map`, `--merc-ptr`, `--name`
appends `{name, x, y, z}` to `navmesh/<map>/hotspots.json`, reusing `pine_client.connect_auto` +
`merc_locator.ENTITY_POS_OFFSET` the same way every other live script here does. `--list` prints the
current set without logging anything new. Deliberately logging-only - does NOT implement the actual
hotspot-BIASED goal selection (balanced against the existing spy-chase bias, part 28) that item 2
originally called for; that's still separate follow-up work once there's data to bias toward.

### Station map: 4/4 objective points logged, live, this session
Workflow: assistant asked the user to navigate to each point and name it in chat; each time confirmed,
ran `log_hotspot.py` immediately against the merc pointer already known valid this session
(`0x0139e1b0`, same live session continuing since part 24 - confirmed via a live position read
matching plausible bounds before starting).

    station-balcony:        (1703.2, -3118.5, 660.6)
    station-stairs:         (-1934.7, -3264.0, 660.6)
    station-control-right:  (-41.2, -5737.4, 148.6)
    station-control-left:   (-409.6, -4277.5, 148.6)

### Known follow-ups
- Hotspot-BIASED goal selection itself is not implemented yet - `pick_goal()` in roam.py (part 28)
  currently only knows about spy-biased vs. random goals. Next step: extend it with a hotspot source,
  and design the "balance chase-spy vs. don't wander too far from objectives" logic part 30 originally
  flagged - genuinely needs both a spy AND hotspots active together to test meaningfully, so likely
  blocked again until spy control/a second emulator is available (same blocker as items 1, 4, 5 from
  part 30).
- Only Station's hotspots are logged - other maps (if/when used) will need their own pass through this
  same workflow.

### Unrelated but important: this log's own part 27-30/32 headings got corrupted mid-edit, now fixed
While adding this entry, found that several of THIS SESSION's own earlier edits to memory.md had a
real bug: inserting a new part's content by matching just the PREVIOUS heading text as `old_string`,
then writing `new_string` as [new content] WITHOUT re-appending that previous heading at the end -
silently deleting it. This happened for parts 27, 28, 29, and 30's headings (their body content
survived, un-lost, just headerless and effectively merged into whichever part's text preceded them),
and separately part 24's entire block got left stranded at the very top of the file instead of its
correct newest-first position (between 25 and 23), for the same root-cause reason applied to an
earlier edit. Fixed by re-inserting all four missing headings in place and moving part 24's block back
to the right spot - content itself was never lost, just misfiled. **Lesson: any edit that inserts new
content "before the current newest heading" must end its replacement text with that SAME heading text
restated verbatim - never just the new content - and should be spot-checked afterward (e.g. grep for
all `^## Session` lines and eyeball the ordering) rather than assumed correct.**

---

## Session 2026-07-31 (part 31 - bunny-hopping implemented and live-tested; jump button corrected)

**Task:** direct continuation of part 30, same session. User couldn't control the spy or set up a
second emulator right now, so picked the spy-independent items to start on: bunny-hopping (item 3,
melee explicitly excluded per the user - "we will just do the bunny hopping and no melee") and hotspot
location logging groundwork (item 2 - see next part).

### Real bug found first: "gadget" (Triangle) was actually never verified, and is really jump
Implementing bunny-hopping needed a jump input, but `controller.py` had no confirmed jump button at
all - the original jump() was renamed to melee() (part 21-22 correction) and nothing filled the gap.
Asked the user directly rather than guess: **Triangle (previously `gadget()`, "weapon/gadget select",
itself only ever a best-effort guess) is actually jump.** Same shape of mistake as the original
melee/jump mixup - an assumed binding that was never independently verified. Fixed by renaming
`gadget()` -> `jump()` outright (no back-compat alias, same as the melee rename) in `controller.py`,
updated the module docstring's button table. **The real gadget/taser binding is now unknown again** -
was never actually Triangle, still needs live discovery whenever item 4 (memory.md part 30) is picked
up.

### `roam.py` - new `--bunny-hop` flag
`JUMP_INTERVAL_S` constant + a caller-owned `bunny_hop_state = [last_jump_time]` (mutable single-element
list, same sharing pattern as `blocked_edges`) threaded through `drive_to_goal` -> `drive_one_hop`;
taps `controller.jump()` on that cadence during the normal driving tick loop, independent of
movement/stuck-recovery/combat. Opt-in flag, default off, matching this session's established pattern
for new roam.py behaviors (`--track-spy-ptr` before it).

**Live-tested successfully**: `roam.py --map Station --bunny-hop --duration 45` - user confirmed "it
hopped the whole time, looked good," movement unaffected (4/5 legs reached, no new stuck hotspots).
**Follow-up from the same live test**: user asked to reduce hop FREQUENCY, since each `jump()` call
blocks the tick loop for ~0.1s (its `hold_seconds`), which eats into `aimlock.py`'s reaction cadence
when camera-lock is also running - more frequent hops meant more ticks where the aim-lock controller
couldn't react. Raised `JUMP_INTERVAL_S` from the tested 0.7s to 2.5s accordingly - **not yet
re-tested at this new value**, next session should confirm it still looks like real bunny-hopping at
this slower cadence and that it noticeably reduces any aim-lock jitter when combined with
`--track-spy-ptr` (untested combination - today's live test didn't have `--track-spy-ptr` active
simultaneously).

---

## Session 2026-07-31 (part 30 - next-session TODOs recorded; image recognition deprioritized)

**Task:** a plan for auto-labeling image-recognition training data (using known merc/spy positions to
project bounding boxes, then a Label Studio review pass) was drafted and presented, but the user
redirected: five concrete merc-bot behavior improvements should come FIRST, all buildable on the
existing roam.py/aimlock.py/controller.py stack with no new subsystems - unlike image recognition,
which needs a whole new capture+projection+review pipeline. Nothing below is implemented yet - this is
purely a recorded TODO list for whichever session picks this up next, in the user's own words where
precision matters more than the assistant's guess.

1. **Multi-spy target selection**: once two spies are in a session (needs a second emulator instance
   set up to test), the merc's aim-lock should target whichever spy is CLOSEST to it, not assume a
   single spy pointer the way `aimlock.py`/`spy_tracker.py` do everywhere today.
2. **Map hotspot bias**: add point-of-interest/hotspot locations ("near the nd133s" - user's own
   phrasing, meaning NOT understood by the assistant, needs clarification next session rather than a
   guessed interpretation) that goal-selection should weight toward, balanced against the existing
   spy-chase bias (part 28) so the merc doesn't wander arbitrarily far from objectives while chasing.
3. **Roaming "annoyance" behaviors**: continuous jumping (bunny-hopping) and occasional melee layered
   into ordinary roaming - not tied to combat or spy-proximity, just background behavior.
4. **Close-range spy-behind-merc behavior**: when the spy is near the merc AND behind the merc's
   view/facing, do repeated crouch up/down + standing quick-turn maneuvers, plus melee and the
   taser/gadget weapon. Gadget-switch binding is still unverified (`controller.py`'s own docstring:
   Triangle/gadget-select was only ever a "best-effort guess, NOT verified") - user says this will need
   to be taught to the assistant, i.e. live-confirmed the same way melee/jump's binding was corrected
   in part 21-22.
5. **Distance-keeping "bubble" around the merc**: change spy-biased movement (part 28) from "close the
   distance and stop within ARRIVAL_TOL" to maintaining a target standoff band - back away if the spy
   closes in too fast/gets inside the bubble (e.g. charging the merc head-on), move to re-close the
   distance if the spy circles/strafes around the merc (can increase separation even while not
   retreating). User's own framing: "keep a bubble around the merc." Interacts with items 1 and 4
   above - worth designing together, not in isolation.

Image recognition (the auto-labeling plan: `projection.py` camera-space math, a one-time
`calibrate_camera.py` fit for FOV + eye-height offset, `screen_capture.py` via win32gui+PIL,
`auto_label.py` running alongside `roam.py --track-spy-ptr` to generate YOLO-format labeled frames, a
Label Studio review pass using the already-installed `label_creation/env` tooling) is NOT abandoned,
just explicitly deferred until after the five items above - see this plan if/when that resumes, it was
fully drafted and just needs picking back up.

---

## Session 2026-07-31 (part 29 - Ghidra static analysis of SC3_ON.ELF, no PCSX2/live game needed)

**Task:** user provided a Ghidra MCP server with `SC3_ON.ELF` (presumed the online/multiplayer
executable) already loaded, and asked for anything useful found via static analysis while away from
the keyboard - no live game/PCSX2 required for this, unlike everything else in this project.

### Confirmed: this Ghidra database IS the same build used in every live session so far
`0x001AC640` (the RE candidate PCSX2 disassembly flagged in memorymapping.md's "collision-mesh search"
section but never got a clean decompile) exists here with the EXACT same body range
(001ac640-001ad517) previously observed live. Same-build confirmation, not a coincidence - everything
below can be trusted as describing the actual running game.

### Real per-entity collision/movement-resolution function found and decompiled: 0x001AC640
This is what memorymapping.md's collision-mesh search was looking for evidence of, and never got a
clean confirm on via raw disassembly alone. Ghidra's decompile makes it unambiguous:
- Operates generically on ANY entity pointer (called with the merc's own entity AND iterates other
  entity pointers from a spatial query) - confirms the struct layout this project reverse-engineered
  empirically (`ENTITY_POS_OFFSET=0x90` as a 128-bit vector, `ENTITY_PITCH_OFFSET=0x110`/
  `ENTITY_YAW_OFFSET=0x114` as adjacent int32 slots) is the SAME layout the game's own code uses -
  independent confirmation via a completely different method (static decompilation vs. empirical
  breakpoint/memory-search), not just re-deriving the same facts.
- Does real dynamic entity-vs-entity collision: queries nearby entities via a broadphase/spatial call
  (`FUN_001c9550`), tests a proposed move (`param_3`, a vec3 delta) against each candidate, and adjusts
  the move via a vtable "sweep/resolve" call when blocked. Fires game messages (event IDs `0x147`/
  `0x148`, likely OnCollision-style) to self/other on contact.
- **Does NOT settle whether STATIC LEVEL GEOMETRY collision lives in this same function or elsewhere** -
  the deepest checks go through runtime vtable dispatch (`(**(code**)(*piVar3+0x8c))()` then further
  virtual calls) that Ghidra's static decompiler can't resolve without manually reconstructing the
  C++ class/vtable layout, which wasn't attempted this session (large, separate effort - same
  conclusion memorymapping.md already reached, just via a different path this time). The original
  "where's the collision mesh" question from memorymapping.md is still open.
- A previously-flagged lead (a GP-relative table of 4 pointers, one suspected of maybe being level/
  collision-specific) is now RULED OUT for a different reason than before: `0x4d8130`, which
  memorymapping.md's search independently flagged, turns out here to just be an opaque constant
  argument (likely a type/category tag) passed straight through into the broadphase query, not a
  pointer to any data structure. Don't re-chase this specific address.

### New lead: a SECOND entity contact-list array, actively used (unlike the known-empty one)
CLAUDE.md/memorymapping.md's `+0x230`/`+0x234` "nearby entity array" was flagged as a real code path
that nonetheless read back empty (`0,0`) in every session tried. `FUN_001AC640` walks a DIFFERENT
array+count pair - **entity `+0x208` (pointer) / `+0x20C` (count)** - as a genuine, live contact list
during actual collision resolution (iterates entity pointers, skips self, calls a vtable check function
on each). This is a strong candidate to check empirically next time PCSX2 is live - if it's reliably
populated (unlike +0x230/+0x234), it could be a much faster path to a full player roster than the
current pool-region-detection heuristic. Caveat: its use in the decompiled function is gated by a
`param_5 != 0` check (a caller-supplied flag) - not necessarily populated/walked on every code path
that calls this function.

### New unexplored struct offsets, found via this decompile, not yet independently confirmed live
| Offset | Type (from decompile) | Notes |
|---|---|---|
| `+0x118` | int32 | Sits immediately after pitch(`+0x110`)/yaw(`+0x114`), saved/restored alongside them in the same pattern - a third orientation-related field (roll? something else?) never previously documented. |
| `+0xD0/+0xD4/+0xD8` | float triple | Used as multipliers in a rotation/reflection calculation alongside position and orientation - possibly a basis/scale/velocity vector. Not identified. |
| `+0xE0/+0xE4/+0xE8` | float triple | Same computation, paired with the above. Not identified. |
| `+0x315`, `+0x319` | single bits (flag byte) | Checked before allowing collision/movement resolution to proceed at all - plausible candidates for is-alive/is-ragdoll/collision-enabled state, not confirmed. |
| `+0x208` (ptr) / `+0x20C` (count) | pointer + int32 | See "new lead" above - actively-walked contact list. |
| `+0x25C` | int32 (flag) | Checked on the OTHER entity in a contact pair - gates part of the resolve logic. |
| `+0x28C/+0x290` | floats | Read from the other entity, used similarly to a collision radius/height in the resolve math. Not confirmed. |

### Dead end, ruled out (don't re-chase): "Team="/"Health=" strings are NOT live entity properties
These strings looked like a promising lead for a definitive spy-vs-merc discriminator (something this
project has never had - see merc_locator.py's own note that `+0x2DC` "isn't discriminating"). Traced
via xref to `FUN_0023b890`, which turned out to be a general-purpose **URL/URI parser** (handles
`scheme://host:port/path?query`, standard component splitting) - `"Team="`/`"Health="` are query-string
KEYS used for matchmaking/lobby connection strings (GameSpy-style, e.g.
`gamespy://host:port/?Team=1&Health=100...`), not fields read from a live entity at runtime. Confirmed
dead end, not worth another look via this string.

### Follow-up (same session): identified what's actually encrypting the network traffic
User asked specifically whether any strings point to the network obfuscation CLAUDE.md's abandoned
packet-analysis approach found (7.2-7.95 bits/byte entropy past the 2-byte framing header, never
identified as encryption vs. compression, or by what). Now answered concretely:
- `CipherModule_Blowfish` / `:CBlowFish` - the game links a Blowfish cipher implementation, behind a
  pluggable `CryptoAlgorithm` interface (`clPointerMap<void*, CryptoAlgorithm*>`).
- `clGSEncryptMessage` (GameSpy-prefixed) + handshake-state log strings ("Read/Sending Encrypted
  Message", "Encryption Established/Timeout") - this cipher is wired into a GameSpy-style networking
  message layer.
- **Real key exchange, not a static key**: `"Send/Read Public Key Msg"`, `"GenerateGlobalKeyPair()"`,
  `"GenerateSessionKey()"`, `"Send/Read Cipher Key Msg"` - each connection negotiates a fresh
  public/private keypair and derives a per-session key, which then drives the Blowfish encryption.
  **This is why the entropy approach was correctly abandoned**: there's no static/hardcoded key sitting
  in the binary to extract and apply to a captured pcap after the fact - recovering it would mean either
  breaking the key exchange itself (impractical) or reading the negotiated session key out of live PS2
  memory during the handshake, which is just the memory-reading approach this project already committed
  to, via a different field. Concrete confirmation, not just an entropy-based guess, of why CLAUDE.md's
  pivot away from packet analysis was the right call.
- Also found nearby, but NOT part of this path (different subsystems, didn't chase further):
  `auth_name`/`auth_key`/`peer_name`/`peer_key` strings look like generic PPP-authentication library
  leftovers (classic RFC "peer" terminology, ties to the `PPP_VJC_COMP` strings found earlier); `Key1=`/
  `Key2=` format strings look like more of the same URL-query-string subsystem that produced the
  `Team=`/`Health=` dead end above, not cryptographic key material.

### Not attempted this session (good next Ghidra target)
Camera/look-input sensitivity code (the source of this project's empirically-probed deadzone ~0.33-0.36,
saturation ~200-205deg/s, pitch clamp ~-71.8/+72.6deg - all measured via live stick-hold experiments in
part 25, never confirmed against actual code constants). Not findable via the tools used this session
(no immediate-value/byte-pattern search available in this Ghidra MCP surface, and no debug strings
identify "camera"/"look"/"sensitivity" internals directly - this binary has zero recovered C++ class
names, `list_classes` only returned Ghidra's own auto-generated switch-table labels). Best approach for
a future session: get the exact PC address of the code that WRITES `+0x110`/`+0x114` from a live PCSX2
breakpoint during a short, controlled stick-input test (brief enough to not disconnect anyone), then
decompile that address in Ghidra - combining live+static instead of trying to find it via static
analysis alone.

---

## Session 2026-07-31 (part 28 - spy-biased goal selection added to roam.py, not yet live-tested)

**Task:** with camera-lock + roaming both confirmed working live (parts 26-27), user asked what's next
and chose the smallest natural extension: bias roam.py's random goal-picking toward the spy's actual
location instead of wandering randomly, using the same `--track-spy-ptr` pointer already driving
aimlock.py. Explicitly deferred (user's own call, discussed but not started): image recognition
(mostly a downgrade vs. exact memory-read position for this specific purpose - real value would be
line-of-sight, a different question) and combat/weapons training (much bigger scope, better as its own
later phase once movement+tracking - just barely solid as of today - has more mileage on it).

### New `pick_goal()` in roam.py
Extracted the existing random-goal-with-retry loop into its own function, and added a spy-biased path
in front of it: when a `spy_target_node` (navmesh node nearest the spy's CURRENT position, resolved
fresh each leg) is given and isn't already the merc's own nearest node, try routing there FIRST;
fall back to the pre-existing 20-attempt random retry if that route doesn't exist (blacklisted edges,
etc.) - so a temporarily-unreachable spy doesn't stall the whole run, it just resumes normal random
roaming until a route opens back up.

### New in main()'s loop: "already near spy" hold state
Without this, once the merc reached the spy's last-known node, the NEXT leg-pick would immediately
route to a fresh (spy-biased, but now-stale) or random goal and walk away again. Added an explicit
check (same ARRIVAL_TOL=80 units already used for hop arrival) - if already within that distance of the
spy's live position, skip goal-picking entirely and just hold (1s sleep, loop again) - aimlock.py's
camera-lock keeps tracking regardless of whether the body is moving.

### Design choices, not deeply validated yet
- Re-biasing happens once per LEG (same cadence as before), not continuously mid-leg -
  `drive_to_goal`/`drive_one_hop` still walk toward a fixed point once a leg starts, same as always. For
  a moving spy, a shorter `--leg-max-time` than the 60s default will refresh the target more often -
  this is a usage recommendation, not enforced in code.
- No exploration/chase mixing - when `--track-spy-ptr` is given, EVERY leg pick tries the spy-biased
  goal first (per the user's literal request, "move toward the spy when possible"), not some
  probability-weighted blend with random wandering.

### Known follow-ups
- NOT YET LIVE-TESTED - only offline-checked (pick_goal returns the spy's node when reachable, falls
  back to random when spy_target_node=None). Next live test should watch: does the merc actually walk
  toward a moving spy leg-over-leg, does the "holding" state look sane when it catches up, and does
  chasing interact OK with the existing stuck-recovery/blacklist machinery (untested combination).

### LIVE-TESTED (same session) - user ran it themselves this time, moving the spy around: "worked great"
User ran `roam.py --track-spy-ptr` directly (not run by the assistant this time) with the spy actively
moving, per the follow-up above. Confirmed working - the per-leg re-biasing chases a MOVING target
across multiple legs, not just a stationary one (parts 26-27 only ever tested a stationary spy for the
full pipeline).

**Notable emergent behavior, unprompted by any code written for it:** the user ran the spy down one
stairwell while directly under/near the merc, and the merc took a DIFFERENT stairwell down and
effectively headed the spy off, since (per the user) the spy generally moves faster than the merc.
Nothing in `pick_goal()` or `drive_to_goal()` does any kind of prediction/interception planning - it
always targets the spy's LATEST known position, re-picked fresh each leg (part 28 design, see above).
The interception look came entirely from: (1) that per-leg re-targeting to a moving point, (2) A*
naturally choosing whichever route is geometrically shortest to wherever the spy currently is, which on
this level's layout happened to be a different stairwell than the one the spy was physically using at
that moment. Worth remembering as a real, positive property of "always chase current position, replan
often" over anything more complex (predictive intercept, etc.) - at least on this level's geometry, it
already produces intercept-like behavior for free.

---

## Session 2026-07-31 (part 27 - roam.py integration live-tested: tracking held on target the whole time, but single-tier bang-bang overshoots wildly - moved to two speed tiers)

**Task:** direct continuation of part 26, same live session. User's request: have the merc roam
autonomously (roam.py's navmesh/A* pipeline, spy held STATIONARY) while just watching whether the
camera keeps tracking. First real test of the `--track-spy-ptr` integration from part 24.

### Movement pipeline unaffected by camera decoupling - confirmed
`roam.py --map Station --track-spy-ptr 0x013c9170 --duration 90 --leg-max-time 25`: 9/10 legs reached
across ~2000+ units of real navigation, one brief tier-1 stuck-recovery, otherwise clean. Confirms
forward/strafe (still computed the normal path-heading way) really is unaffected by turn_x/turn_y being
reassigned to aim-lock, exactly as part 24's design intended.

### Camera tracking - user's report: "that looked like it was locked on the entire time"
Big positive result - the merc kept the stationary spy in view continuously while autonomously
navigating, turning corners, etc. First real validation that this whole feature does what CLAUDE.md's
"know where the spy is" goal implies for actual gameplay use.

### New bug found + fixed: single-tier bang-bang overshoots badly at short range
User's report: "the left and right yaw overcorrects wildly... it tries to center on the spy as
intended, overshoots left to right, then overshoots correction right to left." Root cause: part 25's
fast-only magnitude (0.75, confirmed ~200-205deg/s) swings ~30deg in a single TICK_S=0.15 tick - much
coarser than the small errors it was trying to null out near the target, so it kept blowing past center
and correcting back, a classic bang-bang limit-cycle.

**Fix:** two-tier magnitude, not one. `deadzone_probe.py`'s own part-25 data already showed turn_x
0.36-0.38 is real (not deadzone-dead) but slow (~8-10deg/s, ~1.2-1.5deg/tick) - reused that as a "fine"
tier for smaller errors (<=20deg, both axes - pitch's fine tier is UNVERIFIED, assumed symmetric with
yaw's since it's the same physical stick, only yaw's fine-tier rate was actually measured), reserving
the fast/saturated 0.75 tier for errors large enough that a coarse snap is still worth the overshoot
risk. `error_to_stick()` restructured around a shared `_tiered_stick()` helper.

### Known follow-ups
- Two-tier fix is CODE-ONLY as of this note - not yet re-tested live. Next step: repeat the same
  roam.py --track-spy-ptr test and confirm the wild overshoot is gone/much reduced, especially checking
  whether pitch's assumed-symmetric fine tier (0.37) actually behaves reasonably too, not just yaw's.
- MIN_HORIZONTAL_DIST_FOR_YAW (part 26's near-overhead fix) also still hasn't been live-tested -
  today's roam.py run didn't happen to walk the merc under/near the stationary spy's exact position, so
  it didn't exercise that path either.
- Tuning constants (YAW_FINE_THRESHOLD_DEG=20, PITCH_FINE_THRESHOLD_DEG=15, both fine mags=0.37) are
  first-pass guesses built from the SAME session's own probe data - reasonable, but not yet tuned
  against live "does it still overshoot" / "does it converge fast enough" feedback the way the fast
  tier's magnitude was.

### RE-TESTED (same session): two-tier fix confirmed live, AND the near-overhead fix got exercised for free
Re-ran the identical `roam.py --track-spy-ptr` setup (spy stationary, merc roaming, 90s, 7/8 legs
reached, no new stuck hotspots). User's report: "greatly reduced" overshoot, AND - unprompted - "stayed
on target even when merc was overhead of the spy and passed over them." That's `MIN_HORIZONTAL_DIST_FOR_YAW`
(part 26) working live for the first time, in the same run, without a dedicated test for it. Both
part 26 and part 27's fixes are now considered live-confirmed, not just code-complete. This is the
first point in the project where the full aimlock.py + roam.py integration has looked solid end to end
against real (if stationary) spy tracking during real autonomous navigation.

---

## Session 2026-07-31 (part 26 - bang-bang redesign re-tested live: yaw/pitch respond immediately now; found + fixed a near-overhead yaw instability)

**Task:** direct continuation of part 25, same live session. Re-ran the corrected (bang-bang,
correct-sign) `aimlock.py --spy-ptr` with the user watching and moving the spy.

### Bang-bang fix confirmed working - immediate response, no more ~20s dead window
Printed log showed merc_yaw/merc_pitch starting to change on the very first tick this time (vs. ~130
ticks/~20s of bit-identical frozen values before the fix). User confirmed live: "it seemed to work as
long as i was in front of the merc."

### New bug found + fixed: yaw goes unstable when the spy is nearly directly overhead
User's report: "once i went upstairs and when over the mercs head, it didnt know to turn around."
Real, expected failure mode, not a fluke: `compute_aim_error`'s yaw math is `atan2(dy, dx)` using only
the HORIZONTAL (X/Y) offset to the target - as horizontal distance shrinks toward zero (target nearly
directly above/below), that bearing becomes numerically unstable, since a target essentially overhead
can be "faced" from any yaw and tiny position noise can flip the computed desired direction. The
bang-bang controller then can't commit to a turn direction, which reads on screen as "doesn't know
which way to turn." Separately, and NOT fixable in software: merc_locator.py's already-confirmed pitch
clamp (~-71.8..+72.6deg) means the camera physically cannot reach a true 90deg straight up - a target
truly directly overhead can never be exactly faced no matter what this code does; the best it can do is
pitch-max and pick SOME reasonable yaw.

**Fix:** new `MIN_HORIZONTAL_DIST_FOR_YAW = 150.0` (untuned starting guess) in `aimlock.py` -
below this horizontal distance, `compute_aim_error` freezes yaw_err at 0 (hold current heading) instead
of feeding the controller a noisy bearing, while pitch_err still computes and chases normally (pegging
against the real clamp is harmless, just wasted input past that point). Sanity-checked offline (no game
needed): a target with small horizontal offset + large vertical offset now returns yaw_err=0.0 while
still returning a large pitch_err; a normal horizontally-offset target is unaffected.

### Known follow-ups
- This latest fix (MIN_HORIZONTAL_DIST_FOR_YAW) has NOT yet been re-tested live - next step is another
  short `aimlock.py --spy-ptr` run specifically walking the spy from a normal position up to nearly
  overhead, watching whether the camera now holds its heading steady (rather than visibly hunting/
  flip-flopping) as it did before this fix.
- 150.0 units is a first guess with no live calibration behind it - may need retuning (too small: still
  unstable near the true singularity; too large: gives up on real, trackable close-range horizontal
  targets too early).
- Everything else from part 25's follow-ups still applies (pitch's exact deg/s at ENGAGE_MAG still
  unmeasured beyond short bursts; roam.py's `--track-spy-ptr` integration inherits all of today's fixes
  automatically but is still further from live-tested than standalone aimlock.py).

---

## Session 2026-07-31 (part 25 - aimlock.py's first live test found 2 real bugs: right-stick deadzone/saturation, and a backwards pitch sign)

**Task:** continuation of part 24 (same live PCSX2 session, not restarted - confirmed by the same
merc/spy pointers from part 23 still resolving correctly: merc 0x0139e1b0, spy 0x013c9170). Ran
aimlock.py's live verification steps from the approved plan with the user watching the screen and
manually moving the spy. Found real problems in both areas the plan flagged as needing a live check.

### Bug 1: right stick has a real deadzone AND a saturating (non-linear) response curve
First live run (`aimlock.py --spy-ptr`, merc stationary) looked broken: `merc_yaw` stayed
BIT-IDENTICAL for ~20s despite `turn_x` being sent continuously (-0.05 to -0.29), then suddenly swung
hard once error grew large enough to push turn_x past ~-0.35. User's own live report matched this
exactly: "when i was far away i didnt see the mercs field of view move. when i got close the merc
definitely tracked the spy" - consistent with small angular errors (far away) staying below whatever
threshold the stick needs, and only large sweeps (close up) crossing it.

Measured directly (new `deadzone_probe.py`, held fixed turn_x levels, read real yaw via memory):
  - turn_x <= 0.32: **exactly zero** yaw change over a 5s hold - a hard deadzone, not just slow.
  - turn_x = 0.34: right at the boundary - inconsistent between runs (zero once, ~6.6deg/s once).
  - turn_x = 0.36-0.38: real but slow, ~8-10deg/s.
  - turn_x = 0.60 and 1.00: **first measured as 2.99/1.35deg/s** (see bug 1b below - this was WRONG) -
    corrected measurement: **~200-205deg/s for both**, i.e. the response SATURATES well before full
    deflection - going from 0.6 to 1.0 buys nothing.

So the usable range is: dead below ~0.33, a narrow/mushy slow band ~0.34-0.4, then a hard jump to a
fast ~200deg/s saturated regime by ~0.6. A smooth proportional turn_x=err/gain (the first version of
aimlock.py's error_to_stick()) spends almost its entire effective range inside that unreliable slow
band - exactly what produced the ~20s of apparent non-response.

**Fix:** redesigned error_to_stick() from proportional to **bang-bang with a deadband** - zero inside
a small error tolerance (yaw 5deg, pitch 4deg), otherwise a fixed ENGAGE_MAG=0.75 deflection (yaw
confirmed solidly inside the saturated ~200-205deg/s regime; pitch uses the same tested-working
magnitude, see bug 2). Known trade-off, not yet resolved: ~200deg/s at TICK_S=0.15 swings ~30deg per
engaged tick, coarser than the deadband - expect some hunting/jitter right at the boundary, watch for
this in the next live test.

### Bug 1b (methodology, caught mid-session by the USER questioning the data): 5s before/after diff aliases fast spins
The first "0.60/1.00 turn slower than 0.38" result was itself wrong - a self-inflicted measurement bug,
not a real finding. User's exact words, watching the same run: "it was spinning fast, but i wonder if
there is some sort of acceleration curve" - correctly smelled that the visual (fast) didn't match the
numbers (slow). Root cause: this is the SAME wrap-ambiguity trap movement.md already documented for
yaw turn-rate measurement ("a naive before/after yaw-diff is only trustworthy for a hold staying under
~150-160 degrees... a 3-second hold covers ~444 degrees") - deadzone_probe.py's first version used a
single before/after diff over a 5s hold, which at ~200deg/s covers 700-1000+ degrees (multiple full
revolutions), and the wrap-correction silently collapsed that down to just the leftover fraction of one
spin. Fixed by resampling every 0.15s and phase-unwrapping cumulatively (same technique
`heading_decode.py` already used) - re-measured 0.60/1.00 at ~200-205deg/s each, consistent with each
other and roughly matching movement.md's own older "~220deg/s continuous" figure (not its lower
~148deg/s short-burst figure, which that same doc already flags as possibly a ramp-up artifact).
**Lesson reinforced, not new: any single before/after diff over a hold long enough to plausibly exceed
~150-160 degrees of real rotation needs continuous phase-unwrapped sampling instead, no exceptions.**

### Bug 2: pitch stick sign was BACKWARDS - contradicts memory.md part 7, now corrected
memory.md part 7 (via heading_decode.py) documented turn_y=-1.0 -> pitch increases -> looks up, and
this was carried into controller.py's turn() and this session's own first aimlock.py version. A
targeted live re-check this session (new `pitch_probe.py`: turn_y=+0.75 for a short 0.4s burst, read
pitch via memory before/after) found pitch INCREASED (+8.99), the opposite of what part 7's mapping
would predict. Rather than trust either measurement over the other, did a direct visual check: sent
turn_y=+0.5 for 1s and asked the user what the camera did. **User: "camera went up."** This is
authoritative - **turn_y=+1.0 (not -1.0) increases pitch and looks up**, under the exact
right_joystick_float code path both controller.py and aimlock.py use. Whether part 7's original
measurement was wrong, or some camera-invert setting changed between sessions, is unresolved and
probably not worth chasing - what matters is this is now re-verified live and supersedes the old note.
Yaw was cross-checked against the same live run (merc_yaw decreased when turn_x was negative, matching
the long-established "positive turn_x = turn right = yaw increases" convention) and is UNAFFECTED -
only pitch was backwards.

**Fixed in:** `controller.py`'s `turn()` (up/down swapped) and `set_move_strafe_look()`'s docstring;
`aimlock.py`'s `error_to_stick()` (turn_y is now same-signed with pitch_err, was negated before).

### Known follow-ups
- The redesigned bang-bang control law is CODE-ONLY as of this note - the corrected aimlock.py has not
  yet been run live end-to-end. Next step (same session or next): re-run `aimlock.py --spy-ptr` with
  the user watching again, specifically checking (a) does yaw/pitch now respond promptly instead of the
  ~20s dead window, (b) how bad is the expected ~30deg/tick hunting near the deadband, (c) does pitch
  behave sanely near its clamp limits given the tighter (~144deg total) range.
- Pitch's exact deg/s at ENGAGE_MAG=0.75 is still not solidly measured (only ever over short 0.4s
  bursts to avoid the clamp) - if live testing shows it's meaningfully different from yaw's ~200deg/s,
  PITCH_ENGAGE_MAG may need its own re-tuning independent of yaw's.
- roam.py's `--track-spy-ptr` integration (part 24) inherits both fixes automatically (calls the same
  `error_to_stick()`) but is even further from being live-tested than standalone aimlock.py - don't
  attempt it until standalone aim-lock itself looks solid live.

---

## Session 2026-07-31 (part 24 - aimbot reticle-tracking built, resuming part 23's paused thread; NOT yet live-tested)

**Task:** user confirmed the next phase is the aimbot reticle-tracking work part 23 explicitly paused
("resume once the user wants it"). Now that spy_tracker.py can non-cooperatively locate the spy
(part 23), built the bearing/pitch-to-target control loop that keeps the merc's camera on it.
Camera-tracking only - no auto-fire, no button input, just right-stick aim.

### New `aimlock.py`
- `compute_aim_error(merc_pos, merc_yaw_deg, merc_pitch_deg, target_pos) -> (yaw_err_deg, pitch_err_deg)`:
  yaw reuses the already-trusted `desired_yaw = atan2(dy, dx)` convention (same one
  `rvo.velocity_to_stick_input` uses, validated against 716 real recorded movement steps). Pitch is
  NEW - `desired_pitch = atan2(dz, horizontal_dist)` - and is explicitly **UNVERIFIED LIVE**: per
  merc_locator.py's own `ENTITY_PITCH_OFFSET` comment, pitch's degree *scale* (raw*360/65536, same
  formula as yaw) was only ever applied by inference, never independently proven the way yaw's wrap
  period proved it. Only pitch's *sign* (positive raw = look up) and raw clamp range (~+-72deg) are
  solid. This module is pitch's first real consumer beyond passive display, so it needs its own live
  watch-the-screen check before anything downstream trusts it.
- `error_to_stick(yaw_err, pitch_err, yaw_gain=120.0, pitch_gain=60.0) -> (turn_x, turn_y)`: turn_x
  matches rvo.py's existing `err/120.0` gain style. turn_y is **negated** relative to pitch_err - the
  confirmed stick convention is right-stick y=-1.0 (`turn("up")`) = increases pitch/looks up, so a
  positive pitch_err (need MORE pitch) has to map to NEGATIVE y. Both gains are untuned first-pass
  guesses, flagged for re-tuning after a live watch, same as this project's other first-pass constants.
- Offline sanity-checked (no game connection, pure math): target 90 deg left -> yaw_err=90; target
  straight ahead, 50 units below at 100 units horizontal -> pitch_err=-26.57 (atan2(-50,100)); gain
  round-trips confirm turn_y sign (+30 deg pitch_err -> turn_y=-0.5, -30 -> turn_y=+0.5). Confirms the
  arithmetic is internally consistent - does NOT confirm the pitch degree-scale assumption itself,
  which can only be checked by watching the real camera on screen.
- CLI holds the merc fully stationary (forward=strafe=0, only the right stick moves) specifically so
  the pitch convention can be validated in isolation, without movement steering as a confound - matches
  a fixed point (`--target-x/y/z`, for calibration against a known landmark) or a live pointer
  (`--spy-ptr`, re-read every tick). `--merc-ptr` optional, same auto-identify fallback pattern as
  roam.py/spy_tracker.py.

### `controller.py` - new `set_move_strafe_look(forward, strafe, turn_x, turn_y)`
Same persistent-hold pattern as `set_move_strafe_turn`, extended to also drive right-stick Y - no
existing persistent-hold method touched that axis before (only the fixed-duration `turn(direction,
seconds)` did). Needed because aim-lock must hold a continuous right-stick deflection every tick, not
a timed burst.

### `roam.py` - optional `--track-spy-ptr`, threaded through `drive_one_hop`/`drive_to_goal`
When given, `drive_one_hop`'s tick loop hands `turn_x`/`turn_y` entirely to aimlock's bearing/pitch
math instead of `velocity_to_stick_input`'s path-heading turn_x + the swivel sweep (both disabled in
this mode - they'd otherwise fight aim-lock for the same stick). `forward`/`strafe` are UNCHANGED -
both were already computed relative to whatever the CURRENT yaw happens to be, so navigation doesn't
care what the camera is doing. This is exactly the "decoupling camera-lock from movement via existing
per-tick forward/strafe-relative-to-yaw decomposition" part 23 anticipated.

### Known follow-ups - this is all code, NOT yet run against the live game
Per the approved plan (`tender-churning-mango.md`), next session should, in order: (1) run
`aimlock.py` against a fixed known-landmark target with an obvious up/down offset, merc stationary,
and watch the screen for correct tilt direction + no wild overshoot - this is the live check the
pitch-scale assumption above needs; (2) run it again against a live `--spy-ptr` to confirm it tracks
a moving target; (3) only after both pass, try `roam.py --track-spy-ptr` for a short run and confirm
movement is unaffected while the camera independently tracks the spy. Gains (120/60) are first-guess
constants, expect to retune after step 1's watch. Needs fresh merc/spy pointers each session as usual
(heap addresses don't survive a restart) - reuse `spy_tracker.py`/`merc_locator.py` to get them.

---

## Session 2026-07-31 (part 23 - post-restart: spy diagnostics, a real identify_merc_auto bug, a stranded-node incident, and blacklist convergence resumed)

**Task:** user restarted PCSX2 + the game fresh and added a spy to the other team for the first time
this project has had a real second player in the match. Two asks: (1) resume the blacklist-convergence
loop from part 22 (5-min roam.py iterations until one adds nothing new), (2) use memory diagnostics to
find the spy, then plan how a merc-side aimbot could keep its reticle on the spy's direction.

### Spy diagnostics - inconclusive this session, real dead end identified
New `spy_locator.py`, built on merc_locator.py's registry-chain/pool-region machinery. Two techniques
tried:
- **Movement-diff** (short controller burst on the merc + before/after positions of every other active
  pool entity): correctly separated the merc's own lockstep group (this session: ptrs `0x0139e1b0`,
  `0x013cc8e0`, `0x013d0390`, `0x01420d80` - stable across every re-check this session) from everything
  else, but found **zero** independently-moving entities over a 12s passive window. Root cause: per the
  user, the spy was manually placed near the merc but is holding perfectly still - movement-diff
  structurally cannot identify a non-mover.
- **Proximity scan** (full registry-array scan, ranked by 3D distance to the merc's live position,
  independent of the pool-region/repeated-default heuristic - added specifically because a 1v1 match may
  never repeat a "parked default" position >= MIN_POOL_REPEAT times, so the spy's region might never be
  flagged as a pool at all): tried at 600 and 1200 units. Found nothing convincing - this level is dense
  with static props within any reasonable radius (135 entities within 1200 units), most `+0x34C`
  "throwable_count" reads on them are obvious garbage (values in the millions), and nothing sat at a
  Z-height plausibly close to the merc's own. **Not solved this session.** Real fix needs the spy to
  actually take a few steps so movement-diff can catch it - proximity-alone has no reliable discriminator
  in this level's clutter.

### Real bug found + fixed: identify_merc_auto crashed with a real second player in the pool
`merc_locator.identify_merc_auto`'s before/after check used exact tuple inequality
(`before[ptr] != after[ptr]`). Harmless every prior session (solo/practice, nothing else in the pool ever
moved), but entity index 608 (some non-merc, non-companion object, seen jittering in BOTH this session's
first spy_locator run and a second run) shifts by sub-1-unit amounts in X/Y on its own - probably physics
settle/animation noise, not real movement. With a real second player now theoretically in the pool too,
608's jitter was enough on its own to trip the ">1 survivor, do they agree on X/Y" ambiguity path and
**crash roam.py's identify() with a RuntimeError** the first time this session's post-fix roam.py run was
attempted (`[auto-move] forward produced 5 candidates that do NOT agree on X/Y`). **Fixed:** added
`MOVED_TOL = 10.0` units and a `_moved()` helper (X/Y distance, same convention as `_xy_all_agree`) to
`merc_locator.py`, replacing the exact-inequality check in both `identify_merc()` and
`identify_merc_auto()`. 10 units is far below any real 2-second stick hold (150-500+ units observed) but
comfortably above jitter noise. Re-ran clean afterward.

### Stranded-node incident + a useful diagnostic distinction
After the restart, roam.py's own `identify()` auto-move burst happened to walk the merc onto navmesh node
411 - which, per a fresh check, had **all 6 of its edges already blacklisted** (part of the same
"recurring corridor" X:0-900/Y:-3333 flagged unresolved in part 22). The run spent its entire 5-minute
budget silently retrying "20 consecutive goal picks had no valid route" with zero real movement - the
known "no automatic recovery for a stranded merc" gap from part 22, now confirmed to also trigger from
identify()'s own movement, not just from within a roam leg.

Separately, before that was diagnosed, a **different, unrelated cause of "the merc isn't moving"** showed
up mid-session: the Windows session itself was locked (foreground window = `LockApp`), which silently
blackholes ALL virtual-gamepad input while memory reads keep working completely normally (PINE/DebugServer
don't need window focus) - this looked superficially identical to being stuck, but is diagnosable
by trying movement in several different directions: a real stuck-on-geometry case still usually
produces SOME partial/oscillating movement (see part 22's strafe-escape), while a lock-screen/input-not-
reaching-the-game case produces **exactly zero movement in every direction tried, with no exceptions**.
Worth checking window focus / lock state early any time movement attempts show literal zero-in-all-directions,
before assuming it's a navmesh/geometry problem.

New `unstick_merc.py` - one-off recovery script: tries strafe-right, strafe-left, quick_turn_180+forward,
plain forward, plain backward in sequence, checking after each whether the merc's `nearest_node` now has
at least one non-blacklisted edge. Worked live this session (strafe_left escaped node 411 to node 455 in
one shot, 493 units).

### Blacklist convergence resumed (picking up from part 22's interrupted iteration 5)
Baseline this session: 51 edges (carried over from part 22, navmesh coordinates/blacklist survive a game
restart fine since they're geometry-derived, not heap addresses).
- **Iteration 1 (post-fix, post-unstick): 51 -> 62 (+11).** 19/20 legs reached, 4604 pose samples logged.
  Dwell-time hotspots again cluster at Y ~ -3333 across several different X values (779/692/-308/-176) -
  same recurring corridor, still not architecturally resolved, still just being ground through
  edge-by-edge per the user's standing preference (part 22: "user chose to keep looping as-is").
- Further iterations: see below / next session if not converged by end of this one.

### Spy positively identified - via known-value narrowing, not movement-diff
Movement-diff and proximity scanning (above) both dead-ended because the spy was stationary. User's own
proposal solved it instead: spy had 5 flashbangs (a known starting value), so did a classic Cheat-Engine-
style "unknown address, known value" scan - new `narrow_scan.py`, full PS2 RAM (0x00100000-0x02000000),
2-byte width, filtering the SAME candidate set after each real in-game change instead of rescanning from
scratch:
  - value==5 (fresh scan): 42342 candidates
  - value==4 (after 1 throw): 5 candidates
  - value==3 (after 1 more throw): 2 candidates, both already inside the known character-heap address
    range (`0x0139xxxx`-`0x0142xxxx`) - a strong early signal even before the final check.
Of those 2, only ONE (`0x013cf0bc`) sits at exactly `entity_base + 0x34C`
(`ENTITY_THROWABLE_COUNT_OFFSET`, same convention merc_locator.py already uses for the merc's own
inventory) for a base address that is ALSO a genuine live entry in the registry array
(`RegistryChain.dump_array()`) - the other candidate (`0x0142960c`) didn't validate against that pattern
at all and is almost certainly coincidence. Confirmed via 3 re-reads 1.5s apart, all bit-identical:

    **Spy entity base: 0x013CED70 (registry array index 604)**
    **pos = (2594.629150390625, 2141.327392578125, 94.39996337890625), yaw = -177.89 deg, pitch = 3.52 deg**
    (throwable_count read back as 3, matching 5 - 2 thrown - direct confirmation, not just address plausibility)

This entity was NOT in any previous session's `find_active_candidates()` output - its "parked default"
position apparently never repeated >= MIN_POOL_REPEAT times (or repeats with a different set of siblings
than the merc's own cluster), exactly the blind spot `spy_locator.py --near-merc`'s docstring flagged as
a real risk of the pool-region heuristic. The known-value-narrowing technique sidesteps that blind spot
entirely since it doesn't depend on pool/region detection at all - **worth reaching for FIRST, not last,
any time a live second player needs identifying and pool-detection comes up empty.** General-purpose
`narrow_scan.py` (not spy- or flashbang-specific) is reusable for any known-starting-value field.

Should be treated as **session-specific** like every other heap address here - re-derive via the same
narrow_scan.py technique (or a fresh pool-detection pass, now that this specific entity's default position
is known and can be explicitly searched for) after any restart.

### CORRECTION (same session, later): 0x013CED70's position field does NOT track the spy - real position
is a SEPARATE nearby registry-array entry, same pattern as merc's own transform/inventory split
User asked to verify with a real move test (having previously only confirmed the flashbang-count field
via the narrowing scan, not position specifically). Two manual-move attempts produced ZERO change at
`0x013CED70+0x90` despite the user confirming the spy moved both times - even though `throwable_count`
at the same struct still read back correctly (3, unchanged, consistent with no further throws). Initially
suspected window-focus (the same issue that caused the merc's earlier stuck incident) - user corrected
this: the spy runs on a **separate physical machine entirely**, so local window focus is irrelevant to it.

Root cause instead: **position for this entity apparently isn't a live/continuously-synced field at
`+0x90`** - possibly a spawn-time snapshot, a network sync buffer that only updates on certain events, or
simply a different (non-transform) entity than assumed. Resolved using the exact same principle CLAUDE.md
already documented for the merc's own struct split (transform and inventory/mine-count are TWO SEPARATE
registry-array entries, not offsets within one struct, found empirically as "2 slots apart" - not assumed
stable): scanned a window of registry-array INDICES around 604 (not memory addresses) during a real
move-then-hold-still test (new `scan_near_index.py`). Exactly one index in a +/-20 window moved (1117
units, Z constant at 93.3 - flat-ground movement, matches CLAUDE.md's Z-axis convention) and then went
**perfectly stable** the instant the user stopped - re-confirmed with an additional 2s re-read, bit-identical.

    **Spy transform entity: base 0x013c9170 (registry index 586) - NOT 0x013CED70 (index 604, which still
    only holds the flashbang/inventory-type field, confirmed real but position-inert for this player).**
    **Live position: base + 0x90 = 0x013c9200.**

Also worth recording as a real methodology lesson: an intermediate differential scan (`diff_scan_spy.py`,
full character-heap region, before/after around a move window) turned up THIS SAME address as one of
several "erratic" hits that appeared to keep changing between successive checks even without an explicit
new move prompt - at the time this was (wrongly) written off as an unrelated continuously-moving prop/AI.
In hindsight the far simpler explanation was correct: the user was very possibly still adjusting the
spy's position in the gaps between separate diagnostic commands, since no explicit "hold still now" signal
had been given yet. **Any live-entity movement test should always end with an explicit hold-still + re-read
step before concluding an address is unrelated noise** - `scan_near_index.py`'s settle-check does this now
and should be the template for any future re-verification, not a bare before/after diff.

Also caught and fixed a real bug in `diff_scan_spy.py` while building it: its first version read an entire
multi-MB region via one `reader.read_bytes(start, huge_length)` call with no chunking - PINE/DebugServer
silently cap a single read at 64KB (`0x10000`), so the "scan" was actually only ever reading the first 64KB
of whatever range was requested (confirmed by requesting 16MB and getting exactly 65536 bytes back,
"0.0s" elapsed for what should take much longer - the giveaway). `narrow_scan.py` already chunked
correctly and was unaffected. Fixed by chunking `read_region()` the same way.

### FINAL RE-VERIFICATION (same session): simple still -> move -> still delta check, requested by user
One more direct confirmation after the above, with no other diagnostics running concurrently (roam.py not
active, no other scripts touching memory) - single read while the spy held still, told the user to move
and stop, single read again:

    BASELINE (spy still): (-609.5195922851562, -3085.73193359375, 93.30000305175781)
    AFTER-MOVE (spy stopped): (367.97784423828125, -3589.855712890625, 93.0949935913086)
    Delta: dX=+977.50, dY=-504.12, dZ=-0.21, horizontal distance ~1100 units

Z changed by only ~0.2 units (flat-ground movement, matches CLAUDE.md's Z-axis convention) while X/Y moved
a single clean ~1100-unit displacement - a real, unambiguous move, not noise or an unrelated object. This
is the final confirmation for **0x013c9200 (base 0x013c9170, registry index 586) as the spy's live
position this session** - re-derive fresh next session the same way (scan_near_index.py around a
flashbang/known-value-narrowed index, or repeat narrow_scan.py from scratch), since heap addresses do not
survive a restart.

### Non-cooperative locator built + validated: spy_tracker.py
User raised the obvious real-world problem: every technique above (diff_scan_spy.py, scan_near_index.py)
relied on the user staging a clean "move now / hold still now" window against a spy they were personally
controlling for testing - a REAL opponent won't cooperate with that protocol at all. New `spy_tracker.py`
solves this by not needing an isolated before/after diff in the first place:
  1. Exclude the merc's own confirmed entity group (supplied via `--known-merc-ptr` or re-identified fresh
     via a short controller burst).
  2. Get the character-pool "active" candidate set via the same pool-region detection merc_locator.py
     already uses (`find_active_candidates()`, ~63 candidates this session - a tractable number to poll
     repeatedly, unlike the full ~600-1000 entry registry array).
  3. Passively poll ONLY that candidate set at a fixed interval over a natural observation window - no
     staged movement, no cues, just real gameplay happening in the background.
  4. Classify each trajectory: reject anything exceeding a calibrated speed cap (300 units/s from roam.py's
     own steering constant, x1.6 safety margin - almost certainly a bogus/garbage read or unrelated
     fast-changing value, not real player movement) or below a minimum total path length (static/jitter);
     flag (don't reject) anything that revisits near-identical positions often as "possibly cyclic/AI-like,
     lower confidence" since patrol AI/moving platforms tend to repeat a fixed loop and a free-roaming human
     generally doesn't.

**Validated live, twice:** a first 30s pass with nobody told to move produced 0 survivors (correctly - all
63 candidates were static/jittering, nothing exceeded the min-path-length bar). A second 30s pass with the
user explicitly asked to move the spy (but with NO other staged protocol - no "go"/"stop" timing cues
beyond "start now, play for 30s") produced **exactly one survivor: `0x013c9170`** - path_length=8798,
net_displacement=1743, max_speed=427/s - the SAME entity confirmed earlier via the cooperative test. This
is strong evidence the classifier generalizes to real, unstaged play, not just the artificial move/hold
protocol used to first find the address.

Known limitations, not yet addressed:
  - Speed cap (300 * 1.6 = 480 units/s) and min-path-length (150 units) are this-session heuristics, not
    independently validated constants - may need retuning if movement speed differs (sprinting vs walking,
    crouched movement, etc.).
  - The cyclic-motion flag is a soft heuristic (revisit-tolerance based), not tested yet against any actual
    patrol AI or moving platform in this game - untested whether this mode even has any, so the "how do we
    disambiguate multiple survivors" question remains open until/unless that's observed.
  - Requires the character-pool region detection to have already found the spy's pool (i.e., depends on
    merc_locator.py's repeated-parked-default heuristic still working) - if that heuristic ever misses the
    spy's region (as flagged as a real risk earlier this session), spy_tracker.py's candidate set would
    exclude it before classification ever runs. A full-array (not pool-region-limited) fallback mode would
    close this gap if it ever becomes a problem.

### Known follow-ups (carried over + new)
- Aimbot reticle-tracking planning was started (bearing/pitch-to-target math, decoupling camera-lock from
  movement via existing per-tick forward/strafe-relative-to-yaw decomposition) but explicitly paused by
  the user to focus on spy-location first - resume once the user wants it, using the now-confirmed spy
  entity base above (re-derive fresh next session, see caveat above).
- The recurring corridor (part 22) is still unresolved - now confirmed able to strand the merc from
  identify()'s own auto-move test, not just mid-leg.
- No safeguard yet against blacklisting a node down to zero degree (part 22's gap, hit again this
  session via node 411).

---

## Session 2026-07-31 (part 15 â€” checkpoint before pivot: recorded-input replay strategy)

**Task:** before trying a new path-following strategy, checkpoint the graph-based
replanning approach (parts 12-14) as a known-good baseline, then build something
new: the user wants the bot's output to look closer to their ORIGINAL recorded
demonstration, specifically including their **point of aim** - not just where the
merc ends up standing. Every existing strategy (`discrete`/`continuous`/
`pure_pursuit`/`graph`) derives the right stick purely from a live
position-vs-target heading error; none of them can reproduce a recorded moment
where the human aimed somewhere that ISN'T just "facing the next waypoint" (e.g.
aiming down a side corridor while still walking forward). User's own proposal,
adopted as-is: **record the human's real thumbstick input (both left/movement and
right/aim) alongside the memory-read position**, then play those exact stick
vectors back instead of recomputing steering from position math.

### Baseline being checkpointed: graph-based replanning (parts 12-14) - NOT retired
- `waypoint_graph.py` + `path_follower.py --strategy graph`: cluster recorded
  samples into nodes, Dijkstra shortest path, replan from live position every hop
  (`drive_graph_to_goal`), strafe+forward+gentle-turn control law
  (`goto_continuous`), two-tier jump-assisted stuck recovery.
- Best validated result: 50/50 hops, goal reached, 47.4s, opposite-corner
  traverse (part 14 section 5). Solid for "get from A to B via previously-walked
  ground" when the end pose doesn't matter, just the end position.
  `--strategy graph/continuous/discrete/pure_pursuit` all remain available
  unchanged, for comparison against the new strategy below.

### New: `--strategy replay` - reproduces recorded stick input, not just position
Implemented this session (not yet live-tested - see follow-ups):
- **`gamepad_reader.py` (new)** - `PhysicalGamepadReader`, reads a REAL
  physically-connected controller's live thumbstick state via ctypes +
  `XInputGetState` (deadzone-corrected, normalized to [-1,1]). Deliberately
  separate from `controller.py`'s `MercController` (vgamepad/ViGEmBus,
  write-only, virtual pad for autonomous playback) - this module only reads a
  real controller, no virtual-pad involvement, so recording sessions (human
  playing normally) and playback sessions (script driving the virtual pad) can
  never be confused with each other.
- **`record_trajectory.py`** - now also samples the physical controller's
  left/right stick state every tick (best-effort: falls back to position/yaw-only
  recording with a warning if no XInput controller is detected, via `--no-sticks`
  or auto-detection failure - doesn't hard-fail the whole recording over it). New
  CSV columns: `lstick_x, lstick_y, rstick_x, rstick_y` (blank if unavailable for
  a given row). Old recordings (pre this session) simply lack these columns.
- **`controller.py`** - new `set_raw_sticks(lx, ly, rx, ry)`: direct pass-through
  of all four stick axes with zero interpretation, unlike `set_move_and_turn`/
  `set_move_strafe_turn` (both of which only ever expose a right-stick-X turn
  derived from heading error, never a full recorded aim vector). **Unverified
  assumption, flag if replay looks mirrored/inverted**: physical-stick `sThumbLY`
  positive (pushed forward/up) is assumed to match vgamepad's `y_value_float=+1.0`
  = forward (the sign `move_forward()` already confirmed empirically for
  SCRIPTED input, part 5) - i.e. reading a physical stick and feeding it straight
  into vgamepad should reproduce the same movement direction with no extra sign
  flip. This is standard XInput convention and plausible, but has NOT been
  independently live-verified the way every other sign convention in this project
  was before being trusted (see move_forward()'s own docstring for why that
  discipline exists) - first thing to check if a replay run moves backward/
  mirrored relative to the original recording.
- **`path_follower.py`** - new `load_recorded_input()` (loads the stick-enabled
  CSV format, raises a clear error on old/stick-less recordings rather than
  silently replaying nothing) and `PathFollower.goto_replay()`: advances a
  monotonic index into the recording as wall-clock time elapses (assumes
  real-time 1:1 playback against the recording's own `elapsed_s` timeline) and
  calls `set_raw_sticks()` every tick - no position-based steering at all during
  normal playback. The existing rolling-window stuck check + two-tier
  jump-escalated recovery (parts 10-11) still runs underneath as a safety net,
  checked against the recording's FINAL point only (same reasoning as
  `goto_pure_pursuit`: a constantly-advancing target makes a progress check
  meaningless) - if it fires, playback pauses for the recovery maneuver, then
  resumes from wherever the wall clock has advanced the index to (the paused
  seconds are skipped in the recording, not replayed at reduced speed - accepted,
  untuned trade-off).

### Known follow-ups (not yet done - implementation only this session)
- **Not yet live-tested at all** - no confirmation yet that (a) XInput actually
  sees the user's physical pad while PCSX2 also has a virtual pad bound
  elsewhere, (b) the sign-convention assumption above holds, (c) 1:1 wall-clock
  playback actually tracks the original recording closely enough to be useful
  (emulator/PINE timing jitter could desync it more than expected).
- No A/B comparison run yet against the graph-based baseline this checkpoint
  preserves - that's the actual point of building this as a second, independent
  strategy rather than replacing the existing one.
- `goto_replay`'s "skip ahead in the recording after a stuck recovery" behavior
  is a first guess, not tuned - if stuck events are frequent on a given
  recording, replay could end up skipping large chunks of the demonstrated aim
  sequence. Revisit if that's observed.
- Recording UX: `record_trajectory.py` needs a physical controller connected
  AND unobstructed XInput detection at start - if the user's controller shares
  a slot ambiguity with anything else, `find_connected_index()` just takes the
  lowest connected slot, which may not always be correct (see its docstring).

---

## Session 2026-07-31 (part 16 â€” recorded-input replay redesigned as position-indexed graph edges; two real live bugs found and fixed)

**Task:** part 15's plain time-based `goto_replay()` (open-loop, wall-clock-scheduled
playback of a whole recorded clip from t=0) was tested live for the first time and
failed badly: **0/1 reached, final_dist=1562.7, 35 stuck events (24 jump-escalated),
mean deviation 95.7 units**. User's diagnosis, given directly in chat: the strategy
never checks where the merc actually IS before playing back - it needs to (1) resume
the recorded line from the merc's CURRENT position (like `--start-near-current`/the
graph strategy), not always from the recording's own start, and (2) have "some
variability like the graph" (replanning/rerouting robustness), not a single rigid
script. Adopted as the redesign for this session.

### New design: bind recorded stick traces to GRAPH EDGES, not a flat timeline
`WaypointGraph.add_trajectory_with_input(rows)` (new) builds nodes/edges exactly like
the existing `add_trajectory()`, but additionally captures, per edge, the actual
recorded stick samples that produced that specific node-to-node transition (the
"pending" window of samples since the last node change). `drive_graph_to_goal_replay()`
(new, mirrors `drive_graph_to_goal`) replans via Dijkstra from the merc's ACTUAL live
position before every hop (same as the position-based graph strategy - this is what
gives "restart from anywhere" + "variability"/rerouting), but drives each hop by
replaying that specific edge's recorded stick trace (`goto_edge_replay`, new) instead
of `goto_continuous`'s position-derived control law - reproducing the recorded point
of aim, not just position. Falls back to `goto_continuous` for any hop with no
recorded trace (always true for at least the first "off-graph" hop, since the live
start position is a straight-line nearest-node guess, not a recorded edge).

### Bug 1 (found live): edges are undirected, but a recorded stick trace is NOT
First live test of the new design (`--strategy graph_replay`, cluster_radius=100)
failed immediately: **2 hops, both blacklisted, "no graph path" by hop 2**, with
`dist_to_goal` completely flat across hops (1526 -> 1526, no net change at all).
Root cause: `edge_input` was keyed by `frozenset((prev_idx, idx))` - same as
`self.edges`' legitimately-undirected weight - but a recorded stick trace is
inherently directional (walking A->B produced different input than walking B->A, not
the same trace played backward). Whichever direction a replanned hop actually needed,
the lookup returned the trace regardless of which way it was recorded - so a hop
needing the REVERSE of how an edge was walked played the forward trace anyway,
driving the merc roughly the wrong way. **Fix: `edge_input` re-keyed to an ORDERED
(from_idx, to_idx) tuple.** Offline check against the real recording (163 nodes/202
edges @ cluster_radius=100): only 80/202 undirected edges had BOTH directions
recorded; 122 had only one - the other 122 now correctly fall back to
`goto_continuous` for the un-recorded direction instead of guessing at a reversal.

### Bug 2 (found live, same session, AFTER bug 1's fix): left-stick input is relative to CURRENT facing, not absolute
Even with direction fixed, hop-to-hop progress was wildly inconsistent - sometimes
real progress (e.g. +150 units), sometimes strongly NEGATIVE (-217, moving further
from the target) for hops that looked structurally identical. Root cause: the left
stick's forward/strafe is relative to whatever direction the merc is CURRENTLY
facing, not an absolute world-space direction. The recorded trace's world-space
effect only reproduces correctly if playback starts at roughly the SAME yaw the
recording had at that exact moment - but a replanned hop can start from any leftover
yaw (whatever the merc was doing during the previous hop, or during
`identify_merc_auto`'s own auto-move disambiguation, which itself moves the merc in
essentially arbitrary directions). The right stick (turn) is fine as-is - a stick
deflection commands an angular rate/delta, so replaying the same deflections
reproduces the same RELATIVE rotation regardless of starting yaw - but the left
stick's absolute world-space effect depends entirely on starting orientation. **Fix:
`goto_edge_replay()`/`goto_replay()` now call `turn_to(start_yaw)` (existing
closed-loop turn helper) BEFORE playing back the trace**, where `start_yaw` is the
recorded yaw_deg at the edge/recording's first sample (`load_recorded_input()` now
requires yaw_deg present, not just sticks; `WaypointGraph.edge_input` entries are now
`{"start_yaw": deg, "trace": [...]}` instead of a bare trace list).

### Bug 3 / tuning issue (found live): blacklisting on strict arrival_tol was too aggressive for open-loop hops
After fixing bugs 1-2, hops were STILL getting blacklisted after landing "close but
not within the strict 80-unit arrival_tol" - reasonable for `goto_continuous` (which
corrects position error continuously over up to 15s) but unreasonable for a short
(0.5-2.5s), open-loop replay burst with no mid-hop self-correction chance. Fix:
`drive_graph_to_goal_replay` now blacklists an edge only if the hop made LESS than
`MIN_HOP_PROGRESS_UNITS` (30.0) of real progress toward its target, not merely for
missing `arrival_tol` - "closed most of the gap but didn't land in the bullseye" is
now treated as an acceptable hop (the next replan just picks up from wherever the
merc actually landed), not a reason to permanently avoid that edge.

### Result after all three fixes: real, substantial (not yet complete) success
`--strategy graph_replay --cluster-radius 400` (larger radius chosen after an offline
check showed cluster_radius=100 produces very short edges - mean trace duration only
0.49s, too short for the stuck-detection safety net to get even one check in before
the hop ends; 400 gives mean 2.36s/edge): **5/5 hops used REAL recorded replay (zero
fallback-to-continuous needed), every hop made positive progress (97 to 425 units),
final_dist_to_goal dropped from 1507 to 285 over 5 hops (16.1s total), mean path
deviation 62.2 units** - comparable to other validated strategies in this project
(continuous ~44-124, pure_pursuit ~67). Did not fully reach the goal - ran out of
route options after one edge got blacklisted (progress=21, just under the 30-unit
bar) and the graph (only 24 nodes/33 edges at this cluster_radius) had no alternate
path around it.

### Known follow-ups (not yet done)
- Not a full success yet - the remaining gap (285 units short) is a graph-coverage
  problem (too few nodes/edges/alternate-direction traces at cluster_radius=400 on a
  single recording), not a control-law problem anymore. Recording additional passes
  over the same map (or the same route in reverse) would fill in missing reverse-
  direction traces and give Dijkstra real alternatives when an edge gets blacklisted.
- `MIN_HOP_PROGRESS_UNITS=30.0` and `cluster_radius=400` are this session's first
  reasonable-looking values, not tuned/swept systematically.
- No comparison yet against the position-based `graph` strategy's own numbers (part
  14: 50/50 hops, 47.4s) on an equivalent goal - `graph_replay` hasn't been run to a
  full completion yet to compare apples-to-apples.
- `goto_replay` (whole-clip, part 15) got the same `turn_to(start_yaw)` fix but has
  NOT been re-tested live since (all live testing this round focused on
  `graph_replay`, the design the user actually asked to pivot to).

---

## Session 2026-07-31 (part 22 â€” iterative blacklist-convergence loop: 2 real strandings found and recovered, one persistent unresolved corridor)

**Task:** user asked to run roam.py in a loop - 5 minutes, check blacklist growth, rerun, repeat until an
iteration adds nothing new - to systematically exhaust the map's bad edges. Also asked for a "visually
scanning for spies" swivel behavior during these runs (added first, see `swivel_offset()` in roam.py -
a slow sine sweep layered onto the corrective turn_x, safe because forward/strafe are recomputed fresh
every tick relative to whatever the current yaw actually is, so the added sweep doesn't break steering,
just adds scanning motion and a bit of extra strafing to compensate).

### Growth pattern across 5 iterations (starting blacklist size 24, from part 21's own validation runs)
- **Iteration 1: 24 -> 34 (+10).** Clean run, no new bugs.
- **Iteration 2: 34 -> 34 (+0), but 0/0 legs reached in the full 300s** - not real convergence, a
  genuine new bug: `main()`'s goal-picking loop called `continue` with **no sleep at all** whenever
  `hierarchical_astar` found no route for a randomly-picked goal - fine normally, but once the blacklist
  removed enough edges, "no route" became common enough to spin the loop at full CPU speed, flooding
  `pose_log` with tens of thousands of near-duplicate samples in a fraction of a second (confirmed via a
  dwell-time run showing an impossible 86.4s/39885-sample "hotspot" - an artifact, not a real stuck
  spot). **Fixed:** retry up to 20 random goals without touching `pose_log`, and if all 20 fail, sleep
  2s and log a warning instead of spinning.
- **Root cause of iteration 2's actual 0/0 result (separate from the busy-loop bug):** the merc was
  physically standing on **node 358, which had exactly 4 edges - and all 4 got blacklisted** across two
  different legs in iteration 1 (`358<->211`, `358<->285`, `358<->251`, `358<->359`), making it a fully
  isolated single-node island. Confirmed via a connectivity check (BFS over the graph minus blacklisted
  edges): 505/507 nodes reachable, 2 isolated singletons - node 358 was one of them, and the merc was
  standing exactly there. **This is a real, general risk of per-edge blacklisting**: individually
  blacklisting each bad edge, discovered independently across different legs/sessions, can accumulate
  enough removals to fully strand a low-degree node even though no single blacklist decision was wrong
  in isolation. Not fixed architecturally this session (would need e.g. refusing to blacklist an edge if
  doing so would zero out its source node's remaining degree) - worked around live instead: manually
  drove the merc off the dead node (see below).
- **Iteration 3: 34 -> 40 (+6).** Hit the SAME general corridor again (different specific nodes this
  time: 249/435/388/389), consuming several more edges before escaping. Asked the user whether to keep
  grinding, exclude the region outright, or stop - **user chose to keep looping as-is.**
- **Iteration 4: 40 -> 43 (+3).** Merc ended up stranded again, this time on **node 410** (part of the
  ORIGINAL iteration-1 stuck cluster: 410/411/402/403/409/412/183) - same class of problem, different
  node. Recovery this time needed **strafing, not just turning**: repeated backup+jump+turn+forward
  attempts only oscillated the merc between two points ~130 units apart (a tight corridor with walls at
  both ends), going nowhere net; a perpendicular `strafe_right` burst found a real ~500-unit escape route
  the turn-based attempts never located. Lesson for any future manual recovery in this project: if
  alternating-direction turn+forward attempts oscillate without net progress, try strafing perpendicular
  before concluding the merc is trapped.
- **Iteration 5:** launched, still running as of this entry.

### The recurring corridor: a real, still-unresolved structural finding
Across iterations 1, 3, and 4, blacklist growth kept coming from the SAME broad area - roughly
**X: 0 to 900, Y: -3333** - just different specific node clusters within it each time
(410/411/402/403/409/412/183 â†’ 445/446 â†’ 358/359/211/251/285/252/360 â†’ 249/435/388/389/299/300/304/305).
Blacklisting one bad edge there doesn't fix the area, it just shifts the failure to a neighboring edge
next time a route passes through. This looks like a genuine geometric complexity (pillars, a narrow
multi-path corridor, something the straight-line-only hop steering structurally can't navigate reliably
at the current `cell_size=150` resolution) rather than a handful of independently-bad edges - edge-by-edge
blacklisting is treating a systemic problem as a whack-a-mole game. Not solved this session; the user
explicitly chose to keep grinding through it via the loop rather than pursue a targeted fix (coordinate-
region exclusion, or re-exploring this area with jump-assisted probing) for now.

### Known follow-ups (not yet done)
- No safeguard against blacklisting a node down to zero degree - the isolated-node strandings (twice this
  session) are a direct consequence and will keep happening as the blacklist grows, especially in the
  recurring corridor above.
- The corridor itself is unresolved - revisit with either a coordinate-based exclusion zone or a
  navmesh_explorer.py re-pass using jump-assisted probing (not just plain walking) if it keeps consuming
  disproportionate iteration time.
- No automatic recovery for a stranded merc - both strandings this session needed manual, live
  trial-and-error (turn-based attempts, then strafing) to escape; roam.py itself has no "I'm on an
  isolated node, do something different" handling.

---

## Session 2026-07-31 (part 21 â€” roam.py: first live integration of the full pipeline, three real bugs found and fixed via live testing)

**Task:** assemble navmesh_explorer.py's grid + hierarchical_astar.py + rvo.py + controller.py into one
live, autonomous system and let the merc "roam free" - the first time any piece of the part 17 reset's
navmesh/A*/RVO stack actually drove the character live, end to end.

### `roam.py` (new): random-goal roaming loop
Repeatedly picks a random reachable navmesh node, plans a route with `hierarchical_astar`, and drives it
with continuous RVO-adjusted steering (`velocity_to_stick_input`, `set_move_strafe_turn`) - RVO's
`compute_avoidance_velocity` is called every tick with an empty agent list (no live second-agent tracking
exists yet, see part 20), so this run exercised the full pipeline's plumbing without yet exercising real
avoidance behavior. Includes a lightweight reimplementation of the archived path_follower.py's rolling-
window stuck-detection + two-tier jump-escalated recovery (`Unstick` class) - restated, not revived,
since that module is retired.

### Bug 1: walking into the same wall repeatedly (user's live report, first run)
First version drove ONE precomputed path's waypoints in sequence, aiming a dead-straight line at each.
**Root cause: a navmesh edge only proves connectivity was found - possibly via one of
navmesh_explorer.py's wiggle-retry angles - not that a straight-line chord between the two points is
walkable.** Exact same class of bug the archived path_follower.py's `drive_graph_to_goal` hit and fixed
(part 14). **Fix: `drive_to_goal()`** - replans from the merc's ACTUAL live position before every single
hop (not once per whole route) and blacklists a specific edge if driving it fails, forcing the next
replan to route around it. `hierarchical_astar()` gained a `blocked_edges` parameter (pre-filters the
edge list) to support this.

### Bug 2: "3 steps forward and stopped" (user's live report, second run)
Live-verified the fix above worked (no more wall-repeating), then hit a NEW failure: the merc would move
a little, then go completely motionless for the rest of a leg. **Root cause: two navmesh nodes can end up
closer together than `ARRIVAL_TOL` (80 units) - the exact same bug, same fix, as the archived
path_follower.py's `drive_graph_to_goal` (part 14): if the plan's very next node is already trivially
"arrived at" from the current position, the hop reports instant success without the merc moving at all,
and since nothing moved, the next replan proposes the identical trivial hop again - an infinite loop with
zero real motion.** Confirmed empirically: 82 of the navmesh's 1067 edges (~8%) connect nodes under 80
units apart. **Fix:** walk forward through the computed path past every node already within `ARRIVAL_TOL`
of the current position before picking the real drive target, so one replan consumes as many trivially-
satisfied nodes as needed instead of looping on one forever.

### Dwell-time analysis: built to empirically find stuck spots instead of guessing from scrollback
Added `pose_log` threading (every `read_pose()` call can append `(t, x, y, z, yaw)` to a shared list),
`write_pose_log()` (CSV dump), and `analyze_dwell_time()` (buckets logged positions into 100-unit cells,
sums wall-clock dwell time per cell, flags cells over a threshold as hotspots). First full 5-minute run
with both fixes above: **18/20 legs reached** (up from near-zero before). Dwell analysis found 2 real
hotspots; cross-referencing them against the navmesh confirmed one was the exact leg-6 stuck cluster
already visible in the log (nodes 410/411 and neighbors, all correctly auto-blacklisted), and the other
was a genuinely NEW problem: nodes 445/446, only 156 units apart, with the merc oscillating
445->446->445->446 for a large chunk of a leg's time budget.

### Bug 3: oscillation - a hop that "succeeds" every time can still make zero net progress
The 445/446 oscillation never triggered the existing failure-detection at all, because each INDIVIDUAL
hop genuinely reached `ARRIVAL_TOL` - `drive_one_hop` only ever asks "did THIS hop's own target get
reached," which said yes every single time; the failure is only visible one level up, in the SEQUENCE of
hops. **Fix:** `drive_to_goal` now tracks the last traversed hop and blacklists a hop that immediately
reverses it (A->B then B->A) as an oscillation, even though each half technically succeeded.

### Persistent blacklist: previously forgotten every leg (a real, separate bug)
Also found via the same dwell-time analysis: `blocked_edges` was created fresh (`= set()`) at the top of
every `drive_to_goal()` call, so an edge blacklisted during one leg was completely forgotten the instant
the next leg started - a later leg that happened to route through the same bad spot had to rediscover it
from scratch. **Fix:** `blocked_edges` is now caller-owned (created once in `main()`, passed by reference,
mutated in place across the whole run) and saved to `navmesh/<map>/blacklist.json` immediately on every
new addition (`load_persistent_blacklist`/`save_persistent_blacklist`), so the lesson survives across
separate `python roam.py` invocations too, not just within one run. Seeded the file with 9 edges already
confirmed bad in this session's logs before any further live testing.

### Known follow-ups (not yet done)
- No live validation of RVO's actual avoidance behavior yet - every run so far has had an empty agent
  list (see part 20 - no live second-agent tracking exists).
- The persistent-blacklist + isolated-node-stranding interaction was found and dealt with in part 22
  (this file, above) - a direct consequence of this session's persistence fix, not caught until the
  follow-up iterative-loop session.

---

## Session 2026-07-31 (part 20 â€” rvo.py: Reciprocal Velocity Obstacles, offline-validated, live bridge still unverified)

**Task:** third piece of the navmesh + hierarchical A* + RVO stack (part 17's reset
plan). Built while navmesh exploration (part 18) continued growing in the
background - "let's work in parallel."

### Design: classic RVO (2008), not the later ORCA (2011) refinement
`rvo.py` implements the ORIGINAL Reciprocal Velocity Obstacles construction (van den
Berg et al. 2008): a collision cone in velocity space, apex shifted to the AVERAGE of
both agents' velocities (the "reciprocal" part - each agent takes half the avoidance
responsibility, avoiding the oscillation plain one-sided Velocity Obstacles produce
when both agents react symmetrically). Deliberately NOT the 2011 ORCA follow-up
(time-horizon-truncated cone + simultaneous multi-agent linear-program solve) -
reasoning: this project will realistically only ever need to avoid ONE other agent at
a time (a 1v1 merc/spy match, per CLAUDE.md's original goal), so a full LP solver
solves a problem this project doesn't have, and reproducing ORCA's more intricate
truncated-cone case-branching from memory carries real risk of a subtle sign/case
error that would be hard to catch without a reference implementation to check against.
The simpler construction is easier to derive from first principles and verify with
straightforward geometric tests - and matches exactly what was asked for by name.

Core functions: `avoid_one()` (single-agent cone construction + clip to nearest
boundary ray, with a separate "already overlapping -> push straight apart at max
speed" emergency case), `compute_avoidance_velocity()` (sequential nearest-agent-first
approximation for multiple agents - not an exact simultaneous solve, an accepted
simplification given the small agent counts this project needs),
`estimate_velocity()` (derives a 2D velocity from consecutive position reads, since
the PS2 entity struct has no stored velocity field - CLAUDE.md's original "Deferred -
come back to this" project-checkpoint note, now actually revisited), and
`velocity_to_stick_input()` (bridges an RVO-adjusted world-space velocity to
forward/strafe/turn stick deflections, reusing the archived path_follower.py's
goto_continuous decomposition: forward=cos(err), strafe=sin(err)).

### Real bug found via offline sweep testing, not live (nothing to test live against yet)
First self-test pass (6 checks: no-collision unchanged, head-on deflects, overlap
emergency push, closed-loop two-agent simulation, 2x stick-input sanity) used
arbitrary toy-scale units (speed=2, dt=0.1, radius=1) and **FAILED the simulation
check**: two agents on a head-on course still got closer than the required separation
(min_dist=0.85 vs required 1.0). Root cause: this construction reacts to the CURRENT
relative position, not a predicted future one (that's what ORCA's time-horizon
truncation is FOR) - it only starts deflecting once an approaching agent's
straight-line direction geometrically falls inside the cone, which narrows as agents
get farther apart. At high closing speed and/or a coarse control-tick rate, two agents
can close a meaningful chunk of distance before the reaction engages at all.

Re-tested with a broader sweep (varying speed/dt/start-gap/avoidance-radius) at this
project's REAL measured scale (merc forward speed ~272-338 units/s, memory.md part 9)
instead of arbitrary units - found genuine collisions (margin as bad as -54 units, i.e.
agents ending up 54 units INSIDE their required separation) at unfavorable but
realistic combinations (e.g. speed=450, dt=0.35-0.5, avoidance_radius only lightly
padded above the true collision radius).

**Fix: `recommended_avoidance_radius(true_collision_radius, max_speed, tick_dt,
safety_factor=2.0)`** - an empirically-derived (NOT rigorously proven) safety margin
scaled to `speed * tick_dt`, sized to compensate for the reaction-lag limitation above.
Validated via a 64-combination sweep across this project's realistic speed range
(150-450 units/s) plus headroom (600, beyond anything measured) and plausible tick
rates (0.15-0.5s): worst-case margin +25.5 units clear of the true collision radius,
zero violations. This is the standard, well-justified mitigation for this known
limitation of the non-time-horizon construction - not a proof of universal safety,
an empirically-checked starting point that must be re-validated (re-run the sweep
methodology) if real speed, tick rate, or collision radius change meaningfully.

### Status: algorithm validated offline; live bridge completely unverified
`avoid_one`/`compute_avoidance_velocity`/`recommended_avoidance_radius` are all
offline-tested and passing (6/6 self-test, 64/64 sweep). `velocity_to_stick_input()`
- the piece that would actually drive the virtual gamepad based on RVO's output - has
NEVER been exercised against the real game, because there is no live second agent to
avoid: this project has never had a live 2-player match to track the spy's position in
(CLAUDE.md's original goal, still open). Flag this explicitly before trusting it live,
per this project's standing "verify empirically" discipline - do not assume it works
just because the math it's built on does.

### Known follow-ups (not yet done)
- No live validation of anything past the pure math - blocked on solving spy-position
  tracking (a live 2-player match) first, same blocker CLAUDE.md started with.
- `compute_avoidance_velocity`'s nearest-first sequential approximation has not been
  stress-tested with more than 2 simultaneous agents (this project doesn't need more
  than that yet, but worth flagging if a future multi-player mode changes that).
- No integration layer yet connecting hierarchical_astar.py's waypoint output (the
  "preferred velocity" RVO needs) to rvo.py's avoidance layer to controller.py's
  actual movement primitives - each piece exists and is validated in isolation, the
  three-piece pipeline as a whole has not been assembled or run end-to-end.

---

## Session 2026-07-31 (part 19 â€” hierarchical_astar.py: two-level A* over the navmesh grid, one real clustering bug found and fixed)

**Task:** second piece of the navmesh + hierarchical A* + RVO stack (part 17's reset
plan), built as a pure offline graph algorithm against navmesh_explorer.py's saved
grid.json - no live game connection needed for this piece at all.

### Design
Two-level: FINE layer is the navmesh grid itself (nodes = grid cells, edges = proven
walkable connections, weight = 3D Euclidean distance). COARSE layer groups fine nodes
into clusters by simple spatial binning (`gx // cluster_size, gy // cluster_size, gz`
- gz kept as its own axis so a cluster never spans floors, which would make a
straight-line centroid heuristic meaningless across a stairwell gap). A coarse edge
connects two clusters if at least one fine edge crosses between them. Search: same-
cluster start/goal just runs fine A* directly; otherwise coarse A* finds a cluster
route, then fine A* stitches the actual path within each cluster from its entry point
to whichever fine node crosses to the next cluster in the route.

Chose hierarchical over plain A* even though plain A* is already fast enough at the
navmesh's current scale (a few hundred nodes, sub-millisecond) - matches the
architecture asked for, and is the right foundation for later: multiple maps, denser
meshes, and (eventually) frequent RVO-driven replanning, where re-running full-graph
A* from scratch every tick scales far worse than a coarse route that's only
recomputed when actually invalidated.

### Real bug found: naive spatial clustering doesn't guarantee intra-cluster connectivity
First test (a real ground-floor-to-second-floor route on the then-331-node mesh)
found the hierarchical path 4% longer than plain full-graph A*'s optimal route -
acceptable. But two OTHER test routes came back "NO PATH FOUND" despite plain A*
finding a path fine. Debug trace isolated it: cluster `(-2,-6,1)` had a member node
(262) whose only real edges all crossed to OTHER clusters - stranding it from another
member of its own nominal cluster (176) when `fine_astar_within()` restricted the
search to just that cluster's members. Geometric binning groups nodes by POSITION
only; it doesn't verify they're actually mutually reachable via intra-cluster edges
alone. This is a known real limitation of naive HPA*-style clustering - the textbook
fix is to only create cluster "entrances" that are verified mutually reachable
(splitting a cluster into connected sub-clusters if needed), not implemented here.

**Fix: fall back to full-graph fine A* whenever the hierarchical coarse-then-stitch
process fails to produce a path**, rather than incorrectly reporting "no path" when
one may exist. At the navmesh's current scale a full-graph fallback costs low-single-
digit milliseconds - correctness-via-fallback is a fine trade for now; revisit with
proper connected-sub-cluster splitting if/when the mesh grows large enough that the
fallback stops being cheap.

### Validation
Contiguity check (every consecutive pair in a returned path is a real graph edge) on
3 manual test routes: 0 gaps after the fallback fix (2 of the 3 needed it). Then a
200-random-pair stress test against the 331-node mesh: 0 reachability mismatches vs.
plain A*, 0 contiguity gaps, ~1.3ms/query average, no grossly suboptimal (>1.5x)
results. Re-ran the same stress test after part 18's exploration run grew the mesh to
420 nodes: still 0/0, ~1.7ms/query, one path flagged 1.65x longer than optimal in 200
trials (an accepted characteristic of the greedy per-cluster-crossing-candidate
selection, not a bug - it still found A valid path, just not necessarily the globally
shortest one).

### Known follow-ups (not yet done)
- No proper connected-sub-cluster splitting - relying on the full-graph fallback
  whenever naive clustering strands a node. Fine at current scale, revisit if the mesh
  grows enough that the fallback becomes non-trivial cost.
- Not yet wired to anything that would actually DRIVE the merc along a returned path
  (that's controller.py + the not-yet-built RVO-to-stick-input execution layer, see
  part 20).

---

## Session 2026-07-31 (part 18 â€” navmesh_explorer.py: autonomous exploration, 3 real bugs found and fixed, then supercharged by seeding from the archived human recordings)

**Task:** first piece of the navmesh + hierarchical A* + RVO stack (part 17's reset
plan) - build a way to construct real walkable-space data for Station without relying
on human-recorded trajectories the way the retired approach did. User chose
"autonomous grid exploration" over guided-walk-sampling or collision-geometry
extraction from memory (see the options presented and part 17's reset entry).

### v1: DFS grid exploration, 4-connected, 200-unit cells, no Z-awareness
`navmesh_explorer.py` (new): bot picks an untested cardinal direction (N/E/S/W only -
diagonals deliberately excluded, a diagonal probe can clip a wall corner even when
both orthogonal neighbors are individually blocked), turns to face it, walks forward
one cell's worth of distance, and uses the same wall-collision signal this project has
relied on since parts 9-10 (near-zero movement despite held forward input = blocked)
to mark the cell walkable or blocked - directly probing real geometry instead of
recording wherever a human happened to walk. Small bounded test (8 cells) worked
cleanly live; a follow-up 150-cell run completed naturally (DFS stack emptied, not a
crash) at 115 cells, fully connected, one floor.

**User feedback after watching live (two real gaps, not just "run longer"):** (1) at
least one real room on the ground floor was never explored, (2) the mesh completely
ignores Z, so how would it ever handle the map's two stairwells to a second floor?

### Fix 1+2: 3D-aware cells, and an angle-wiggle retry
Both real design gaps, not tuning issues:
- **3D-aware**: cell keys became `(gx, gy, gz)` (Z on its own grid axis,
  `--z-cell-size`, defaulting to `--cell-size`) and probe success is measured as full
  3D displacement, not just X/Y - the original X/Y-only check would have misclassified
  a genuine steep-staircase climb (lots of Z, little X/Y) as "blocked". Also removed
  the original "predicted neighbor already known, skip the real movement" shortcut -
  unsafe once Z can change unpredictably (a horizontal probe direction can land in a
  different Z-band near a ramp/stairwell), so every direction now gets a REAL probe
  every time; a node is merged into an existing one only if the ACTUAL measured
  position lands in an already-known cell.
- **Angle-wiggle retry**: each direction now retries at a few small yaw offsets
  (0/+-25/+-45 deg) before being marked blocked, instead of one rigid straight-line
  attempt - addresses the missed-room report (leading theory: a doorway/corridor
  narrower than one cell, where the exact nominal bearing clips the frame even though
  the opening is real). Also lowered default `--cell-size` from 200 to 150.
- Small 3D re-test (10 cells) confirmed 3D keys populate correctly (`gz=1` at ground
  level ~149 units); a 150-cell background run was launched to keep growing.

### Detour: seeding from the ALREADY-RECORDED archived human walks
Mid-background-run, user asked: "would it not be better to use my original recorded
route as a base, and do navmesh on top of that?" - a genuinely better idea, adopted
immediately. The retired recorded-replay project (archived part 17) left two 3-minute
human recordings sitting unused in
`_archive/pathfinding_v1_recorded_replay_2026-07-31/maps/Station/`. Checked their
actual coverage before committing: ~5000x3000 units (much more than blind exploration
had reached), and - confirmed via Z clustering - REAL two-floor coverage (~146-151
ground floor, ~658-664 second floor, a transition band between = a real recorded
stairwell traversal). Re-discovering that from scratch via blind probing would waste
a lot of live time reproving things a human already walked.

**`seed_from_csv()`** (new): loads recorded (x,y,z) CSVs (stick-input columns, if
present, ignored - not needed for pure geometry), clusters samples into cells (same
cell-keying as live exploration), adds an edge only for CONSECUTIVE recorded samples
landing in different cells - never nearest-neighbor guessing, same principle the
archived waypoint_graph.py used and for the same reason (two points can be close in
space but only reachable via a long way around; a nearest-neighbor edge would silently
claim a straight line through a wall is walkable). Offline-tested against a scratch
file first (276 cells, fully connected, both floors, 21 cross-floor edges) before ever
touching the live grid.json.

User then said to stop the in-progress blind run and try the seeded approach
immediately. Stopped it via `TaskStop`, then explicitly neutralized the virtual
gamepad (`MercController().stop()` x2) before doing anything else - a hard-killed
background process can't run its own cleanup `finally` block, and this project
already knows a virtual pad can be left with a stick latched mid-hold if not
explicitly zeroed (memory.md part 7's disconnect gotcha). Seeded the LIVE grid.json
(merging with whatever the killed run had already found): 311 cells, fully connected,
both floors.

### Fix 3: frontier-based BFS travel, and a real infinite-reprobe bug found live
A first live validation pass against the seeded mesh (5-minute bounded run) technically
worked but was very inefficient: nearly the entire budget went to re-walking and
re-confirming already-known seeded connections one hop at a time via plain DFS (5 new
cells found in 5 minutes). **Fix: `bfs_nearest_frontier()`** - BFS over the
CONFIRMED-edge graph from the merc's live position straight to the nearest cell with
an untested direction, walking there via cheap known-good hops, THEN running a local
DFS probing burst from there. Also started persisting blocked-direction results
(previously silently forgotten every run, so old blocked probes got needlessly
re-tested too).

First live test of this new design immediately hit a REAL bug: the same edge kept
getting "re-discovered" and re-probed identically dozens of times in a tight loop,
burning the whole time budget with zero new cells. Root cause: the "is this direction
already resolved" check only looked for a confirmed edge to the SAME-Z-BAND predicted
neighbor - but a successful probe can land in a DIFFERENT Z-band (near a
ramp/stairwell), so the resulting edge gets recorded against a key the check never
looks at, and the same direction reads as "unresolved" forever. **Fixed with a
`tested_dirs` set** - persisted, tracks every direction that's ever been PHYSICALLY
probed (any outcome), independent of where it actually led; combined (OR) with the
same-z-band-confirmed-edge check, which is still needed because seeded data never
populates `tested_dirs` at all (seeding never calls probe_direction) but often
confirms cardinal-aligned connections that check can recognize.

Re-validated: 60s live test showed no more bouncing; a 5-minute test with the fix
found 5 new cells + 25 new edges via genuine BFS-travel hops (visible in the log as
`[travel] X -> Y via N known hop(s)`) - real, if modest, progress instead of a stuck
loop.

### Final result this session: 420 cells, 793 edges, fully connected, both floors
A full 30-minute exploration run (after all three fixes) grew the mesh from 331 to 420
cells and 549 to 793 edges. Connectivity re-verified (420/420 reachable), floor
distribution: 188 ground-floor cells, 190 second-floor cells, 42 transition cells
across the two stairwells (gz=2/3 bands). A second 30-minute run was started
immediately after to keep growing coverage in the background while part 19/20 (A* and
RVO) were built in parallel - see those entries for what came out of that time.

### Known follow-ups (not yet done)
- No proper handling for a cluster/region that's reachable only via jump (not just
  walking) - probing is still walk-only; a gap that needs a jump to cross would read
  as permanently blocked.
- `MIN_HOP_PROGRESS_UNITS`-style tuning was never revisited for this module (that
  constant lived in the now-archived path_follower.py) - not needed so far since
  navmesh_explorer.py's probes are evaluated as pass/fail per-direction, not a
  continuous progress metric.
- Exploration coverage is still bounded by whatever the seeded recordings + live
  exploration have reached so far - not a complete map (no map ever fully explored is
  a realistic end-state anyway; this is an ongoing, extensible process by design,
  same as the "load existing, extend" pattern already built in).

---

## Session 2026-07-31 (part 17 â€” pathfinding RESET: recorded-replay/graph approach retired, pivoting to navmesh + hierarchical A* + RVO)

**Decision (user, direct):** after part 16's recorded-input-replay debugging session (real
bugs found and partially fixed, but still not a clean full success, and requiring a
non-tuning fix - more recorded coverage - to close the gap), the user judged the whole
"record a human trajectory, then either replay it or graph-ify it" line of work
(parts 8-16) had become overcomplicated and was heading down a technical hole. **Decision:
scrap it and start the pathfinding effort over completely** with a different
architecture: a navigation mesh, hierarchical A* over that mesh, and reciprocal
velocity obstacles (RVO) for local/dynamic avoidance. This is a clean-slate restart of
the PATHFINDING sub-project specifically - the underlying memory-reading/position
infrastructure (registry-chain, entity identification, position/yaw decoding, virtual
gamepad control) is unaffected and is exactly what the new approach will still build on.

### What was archived (NOT deleted - this project has no git repo, so there is no
version-control safety net for a hard delete; moved instead to
`_archive/pathfinding_v1_recorded_replay_2026-07-31/` so the old approach is fully
recoverable if ever wanted for reference, while the working directory starts clean):
- `path_follower.py` - all four control strategies (discrete/continuous/pure_pursuit/
  replay), both graph drivers (position-based and recorded-input-based), all the
  stuck-detection/jump-recovery machinery (parts 9-11), pure-pursuit polyline math.
- `waypoint_graph.py` - the empirical node/edge graph + Dijkstra (part 12) and its
  directional-edge-with-recorded-input extension (part 16).
- `record_trajectory.py` - human trajectory + stick-input recording (parts 8, 15).
- `gamepad_reader.py` - physical-controller XInput reader, added part 15 solely to
  support recorded-input capture; no longer has any caller.
- `maps/` - all recorded session CSVs (Station map, two sessions).

### What was kept (still the foundation for whatever comes next):
- `merc_locator.py` - registry-chain traversal, entity-pool detection, merc
  identification (interactive and automated), yaw/pitch decoding. This is how the new
  approach will still read live position/orientation - untouched by the pathfinding
  reset.
- `pine_client.py`, `spy_scanner.py`, `find_merc_position.py` - memory-access/RE
  tooling, unrelated to the pathfinding strategy layer.
- `controller.py` - the virtual-gamepad wrapper. Removed `set_raw_sticks()` (the one
  method that only ever existed to replay a human's exact recorded stick trace - has
  zero use in an algorithmic navmesh/A*/RVO system, since there is no recording to
  replay). Kept `set_move_and_turn()`/`set_move_strafe_turn()` - these are generic
  continuous-hold "track a desired forward/strafe/turn deflection every tick"
  primitives, not conceptually tied to the old graph strategy that introduced them;
  an RVO-based local controller will very likely need exactly this kind of primitive
  again (RVO produces a desired velocity vector every tick that still has to be
  converted into a held stick deflection somehow), so removing them would likely mean
  re-adding the same thing shortly.
- `heading_decode.py` - one-time yaw/pitch BAM-encoding decode research (part 7),
  general RE knowledge already folded into merc_locator.py, unrelated to pathfinding
  strategy.
- All memory.md history (parts 1-16) - kept as-is, not rewritten or deleted. It
  remains the accurate record of what was tried, what worked, what didn't, and why -
  useful context for not repeating the same mistakes (e.g. the network-packet-
  encryption dead end, the various sign-convention gotchas, the stuck-detection
  blind spots) even though the pathfinding STRATEGY layer itself is starting over.

### Not yet started (next session's actual work)
Nothing has been built yet for navmesh/hierarchical-A*/RVO - this entry only records
the reset/archival decision. Open design questions for whenever this resumes:
- Where does navmesh geometry come from? Part 13's collision-mesh memory search
  (candidate movement-resolver function `0x001AC640` found, but NOT confirmed to
  perform actual geometry/collision testing, and the deeper geometry pointers were
  never confirmed either) is the leading candidate for extracting REAL walkable-space
  data directly from game memory, which would be a much stronger foundation than
  empirical human-trajectory sampling ever was. Alternatively, a navmesh could still
  be built empirically (flood-fill/exploration-based sampling) without solving the
  collision-geometry RE problem - an explicit choice to make before writing code.
- Hierarchical A* implies some notion of clusters/regions over the navmesh (coarse
  layer for long-range planning, fine layer for local moves) - needs a concrete
  mesh representation decided before the hierarchy can be designed.
- RVO needs a notion of other agents' positions/velocities (at minimum the spy, if
  this ties back into CLAUDE.md's original spy-location goal) - worth deciding
  whether RVO here means "avoid the other real player" or "avoid static
  obstacles/geometry" or both, since that changes what state RVO needs each tick.

---

## Session 2026-07-30 (part 14 â€” strafe-based movement, "50 hop run" request, and two rounds of real bugs found live)

**Task:** user asked to see a ~50-hop graph-pathfinding run, then live-watched
it and reported the movement "does not look good... relying only on
left/right looking to navigate... not using strafing at all" and asked
for a fix targeting "as close to 30 seconds as possible" for a full
cross-map traverse. Multiple real bugs found and fixed via live testing,
same discipline as every prior round this session - code that looked
right on paper kept failing live in ways review wouldn't have caught.

### 1. `--max-hops` CLI flag added, and a real "trivial arrival" infinite loop found

First attempt at a long run (`--cluster-radius 40` for finer node
resolution, needed to actually get ~50+ hops out of the map) exposed a bug
in `drive_graph_to_goal` (part 12): when `cluster_radius` (40) is smaller
than `PathFollower.arrival_tol` (80, unchanged), two adjacent nodes can
end up closer together than "arrived" tolerance. Live result: **80/80
hops "succeeded" against the identical target node, 0.1s total wall time,
0 move actions** - the merc never moved because it was already trivially
"at" the next node from the start, and since it never moved, every
replan snapped to the same start node and proposed the same target
forever. Fixed in `drive_graph_to_goal`: walk forward through the
computed node path past any node already within `arrival_tol` before
picking the real drive target, so one replan consumes as many
trivially-satisfied nodes as needed instead of looping on one.

### 2. Movement redesign: strafe+forward decomposition replaces camera-only steering

User's complaint was accurate: `goto_continuous` (part 12) expressed
EVERY course correction - including tiny ones between closely-spaced
graph nodes - as a right-stick camera turn, while the left stick only
ever pushed straight forward. Constant small corrections = constant
camera whipping.

Added `controller.set_move_strafe_turn(forward, strafe, turn_x)` and
changed `goto_continuous`'s control law to decompose the desired
direction into the merc's local frame: `err` = signed angle from current
facing to target bearing (existing `yaw_error`/`desired_yaw_deg`),
`forward = cos(err_rad)`, `strafe = sin(err_rad)`.

**Verified the strafe sign empirically before trusting it** (this
project already found the left-stick Y-axis inverted from the naive
ini-label reading once before, in part 5 - not assuming X is safe
either): read merc position before/after a plain `strafe_right(1.5s)`
burst, computed the actual world-space displacement bearing, compared
against the merc's yaw. Result: displacement bearing 17.2 deg vs
predicted `yaw+90` = 14.5 deg (yaw was -75.5) - confirms `strafe_right`
moves in world direction `yaw+90`, which is exactly what the
`forward=cos(err), strafe=sin(err)` decomposition requires (verified via
the angle-addition identity: composing `forward*(cos yaw,sin yaw) +
strafe*(cos(yaw+90),sin(yaw+90))` reduces exactly to
`(cos(yaw+err), sin(yaw+err))` when `forward=cos(err), strafe=sin(err)`).
So the sign was right - first live test's failure (below) was NOT this.

First cut gated camera turning behind a hard `abs(err) > 70 deg`
threshold (turn only for big corrections). Live-tested: **5/5 replans
stuck at the same node, final_dist stuck ~110 units, 15 stuck events, 10
jump-escalated, no progress** - near-perpendicular targets (err ~ 90) get
both near-zero forward AND zero turn under a hard gate, so nothing pulls
the merc out of that regime. Fixed by making the turn ALWAYS active but
gentle (`turn_x = err/120`, vs the original turn-everything law's
`err/45`) - lets the camera continuously drift back toward the target
bearing (restoring forward thrust over a few ticks) without the constant
hard whipping that motivated switching to strafing in the first place.

### 3. Float-precision bug in the X/Y lockstep-duplicate check

A subsequent run crashed `identify_merc_auto` with "4 candidates that do
NOT agree on X/Y" - but the printed positions in the error were IDENTICAL
to 6+ significant digits. The check (`identify_merc`/`identify_merc_auto`,
part unspecified/pre-existing) used an exact-tuple `set()` for grouping
by X/Y; genuine lockstep duplicates apparently don't always get
bit-identical float32 syncs even when they visually/numerically round the
same. Fixed with a new `_xy_all_agree(positions, tol=2.0)` helper (real
distance tolerance, not exact equality), used in both `identify_merc` and
`identify_merc_auto`.

### 4. The REAL "stuck at one node" cause: straight-line chord vs curved real path - not a control-law bug

A full cross-map run (opposite corner, `--goal -1911 -3387`) got 10 clean
fast hops (all <=0.7s) then **ground on ONE node for 69 consecutive
replans - 1057s (17+ minutes), 207 stuck events, 138 jump-escalated,
final_dist frozen at ~114 units the entire time.** Diagnosed live by
directly testing the SAME hop with `goto_discrete` (the old, previously
100%-reliable pure turn+forward strategy, no strafe at all) - it ALSO
failed (114 -> 121 units, worse). **This proved the failure was not
about strafing at all** - it's that a graph edge only proves a human
walked SOME (possibly curved) path between two node centers; both
driving strategies always aim in a dead-straight line at the target
coordinates, and a curved real edge can produce an undrivable straight
chord that no control law can walk through.

Fixed with two changes to `drive_graph_to_goal` (and
`WaypointGraph.shortest_path_indices`, new - returns node INDICES with an
optional `blocked_edges` set, so a specific edge can be excluded from
future Dijkstra runs without touching the underlying graph):
1. **Edge blacklisting**: any hop that doesn't reach `ok=True`
   blacklists the specific edge it used for the rest of that
   `drive_graph_to_goal` call, forcing the next replan to route around
   it instead of proposing the identical doomed edge again.
2. **Hard overall time budget** (`max_total_time=150.0`, independent of
   `max_hops`) - `max_hops` alone didn't bound the 17-minute disaster
   above (80 hops just meant 80 * 15.2s); this is a safety net
   regardless of how well edge-blacklisting works.

### 5. Result after all four fixes: 50/50 hops, goal reached, 47.4s

Re-ran the exact same opposite-corner goal that ground for 17 minutes:
**REACHED GOAL, 50 hops, 47.4s total, 6 stuck events (4 jump-escalated),
114 move actions, mean path deviation 13.4 units.** Only 2 of 50 hops
failed outright (both immediately routed around via edge-blacklisting on
the very next replan, costing one 15.2s timeout each rather than
repeating). 48/50 successful hops each took ~0.4s - notably faster and
smoother per-hop than any pre-strafe run this session. **Did not quite
hit the user's "~30 seconds" target (47.4s) - the two blocked-edge
detours (2 * 15.2s = 30.4s) account for most of the gap; a version that
fails faster on a bad edge (shorter `hop_time` for early detection, or a
lower jump-escalation ceiling before giving up on an edge) would likely
close most of the remaining gap.** Not yet attempted - next thing to try
if more speed is wanted.

### Known follow-ups (not yet done)
- `hop_time` (15.0s) still means every blocked-edge detection costs a
  full 15.2s before blacklisting kicks in - reducing it (or detecting
  "stalled" faster and bailing before the full timeout) is the most
  likely lever left for closing the gap to ~30s.
- `goto_pure_pursuit`, `goto_discrete`'s own internal control laws were
  NOT changed to strafe-based movement this round - only
  `goto_continuous` (what graph mode drives with).
- Edge-blacklisting is scoped to a single `drive_graph_to_goal` call
  (local variable, not persisted on the `WaypointGraph` instance) -
  intentional for now (a "blocked" edge might just reflect the merc's
  approach angle that one time, not a permanently bad edge), but worth
  reconsidering if the same edges keep failing across many separate runs.

---

## Session 2026-07-30 (part 13 â€” collision-mesh search: candidate movement-resolver function found, level-geometry root NOT yet confirmed)

**Task:** user asked for a parallel search for a static collision-mesh/
level-geometry pointer in PS2 RAM, motivated by part 12's pathfinding work
(wanting an alternative to reactive-only stuck detection eventually).
Time-boxed exploratory session, done live via DebugServer breakpoints
(confirmed safe - single-player context this whole session, no remote
spy connection to disconnect). **Not solved - concrete leads only, see
"Not yet done" below.**

### Method

Started from CLAUDE.md's already-documented position-store site
(`sqc2 vf01, 0x90(v1)` copying a struct's final position from a stack
temp). Re-confirmed still valid this session (code addresses are stable
across sessions - only heap/struct-instance addresses move):

- `0x001aa598` (and five sibling call sites) - the actual per-frame
  "commit final position to struct" store, source = `sp+0xB0` (a stack
  local, not the struct itself - i.e. the real position math already
  happened by this point).
- Traced backward from there (plain disassembly reading, no breakpoints
  needed for this part) to `0x001aa3a0-0x001aa3c0`: copies `sp+0xB0` into
  `sp+0x90`, then calls **`0x001AC640`** with
  `a0=?, a1=entity_ptr(s0), a2=&position_copy(sp+0x90), a3=entity+0x110`
  (`+0x110` is our already-confirmed pitch/yaw field - CLAUDE.md/part 7).
  Signature (entity, position-in/out, orientation) plus a huge stack frame
  (`addiu sp,-0x530` = 1328 bytes of locals) and heavy `f20-f29` float-reg
  save/restore is a strong signature match for "resolve this tick's
  movement, including collision" - **not directly confirmed (no
  smoking-gun compare/clamp instruction identified yet)**, but a solid
  working hypothesis given the call-site context.

### Findings inside `0x001AC640`

- Early on it computes what looks like a rotation matrix/quaternion from
  the orientation input (`a3`) via chained `mul.s`/`add.s`/`sub.s` and
  three calls to a helper at absolute static address **`0x004966F0`**
  with a different orientation-axis scalar each time. **Dead end**: read
  that address directly (`00000000 00000000 00000000 3f800000 3f800000
  00000000 ...` = repeating 0.0/1.0 float32 pairs) - this is a small
  constant table (basis vectors / identity elements for building a
  rotation matrix), not level data.
- One **GP-relative** static access: `addiu v0, gp, -0x1CC0`. GP-relative
  addressing is itself a strong "genuine static/module root" signal (same
  category as `STATIC_REGISTRY_ROOT`, just accessed via `gp` instead of a
  `lui/addiu` absolute pair). Live-read via breakpoint (see below):
  **`gp = 0x004D9DF0` this session â†’ root address `0x004D8130`** (in the
  same low `0x004D-0x004E` static/.data region as everything else found
  so far). Contents (first 32 bytes):
  ```
  0x00000000, 0x00000000, 0x00010000, 0x00000000,
  0x008c83a0, 0x004db070, 0x008d0d90, 0x00715a60
  ```
  The last four words look like a small table of SUBSYSTEM pointers (one
  more `0x004D-range` static, `0x004db070`; the rest heap - `0x0071xxxx`
  matches the range of the unrelated "manager"-looking object found in
  part 2's tracing, `0x00713B40`, suggesting `0x0071xxxx` is a general
  "manager object" heap arena, not specific to collision).
  - Dereferenced the first candidate (`0x008c83a0`): looks like a small
    resource-manager-style object - a code pointer (`0x004c3700`), a
    self-relative sub-pointer (`0x008c84a0`), then what read like 2-3
    `(pointer, capacity, count)` growable-array triples
    (`0x008c8410`/`0x14`/`0x14`, `0x008c8430`/`0x0d`/`0x0d`). Plausible
    generic container pattern - **not confirmed as level/collision data
    specifically**, would need each sub-array dereferenced and inspected
    for triangle/BSP-shaped content to confirm either way.

### Live breakpoint note

`pcsx2_set_breakpoint(0x001AC640, condition="a1 == 0x016d8480")` did NOT
actually restrict to the known merc entity - it fired on the very first
`continue` (this function runs every tick, evidently for multiple
entities, not just the merc) with `a1 = 0x0170DC00`, a different entity
entirely. **The condition parameter did not appear to filter** (or this
tool's condition syntax needs a different form than `a1 == 0xHEX`) -
worth re-testing with a simpler/known-working condition form before
relying on conditional breakpoints again. Also: the `temporary: true`
flag did not remove the breakpoint after one hit either - a second
`continue` immediately re-hit the same PC. Cleared explicitly via
`pcsx2_clear_all_breakpoints()` rather than trusting `temporary`. Total
live-paused time this round: two brief hits, seconds each - well within
the project's "quick hit-then-resume" safety margin, and no remote spy
connection was at risk this session anyway.

### Not yet done (this remains the "much larger, separate RE project" CLAUDE.md flagged)

1. Confirm or refute `0x001AC640` actually performs collision clamping
   (vs. just physics/rotation math with no world-geometry test at all) -
   would need to single-step through the ~1300-byte frame's back half, or
   set breakpoints at multiple points within it and diff `sp+0xB0`
   (candidate position) against `sp+0x90`/final struct position across a
   call where the merc is known to be blocked vs. known to be free.
2. Dereference and inspect the sub-arrays under `0x008c83a0` (and the
   other three pointers at `gp-0x1CC0`: `0x004db070`, `0x008d0d90`,
   `0x00715a60`) for triangle/vertex/BSP-node-shaped data.
3. If `0x001AC640` turns out to be pure physics/rotation with no geometry
   test, the actual collision test is called from somewhere else - the
   next place to look would be the callees `0x001AD680`, `0x001AD640`,
   `0x001AD5A0`, `0x001AD520`, `0x001AD560` (all in the same tight
   `0x001ADxxx` code region, called repeatedly with position-sized
   stack args - looked like coordinate-transform helpers, not inspected
   yet) or `0x0010BD00`/`0x00108B80` (called with orientation components,
   likely trig/sin-cos helpers given the args, not inspected yet).

---

## Session 2026-07-30 (part 12 â€” stick-jitter fix, pure_pursuit's self-intersection failure, and a graph-based replanning navigator)

**Task:** user reported goto_continuous's movement looked jittery ("coming
on and off the thumbstick over and over") and asked to smooth it out,
stick closer to the recorded line, and explore whether pathfinding was
even the right tool after a live "100 waypoint run" demo got stuck badly.
Also asked for a collision-mesh memory search as a separate, parallel
thread (see part 13).

### 1. Stick-jitter root cause + fix (CONFIRMED live)

`controller.py`'s `move_and_turn()` held the stick for one tick then
**recentered both sticks to zero** before returning. `goto_continuous`
called it fresh every ~0.35s tick, so the stick was genuinely cycling
deflectedâ†’zeroâ†’deflectedâ†’zero the whole time - visibly jerky on screen.
Replaced with `set_move_and_turn(forward, turn_x)`: sets deflection and
returns immediately, no sleep, no recenter. The tick loop now holds the
stick continuously and only calls `controller.stop()` at arrival, timeout,
or right before an `_unstick()` recovery maneuver takes over (needed -
`_unstick()`'s discrete moves only touch the axes they use, so a stale
right-stick turn deflection would otherwise stay latched through a
backup/jump maneuver). User confirmed live: "the movement is smoother."
Same fix applied to `goto_pure_pursuit` (shared the same primitive).

### 2. `goto_pure_pursuit` stuck-in-one-room failure - diagnosed and explained (not a control bug)

After the jitter fix, a live run (`--strategy pure_pursuit --count 0`,
full Station CSV as the polyline) still got the merc stuck circling one
room, per direct user observation. Root cause, confirmed offline against
`maps/Station/session_20260730T194238Z.csv`:

```
676/718 points (94%) have a non-adjacent revisit within 100 units
max simultaneous revisit count at one point: 13
```

The 3-minute freeform recording crosses itself constantly (expected for
free-roam walking in a small room). `goto_pure_pursuit`'s steering target
is "the point `lookahead` units further along the polyline than wherever
the merc currently projects onto it" (nearest-point projection) - that
assumes the polyline never crosses itself. Against self-intersecting data
the projection locks onto whichever pass through a crossing is spatially
closest at each tick, which can jump backward/forward in arclength tick to
tick instead of monotonically advancing. **This is a real, general
limitation of naive pure pursuit against a free-roam (not point-to-point)
recording, not a bug in the tick loop or the jitter fix** - the earlier
part-10/11 pure-pursuit validations that looked clean were against
straighter subsections that happened not to self-intersect much.

### 2. `waypoint_graph.py` (new) - empirical navigation graph, replaces raw-trajectory replay

Built to fix the self-intersection problem at the root: cluster nearby
recorded samples into NODES (default `cluster_radius=100.0` units - this
dedupes revisits, e.g. 13 passes through one doorway collapse to 1 node),
and add an EDGE for every consecutive-sample transition between two
DIFFERENT nodes (never a nearest-neighbor guess between spatially-close-
but-unconnected points - same principle already used for
record_trajectory.py's disambiguation). `WaypointGraph.shortest_path()` is
plain Dijkstra between the nodes nearest two live (x,y) points. Station
CSV: 718 raw points â†’ 143 nodes, 177 edges. Multiple recordings can be
folded into one graph via repeated `add_trajectory()` calls (future
multi-session maps).

Wired into `path_follower.py` as `--strategy graph --goal X Y`.

### 3. Round 1 (static plan) - FAILED, and why: two real bugs, not a graph-design flaw

First live test (`--goal 1650 -2900`, from wherever the merc was left):
computed the full node path ONCE via Dijkstra, dropped the start node
(`waypoints = node_path[1:]`), then drove the static list via
`follow_waypoints`. Result: **3/15 waypoints, 327.7s, 63 stuck events
(50 jump-escalated)**. The first 12 waypoints show a damning pattern -
`final_dist` growing ~monotonically (262 â†’ 397 â†’ 537 â†’ ... â†’ 2036),
identical unstick signature every single time (`5 unstick, 4 jump`),
**zero** `hard_stuck` triggers the whole run (per-tick movement was
never near-zero - the merc was visibly jostling, just never making net
progress). That signature means the merc was essentially frozen near its
start position for 12 consecutive 25s timeouts while the target list kept
marching further away, then broke free by luck right at waypoint 12 -
after which the remaining real graph edges resolved in 1.4s each with 0
stuck events, proving the graph itself was fine.

Two real bugs identified:
- **The live start position is never validated against the graph.**
  `WaypointGraph.nearest_node()` is a straight-line nearest-neighbor
  guess by construction (the merc's actual current position was never
  part of any recording) - unlike node-to-node edges, this first "hop" has
  no guarantee of being obstacle-free, exactly the kind of guess the
  graph's edge design was built to avoid for everything else.
- **Dropping the start node and computing the plan once meant a bad first
  hop poisoned the entire run** - the loop kept marching to the
  ORIGINALLY planned next node regardless of where the merc actually
  ended up after 25s of struggling, instead of reassessing.

Confirmed the merc was NOT actually stuck by the end of the run - live
memory read of `0x016d8480+0x90` right after showed
`(1678.0, -2802.1, 148.6)`, right next to wp14's target - the run really
did complete near the goal.

### 4. Round 2/3 (replanning) - FIXED, validated live twice, 25/25 hops, 0 stuck events

Added `drive_graph_to_goal()`: re-runs `graph.shortest_path()` from the
merc's **actual live position** before every single hop (not once at the
start), with a shorter per-hop timeout (`hop_time=15.0` vs
`goto_continuous`'s 25s default, since replanning is now cheap - no
benefit grinding one bad hop for a long timeout). `path_follower.py
--strategy graph` now always drives this way.

Live results, same map, two different distant goals:
- `--goal 422 -4742` (the exact goal round 1 failed 12/12 times
  approaching): **13/13 hops, 0 stuck events, 19.7s total**, mean
  deviation 24.6 units.
- `--goal 161 -3545` (opposite direction, back toward the recording's
  start point): **12/12 hops, 0 stuck events, 17.2s total**, mean
  deviation 27.6 units.

Same physical route that failed for 5+ minutes in round 1 now completes
in under 20s with zero recovery events - confirms the failure was purely
the "compute once, execute blindly" plan-staleness bug plus the dropped
start-node bug, not a real environmental obstruction or a flaw in the
graph/control design.

**Conclusion on "was pathfinding the right tool" (user's question):**
yes - raw chronological CSV replay (what `pure_pursuit`/`continuous`/
`discrete` were all doing) is not actually pathfinding, it's trajectory
replay, and that's exactly what breaks on a self-intersecting free-roam
recording. A real graph + shortest-path + continuous replanning is the
right architecture and is now live-validated end to end.

### Known follow-ups (not yet done)
- `goto_discrete`/`goto_continuous`/`goto_pure_pursuit` (the older
  strategies) were NOT given the jitter-fix's `controller.stop()`-before-
  recovery treatment beyond what's described above - re-check if any of
  them get reused standalone again.
- `drive_graph_to_goal`'s `max_hops=60` cap is untested against a route
  that legitimately needs more than ~15-20 hops (both live tests stayed
  well under it).
- Multi-recording graph merging (`add_trajectory()` called more than
  once) is implemented but not yet tested against a second real session
  or a second map.
- No goal-unreachable test performed - for a single continuous recording
  the graph is one connected component by construction, so
  `shortest_path()` returning `None` hasn't actually been exercised live.

---

## Session 2026-07-30 (part 11 â€” jump-assisted unstick recovery + a real bug caught by live validation)

**Task:** close the one concrete gap part 10 flagged - `_unstick()`'s
backup+turn recovery is under-powered for a genuine geometry wedge, and a
manual test found adding `controller.jump()` frees it. Add jump to the
recovery path, and validate live rather than trusting the code on paper.
Session continuity confirmed again: `identify_merc_auto()` found the merc
at the same pointer parts 8-10 used (`0x016d8480`) - still no PCSX2
restart across four consecutive sessions now.

### 1. Design: two-tier escalation in `_unstick()`

Added `UNSTICK_ESCALATE_AFTER = 2` and reworked `_unstick()` to track
`self._consecutive_unsticks` - the count of `_unstick()` calls against the
SAME stuck episode. Below the threshold it's the existing plain
backup+turn (unchanged maneuver); at/above it, it's back up + `jump()` +
turn (alternating right/left across escalated attempts, in case the wedge
is asymmetric) + walk forward - the exact sequence part 10's manual test
confirmed works. Chose 2, not 1: part 10's full-trajectory run resolved
9/9 real stuck events with plain backup+turn alone, so jumping on the
very first stuck tick would add jump's own risk (launching off a ledge,
into a hazard, interrupting the walk cycle) for cases the cheap maneuver
already handles. Chose 2, not higher: the wedge case that motivated this
kept re-triggering `_unstick()` with backup+turn alone for a full 60s
timeout with no sign more attempts would ever work, so escalating after
just one confirmed failure wastes the least max_time before trying the
maneuver actually known to work.

### 2. A real bug, caught only because this got validated live

**First implementation was wrong, and looked fine in isolation.** The
initial version reset `_consecutive_unsticks` via a per-tick "was THIS
tick flagged stuck" signal (`_note_tick_health()`, called every loop
iteration). A live 30-waypoint batch run (continuous strategy,
`--start-near-current`, fresh CSV stretch) immediately exposed it: two
waypoints each burned **5 straight `_unstick()` calls with
`jump-escalated=0` for all 5**, and both waypoints failed outright
(timed out at their full 25s budget, final_dist 148.7 and 205.9 - see
raw run log reasoning below). The escalation branch was, in practice,
never reachable.

**Root cause:** `_progress_stalled()` deliberately returns `False` for a
mandatory ~`STUCK_WINDOW_S` grace period immediately after every window
reset (by design - see its docstring, added part 10). Those grace-period
ticks aren't evidence the merc actually got unstuck, just the check being
unable to speak yet - but the per-tick reset couldn't tell the
difference, and zeroed the counter during every single grace period.
Net effect: `_consecutive_unsticks` could never reach 2, no matter how
many real recovery failures happened in a row.

**Fix:** replaced the per-tick signal with an explicit distance
comparison. `_unstick()` now takes `dist_to_target` and compares it
against `self._dist_at_last_unstick` (recorded at the previous call): only
resets to tier 1 if real ground was gained (>= `STUCK_MIN_PROGRESS_UNITS`,
the same bar `_progress_stalled()` itself uses for "real progress") since
the last recovery attempt. This measures the actual outcome instead of
inferring it from single-tick/grace-period noise. All three `goto_*`
loops updated to pass `dist2` (the just-computed post-move distance) into
`_unstick()`; `_note_tick_health()` was removed entirely (wrong
abstraction, not fixable by tweaking - the whole "per-tick health" framing
was the bug).

**This is the concrete payoff of the task brief's "validate it, don't just
implement it" instruction** - the bug was invisible in code review and in
an isolated unit-style check that didn't feed realistic distance values;
it only surfaced by running the real strategy against the real game and
noticing `jump-escalated=0` despite 5 consecutive stuck calls, which is
the tell that something in the "same episode" bookkeeping was wrong.

### 3. Validation, post-fix

**Phase A - deterministic, against the live merc** (scratch script, not
checked in): called `_unstick(dist)` directly with a scripted sequence -
(1) fixed/near-fixed distance three times in a row -> confirmed tier
1/2/3 escalate exactly on schedule (`jump_unstick_events` incrementing
starting at call 2, turn direction alternating), (2) a 4th call with
distance dropped by `STUCK_MIN_PROGRESS_UNITS + 50` since the last call
-> confirmed it's treated as a NEW episode and resets to tier 1. All
assertions passed; each call executed real button/stick input against the
live game (2 real `jump()` presses), and the merc's logged pose moved
across all 4 calls (confirming the escalated maneuver isn't a no-op).

**Phase B - live batch run, 30 waypoints, continuous strategy,
`--start-near-current` on the previously-untested tail of the Station CSV
(started at sample 82 this time - a different stretch than part 10's
full run or Phase B run 1 above): Reached 30/30 waypoints (100%), 65.9s
total, 4 stuck events (all via the rolling-window check, 0 hard), 1
escalated to jump, deviation mean=36.7/max=182.4 units** - in line with
part 10's full-run numbers (42.0/242.0), no regression. The one waypoint
with 2 consecutive stuck events (`unstick=2 jump=1`) resolved and was
reached in 12.3s - concretely different from the PRE-FIX run's outcome on
similarly-repeated-stuck waypoints, where 5 consecutive plain-only
attempts burned the full 25s timeout and still failed (see bug section
above). Not a perfectly matched A/B (different waypoints/locations - a
live session doesn't offer a controlled replay), but it's the clearest
signal available this session that escalation firing correctly changes
the outcome, not just the log line.

**Not attempted this session:** reproducing the EXACT wedge from part
10's pure-pursuit test (same map, but the precise blocked spot wasn't
logged as coordinates, only "same spawn point" - and the merc has moved
on since). Considered pursuing this but judged the organic Phase B
reproduction (a real, naturally-occurring multi-attempt stuck episode
that the pre-fix code demonstrably mishandled and the post-fix code
demonstrably resolved) as strong enough evidence without spending
more of the session's time budget hunting for the identical spot.

### 4. Pure-pursuit A/B - not reached this session

Time budget (this was scoped as a ~30-60 min closeout round) went
entirely to the jump-recovery implementation, the bug found in it, and
re-validating after the fix - all higher priority per the task brief than
the pure-pursuit comparison, which was explicitly a nice-to-have. Still
open for a future round: run `goto_pure_pursuit()` against a real
CSV-backed stretch (ideally the still-not-fully-covered early Station CSV
samples) now that jump-assisted recovery might resolve the kind of wedge
that killed the one live pure-pursuit attempt in part 10.

### Code changes (`path_follower.py`)

- New constant `UNSTICK_ESCALATE_AFTER = 2` (reasoning above/in-file).
- `PathFollower.__init__` gained `self.jump_unstick_events` (counter) and
  `self._dist_at_last_unstick` (episode-tracking state).
- `_unstick()` now takes `dist_to_target` and implements the two-tier
  escalation described above (replaces the single always-plain
  maneuver).
- `_note_tick_health()` - added, found buggy, then REMOVED same session
  (see bug section above) - not present in the final code.
- All three `goto_*` methods (`goto_discrete`, `goto_continuous`,
  `goto_pure_pursuit`) now reset `self._consecutive_unsticks` and
  `self._dist_at_last_unstick` at the start of every call, and pass
  `dist2` into `_unstick(dist2)`.
- `follow_waypoints()` metrics dict gained `jump_unstick_events`; verbose
  per-waypoint output and the CLI's final summary line both now show a
  `jump=`/`jump-escalated=` count alongside hard/stalled.
- Module docstring gained a "Jump-assisted stuck recovery (part 11)"
  section documenting the design AND the bug/fix, matching this file's
  existing practice of keeping the "why," not just the "what," inline.

### Status / recommendation for a follow-up round

1. **Jump-assisted recovery is implemented, live-validated (both a
   deterministic direct-call check and a real 30-waypoint batch run), and
   the escalation logic's only bug this session was caught and fixed
   before being trusted** - the mechanism itself has real evidence behind
   it now, not just a plausible-looking implementation.
2. **Pure-pursuit vs. continuous A/B is still not done** - lowest-risk
   next step for a future round, now genuinely more likely to complete
   cleanly given jump-assisted recovery.
3. **Overall assessment of the 3-round path-following effort (parts
   9-11):** the core capability - autonomous waypoint following against
   the live game, using the continuous-correction strategy - is solid and
   validated at full-trajectory scale (part 10: 102/102 waypoints) with a
   now-fixed two-layer stuck-detection-and-recovery system (rolling-window
   progress check from part 10 + jump escalation from part 11, both
   caught real bugs during live validation rather than shipping on faith).
   Remaining open items (pure-pursuit A/B, the still-not-fully-covered
   early CSV stretch) are small and well-scoped, not open questions about
   whether the approach works. Reasonable to treat tonight's path-following
   work as DONE for now; a human reviewer's main judgment call is whether
   pure-pursuit is worth finishing later or whether continuous-with-jump-
   recovery is good enough to move on to the next roadmap phase (another
   map, or the collision-geometry investigation) without it.

---

## Session 2026-07-30 (part 10 â€” stuck-detection fix + full-trajectory validation + pure pursuit)

**Task:** fix part 9's diagnosed-but-unfixed stuck-detection blind spot, then
run the (now-confirmed-winning) continuous strategy across the FULL
recorded Station trajectory instead of short subsets, then try a
pure-pursuit lookahead evolution time-permitting. Session continuity
confirmed again at the start: `identify_merc_auto()` found the merc at the
exact same pointer part 9 used (`0x016d8480`) - still the same PCSX2
process/map as parts 8-9, no restart.

### 1. Stuck-detection fix: rolling-window net-progress check

Added `PathFollower._progress_stalled(dist_to_target)` alongside the
existing single-tick `_is_stuck()` (kept, not replaced - see its updated
docstring). Both run every tick in `goto_discrete`/`goto_continuous`/the
new `goto_pure_pursuit`; either can trigger `_unstick()`.

**Design:** track `(timestamp, dist_to_target)` per tick in
`self._progress_window` (reset at the start of every `goto_*` call AND
after every `_unstick()`, so stale/pre-recovery history can't immediately
re-trigger it). Once the window spans >= `STUCK_WINDOW_S` seconds, compare
distance at the start of the window to the current distance; flag stalled
if it shrank by less than `STUCK_MIN_PROGRESS_UNITS`. Chosen constants
(see `path_follower.py` for the full reasoning, matched in module-level
comments):
- `STUCK_WINDOW_S = 3.0` - roughly 8 ticks at the continuous strategy's
  0.35s tick rate; long enough to average out per-tick wall-hugging
  jitter, short enough for several independent recovery attempts inside a
  25s `max_time` budget.
- `STUCK_MIN_PROGRESS_UNITS = 40.0` - deliberately generous/low relative to
  unobstructed travel (~900 units possible in 3s at the ~300 units/s
  forward-speed estimate) so a healthy approach essentially never trips it.

The window-trim logic intentionally does NOT truncate to a fixed sample
COUNT (tick duration varies - controller hold time, PINE/DebugServer round
trips, `turn_to()` bursts folded into inter-sample gaps for the discrete
strategy) - it trims from the front only while doing so still leaves the
window covering >= `STUCK_WINDOW_S` seconds of real wall-clock time, which
keeps "distance approximately `STUCK_WINDOW_S` ago" meaningful regardless
of tick-rate jitter.

**Validation, two layers:**
- **Offline synthetic sanity check** (no game needed, scratch script - not
  checked in, trivial to recreate: instantiate `PathFollower` with dummy
  reader/controller, monkeypatch `time.time` with a fake clock, feed
  synthetic distance sequences). 6/6 cases passed: steady healthy approach
  never stalls; a slow-but-genuinely-progressing approach (15 units/tick,
  ~127 units/window - well above the 40-unit bar) never stalls; a
  wall-hugging-jitter sequence (small sinusoidal oscillation, ~zero net
  progress) DOES fire, at tick 9 (right when the 3s window first fills -
  exactly the expected timing); after a simulated `_unstick()`-style reset
  the check does not immediately re-fire, and a healthy resume afterward
  never stalls. This gave confidence in the logic before spending live
  game time on it.
- **Live validation, for free, from the full-trajectory run below:** the
  full run logged **9 stuck/unstick events, all 9 fired by
  `_progress_stalled()` (the new check) with `_is_stuck()` (the old
  single-tick check) at ZERO for every one of them** (per-waypoint
  breakdown: waypoints 44, 54, 56, and 6 more scattered through the run,
  each showing `hard=0 stalled=1`). This is exactly the part 9 failure
  mode reproduced and this time actually caught: real stuck moments that
  the old check would have silently missed (as it did twice in part 9's
  sparse-spacing test). All 9 recovered successfully (backed up, turned,
  resumed) and every waypoint was still reached.

### 2. Full-trajectory run: 102/102 waypoints, 220.9s, clean

Ran `path_follower.py --strategy continuous --spacing 300 --count 0
--start-near-current --verbose` (new `--count 0` = "all remaining
waypoints", new default `--merc-ptr`-omitted auto-identify path, both
added this session - see "Code changes" below).

**`--start-near-current` picked CSV sample 284** (of 718) - i.e. this run
continued from wherever part 9's live testing left the merc, walking the
REST of the recorded route (samples 284-717) rather than starting over
from sample 0. This was a deliberate choice, not an oversight: the merc's
actual live position was already ~2/3 of the way through the recording,
and forcing a walk back to sample 0 would mean traversing a straight-line
route the recording never validated as walkable (exactly the corner-cutting
risk part 9's sparse-spacing test warned about), for no real benefit to
what this run is trying to measure. **Residual gap: CSV samples 0-284
(~68 of the 170 total spacing=300 waypoints) were not covered by one
continuous pass this session** - part 9 covered small, non-contiguous
subsets of that range in its 3 short experiments, but not the whole
stretch in one continuous run. Flagged as leftover work, not urgent (the
continuous strategy's behavior on the covered 60% of the map, spanning
multiple rooms and the harder middle/late stretch of the recording,
already gives strong signal it generalizes).

**Result: 102/102 waypoints reached (100%), 220.9s total, 549 move
actions, 0 turn bursts** (expected - continuous strategy never calls
`turn_to()`, that's a discrete-strategy-only path), **9 stuck/unstick
events (all via the new rolling-window check, see above), path deviation
mean=42.0 units, max=242.0 units.** Mean deviation is essentially tied
with part 9's short continuous run (44.3); max is higher (242 vs 163.9) -
consistent with covering a much longer, harder stretch (multi-level,
several of the stuck/recovery moments) rather than a regression in the
strategy itself. No crashes, no lost merc, no need for manual
re-identification mid-run - `identify_merc_auto()` at the start was
sufficient for the whole 220s run.

**Verdict: continuous correction, now with the fixed stuck-detection, is
solid at full-trajectory scale**, not just on short hand-picked subsets.

### 3. Pure pursuit: implemented, steering math validated, NOT yet a fair A/B win/loss

Added `goto_pure_pursuit()` plus three module-level helpers
(`polyline_cumulative_lengths`, `project_to_polyline_arclength`,
`point_at_arclength`) implementing classic pure-pursuit: every tick,
project current position onto the waypoint polyline (arc-length, not just
nearest-vertex), then steer at the point `lookahead` units further along
the polyline (re-projected fresh each tick, so it self-corrects if the
merc drifts off-line). Arrival/stuck-progress bookkeeping intentionally
uses distance to the polyline's FINAL point, not the constantly-advancing
lookahead point (a moving target would make the progress check meaningless
- see the method's docstring).

**Live test setup:** since the merc was near the very end of the Station
CSV after the full-trajectory run above, tested on a synthetic 5-leg
zigzag (not the recorded CSV) near wherever the merc currently was - this
isolates the CONTROL STRATEGY (single-waypoint aim vs. lookahead) from
CSV-specific geometry, at the cost of not being validated-walkable terrain
the way the CSV route is.
- **Continuous, zigzag 1: 5/5 reached in 14.5s**, deviation mean=67.2/
  max=190.1 (higher than the CSV runs' deviation - expected, a synthetic
  zigzag has sharper turns than a human's recorded walking line, and isn't
  pre-validated as an obstacle-free route the way the CSV is).
- **Pure pursuit, zigzag 2 (starting where continuous left off): FAILED**
  - `ok=False`, `final_dist=1105.2` after the full 60s timeout.

**Root-caused via a tick-by-tick debug trace** (bypassing the class method
to print lookahead point/heading-error/turn_x every tick): the steering
math itself looks completely sane and convergent for ~35 ticks (turn_x and
heading error shrinking smoothly, e.g. err dropping from -26.6 to 0.1
degrees over ticks 0-24 as the projection/lookahead point settled) - then
**the merc's position AND yaw both went completely frozen from tick 36
onward**, unresponsive to continued forward+turn input. This is a genuine
**geometry wedge** (confirmed independently: the SAME spawn point had
already shown "forward: no candidate moved (possibly blocked by geometry)"
during this run's own `identify_merc_auto()` auto-move sequence, before
pure pursuit even started) - **not a bug in the pure-pursuit math**. The
in-flight `_unstick()` calls (simple back-up + turn) fired repeatedly
during the 60s timeout but weren't enough to free it from this particular
trap.

**Confirmed the diagnosis and found a fix by hand:** a manual recovery
script alternating `move_backward` + **`jump()`** + `turn` + `move_forward`
freed the merc within a single attempt (position changed immediately and
kept changing over 6 follow-up attempts, ending well clear of the original
wedge point). **Concrete, actionable finding for next round: add a
`jump()` call to `_unstick()`'s recovery sequence** - the current
back-up-and-turn maneuver is under-powered for a real corner/geometry
wedge, and this session found a jump alone was enough to break the exact
case that defeated it.

**Net status on pure pursuit: implemented and the steering logic itself is
validated as sound (converges correctly right up to the point of an
unrelated map hazard), but there is NOT yet a clean, completed head-to-head
comparison against plain continuous** - the one live attempt hit a map
wedge, not a controlled result. Re-run on a matched stretch (ideally the
untested CSV samples 0-284 - two birds one stone) once `_unstick()` gets
the jump-recovery upgrade above.

### Code changes (`path_follower.py`)

- New constants `STUCK_WINDOW_S=3.0`, `STUCK_MIN_PROGRESS_UNITS=40.0`
  (see reasoning above).
- New `PathFollower._progress_stalled()` / `_reset_progress_window()`;
  `_unstick()` now calls `_reset_progress_window()` too.
- New counters `hard_stuck_triggers` / `progress_stalled_triggers`
  (separate from `unstick_events`) specifically so future runs can see
  which check is doing the work, the way this session's validation relied
  on them.
- `goto_discrete`/`goto_continuous` both now check
  `_is_stuck() or _progress_stalled()` every tick.
- New `goto_pure_pursuit()` + polyline arc-length helpers (see above).
- `follow_waypoints()` gained `verbose=True` (per-waypoint progress
  printing - needed for monitoring a multi-minute full-trajectory run
  live) and now reports the hard/stalled trigger split.
- CLI (`__main__`): `--merc-ptr` is now optional - omitting it
  auto-identifies via the same registry-chain + `identify_merc_auto()`
  pattern `merc_locator.py` uses, instead of requiring a pre-supplied
  pointer (heap pointers don't survive restarts/map changes, so this is
  now the recommended default path, not just a fallback). `--count 0` (or
  negative) now means "all downsampled waypoints" instead of being capped
  at a small default - what made the full-trajectory run possible from the
  CLI. Default `--strategy` changed from `discrete` to `continuous` to
  match part 9's conclusion.

### Status / recommendation for a follow-up round

1. **Add `jump()` to `_unstick()`'s recovery sequence** - concrete,
   diagnosed fix from this session's pure-pursuit test, cheap to implement,
   not done yet (ran out of session time budget after diagnosing it).
2. **Re-run pure pursuit vs. continuous on a matched, real (CSV-backed)
   stretch** - ideally the still-untested Station CSV samples 0-284 - once
   (1) is in place, for an actual verdict instead of an inconclusive single
   attempt.
3. Path-following capability now looks solid enough at full-trajectory
   scale to justify moving on to the next roadmap phase (extending to
   another map, or starting the static-geometry/collision-data
   investigation) - the remaining known gaps (jump-recovery, full pure-
   pursuit A/B, the untested CSV head) are all small, well-scoped follow-
   ups, not open questions about whether the core approach works.
4. Session ended with the merc live, freely moving, mid-map (~(1308,
   -3422) in Station's coordinate space) after the manual jump-recovery -
   game process healthy throughout (`pcsx2_status` reconfirmed
   post-recovery), no restart needed.

---

## Session 2026-07-30 (part 9 â€” autonomous path-following: strategy experiments)

**Task:** figure out the best way to make the merc autonomously walk a
path, using part 8's recorded Station trajectory
(`maps/Station/session_20260730T194238Z.csv`) as test data. Built
`d:\Projects\bot\path_follower.py` (new) and a small `move_and_turn()`
addition to `controller.py`, then ran 3 live comparative experiments.
**Headline result: a "continuous correction while moving" strategy beat a
"stop, turn, then walk" strategy by roughly 8x on time-to-reach and 1.5x
on waypoints-reached, at matched waypoint spacing, with comparable path
fidelity.** Session continuity confirmed at the start: `identify_merc_auto()`
found the merc at the exact same pointer part 8 used
(`0x016d8480`) - same PCSX2 process, same map, no restart since last night.

### atan2-to-game-yaw calibration - CONFIRMED, done entirely offline
Instead of guessing-then-testing live, this was worked out for free from
part 8's already-recorded CSV: for every consecutive-sample step with
>=15 units of XY movement (716 usable steps), computed the movement
direction under all 8 sign/axis-order atan2 conventions and compared each
against the recorded yaw at that sample. One convention won by a wide,
unambiguous margin:
```
desired_yaw_deg = degrees(atan2(dy, dx))      # dx = tx-x, dy = ty-y
```
mean abs error 24.4 deg, median 16.1 deg, 54% of steps within 20 deg -
every other of the 7 candidate conventions had mean error >70 deg, so this
isn't a close call. **This is standard math atan2(y, x) with zero sign
flips and zero axis swap** - i.e. the game's world X/Y axes and its yaw
encoding already line up with the "obvious" convention; no calibration
offset needed. The ~24 deg residual is expected slop (strafing,
backpedaling, mid-step turning, and up to one 0.25s sample interval of
turn lag in the source recording), not miscalibration - re-ran the same
check with a stricter >=60-unit-step filter and got the same winner with
near-identical error (24.05 deg mean), confirming it's not sensitive to
the noise-filter threshold.

### Turn rate calibration - measured live, and a real methodology gotcha found
Using `controller.py`'s `turn("right", ...)` against the confirmed merc
pointer, reading yaw before/after each hold:
- **First attempt (3 different-duration holds: 0.5s/1.0s/2.0s) gave
  nonsensical, inconsistent rates: 29.1 / 152.0 / 19.5 deg/s.** Looked
  like pure noise at first.
- **Root cause found via a cleaner test: 5 repeated SAME-duration (1.0s)
  holds.** The first came back low (99.6 deg/s - plausibly a ramp-up-from-
  rest artifact), but the next four were tightly consistent: 147.9, 148.2,
  148.2, 148.1 deg/s. **Steady-state estimate this session: ~148 deg/s**
  for short (<~1s) bursts.
- **A single sustained 3.0s continuous hold (no stop/restart) then measured
  an apparently NEGATIVE rate (-29.8 deg/s)** using the same simple
  before/after diff. This is almost certainly a measurement artifact, not
  a real reversal: at ~148 deg/s, 3s of turning covers ~444 degrees - MORE
  than one full revolution - and a naive shortest-path before/after diff
  cannot tell "+270 deg the long way around" from "-90 deg the short way".
  **New general gotcha for this project, not just this script: a
  before/after yaw-diff measurement is only trustworthy when the real
  rotation during the hold stays under ~150-160 degrees. For anything
  longer, either cap the hold duration, or sample continuously and
  phase-unwrap the way `heading_decode.py` already does (that's how part
  7 got its ~220 deg/s figure, which this session's ~148 deg/s does NOT
  fully reconcile with - open discrepancy, possibly context-dependent
  turn rate, e.g. camera-only-turn vs turning-while-moving, or simply
  different measurement rigor between the two sessions - not resolved,
  flagging for whoever revisits precise turn-rate work).**
- **Design response, baked into `path_follower.py`:** `PathFollower.turn_to()`
  never issues one long open-loop turn computed from a fixed deg/s
  constant. It issues short bursts (capped at `MAX_TURN_BURST_S = 0.8s`,
  well under the unambiguous-measurement zone above) and re-measures
  yaw between every burst, closing the loop instead of trusting the
  calibration number for large gaps.

### Forward speed - measured live, noisy
1.0s and 2.0s full-forward holds gave 272.2 and 338.4 units/s
respectively (`FORWARD_SPEED_UNITS_PER_S = 300.0` used as a rough
estimate in `path_follower.py` - only used for stuck-detection thresholds
and rough chunk sizing, not for any precise timing, so this level of
noise was judged acceptable rather than worth a dedicated recalibration
pass this session).

### Strategies tried and results (live, against the running game)
All three runs used `path_follower.py --start-near-current` (waypoints
downsampled from the recorded CSV, starting at whichever recorded sample
is closest to the merc's actual live position at run start - so each run
starts from wherever the previous run left the merc, not a reset
position; not a perfectly controlled A/B, but comparable given the same
map/route and similar route character throughout the tested stretch).

**1. Discrete "stop, turn, then walk" (`goto_discrete`), spacing=300, 6
waypoints:** turn fully to face the target (closed-loop `turn_to`), THEN
walk forward in fixed 0.6s (~180 unit) chunks, re-checking between chunks.
**Result: 4/6 waypoints reached, 62.5s total, 73 turn bursts, 34 move
actions, path deviation mean=47.6 / max=91.8 units.** The two failures
(wp1: final_dist=96.5 after the full 25s budget; wp3: final_dist=82.4)
both burned their ENTIRE time budget without ever being flagged as
"stuck" (0 stuck events all run) - the leading explanation is
**overshoot/oscillation**: a 0.6s chunk covers roughly the same distance
as the 80-unit arrival tolerance, so when remaining distance is in that
awkward middle zone the merc can repeatedly overshoot past the target,
turn around, overshoot again, never settling inside the tolerance ring
within the time budget. Not fixed this session - documented as a design
flaw to address (adaptive/shrinking chunk size as distance closes, or a
looser tolerance relative to chunk size) rather than a strategy verdict
against "discrete" in general.

**2. Continuous correction (`goto_continuous`), same spacing=300, 6
waypoints (immediately following run 1, same route continuation):** hold
forward AND nudge the right stick toward the target heading
simultaneously every 0.35s tick (`controller.py`'s new `move_and_turn()`),
turn strength proportional to heading error, forward speed reduced (not
zeroed) while turning hard. **Result: 6/6 waypoints reached, 8.0s total
(~8x faster than discrete), 21 move actions, path deviation mean=44.3 /
max=163.9 units** (mean deviation essentially tied with discrete; max
deviation higher - expected, since it never fully stops to nail a heading
before moving, so individual moments can drift further off-line even
though it still reaches every waypoint). **This was the clear winner of
the two "control style" strategies at matched spacing** - faster, more
reliable arrival, comparable average path fidelity.

**3. Continuous correction, SPARSE spacing=800, 5 waypoints (shortcut/
corner-cutting test):** **Result: only 3/5 reached, 62.9s total, 165 move
actions, path deviation mean=124.3 / max=167.6 units** - markedly worse
than the same strategy at spacing=300. wp3 ended at final_dist=173.2 and
wp4 at final_dist=772.6 after burning their full 25s budgets each, again
with **0 stuck events flagged** despite clearly not making progress. This
is concrete, empirical support for the task brief's hypothesis: **sparse
waypoint spacing causes the bot to aim straight at a far-off recorded
point, cutting a corner that may cross geometry the recorded path never
actually validated as walkable** - the two failed legs are the leading
suspects for exactly that (not confirmed via visual inspection this
session, but the symptom - large final_dist despite continuous forward-
ish effort, occurring only at the wide spacing, never at 300 - fits).
**Recommendation: keep default waypoint spacing in the 250-350 range**
(matching what actually worked cleanly) unless/until real collision data
or a validated-corner-cut check exists.

### New gotcha: the stuck-detection heuristic has a real blind spot
`_is_stuck()` compares ONE tick's before/after position delta against a
threshold. This missed both sparse-spacing failures above (0 stuck events
logged despite two waypoints going unreached) - the leading theory is
**wall-hugging jitter**: a per-tick delta can exceed the stuck threshold
(small back-and-forth or sliding-along-a-wall movement) while still
producing ~zero NET progress toward the actual target over many ticks in
a row. **Not fixed this session** - flagging as the most valuable small
fix for a follow-up round: replace the single-tick check with a
rolling-window net-displacement-toward-target check (e.g. "distance to
target hasn't decreased by more than X in the last N seconds despite
continuous forward input").

### `controller.py` change: new `move_and_turn()` primitive
Added for the continuous strategy - holds left-stick forward/back AND
right-stick horizontal simultaneously in one `gamepad.update()` call (two
independent stick writes, no special interaction code). Worked
immediately with no apparent cross-talk in all of run 2 and run 3 above -
but flagged in its own docstring as lower-confidence than the
individually-verified `move_forward`/`turn` methods (memory.md part 5)
since it hasn't had its own dedicated isolated verification, just
"worked as part of a larger strategy that also succeeded."

### Status / recommendation for a follow-up round
1. **Adopt continuous correction as the default strategy** - it won
   decisively on speed and reliability at matched spacing, with no
   meaningful fidelity cost. Discrete's overshoot bug means it needs real
   tuning (adaptive chunk size) before it's a fair comparison again - not
   verdict-worthy as "discrete is worse in general," just "this specific
   discrete implementation has a fixable oscillation bug."
2. **Fix the stuck-detection blind spot** (rolling-window net-progress
   check, see above) - this is probably the single highest-value small
   fix, since it's what silently ate two 25-second timeouts in run 3
   without ever triggering recovery.
3. **Default to tight-ish waypoint spacing (~250-350 units)** given run 3's
   clear evidence that sparse spacing (800) causes real failures,
   consistent with the corner-cutting-through-unvalidated-geometry
   hypothesis.
4. Reconcile the ~148 deg/s (this session, short bursts) vs. ~220 deg/s
   (part 7, continuous sampled) turn-rate discrepancy if precise turn
   timing ever becomes important - not resolved, not blocking (the
   closed-loop `turn_to()` design sidesteps needing an exact constant).
5. Natural next validation step: run `path_follower.py` (continuous
   strategy, ~300 spacing) across the FULL recorded Station trajectory
   (all ~700 downsampled-from samples, not just a 5-6 waypoint subset) and
   log the full deviation/timing profile - this session only tested short
   stretches to stay inside the time budget for a first experimentation
   pass.
6. Consider a pure-pursuit-style lookahead target (aim a bit ahead on the
   polyline, not strictly at the next single waypoint) as the next
   evolution of the continuous strategy - not tried this session, but a
   natural fit given how well "aim at a point and correct continuously"
   already worked.

---

## Session 2026-07-30 (part 8 â€” first trajectory recording: "Station" map)

**New file: `d:\Projects\bot\record_trajectory.py`** - logs the merc's
live position + yaw/pitch to a CSV while a human walks around, as raw
material for the pathfinding-graph roadmap (see the project checkpoint
below). Output: `maps/<map name>/session_<UTC timestamp>.csv`, written
incrementally (flushed every sample) so an interrupted run doesn't lose
data. Reuses `merc_locator.py`'s registry-chain/pool-detection/
`read_orientation_degrees` directly rather than duplicating logic.

**Map change invalidated the previous session's heap pointer, as
expected.** The user loaded a new map ("Station") mid-session; the
previously-confirmed entity pointer (`0x017fc000`) read back all zeros
afterward - confirmed stale via a direct check before doing anything
else. `STATIC_REGISTRY_ROOT` (`0x004EC98C`) still resolved correctly to
a fresh, valid registry immediately after the map change (new value
`0x017947d0` this map, `+0x30`/`+0x34` both plausible) - **this is
further evidence the static root survives more than just a full PCSX2
restart; an in-game map transition is a smaller discontinuity and it
held up fine, as expected.**

**Bug found: `disambiguate_while_walking()`'s auto-identification failed
twice in a row** (`"No clear single mover after 15.0s"`) despite the
user actively walking both times. Root cause not fully isolated, but a
direct manual test (four individual `pcsx2_memory_diff` snapshots on the
suspected duplicate-cluster pointers, via the MCP tools rather than this
script) worked instantly and confirmed the real merc cluster - so the
registry chain and candidate list were fine, and the bug is specific to
`disambiguate_while_walking()`'s own polling loop (leading suspect: with
~38 candidates and one `read_f32_vec` call per candidate per
`sample_interval`, each polling round over `DebugServerClient`'s
JSON-per-call protocol may take long enough that far fewer rounds
actually complete in the 15s window than the naive
`sample_interval`-based round count would suggest - not confirmed,
just the leading theory). **Not fixed this session** - worked around by
manually diffing the cluster once, then passing the confirmed pointer to
`record_trajectory.py --merc-ptr` directly, skipping the buggy
auto-disambiguation path entirely. **Next session, if this function is
needed unattended: instrument it to print per-round timing, or just
replace the "poll all candidates" approach with the same "diff a single
snapshot vs. a second snapshot after a fixed wait" pattern that
`identify_merc()`/`identify_merc_auto()` already use successfully**,
rather than a tight repeated-polling loop.

**Also learned: `input()`-based "press Enter when ready" prompts don't
work when a script is launched through a non-interactive tool (no real
attached keyboard) - they resolve instantly instead of waiting.**
`record_trajectory.py` uses a printed message + fixed `--countdown`
sleep instead. Even then, the FIRST attempt at prompting the user still
under-shot - the countdown fired before the user had actually seen the
"get ready" message and gotten to the controls. Fix: get an explicit
chat confirmation from the user ("go"/"ready") BEFORE launching the
script, not just before printing the countdown message - the countdown
alone isn't a substitute for confirming the human is actually paying
attention yet.

**Station map, first recording: SUCCESS.** 718 samples over 180s
(~0.25s interval), `--merc-ptr 0x016d8480` (confirmed live via manual
diff first). Coverage: X span ~4989 units, Y span ~2899 units, Z span
~518 units (consistent with a multi-level station - stairs/platforms),
total XY path length ~60,918 units. Good raw material for the next step
(building a waypoint graph from one or more recorded sessions) - not yet
attempted this session.

### Next steps (this thread)
1. Fix or replace `disambiguate_while_walking()`'s polling approach (see
   bug note above) so future recording sessions don't need a manual
   pre-diff workaround.
2. Build the actual graph-construction step from recorded CSV(s):
   consecutive-sample edges only (per the roadmap - never nearest-neighbor
   guessing, to avoid phantom paths through walls), with support for
   merging multiple session files for the same map.
3. Record more Station sessions (and other maps) to improve coverage -
   one 3-minute pass won't reach every corner of even a "relatively
   small" map.

---

## Project status checkpoint (2026-07-30, end of day)

**Deferred - come back to this:** velocity is not a stored field (none found
near the transform struct) - derive from position deltas over a known time
interval if ever needed, rather than reading it directly.

**Decided next major phase: pathfinding**, scoped as building an empirical
waypoint/graph map per level via recorded exploration, NOT extracting the
game's actual collision geometry/BSP from memory (that would be a much
larger, separate RE project - see memorymapping.md's "collision-mesh search"
section for the one exploratory attempt made at this later, in part 13, which
did not reach a confirmed conclusion either way). Spy-position detection (the
original CLAUDE.md goal) is a related but independent workstream, still
blocked on getting a live 2-player match to test whether the spy is findable
in the registry array the same way the merc is - this did not block starting
pathfinding work against arbitrary/static goal points in the meantime, and
still hasn't been resolved as of the most recent session in this file.

---

## Sessions 2026-07-29 through 2026-07-30 (parts 1-7) â€” consolidated into movement.md and memorymapping.md

**2026-07-31 cleanup note:** this file used to carry the full session-by-session
narrative for these seven sessions inline (PS2 memory reverse-engineering and
the virtual-gamepad movement pipeline). That level of detail is no longer
useful as a chronological log - the two areas it covered are genuinely stable
reference material now, so they were extracted, consolidated, and
de-duplicated into:

- **`movement.md`** - virtual gamepad setup, PCSX2 binding requirements, all
  empirically-confirmed sign conventions, turn-rate/speed calibration,
  stuck-detection & recovery design, and movement-primitive design notes
  (persistent-hold vs. recentering, strafe+forward decomposition).
- **`memorymapping.md`** - the registry-chain root and how it was found, the
  full entity struct offset table, the two-stage merc-identification
  methodology, PINE/DebugServer connectivity notes, the collision-mesh search
  leads (part 13, not confirmed), and a dead-ends catalog so old wrong turns
  aren't re-chased.

**Brief narrative arc, for continuity** (see the two files above for the
actual facts/detail):
- **2026-07-29**: first RE session. Found the merc's transform struct via a
  breakpoint-and-pattern-search technique (no static root yet), confirmed
  `+0x90/+0x94/+0x98/+0x9C` = X/Y/Z/W, found the `+0x230/+0x234` "nearby
  entity array" and `+0x218` flag, found `+0x110-0x117` was heading-related
  (not yet decoded to real units). Built `controller.py` (virtual gamepad) but
  could NOT confirm movement worked - diagnosed a likely PCSX2 Pad1 binding
  conflict with a physical controller, a manual GUI+restart fix outside MCP
  tool reach at the time.
- **2026-07-30 (movement re-test + pointer-chain session)**: movement STILL
  not confirmed (refined diagnosis: PCSX2 likely needed a restart to
  re-enumerate input devices, still not performed). Meanwhile, the
  registry-chain root (`STATIC_REGISTRY_ROOT = 0x004EC98C`) was fully solved
  via live breakpoint tracing - this is the single most load-bearing finding
  from this whole era, and is why every later session could start from zero
  prior knowledge instead of re-deriving a struct base each time.
- **2026-07-30 part 2**: `merc_locator.py` built as a standalone script
  implementing the registry chain + pool-region entity-identification
  methodology. PINE root-caused (not fixed - needed a restart).
- **2026-07-30 part 3**: switched to human-driven memory-diff testing (virtual
  gamepad automation parked). Confirmed `+0x110-0x117` reacts to facing, not
  position (strafe test: position changed, heading fields did not).
- **2026-07-30 part 4**: the user's first PCSX2 restart since the root was
  found - confirmed `STATIC_REGISTRY_ROOT` survives a restart. Also directly
  confirmed the merc appears as multiple X/Y-lockstep duplicate entities
  (fixed ~55.5-unit Z offset companion object).
- **2026-07-30 part 5**: movement pipeline FINALLY confirmed working, after
  stacking several fixes (physical controller unplugged, PCSX2 input sources
  enabled, Pad1 rebound to XInput-0, a sign-convention fix for forward/
  backward). This unblocked all later scripted-movement work.
- **2026-07-30 part 6**: fully automated (no human) entity identification -
  `identify_merc_auto()` drives the virtual gamepad itself to disambiguate.
- **2026-07-30 part 7**: yaw and pitch decoded as 16-bit BAM-encoded angles
  (`+0x114` yaw, `+0x110` pitch) via a continuous-turn sampling test.

With movement working, identification automated, and heading decoded, the
project moved into the pathfinding phase - see part 8 onward, above, for that
narrative (kept intact in this file, since it's genuine project-decision
history, not stable reference material like the two files above).
