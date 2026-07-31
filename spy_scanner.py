"""
Scans a range of PS2 memory (via PCSX2's PINE interface) looking for
3 consecutive floats that look like a plausible X/Y/Z position, then
lets you narrow the candidate list the same way you would in a manual
memory-search tool: hold still -> unchanged, move -> changed, repeat.

Because this goes through PINE instead of the debugger, nothing ever
pauses the emulator - the connection to the game stays alive the whole time.

Make sure PINE/IPC is enabled in PCSX2 settings first.
"""
import math

# PineClient now lives in pine_client.py (it also gained a DebugServer
# fallback and a unified MemoryReader - see that file). Kept as an import
# here so existing scripts/callers of `from spy_scanner import PineClient`
# keep working unchanged.
from pine_client import PineClient  # noqa: F401


def scan_range(client, start, end, step=4):
    """Read every aligned word in [start, end) and return {addr: raw_u32}."""
    addrs = list(range(start, end, step))
    raw_values = client.batch_read32(addrs)
    return dict(zip(addrs, raw_values))


def to_float(raw_u32):
    return struct.unpack("<f", struct.pack("<I", raw_u32))[0]


EDGE_EXCLUDE = 0.5  # exclude floats within this distance of 0.0 or 1.0


def is_sane(f, lo, hi):
    """
    lo/hi bound plausible coordinate magnitude. Values near 0.0 or 1.0 are
    excluded separately - real position data is always far from the origin
    (see observed values in CLAUDE.md), so hits there are almost always
    zeroed padding, boolean flags, or scale/identity fields (1.0), not
    position data. Small ints reinterpreted as floats also decode to tiny
    denormals near 0.0, which this also filters.
    """
    if math.isnan(f) or math.isinf(f) or not (lo <= f <= hi):
        return False
    if abs(f) < EDGE_EXCLUDE or abs(f - 1.0) < EDGE_EXCLUDE:
        return False
    return True


def find_candidate_triples(raw_map, addrs_sorted, xy_range=(-10000, 10000), z_range=(-2000, 2000), exclude_ranges=None):
    """
    Look for addr, addr+4, addr+8 where all three decode to plausible
    coordinate-like floats. Returns list of addresses (the X component's address).
    """
    exclude_ranges = exclude_ranges or []
    candidates = []
    addr_set = set(addrs_sorted)
    for addr in addrs_sorted:
        if addr + 4 not in addr_set or addr + 8 not in addr_set:
            continue
        if any(lo <= addr < hi for (lo, hi) in exclude_ranges):
            continue
        x = to_float(raw_map[addr])
        y = to_float(raw_map[addr + 4])
        z = to_float(raw_map[addr + 8])
        if is_sane(x, *xy_range) and is_sane(y, *xy_range) and is_sane(z, *z_range):
            candidates.append(addr)
    return candidates


def main():
    # --- Config: adjust to taste ---
    # Covers nearly all of the PS2's 32MB main RAM (0x00000000-0x01FFFFFF),
    # skipping only the low ~1MB that's normally kernel/BIOS-reserved.
    # Wide on purpose so any player's heap-allocated struct is in range,
    # regardless of where it happens to land this session - this costs
    # more PINE round trips (more addresses to batch-read) but avoids
    # silently missing a player like the old fixed 2MB window did.
    SCAN_START = 0x00100000
    SCAN_END = 0x01FFFFFF
    XY_RANGE = (-10000, 10000)
    Z_RANGE = (-415, -315)  # observed ground-level Z is ~-363 +/- 50

    client = PineClient()
    try:
        print(f"Scanning 0x{SCAN_START:08X}-0x{SCAN_END:08X} ...")
        snap1 = scan_range(client, SCAN_START, SCAN_END)
        addrs_sorted = sorted(snap1.keys())

        candidates = find_candidate_triples(snap1, addrs_sorted, XY_RANGE, Z_RANGE)
        print(f"Pass 1 (static sanity filter): {len(candidates)} candidates")

        input("Have ALL players hold still, then press Enter to take a baseline snapshot...")
        base = scan_range(client, SCAN_START, SCAN_END)

        input("Now have the OTHER player (whoever you're tracking) move around for a couple seconds, then press Enter...")
        moved = scan_range(client, SCAN_START, SCAN_END)

        survivors = []
        for addr in candidates:
            bx, by, bz = (to_float(base[addr]), to_float(base[addr + 4]), to_float(base[addr + 8]))
            mx, my, mz = (to_float(moved[addr]), to_float(moved[addr + 4]), to_float(moved[addr + 8]))
            if (bx, by, bz) != (mx, my, mz):
                # changed - keep it, but sanity check the new values too
                if is_sane(mx, *XY_RANGE) and is_sane(my, *XY_RANGE) and is_sane(mz, *Z_RANGE):
                    survivors.append((addr, (bx, by, bz), (mx, my, mz)))

        print(f"\nPass 2 (changed after other player moved): {len(survivors)} candidates\n")
        for addr, before, after in survivors:
            print(f"0x{addr:08X}: before={before}  after={after}")

        if len(survivors) > 20:
            print("\nStill a lot of candidates - repeat this script (or add another")
            print("round of hold-still/move filtering) to narrow further.")

    finally:
        client.close()


if __name__ == "__main__":
    main()
