# PS2 Memory Mapping Reference

Consolidated reference for reading live game state from PCSX2's emulated PS2
RAM - current best-known facts, not a chronological log (see memory.md for
session-by-session narrative). Extracted and consolidated from memory.md parts
1-14 (2026-07-29/2026-07-30 sessions) during a 2026-07-31 cleanup pass.
Struct/array BASE ADDRESSES are heap-allocated and change every boot/restart/
map-change - always re-derive them fresh each session via the chain below.
OFFSETS within a struct, and CODE addresses, are stable for a given game
build/ELF.

---

## The registry chain (restart-proof root, zero breakpoints needed)

```
1. read32(STATIC_REGISTRY_ROOT = 0x004EC98C)  -> registry_ptr (heap, changes every boot)
2. read32(registry_ptr + 0x30)                -> entity/object array base (heap)
3. read32(registry_ptr + 0x34)                -> element count (~600-1000, varies as objects spawn/despawn)
4. scan array[0..count) for the entity of interest
5. entity_ptr + 0x90 / 0x94 / 0x98             -> X / Y / Z position (float32 each)
```

- **`STATIC_REGISTRY_ROOT` (`0x004EC98C`) is a static/.data address, not heap -
  CONFIRMED to survive a full PCSX2 restart + fresh game relaunch** (re-read
  post-restart, resolved to a fresh but valid registry with zero prior
  knowledge). This is the single fact that makes the whole chain restart-proof;
  every session before this confirmation had to re-derive it from scratch via
  breakpoints/pattern search.
- Also confirmed to survive an in-game **map change** (a smaller discontinuity
  than a full restart) - the root resolved to a fresh, valid registry
  immediately after loading a different map.
- The registry object (`0x015F0F90`-ish, varies per boot) is a genuine
  object registry for the ENTIRE level - not a small player list. Element
  count in the many hundreds (600-1000+), containing props, triggers, AI,
  players, everything, all mixed together.
- Sanity bounds worth checking before trusting a fresh read: array base should
  land in `0x00800000-0x02000000`; count should be in `10-5000`. If either is
  outside that range, the static root likely didn't survive whatever happened
  (restart, patch, different game build).
- The array **index** of any given entity (e.g. the merc) is NOT stable
  session to session - it depends on load order. Re-derive fresh every
  session (either via the pool-detection heuristic below, or a live move-test
  differential), never hardcode an index.
- **How the root was found** (for reference, shouldn't need repeating): traced
  a known live entity pointer's field at `+0x1D4` up through several virtual-
  call frames to the registry object itself, then found the STATIC pointer
  directly to that heap object via `pcsx2_find_pattern` searching for the
  registry's own address as raw bytes across the low `0x00100000-0x00800000`
  static/code region. One clean hit (`0x004EC98C`); a second hit elsewhere
  was ruled out as a coincidental match inside unrelated texture/palette data.

## Entity struct offsets (confirmed)

| Offset | Type | Meaning | Confidence |
|---|---|---|---|
| `+0x90` | float32 | X position | High - confirmed via targeted breakpoint + cross-checked against independent direct memory reads, bit-for-bit |
| `+0x94` | float32 | Y position | High - same confirmation |
| `+0x98` | float32 | Z position (up/height axis - constant on flat ground, changes when jumping) | High |
| `+0x9C` | float32 | W - confirmed constant `1.0` (homogeneous coordinate padding) | High |
| `+0x110` | int16 | Pitch (camera up/down). Does NOT wrap - clamps at hard limits (~-13069 to +13219 raw, this session's measurement). Positive = looking up. | High for the field identity; the exact degree scale is inferred by analogy to yaw, not independently wrap-proven |
| `+0x114` | int16 | Yaw (facing left/right). WRAPS every 65536 raw units = 360 degrees - textbook 16-bit BAM (Binary Angle Measurement): `degrees = raw_int16 * (360.0/65536.0)`. Positive = turning right (right stick pushed right = increasing raw, visually confirmed). | High - rigorously confirmed via 11 clean wraps over an 18s continuous turn, zero irregularities |
| `+0x112/+0x113` | - | NOT a real field - sign-extension echo of `+0x110/+0x111` (always `0x0000` when positive, `0xFFFF` when negative) | Confirmed, don't treat as data |
| `+0x116/+0x117` | - | Same kind of echo, for `+0x114/+0x115` | Confirmed, don't treat as data |
| `+0x164` | int32 | Free-running timer, ticks even at rest - NOT movement-related, ignore in diffs | High |
| `+0x1EC` | float/int | Another free-running timer - NOT movement-related, ignore in diffs | High |
| `+0x218` | flag/counter | Checked (`> 0`) before a call that looks like it triggers an audio/alert/noise cue - NOT position-related. Hypothesis only: this whole containing function may be a "make noise, notify nearby AI" system, not confirmed. | Low-medium |
| `+0x230` | pointer | Base of an array of ENTITY POINTERS (not inline structs) - a "nearby entities" list local to this entity | Confirmed structurally (real code path, does exactly this), but... |
| `+0x234` | int32 | Element count for the `+0x230` array | ...**both read back empty (`0,0`) in every session tried, including once with a real, confirmed-working movement pipeline actively walking.** A movement-gating-flag hypothesis for why it reads empty was tested directly (breakpoint on the gating flag, confirmed the gate was OPEN while the array was still empty) and REFUTED. Simplest remaining explanation: this array is empty because no second live entity was present in any tested session (solo/practice context) - **not independently confirmed with a real second player, so still just a hypothesis for the empty reads, not a proven "this array is unreliable" conclusion.** |
| `+0x2DC` | - | Discriminator field CLAUDE.md originally flagged as "confirms this is a player" - **checked across a whole character-pool neighborhood and found NOT discriminating**: the merc's value (`0`) was shared by 9 of 10 neighbors. Do not use as an is-the-player signal. | Ruled out |
| `+0x34C` | int16/32 | Throwable/inventory count (grenades, mines) - decrements on use. Confirmed for grenades via a live differential (item thrown, value dropped by 1). Confirmed present for mines at least once via a direct known-good address, but no clean pointer link found from the merc's own transform struct to this inventory struct - only reachable via a nearby ARRAY INDEX (empirically ~2 slots before the merc's own index in the same session, not assumed stable). | High for grenades (differential-confirmed); low-medium for mines (single-session, shortlist-only) |
| `+0x1D4` | pointer | Points to the object registry itself (`STATIC_REGISTRY_ROOT`'s ultimate target) - this is how the registry chain root was originally found, by tracing this field up through call frames. Not needed once the static root is known. | High |

**Two copies / duplicate entities is a real, confirmed pattern, not a bug in
this project's own reading:** the merc consistently appears as 2+ heap-
allocated entities kept in perfect horizontal (X/Y) lockstep - one genuine
"primary" and at least one "companion" object at a **fixed Z offset (~55.5
units observed)**, plausibly a collision-capsule or camera-anchor style
object, not a second player. When grouping "did these entities move together"
survivors during identification, **group by X/Y only, never X/Y/Z** - the Z
offset is real and expected, not disqualifying. Also: exact float32 equality
is NOT a safe way to detect these duplicates (two lockstep entities can be
numerically identical to many significant digits while not being bit-identical
- their positions get synced through slightly different code paths); use a
real-world distance tolerance instead (this project settled on ~2.0 units for
this specific check after an exact-equality check failed live on a genuine
duplicate pair, though a later session found even 2.0 units too tight in a
different context and real lockstep pairs measured up to ~5.8 units apart -
if this check ever misfires again, prefer loosening the tolerance further
over trusting exact equality).

## Finding the merc among hundreds of entities (no prior knowledge)

Two-stage filter, fully general, no magic per-session flag needed:

1. **Stage 1 (cheap, structural): pool-region detection by repeated "parked"
   position.** Group ALL entities in the array by their exact position; any
   position repeated across many (this project used a threshold of >=4)
   different entities is a "parked pool default" - level geometry is hand-
   placed and never repeats a coordinate, only pooled/reusable object slots
   do. Entities holding one of these defaults mark pool-region boundaries in
   the array; widen slightly and scan every entity in that window for
   "active" (non-default-position) candidates. This reliably narrows several
   hundred entities down to a double-digit candidate list containing the real
   character pool.
   - **Dead end already tried and ruled out**: clustering by ARRAY-POINTER-
     VALUE proximity instead of repeated position - this heap has dozens of
     similarly-tight address runs from unrelated static-prop/trigger pools, so
     address proximity alone never cleanly isolates just the character pool.
   - Tuning constants (this project's names/values, re-tune if behavior looks
     off in a new session): `MIN_POOL_REPEAT` (how many repeats count as a
     "parked default"), `REGION_MERGE_GAP` (how close two parked-slot array
     indices need to be to treat them as one contiguous region),
     `REGION_MARGIN` (how much to widen each detected region to catch active/
     moved members at the edges).
2. **Stage 2 (general, unambiguous, needs either a human or scripted
   movement): differential move-test.** Among stage 1's candidates, the merc's
   position is whichever one changes exactly when the merc moves. Two
   variants: an interactive version prompts a human to hold still then move;
   a fully automated version (`identify_merc_auto`) drives the virtual gamepad
   itself through a short sequence of directions (forward, strafe-right,
   backward, strafe-left, in that order) so a single wall-blocked direction
   doesn't look like total failure - a direction producing zero movement in
   ANY candidate just tries the next one.

**Untested with a live second player in every session so far** (this project
has never had a live 2-player match to verify against) - stage 1's region
detection and stage 2's move-test have only ever been validated merc-vs-
static-world, never merc-vs-spy. Whether the same technique cleanly
discriminates a live spy from the merc (both moving, potentially at the same
time) remains an open question blocking the original CLAUDE.md goal.

## PINE / DebugServer connectivity

- **PINE (port 28011)**: the lightweight IPC protocol, when working, needs no
  pausing/breakpoints at all for reads. Repeatedly failed to connect across
  many sessions in this project. Root-caused (not fixed) once: the TCP port
  accepts connections fine at the OS level, but PCSX2's PINE IPC thread never
  replies to ANY command including a brand-new connection with no history -
  consistent with the emulator's PINE handler getting wedged after
  accumulated leaked connections from a client that opens a fresh socket per
  call without ever closing it (observed: 6+ long-lived established sockets
  from one client process). **Fix requires a PCSX2 restart** - not verified
  fixed, only diagnosed, since a restart was avoidable at the time. If PINE
  still won't connect in a future session, restart PCSX2 first before
  assuming a deeper problem.
- **DebugServer (port 21512)**: newline-delimited JSON over TCP, works
  reliably as a fallback in every session so far even when PINE doesn't.
  Requires pausing the emulator for some operations (breakpoints, stepping)
  but plain memory reads work whether paused or running.
- `connect_auto()` (this project's connection helper) tries PINE with a short
  probe timeout (~2s) and silently falls back to DebugServer - this has been
  the reliable path essentially every session.
- **Breakpoints pause the ENTIRE emulated console, including the network
  stack** - this disconnects a remote/live spy player within seconds if one
  is connected. Only safe for brief hit-then-resume use, never open-ended
  inspection, in any session where a live remote player might be connected.
  This is the whole reason this project moved toward PINE/DebugServer-based
  live reading instead of debugger-breakpoint-based memory scanning.

## Collision-mesh / level-geometry search (exploratory, NOT confirmed)

A parallel, time-boxed investigation into whether the game's actual static
collision geometry could be found in memory (as an alternative or complement
to the empirical navmesh-by-exploration approach). **Not solved - leads only:**

- Traced backward from the confirmed per-frame position-store site to a
  candidate "resolve this tick's movement, including collision" function at
  `0x001AC640` (entity, position-in/out, orientation signature; large stack
  frame, heavy float-register save/restore - a plausible signature match, but
  **no smoking-gun compare/clamp instruction was ever identified confirming it
  actually performs a geometry/collision test** versus pure physics/rotation
  math with no world-geometry test at all).
- Found a GP-relative static access (`addiu v0, gp, -0x1CC0`) inside that
  function, resolving to a small table of 4 pointers in the same low static
  region as other confirmed statics - one of the 4 pointers led to what looks
  like a generic resource-manager-style container object (code pointer +
  growable-array triples), **not confirmed as level/collision-specific data**
  - would need each sub-array dereferenced and inspected for triangle/vertex/
    BSP-node-shaped content to confirm either way.
- If `0x001AC640` turns out to be pure physics with no geometry test, several
  untried callee candidates in the same code region (`0x001AD680`,
  `0x001AD640`, `0x001AD5A0`, `0x001AD520`, `0x001AD560`, plus
  `0x0010BD00`/`0x00108B80` for likely trig/sin-cos helpers) were noted as the
  next places to look, not yet inspected.
- **Conclusion at the time**: this remains "a much larger, separate RE
  project" - the current pathfinding approach (empirical navmesh built by
  autonomous exploration, see memory.md parts 17-18) was deliberately chosen
  instead of pursuing this further, precisely to avoid depending on this
  unsolved thread.

## Dead ends (documented so they aren't re-chased)

- `lw v1/a0, -0x1C6C(gp)` (resolves to a small table of 4 sequential
  pointers) - looked like a promising "global pointer to local player" lead;
  turned out to be a constant identity quaternion/matrix table used to
  initialize new objects' orientation, unrelated to entity lookup.
- `addiu v0, gp, -0x62B0` compared via `beq` against an entity pointer in one
  code path - looked like an "is this the local player" check; the target
  memory is a class/type-descriptor/factory table (started with the classic
  `0xBAADF00D` uninitialized-memory poison pattern followed by a dispatch
  table of code addresses) - almost certainly a type-identity check, not a
  player-singleton lookup.
- A literal search for the entity struct's own base address as raw bytes,
  anywhere in the static/.data region (below the heap/stack ranges) - zero
  hits outside heap/stack. Confirms there is no static global that directly
  points at the entity object; any root must go through at least one heap-
  allocated manager/registry object (which is exactly what the registry chain
  above is).
- `0x00713B40`-style "manager" object reachable from a static subsystem-
  pointer table near `gp` - real, but unrelated to entity lookup (its own
  sub-fields point to unrelated dynamic objects, not the entity).
- ASCII string search for "alarm"/"Objective" in a heap region found only a
  class-reflection/localization DEFAULT-string table (all instances say
  "Unnamed X") - confirms class names `SAlarm` (numeric ID 2194) and
  `SObjective` (numeric ID 33121) exist in this build, which could be a
  useful search anchor for finding live mission-state instances later, but no
  live alarm/objective/timer value was ever found this way.
- Network packet analysis (the ORIGINAL approach, before switching to direct
  memory reads) - abandoned after profiling a Wireshark capture and finding
  ~7.2-7.95 bits/byte entropy in the payload past a 2-byte framing header,
  consistent with encryption/compression. Position data is not recoverable
  from raw packets without breaking that cipher first. See CLAUDE.md and the
  archived `analyze_pcap.py` if this ever needs revisiting.
