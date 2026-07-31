"""
Connection layer for talking to a live PCSX2 instance from a standalone
Python script (i.e. NOT through the pcsx2-mcp-server / Claude Code MCP
tools, which only exist inside an agent session).

Two backends, tried in this order by `connect_auto()`:

  1. PINE  (TCP 28011) - PCSX2's built-in IPC interface. Lightweight,
     documented in CLAUDE.md, and (when it works) never pauses the
     emulator. Protocol confirmed against the pcsx2-mcp-server's own
     TypeScript source (`pine-client.js`, which itself cites
     `pcsx2/pcsx2/PINE.cpp`):
         Request:  [4-byte LE size, INCLUDES these 4 bytes][opcode byte][addr u32 LE][value, writes only]
         Response: [4-byte LE size][1-byte result: 0x00=OK, 0xFF=FAIL][data...]
     Opcodes 0-7 = Read8/16/32/64, Write8/16/32/64 (matches CLAUDE.md).

  2. DebugServer (TCP 21512) - a custom newline-delimited-JSON protocol
     inside PCSX2 itself. This is what the pcsx2-mcp-server's own
     `mcp__pcsx2__*` tools use, and it has been the *reliable* backend
     across every session so far. Protocol reverse-engineered by reading
     `debug-server-client.js` (found locally under the pcsx2-mcp-server
     install, see below) - not documented in CLAUDE.md, so this client
     is new.
         Request:  {"cmd": "...", ...}\\n
         Response: {"ok": true/false, ...}\\n
     Only the handful of commands this project needs are implemented
     (read_memory, status) - see DebugServerClient.

PINE root-cause note (2026-07-30 session): PINE's TCP port (28011) DOES
accept connections - confirmed both with a brand-new, isolated raw
`socket.connect()` (nothing to do with this file's code) and via
`netstat`, which also showed the PCSX2.ini setting is correctly
`EnablePINE = true` on both local installs. But NO command ever gets a
reply - not even MsgVersion on a fresh connection with a 15s timeout.
`mcp__pcsx2__pcsx2_status` confirms the same thing from a totally
independent client (the running MCP server): "Pine IPC: not connected".
`netstat -ano` showed 6+ long-lived ESTABLISHED sockets on port 28011
already owned by the MCP server's node.js process, accumulated because
its `PineClient.connect()` never calls `disconnect()` between tool
calls, plus a couple of CLOSE_WAIT/FIN_WAIT_2 entries from earlier
manual probes - all against one continuously-running PCSX2 process
(uptime spanned this and at least 2 prior sessions per memory.md, never
restarted). Best available diagnosis: PCSX2's PINE IPC thread is wedged
- most likely deadlocked or stuck servicing a stale/abandoned connection
- and does not recover for ANY client, new or old, without restarting
PCSX2 itself. Restarting PCSX2 was NOT attempted this session (it would
invalidate the live calibration addresses this task depends on), so
this is a diagnosis, not a fix. Next session: if PINE is still needed,
restart PCSX2 first and see if it comes back clean; if it wedges again
after a while, the node MCP server leaking connections is the prime
suspect and should be fixed there (always disconnect() after each
Pine-backed tool call, or keep a single persistent connection instead of
opening a new one per call).

Because of the above, `connect_auto()` tries PINE with a short timeout
and silently falls back to DebugServer - which is confirmed working.
"""
import json
import math
import os
import socket
import struct
import sys
import time

# ============================================================
# PINE (port 28011)
# ============================================================

OP_READ8 = 0
OP_READ16 = 1
OP_READ32 = 2
OP_READ64 = 3
OP_WRITE8 = 4
OP_WRITE16 = 5
OP_WRITE32 = 6
OP_WRITE64 = 7
OP_VERSION = 8
OP_STATUS = 15

MAX_COMMANDS_PER_BATCH = 40000  # keeps well under PINE's message size limits


class PineClient:
    """Raw PINE client. Connects eagerly; raises on failure."""

    def __init__(self, host="127.0.0.1", port=28011, timeout=2.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = self._connect()

    def _connect(self):
        if sys.platform.startswith("win"):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            s.connect((self.host, self.port))
            return s
        else:
            runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
            path = os.path.join(runtime_dir, "pcsx2.sock")
            if self.port != 28011:
                path += f".{self.port}"
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            s.connect(path)
            return s

    def _send(self, body: bytes) -> bytes:
        msg = struct.pack("<I", len(body) + 4) + body
        self.sock.sendall(msg)
        length_bytes = self._recv_exact(4)
        reply_len = struct.unpack("<I", length_bytes)[0]
        rest = self._recv_exact(reply_len - 4)
        status = rest[0]
        if status != 0:
            raise RuntimeError(f"PINE command failed, status=0x{status:02x} (bad address or no VM running)")
        return rest[1:]

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("PINE socket closed unexpectedly")
            buf += chunk
        return buf

    def probe(self):
        """Cheap liveness check - MsgVersion, no address needed. Raises on failure/timeout."""
        return self._send(bytes([OP_VERSION]))

    def read8(self, addr: int) -> int:
        return self._send(bytes([OP_READ8]) + struct.pack("<I", addr))[0]

    def read16(self, addr: int) -> int:
        r = self._send(bytes([OP_READ16]) + struct.pack("<I", addr))
        return struct.unpack("<H", r[:2])[0]

    def read32(self, addr: int) -> int:
        r = self._send(bytes([OP_READ32]) + struct.pack("<I", addr))
        return struct.unpack("<I", r[:4])[0]

    def read_bytes(self, addr: int, length: int) -> bytes:
        """No native 'read N bytes' opcode in PINE - build it from read32/read8."""
        out = bytearray()
        a = addr
        remaining = length
        while remaining >= 4:
            out += struct.pack("<I", self.read32(a))
            a += 4
            remaining -= 4
        while remaining > 0:
            out += bytes([self.read8(a)])
            a += 1
            remaining -= 1
        return bytes(out)

    def batch_read32(self, addresses):
        """Read many 32-bit values in as few round trips as possible (PINE
        supports multiple commands per message - CLAUDE.md/PINE.cpp)."""
        results = []
        for i in range(0, len(addresses), MAX_COMMANDS_PER_BATCH):
            chunk = addresses[i:i + MAX_COMMANDS_PER_BATCH]
            body = b"".join(bytes([OP_READ32]) + struct.pack("<I", a) for a in chunk)
            reply = self._send(body)
            for j in range(len(chunk)):
                results.append(struct.unpack("<I", reply[j * 4:j * 4 + 4])[0])
        return results

    def write32(self, addr: int, value: int):
        self._send(bytes([OP_WRITE32]) + struct.pack("<I", addr) + struct.pack("<I", value))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ============================================================
# DebugServer (port 21512) - newline-delimited JSON
# ============================================================

class DebugServerClient:
    """
    Minimal Python client for PCSX2's DebugServer, reverse engineered from
    `debug-server-client.js` inside the locally-installed pcsx2-mcp-server
    (C:\\Users\\stewa\\Downloads\\PCSX2-MCP-v1.0.0-win64\\...\\dist\\).
    Only implements what this project needs: read_memory + status.
    The full protocol supports much more (registers, breakpoints,
    disassembly, watchpoints, stepping) - see that file for the rest if
    ever needed here.
    """

    def __init__(self, host="127.0.0.1", port=21512, timeout=5.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect((host, port))
        self._buf = ""

    def _send(self, cmd: dict) -> dict:
        self.sock.sendall((json.dumps(cmd) + "\n").encode("utf-8"))
        while "\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("DebugServer socket closed unexpectedly")
            self._buf += chunk.decode("utf-8", errors="replace")
        line, self._buf = self._buf.split("\n", 1)
        resp = json.loads(line)
        if not resp.get("ok", False):
            raise RuntimeError(f"DebugServer error: {resp.get('error')}")
        return resp

    def status(self, cpu="ee") -> dict:
        return self._send({"cmd": "status", "cpu": cpu})["data"]

    def read_bytes(self, addr: int, length: int, cpu="ee") -> bytes:
        resp = self._send({"cmd": "read_memory", "cpu": cpu, "address": f"0x{addr:x}", "length": length})
        return bytes.fromhex(resp["hex"])

    def read8(self, addr: int) -> int:
        return self.read_bytes(addr, 1)[0]

    def read16(self, addr: int) -> int:
        return struct.unpack("<H", self.read_bytes(addr, 2))[0]

    def read32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_bytes(addr, 4))[0]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ============================================================
# Unified reader - same interface regardless of backend
# ============================================================

class MemoryReader:
    """Wraps whichever backend connected and exposes one simple interface."""

    def __init__(self, backend, backend_name):
        self._backend = backend
        self.backend_name = backend_name  # "pine" | "debugserver"

    def read_bytes(self, addr: int, length: int) -> bytes:
        return self._backend.read_bytes(addr, length)

    def read_u8(self, addr: int) -> int:
        return self._backend.read8(addr)

    def read_u16(self, addr: int) -> int:
        return self._backend.read16(addr)

    def read_u32(self, addr: int) -> int:
        return self._backend.read32(addr)

    def read_i32(self, addr: int) -> int:
        v = self._backend.read32(addr)
        return v - 0x100000000 if v >= 0x80000000 else v

    def read_f32(self, addr: int) -> float:
        return struct.unpack("<f", struct.pack("<I", self._backend.read32(addr)))[0]

    def read_f32_vec(self, addr: int, n: int):
        raw = self.read_bytes(addr, n * 4)
        return struct.unpack(f"<{n}f", raw)

    def write_f32(self, addr: int, value: float):
        """PINE-only (DebugServerClient exposes no write path at all) - raises
        NotImplementedError on the DebugServer backend rather than silently
        doing nothing. Added 2026-07-31 to test whether writing a live
        entity's position actually sticks or gets overwritten by the next
        network sync - see memory.md for why that distinction matters before
        trusting this for anything beyond a one-off experiment."""
        if not hasattr(self._backend, "write32"):
            raise NotImplementedError(
                f"{self.backend_name} backend does not support writes (PINE only)")
        packed = struct.unpack("<I", struct.pack("<f", value))[0]
        self._backend.write32(addr, packed)

    def write_f32_vec(self, addr: int, values):
        for i, v in enumerate(values):
            self.write_f32(addr + i * 4, v)

    def close(self):
        self._backend.close()


def connect_auto(pine_port=28011, debug_port=21512, pine_timeout=2.0, verbose=True) -> MemoryReader:
    """
    Try PINE first (fast probe with a short timeout so a wedged server
    - see the module docstring - doesn't hang the whole script), then
    fall back to DebugServer. Raises RuntimeError if neither works.
    """
    try:
        t0 = time.time()
        pine = PineClient(port=pine_port, timeout=pine_timeout)
        pine.probe()  # MsgVersion - cheapest possible round trip
        if verbose:
            print(f"[connect_auto] PINE connected and responsive ({time.time() - t0:.2f}s)")
        return MemoryReader(pine, "pine")
    except Exception as e:
        if verbose:
            print(f"[connect_auto] PINE unavailable ({type(e).__name__}: {e}) - falling back to DebugServer")

    t0 = time.time()
    dbg = DebugServerClient(port=debug_port)
    st = dbg.status()
    if verbose:
        print(f"[connect_auto] DebugServer connected ({time.time() - t0:.2f}s), "
              f"PC={st.get('pc')} paused={st.get('paused')}")
    return MemoryReader(dbg, "debugserver")


if __name__ == "__main__":
    reader = connect_auto()
    print(f"Backend in use: {reader.backend_name}")
    # 0x00000000 is always mapped EE RAM - trivial smoke test.
    print(f"read_u32(0x00000000) = 0x{reader.read_u32(0x00000000):08x}")
    reader.close()
