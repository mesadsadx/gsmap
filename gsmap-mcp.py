#!/usr/bin/env python3
"""gsmap-mcp.py - MCP (stdio) server exposing read-only Genshin state to an LLM.

Transport: MCP over stdio, newline-delimited JSON-RPC 2.0 (protocol 2024-11-05).
Stdlib only. Reads /proc/<pid>/mem exclusively: no writes, no injection, no hooks.

Verified 7.2.0 offsets (Assembly-CSharp dump + live disassembly):
  entity position   Vector3     +0x354
  entity rotation   Quaternion  +0x36C
  entity transform  ptrs        +0x100 / +0x240
Il2CppArray : length int32 @ +0x18, reference elements start @ +0x20 (stride 8)
Il2CppString: length int32 @ +0x10, UTF-16 data @ +0x14

Tools
  get_player_position      live, works once a player pointer is configured
  get_nearby_entities      live fingerprint scan (numpy), capped
  get_character_list       il2cpp array reader; needs avatar_array_ptr + field offsets
  get_character_level      derived from get_character_list
  get_clearing_percentage  il2cpp float array reader; needs exploration_array_ptr

Run:  python3 gsmap-mcp.py                        (config: ./gsmap-mcp.config.json)
      GSMAP_CONFIG=/path/to/config.json python3 gsmap-mcp.py

Register (Claude Desktop / any MCP client):
  { "mcpServers": { "gsmap": { "command": "python3",
    "args": ["/home/metal/projects/gsmap/gsmap-mcp.py"] } } }
"""
import json
import os
import struct
import sys
import time

PROTOCOL = "2024-11-05"
SERVER_INFO = {"name": "gsmap", "version": "1.0.0"}
HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CONFIG = {
    "offsets": {"pos": "0x354", "rot": "0x36C", "tf_a": "0x100", "tf_b": "0x240"},
    "player_ptr": None,
    "player_chain": None,
    "avatar_array_ptr": None,
    "avatar_id_offset": None,
    "avatar_name_offset": None,
    "avatar_level_offset": None,
    "exploration_array_ptr": None,
    "exploration_regions": [],
}


def load_config():
    path = os.environ.get("GSMAP_CONFIG", os.path.join(HERE, "gsmap-mcp.config.json"))
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            user = json.load(fh)
        for k, v in user.items():
            if k == "offsets" and isinstance(v, dict):
                cfg["offsets"].update(v)
            else:
                cfg[k] = v
    return cfg


def hx(v, default=None):
    if v is None:
        return default
    return int(v, 0) if isinstance(v, str) else int(v)


class Game:
    """Lazy read-only view of the GenshinImpact.exe process."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.pid = None
        self.base = None
        self.fd = None
        self.err = None

    def _open(self):
        if self.fd is not None:
            return True
        if self.err:
            return False
        try:
            self.pid = self._find_pid()
            self.base = self._module_base(self.pid)
            self.fd = os.open(f"/proc/{self.pid}/mem", os.O_RDONLY)
            return True
        except Exception as exc:  # noqa: BLE001 - surface any reason to the tool
            self.err = f"{type(exc).__name__}: {exc}"
            return False

    @staticmethod
    def _find_pid():
        cands = []
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                cl = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\0", b" ")
            except OSError:
                continue
            if b"GenshinImpact.exe" in cl:
                cands.append(int(d))
        for pid in cands:
            try:
                if "GenshinImpact.exe" in open(f"/proc/{pid}/maps").read():
                    return pid
            except OSError:
                continue
        if cands:
            return cands[0]
        raise RuntimeError("GenshinImpact.exe not running")

    @staticmethod
    def _module_base(pid):
        for line in open(f"/proc/{pid}/maps"):
            if "GenshinImpact.exe" in line:
                parts = line.split()
                if len(parts) >= 3 and parts[2] == "00000000":
                    return int(parts[0].split("-")[0], 16)
        return 0x140000000

    def read(self, addr, n):
        if not self._open():
            return None
        try:
            return os.pread(self.fd, n, addr)
        except OSError:
            return None

    def u32(self, addr):
        b = self.read(addr, 4)
        return struct.unpack("<I", b)[0] if b and len(b) == 4 else None

    def i32(self, addr):
        b = self.read(addr, 4)
        return struct.unpack("<i", b)[0] if b and len(b) == 4 else None

    def u64(self, addr):
        b = self.read(addr, 8)
        return struct.unpack("<Q", b)[0] if b and len(b) == 8 else None

    def f32(self, addr):
        b = self.read(addr, 4)
        return struct.unpack("<f", b)[0] if b and len(b) == 4 else None

    def vec3(self, addr):
        b = self.read(addr, 12)
        return tuple(struct.unpack("<3f", b)) if b and len(b) == 12 else None

    def quat(self, addr):
        b = self.read(addr, 16)
        return tuple(struct.unpack("<4f", b)) if b and len(b) == 16 else None

    def il2cpp_string(self, addr):
        if not addr:
            return None
        length = self.i32(addr + 0x10)
        if length is None or length < 0 or length > 256:
            return None
        raw = self.read(addr + 0x14, length * 2)
        if not raw or len(raw) != length * 2:
            return None
        try:
            return raw.decode("utf-16-le", "replace")
        except Exception:  # noqa: BLE001
            return None

    def resolve_player(self):
        ptr = hx(self.cfg.get("player_ptr"))
        if ptr:
            return ptr
        chain = self.cfg.get("player_chain")
        if not chain:
            return None
        if not self._open():
            return None
        addr = self.base + hx(chain["rva"])
        for off in chain.get("offsets", []):
            nxt = self.u64(addr)
            if not nxt:
                return None
            addr = nxt + hx(off)
        return addr


# ---------------------------------------------------------------- providers

def player_position(game):
    ptr = game.resolve_player()
    if not ptr:
        return {"available": False,
                "reason": "player pointer not configured",
                "needs": "config.player_ptr or config.player_chain"}
    offs = game.cfg["offsets"]
    pos = game.vec3(ptr + hx(offs["pos"]))
    rot = game.quat(ptr + hx(offs["rot"]))
    if pos is None or not all(abs(v) < 1e6 for v in pos):
        return {"available": False, "reason": "unreadable position at configured pointer",
                "ptr": hex(ptr)}
    out = {"available": True, "ptr": hex(ptr),
           "pos": {"x": pos[0], "y": pos[1], "z": pos[2]}}
    if rot:
        out["rot"] = {"x": rot[0], "y": rot[1], "z": rot[2], "w": rot[3]}
    out["ts"] = time.time()
    return out


def character_list(game):
    arr = hx(game.cfg.get("avatar_array_ptr"))
    if not arr:
        return {"available": False, "reason": "avatar array pointer not resolved",
                "needs": "config.avatar_array_ptr (+ avatar_id/name/level_offset)"}
    if not game._open():
        return {"available": False, "reason": game.err or "game not open"}
    n = game.i32(arr + 0x18)
    if n is None or n < 0 or n > 4096:
        return {"available": False, "reason": "bad array length", "len": n}
    id_off = hx(game.cfg.get("avatar_id_offset"))
    name_off = hx(game.cfg.get("avatar_name_offset"))
    lvl_off = hx(game.cfg.get("avatar_level_offset"))
    chars = []
    for i in range(n):
        obj = game.u64(arr + 0x20 + 8 * i)
        if not obj:
            continue
        rec = {}
        if id_off is not None:
            rec["id"] = game.u32(obj + id_off)
        if name_off is not None:
            rec["name"] = game.il2cpp_string(game.u64(obj + name_off))
        if lvl_off is not None:
            rec["level"] = game.i32(obj + lvl_off)
        if rec:
            rec["ptr"] = hex(obj)
            chars.append(rec)
    return {"available": True, "count": len(chars), "characters": chars}


def character_level(game, character):
    res = character_list(game)
    if not res.get("available"):
        return res
    want = str(character).strip().lower()
    for rec in res["characters"]:
        if str(rec.get("id")) == want or str(rec.get("name", "")).lower() == want:
            return {"available": True, "character": rec.get("name", rec.get("id")),
                    "level": rec.get("level")}
    return {"available": False, "reason": f"character {character!r} not found"}


def clearing_percentage(game):
    arr = hx(game.cfg.get("exploration_array_ptr"))
    if not arr:
        return {"available": False, "reason": "exploration array pointer not resolved",
                "needs": "config.exploration_array_ptr (+ exploration_regions names)"}
    if not game._open():
        return {"available": False, "reason": game.err or "game not open"}
    n = game.i32(arr + 0x18)
    if n is None or n < 0 or n > 512:
        return {"available": False, "reason": "bad array length", "len": n}
    names = game.cfg.get("exploration_regions") or []
    regions = []
    for i in range(n):
        pct = game.f32(arr + 0x20 + 4 * i)
        if pct is None:
            continue
        name = names[i] if i < len(names) else f"region_{i}"
        regions.append({"region": name, "percent": round(pct, 2)})
    return {"available": True, "regions": regions}


def nearby_entities(game, radius, max_mb):
    try:
        import numpy as np
    except ImportError:
        return {"available": False, "reason": "numpy not installed (pacman -S python-numpy)"}
    if not game._open():
        return {"available": False, "reason": game.err or "game not open"}
    import bisect
    pid = game.pid
    readable, regions = [], []
    for line in open(f"/proc/{pid}/maps"):
        p = line.split()
        if len(p) < 2:
            continue
        a, b = (int(x, 16) for x in p[0].split("-"))
        path = p[5] if len(p) > 5 else ""
        if "r" in p[1]:
            readable.append((a, b))
        if "r" in p[1] and (path == "[heap]" or path == ""):
            regions.append((a, b))
    readable.sort()
    starts = [r[0] for r in readable]

    def in_read(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return i >= 0 and readable[i][0] <= addr < readable[i][1]

    cap = max_mb * 1024 * 1024
    chunk = 64 * 1024 * 1024
    regions.sort(key=lambda r: -(r[1] - r[0]))
    out, scanned = [], 0
    for a, b in regions:
        if scanned >= cap:
            break
        size = min(b - a, cap - scanned)
        off = 0
        while off < size:
            n = min(chunk, size - off)
            try:
                buf = os.pread(game.fd, n, a + off)
            except OSError:
                off += n
                continue
            if len(buf) >= 0x380 * 2:
                f = np.frombuffer(buf, dtype=np.float32)
                u = np.frombuffer(buf, dtype=np.uint64)
                M = min(len(u) - 95, (len(f) - 223) // 2)
                if M > 8:
                    K = np.arange(0, M, dtype=np.int64)
                    K = K[((a + off + 8 * K) % 16) == 0]
                    if len(K):
                        q = [f[2 * K + 219 + i] for i in range(4)]
                        norm = q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]
                        px, py, pz = f[2*K+213], f[2*K+214], f[2*K+215]
                        finite = np.isfinite(px) & np.isfinite(py) & np.isfinite(pz)
                        horiz = np.sqrt(px*px + pz*pz)
                        world = finite & (horiz > 50) & (horiz < 30000) & (py > -2000) & (py < 12000)
                        p1, p2 = u[K+32], u[K+72]
                        def plaus(p):
                            return (p >= 0x10000) & (p < 0x7fffffffffff) & ((p & 7) == 0)
                        sel = (norm > 0.9) & (norm < 1.1) & world & plaus(p1) & plaus(p2)
                        for k in K[sel].tolist():
                            if in_read(int(u[k+32])) and in_read(int(u[k+72])):
                                out.append((float(f[2*k+213]), float(f[2*k+214]), float(f[2*k+215])))
            off += n
        scanned += size
    seen, uniq = set(), []
    for x, y, z in out:
        key = (round(x, 1), round(y, 1), round(z, 1))
        if key in seen:
            continue
        seen.add(key)
        uniq.append({"x": x, "y": y, "z": z})
    if radius and uniq:
        players = player_position(game)
        if players.get("available"):
            c = players["pos"]
            uniq = [e for e in uniq
                    if (e["x"]-c["x"])**2 + (e["z"]-c["z"])**2 <= radius*radius]
    return {"available": True, "count": len(uniq), "entities": uniq}


# ---------------------------------------------------------------- MCP wiring

TOOLS = [
    {"name": "get_player_position",
     "description": "Current local player world position (x,y,z) and rotation, read from the game process.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_nearby_entities",
     "description": "Candidate world entities (positions) found by structural scan. Slow; capped by max_mb.",
     "inputSchema": {"type": "object", "properties": {
         "radius": {"type": "number", "description": "optional XZ radius filter around player"},
         "max_mb": {"type": "integer", "description": "scan budget, default 256"}},
         "additionalProperties": False}},
    {"name": "get_character_list",
     "description": "Owned characters with id/name/level (needs avatar array pointer configured).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_character_level",
     "description": "Level of one character by name or id (derived from character list).",
     "inputSchema": {"type": "object", "properties": {
         "character": {"type": "string", "description": "character name or numeric id"}},
         "required": ["character"], "additionalProperties": False}},
    {"name": "get_clearing_percentage",
     "description": "Exploration/clearing percentage per region (needs exploration array pointer configured).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
]


def call_tool(game, name, args):
    if name == "get_player_position":
        return player_position(game)
    if name == "get_nearby_entities":
        return nearby_entities(game, args.get("radius"), int(args.get("max_mb", 256)))
    if name == "get_character_list":
        return character_list(game)
    if name == "get_character_level":
        return character_level(game, args.get("character", ""))
    if name == "get_clearing_percentage":
        return clearing_percentage(game)
    return {"available": False, "reason": f"unknown tool {name}"}


def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def reply(rid, result):
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def reply_err(rid, code, msg):
    send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}})


def main():
    game = Game(load_config())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params", {}) or {}
        if method == "initialize":
            reply(rid, {"protocolVersion": PROTOCOL,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO})
        elif method in ("notifications/initialized", "initialized"):
            continue
        elif method == "ping":
            reply(rid, {})
        elif method == "tools/list":
            reply(rid, {"tools": TOOLS})
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {}) or {}
            try:
                result = call_tool(game, name, args)
                text = json.dumps(result, ensure_ascii=False, indent=2)
                reply(rid, {"content": [{"type": "text", "text": text}],
                            "isError": not bool(result.get("available", True))})
            except Exception as exc:  # noqa: BLE001
                reply(rid, {"content": [{"type": "text", "text": f"error: {exc}"}],
                            "isError": True})
        elif rid is not None:
            reply_err(rid, -32601, f"method not found: {method}")


if __name__ == "__main__":
    main()
