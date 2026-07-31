# Splinter Cell: Chaos Theory (PS2) — Spy Location Bot

## Goal
Build a bot that reads the spy player's live position from the running game
(via PCSX2), so the merc side can know where the spy is even when not
visible on screen.

## Environment
- Game: Splinter Cell: Chaos Theory, PS2, multiplayer (1 merc vs 1 spy)
- Emulator: PCSX2
- Approach: PS2 main RAM is only 32MB, no anti-cheat/obfuscation on
  in-memory game state (unlike the network traffic, which turned out to be
  encrypted/compressed — see "Abandoned approach" below).

## Abandoned approach: network packet analysis
Started by analyzing a Wireshark JSON export (`baseline.json`) of captured
UDP traffic between two PS2s (ports 3658 / 10073). Found:
- Every payload starts with a 2-byte header: byte 0 = payload length − 2,
  byte 1 = 0x00 (framing, not game state).
- The rest of the payload has **~7.2–7.95 bits/byte entropy** (max 8) —
  consistent with encryption or compression. Real position floats would
  show much lower entropy.
- **Conclusion: position is not recoverable from raw packet bytes without
  breaking the cipher first.** Abandoned in favor of reading PS2 memory
  directly through the emulator, which is unencrypted.
- Leftover tooling: `analyze_pcap.py` — profiles a Wireshark JSON export
  (per-message-type constant vs. variable byte offsets, entropy) and can
  diff two captures byte-by-byte. Not currently needed but kept in case
  the memory approach stalls and packet analysis needs revisiting.

## Current approach: PCSX2 memory reverse engineering

### Confirmed struct layout (own merc)
Found via PCSX2 debugger: manual memory search (unknown-initial-value →
alternating changed/unchanged scans) narrowed candidates, then set a
write-breakpoint to get the actual store instruction and register values.

**Inventory/weapon struct:**
- Grenade count: offset `+0x34C` from struct base (2 bytes, decrements on throw)
- Struct base is heap-allocated — **moves every match restart**. Two
  observed bases so far: `0x017D26B0`, later `0x017DC900` (this second one
  was actually the *spy's* inventory struct, found by searching for spy's
  known grenade count).

**Transform/position struct** (separate allocation from inventory, not
contiguous — was `0xD410`–`0xD4A3` bytes away from the inventory struct
each time observed, but that gap should NOT be assumed stable/reusable for
guessing one struct from the other; a direct check came back empty):
- Position (X, Y, Z as 3 consecutive floats): offset `+0x90` from struct base
  - Confirmed via `sqc2 vf01, 0x0(v1)` where `v1 = s0 + 0x90` (128-bit vector
    store — PS2 VU instruction, writes X/Y/Z/W in one shot; W not yet
    identified, possibly padding/1.0)
  - X = base+0x90, Y = base+0x94, Z = base+0x98 (Z confirmed as the
    up/height axis — stays constant during flat ground movement, changes
    during jumps)
  - Base register in that code path was `s0`
- Also found in the same object:
  - `+0x230`: pointer to what looks like an entity array (uncertain —
    see caveat below)
  - `+0x234`: entity count
  - Loop iterating this array reads position at `+0x90/+0x94/+0x98` of
    each entity, and filters on a discriminator field at entity `+0x2DC`
  - **Caveat: this array read back as `0,0` both times it was checked
    (once because the spy had disconnected, once for unknown reasons).
    Not yet confirmed reliable/always-populated — may be a transient list
    only built by specific gameplay code, not a persistent roster.**
  - `+0x218`: some flag/counter checked before an animation-related function
    call (purpose unknown, not position-related)

**Observed real position values (for sanity-checking future finds):**
- Session 1 (room A): merc X ≈ -1615 to -1717, Y ≈ -2187 to -2375,
  Z ≈ -363.25 (flat ground), -304 (jumping)
- Session 2 (room B, different spawn): merc X ≈ 383, Y ≈ -3059, Z ≈ -363
- Struct base addresses are **not stable across sessions** — always
  recompute base = (known field address) − (known offset) each session.

### Key technical facts learned
- Floats must be 4-byte aligned; if a found address isn't a multiple of 4,
  the real float is a few bytes earlier — always double check.
- `lqc2`/`sqc2` = PS2 Vector Unit load/store, moves 128 bits (4 floats) at
  once — a strong signal you've found a position/orientation vector, not a
  scalar field.
- **Any debugger breakpoint pauses the entire emulated console**, including
  the network stack — this disconnects the (remote) spy player within a few
  seconds. Breakpoints are only safe to use briefly (hit → read register →
  resume immediately), not for open-ended inspection. This is why the
  project is moving to PINE (no pausing required).
- Two copies of a value showing up in a memory search (seen with grenade
  count) can mean either (a) a genuine render/interpolation vs.
  network-authoritative duplicate, or (b) pure coincidence between
  unrelated fields. Distinguish by watching both during *real* gameplay
  (no memory editing) and seeing if both track together.
- Struct bases are heap-allocated and change every match/restart. Offsets
  *within* a struct type are stable. No stable pointer chain has been
  found yet back to a static/module-relative root — this is the next
  major blocker for making the bot work without manual re-scanning each
  session.

## PINE setup (in progress — currently stuck)
Moving to PCSX2's built-in PINE IPC interface so a Python script can read
memory live, without ever pausing the emulator (fixes the spy-disconnect
problem entirely).

**Protocol** (confirmed from PCSX2 source, `pcsx2/pcsx2/PINE.cpp`):
- Transport: Unix socket at `$XDG_RUNTIME_DIR/pcsx2.sock` (fallback
  `/tmp/pcsx2.sock`) on Linux/macOS; TCP `127.0.0.1:28011` on Windows
- Message format: 4-byte LE total length, then 1+ commands
- Command = 1 opcode byte + 4-byte address + (writes only) value
- Opcodes: 0=Read8, 1=Read16, 2=Read32, 3=Read64, 4=Write8, 5=Write16,
  6=Write32, 7=Write64
- Reply: 4-byte length + 1 status byte (0=OK) + concatenated results

**Current blocker: PINE enabled in settings but not listening.**
Not yet resolved — was mid-troubleshooting when this doc was written.
Things to check next:
- Was PCSX2 fully restarted after enabling PINE? (setting may not take
  effect on a running instance)
- OS being used, and whether the Python script runs in the same
  OS/environment as PCSX2 itself (e.g. WSL vs. native Windows would break
  a Unix socket / TCP port lookup)
- `netstat -an | findstr 28011` (Windows) or `ls -la /tmp/pcsx2.sock` /
  `ls -la $XDG_RUNTIME_DIR/pcsx2.sock` (Linux/macOS) to confirm whether
  PCSX2 is listening at all, independent of the Python script
- Exact wording/location of the setting toggled, and PCSX2 version

## Scripts in this project
- `analyze_pcap.py` — Wireshark JSON packet analyzer (profiling +
  diff mode). From the abandoned network approach; kept for reference.
- `pine_client.py` — minimal PINE client (`PineClient` class): connect,
  `read32`, `read_float`, `read_vec3`, `write32`. Not yet verified working
  end-to-end (blocked on PINE not listening).
- `spy_scanner.py` — batch memory scanner using PINE. Scans a configurable
  address range for plausible X/Y/Z float triples, then narrows via a
  hold-still/move-the-spy differential pass, same logic as manual GUI
  memory searching but scriptable and without pausing the emulator.
  Needs `KNOWN_MERC_POS_ADDR` and the scan range updated per session until
  a stable pointer chain is found.

## Next steps (in priority order)
1. **Fix PINE connectivity** (see checklist above) — blocking everything else.
2. Once PINE works, re-verify `pine_client.py` against a known-good address
   (e.g. current merc position) before trusting `spy_scanner.py`'s output.
3. Run `spy_scanner.py` to find the spy's transform struct without needing
   any breakpoints (avoids the disconnect problem).
4. **Find a stable pointer chain** back to the transform/inventory structs
   from something static (module-relative, not heap) — this is what makes
   the bot work across restarts without manual re-scanning. Was in progress
   via disassembly tracing (`s0`, `s1` register origins) before switching
   focus to PINE.
5. Investigate whether the `+0x230`/`+0x234` "entity array" is actually a
   reliable full player roster or just a transient/filtered list — if
   reliable, it's a much faster way to get every player's position (including
   future 2v2+ modes) than hunting down each player's struct individually.
6. Decide on bot architecture once data is flowing: polling loop reading
   spy position via PINE, exposed however the "merc bot" consumes it
   (overlay? audio cue? aim assist? not yet specified).
