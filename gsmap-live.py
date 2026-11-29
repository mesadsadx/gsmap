#!/usr/bin/env python3
"""
gsmap-live.py — read-only живой ридер мира Genshin 7.2.0.

Пишет web/player.json и web/markers.json для радара/карты.
Только чтение /proc/<pid>/mem. Никаких записей в игру, инъекций, хуков.

Подтверждённая цепочка (дизасм ManagerController..cctor 0x7153CF0):
    arena            = u64(base + 0x586B480)
    _inLevelManagers = u64(arena + 0x6DA0)      List<InLevelManager>
    entity-manager   = элемент списка с именем класса LFEMMJADHPE
    player_entity    = u64(mgr + 0x78)
    entity_list      = u64(mgr + 0x188)          List<GCGEJOPPGAE>
    entity.pos       = +0x354 (Vector3)
    entity.rot       = +0x430 (Quaternion, PEBCNOEKHKP)
    entity.configID  = +0x48C (uint)  (HIFGCDAPPNG getter 0x8DA5F60)

Классификация по configID:
    1xxxxxxx — аватары/персонажи
    2xxxxxxx — монстры
    5xxxxxxx, 7xxxxxxx — гаджеты/сундуки
    8xxxxxxx, 9xxxxxxx — спец/аватар-прокси
    прочее (4xxx) — NPC

    python3 gsmap-live.py --once
    python3 gsmap-live.py --loop --interval 0.2
"""
import argparse, json, math, os, struct, sys, time

ARENA_SLOT       = 0x586B480
OFF_INLEVEL      = 0x6DA0
LIST_ITEMS       = 0x10
LIST_SIZE        = 0x18
ARR_DATA         = 0x20
KLASS_NAME       = 0x88
MGR_NAME         = "LFEMMJADHPE"
OFF_PLAYER       = 0x78
OFF_ENTITIES     = 0x188
ENT_POS          = 0x354
ENT_ROT          = 0x430
ENT_CONFIGID     = 0x48C

HERE = os.path.dirname(os.path.abspath(__file__))
WEB  = os.path.join(HERE, "web")


def find_pid():
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            comm = open(f"/proc/{p}/comm").read().strip()
        except OSError:
            continue
        if "GenshinImpact" in comm:
            return int(p)
    # fallback: exe path (wine preloader won't match, but native might)
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            exe = os.readlink(f"/proc/{p}/exe")
        except OSError:
            continue
        if "GenshinImpact" in exe:
            return int(p)
    return None


class Mem:
    def __init__(self, pid):
        self.pid = pid
        self.f = open(f"/proc/{pid}/mem", "rb", buffering=0)
        self.base = self._base()

    def _base(self):
        for ln in open(f"/proc/{self.pid}/maps"):
            if "GenshinImpact.exe" in ln:
                return int(ln.split("-")[0], 16)
        raise RuntimeError("GenshinImpact.exe не найден в maps")

    def rd(self, addr, n):
        if not addr or addr < 0x10000:
            return b""
        try:
            self.f.seek(addr)
            return self.f.read(n)
        except (OSError, ValueError):
            return b""

    def u64(self, a):
        b = self.rd(a, 8)
        return struct.unpack("<Q", b)[0] if len(b) == 8 else None

    def u32(self, a):
        b = self.rd(a, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else None

    def i32(self, a):
        b = self.rd(a, 4)
        return struct.unpack("<i", b)[0] if len(b) == 4 else None

    def f3(self, a):
        b = self.rd(a, 12)
        return struct.unpack("<fff", b) if len(b) == 12 else None

    def f4(self, a):
        b = self.rd(a, 16)
        return struct.unpack("<ffff", b) if len(b) == 16 else None

    def cstr(self, a, n=96):
        if not a:
            return None
        b = self.rd(a, n)
        z = b.find(b"\0")
        if z >= 0:
            b = b[:z]
        if not b:
            return None
        try:
            s = b.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return s if s and all(32 <= ord(c) < 127 for c in s) else None

    def klass_name(self, obj):
        k = self.u64(obj)
        return self.cstr(self.u64(k + KLASS_NAME)) if k else None

    def list_of(self, lst):
        items = self.u64(lst + LIST_ITEMS)
        size = self.i32(lst + LIST_SIZE)
        if not items or size is None or size < 0 or size > 100000:
            return []
        out = []
        for i in range(size):
            e = self.u64(items + ARR_DATA + i * 8)
            if e:
                out.append(e)
        return out


def classify(cid):
    if not cid:
        return "other", "#8b97a5"
    r = cid // 10_000_000
    if r == 1:
        return "avatar", "#59d0ff"
    if r == 2:
        return "monster", "#ff5a5a"
    if r in (5, 7):
        return "gadget", "#ffd24a"
    if r in (8, 9):
        return "special", "#b58bff"
    return "npc", "#6ee787"


def yaw_from_quat(q):
    if not q or not all(math.isfinite(v) for v in q):
        return None
    x, y, z, w = q
    # Unity: yaw about +Y
    return math.degrees(math.atan2(2.0 * (w * y + x * z),
                                   1.0 - 2.0 * (y * y + z * z)))


def valid_pos(p):
    """Reject unreadable/corrupt vectors, not stationary players."""
    return p is not None and all(math.isfinite(v) and abs(v) < 1_000_000 for v in p)


def read_world(m):
    arena = m.u64(m.base + ARENA_SLOT)
    if not arena:
        return None
    mgrs = m.list_of(m.u64(arena + OFF_INLEVEL))
    ent_mgr = None
    for g in mgrs:
        if m.klass_name(g) == MGR_NAME:
            ent_mgr = g
            break
    if not ent_mgr:
        return None

    p_ent = m.u64(ent_mgr + OFF_PLAYER)
    player = None
    if p_ent:
        p = m.f3(p_ent + ENT_POS)
        q = m.f4(p_ent + ENT_ROT)
        if valid_pos(p):
            player = {
                "wx": round(p[0], 2),
                "wy": round(p[1], 2),
                "wz": round(p[2], 2),
                "yaw": round(yaw_from_quat(q), 1) if yaw_from_quat(q) is not None else None,
            }

    ents = m.list_of(m.u64(ent_mgr + OFF_ENTITIES))
    markers = []
    for e in ents:
        if e == p_ent:
            continue
        p = m.f3(e + ENT_POS)
        cid = m.u32(e + ENT_CONFIGID)
        if not valid_pos(p) or not cid:
            continue
        if abs(p[0]) < 0.01 and abs(p[1]) < 0.01 and abs(p[2]) < 0.01:
            continue
        if p[1] < -500.0:
            continue
        typ, color = classify(cid)
        markers.append({
            "wx": round(p[0], 2),
            "wy": round(p[1], 2),
            "wz": round(p[2], 2),
            "configID": cid,
            "type": typ,
            "color": color,
        })
    return {"player": player, "markers": markers}


def write_json(name, obj):
    os.makedirs(WEB, exist_ok=True)
    tmp = os.path.join(WEB, "." + name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, os.path.join(WEB, name))


def now_ms():
    return int(time.time() * 1000)


def write_heartbeat(status):
    write_json("player.json", {"wx": None, "wy": None, "wz": None, "yaw": None,
                               "ts": now_ms(), "status": status})
    write_json("markers.json", {"ts": now_ms(), "markers": []})


def open_game(prefer=None):
    """Открыть mem текущей игры. prefer пробуем первым, иначе авто-поиск."""
    pids = []
    if prefer:
        pids.append(prefer)
    fp = find_pid()
    if fp and fp not in pids:
        pids.append(fp)
    for pid in pids:
        if not os.path.isdir(f"/proc/{pid}"):
            continue
        try:
            return Mem(pid), pid
        except Exception:
            continue
    return None, None


def tick(m):
    w = read_world(m)
    ts = now_ms()
    if not w:
        write_json("player.json", {"wx": None, "wy": None, "wz": None, "yaw": None, "ts": ts,
                                   "status": "no_world"})
        write_json("markers.json", {"ts": ts, "markers": []})
        return False
    p = w["player"]
    write_json("player.json", {
        "wx": p["wx"] if p else None,
        "wy": p["wy"] if p else None,
        "wz": p["wz"] if p else None,
        "yaw": p["yaw"] if p else None,
        "ts": ts,
        "status": "ok" if p else "no_player",
    })
    write_json("markers.json", {"ts": ts, "markers": w["markers"]})
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, help="PID игры; при потере процесса — авто-поиск")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=float, default=0.2)
    a = ap.parse_args()

    m, pid = open_game(a.pid)
    if a.once or not a.loop:
        if not m:
            write_heartbeat("offline")
            print("offline: GenshinImpact не запущен")
            return
        print(f"pid={pid} base=0x{m.base:x}")
        ok = tick(m)
        print("tick:", "ok" if ok else "no world")
        return

    if m:
        print(f"pid={pid} base=0x{m.base:x}")
    print(f"loop every {a.interval:.2f}s -> {WEB}/player.json, markers.json")

    while True:
        if m is None:
            m, pid = open_game(None)
            if m is None:
                write_heartbeat("offline")
                time.sleep(max(1.0, a.interval))
                continue
            print(f"pid={pid} base=0x{m.base:x}")

        try:
            tick(m)
        except (FileNotFoundError, ProcessLookupError):
            print("процесс потерян, переоткрываю", file=sys.stderr)
            try:
                m.f.close()
            except Exception:
                pass
            m = None
            continue
        except OSError as e:
            # битая/невалидная страница при живом процессе — пропускаем тик
            if not os.path.isdir(f"/proc/{pid}"):
                print("процесс перезапустился, переоткрываю", file=sys.stderr)
                try:
                    m.f.close()
                except Exception:
                    pass
                m = None
                continue
            print("read error:", e, file=sys.stderr)
        except Exception as e:
            print("tick error:", e, file=sys.stderr)
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
