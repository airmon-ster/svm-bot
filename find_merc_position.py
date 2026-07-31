"""
Locates the merc's own position struct each session by repeating the
hold-still/move differential filter until only one candidate address is
left (or a round limit is hit). Struct bases are heap-allocated and move
every match/restart (see CLAUDE.md), so this is meant to be rerun at the
start of each session rather than relying on a hardcoded address.

Make sure PINE/IPC is enabled in PCSX2 settings first.
"""
from spy_scanner import (
    PineClient,
    scan_range,
    to_float,
    is_sane,
    find_candidate_triples,
)

# --- Config: adjust to taste ---
SCAN_START = 0x00100000
SCAN_END = 0x01FFFFFF
XY_RANGE = (-10000, 10000)
Z_RANGE = (-415, -315)  # observed ground-level Z is ~-363 +/- 50
MAX_ROUNDS = 8


def narrow_round(client, addrs):
    """
    One hold-still/move round: snapshot, wait for movement, snapshot again,
    keep only addresses whose X/Y/Z changed and are still sane.
    """
    input("Hold still, then press Enter to take a baseline snapshot...")
    before = scan_range(client, SCAN_START, SCAN_END)

    input("Now move around for a couple seconds, then press Enter...")
    after = scan_range(client, SCAN_START, SCAN_END)

    survivors = []
    for addr in addrs:
        b = (to_float(before[addr]), to_float(before[addr + 4]), to_float(before[addr + 8]))
        a = (to_float(after[addr]), to_float(after[addr + 4]), to_float(after[addr + 8]))
        if b == a:
            continue
        ax, ay, az = a
        if is_sane(ax, *XY_RANGE) and is_sane(ay, *XY_RANGE) and is_sane(az, *Z_RANGE):
            survivors.append(addr)
    return survivors


def main():
    client = PineClient()
    try:
        print(f"Scanning 0x{SCAN_START:08X}-0x{SCAN_END:08X} ...")
        snap = scan_range(client, SCAN_START, SCAN_END)
        addrs_sorted = sorted(snap.keys())

        candidates = find_candidate_triples(snap, addrs_sorted, XY_RANGE, Z_RANGE)
        print(f"Pass 1 (static sanity filter): {len(candidates)} candidates")

        round_num = 1
        while len(candidates) > 1 and round_num <= MAX_ROUNDS:
            print(f"\n--- Round {round_num} ---")
            candidates = narrow_round(client, candidates)
            print(f"{len(candidates)} candidates remaining")
            round_num += 1

        print()
        if len(candidates) == 1:
            addr = candidates[0]
            print(f"Found merc position struct: X @ 0x{addr:08X}")
        elif len(candidates) == 0:
            print("No candidates left - filters may be too strict, or the merc")
            print("didn't actually move between snapshots. Rerun and try again.")
        else:
            print(f"Still {len(candidates)} candidates after {MAX_ROUNDS} rounds:")
            for addr in candidates:
                print(f"  0x{addr:08X}")
            print("Rerun this script (state resets) or add more rounds to narrow further.")
    finally:
        client.close()


if __name__ == "__main__":
    main()
