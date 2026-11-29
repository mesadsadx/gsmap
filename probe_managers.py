#!/usr/bin/env python3
"""
probe_managers.py — РАЗОВЫЙ read-only зонд по реестру менеджеров.

Открытие (подтверждено дизасмом ManagerController..cctor RVA 0x7153CF0):
    arena            = u64(base + 0x586B480)
    _globalManagers  = u64(arena + 0x6DA8)   List<GlobalManager>
    _inLevelManagers = u64(arena + 0x6DA0)   List<InLevelManager>

World-менеджер MBOOFDHNPAH : InLevelManager (дамп, строка 429168):
    +0x18  GCGEJOPPGAE          (кандидат: локальный аватар)
    +0x20  List<GCGEJOPPGAE>    (список сущностей мира)
    +0x28  GCGEJOPPGAE          (кандидат: управляемый аватар)
    +0x38  LinkedList<GCGEJOPPGAE>
    +0x40  GCGEJOPPGAE          (кандидат)

Только чтение /proc/<pid>/mem, никаких записей.

    python3 probe_managers.py              # найдёт процесс сам
    python3 probe_managers.py --pid 12345 --max 20
"""
import argparse, os, struct, sys

ARENA_SLOT        = 0x586B480
OFF_INLEVEL_MGRS  = 0x6DA0
OFF_GLOBAL_MGRS   = 0x6DA8
LIST_ITEMS        = 0x10
LIST_SIZE         = 0x18
ARR_LEN           = 0x18
ARR_DATA          = 0x20
KLASS_NAME        = 0x88
ENTITY_POS        = 0x354
ENTITY_POS2       = 0x3C8
CANDIDATE_U32     = [0x344,0x37C,0x3D4,0x3FC,0x420,0x458,0x484,0x488,0x48C,0x4C4,0x4DC]
ENTITY_STRINGS    = [0x138,0x1A8]
WORLD_MGR         = "MBOOFDHNPAH"
SINGLE_FIELDS     = [0x18,0x28,0x40]


def die(m):
    print("ERR:", m, file=sys.stderr)
    sys.exit(1)


def find_pid():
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
        self.base = self._module_base()

    def _module_base(self):
        try:
            maps = open(f"/proc/{self.pid}/maps").read().splitlines()
        except OSError as e:
            die(f"maps: {e}")
        for ln in maps:
            if "GenshinImpact.exe" in ln:
                return int(ln.split("-")[0], 16)
        die("не нашёл GenshinImpact.exe в maps")

    def rd(self, addr, n):
        if not addr or addr < 0x10000:
            return b""
        try:
            self.f.seek(addr)
            return self.f.read(n)
        except (OSError, ValueError):
            return b""

    def u64(self, addr):
        b = self.rd(addr, 8)
        return struct.unpack("<Q", b)[0] if len(b) == 8 else None

    def u32(self, addr):
        b = self.rd(addr, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else None

    def i32(self, addr):
        b = self.rd(addr, 4)
        return struct.unpack("<i", b)[0] if len(b) == 4 else None

    def f32x3(self, addr):
        b = self.rd(addr, 12)
        return struct.unpack("<fff", b) if len(b) == 12 else None

    def cstr(self, addr, maxlen=96):
        if not addr:
            return None
        b = self.rd(addr, maxlen)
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
        if not k:
            return None
        return self.cstr(self.u64(k + KLASS_NAME))


def read_list(m, lst):
    """List<T>: klass@0, items@0x10, size@0x18; items: len@0x18, data@0x20."""
    if not lst:
        return None, None
    items = m.u64(lst + LIST_ITEMS)
    size = m.i32(lst + LIST_SIZE)
    alen = m.i32(items + ARR_LEN) if items else None
    return items, (size, alen)


def dump_list(m, name, lst, resolve=True):
    if not lst:
        print(f"  {name}: <null>")
        return []
    items, sz = read_list(m, lst)
    if not items or sz is None:
        print(f"  {name}: list@0x{lst:x} items=0x{(items or 0):x} size={sz}")
        return []
    size, alen = sz
    n = min(x for x in (size or 0, alen or 0) if x is not None) if (size or alen) else 0
    print(f"  {name}: list@0x{lst:x} size={size} arrLen={alen}")
    out = []
    for i in range(max(0, n)):
        e = m.u64(items + ARR_DATA + i * 8)
        if not e:
            continue
        out.append(e)
        if resolve:
            kn = m.klass_name(e) or "?"
            print(f"    [{i:03d}] 0x{e:x}  {kn}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int)
    ap.add_argument("--max", type=int, default=15)
    ap.add_argument("--all", action="store_true", help="печатать все элементы списка сущностей")
    a = ap.parse_args()

    pid = a.pid or find_pid()
    if not pid:
        die("процесс GenshinImpact.exe не найден — запусти игру")
    m = Mem(pid)
    print(f"pid={pid} base=0x{m.base:x}")

    arena = m.u64(m.base + ARENA_SLOT)
    if not arena:
        die("arena == 0")
    print(f"arena=0x{arena:x}")

    inl = m.u64(arena + OFF_INLEVEL_MGRS)
    glob = m.u64(arena + OFF_GLOBAL_MGRS)
    print(f"_inLevelManagers=0x{(inl or 0):x}  _globalManagers=0x{(glob or 0):x}\n")

    print("== InLevelManager registry ==")
    inl_objs = dump_list(m, "_inLevelManagers", inl)
    print("\n== GlobalManager registry ==")
    glob_objs = dump_list(m, "_globalManagers", glob)

    world = None
    for e in inl_objs:
        if m.klass_name(e) == WORLD_MGR:
            world = e
            break
    print(f"\n== world manager ({WORLD_MGR}) ==")
    if not world:
        print("  не найден среди InLevelManager — мир ещё не загружен?")
        sys.exit(2)
    print(f"  world_mgr=0x{world:x}")

    print("\n  singles (кандидаты в локального игрока):")
    singles = {}
    for off in SINGLE_FIELDS:
        ent = m.u64(world + off)
        singles[off] = ent
        if not ent:
            print(f"    +0x{off:X}: <null>")
            continue
        pos = m.f32x3(ent + ENTITY_POS)
        kn = m.klass_name(ent) or "?"
        print(f"    +0x{off:X}: ent=0x{ent:x} klass={kn} pos="
              + (f"({pos[0]:.1f},{pos[1]:.1f},{pos[2]:.1f})" if pos else "nan"))

    lst = m.u64(world + 0x20)
    print("\n  entity list (+0x20):")
    ents = dump_list(m, "entities", lst, resolve=False)
    print(f"  total entities: {len(ents)}")

    n = len(ents) if a.all else min(len(ents), a.max)
    print(f"\n== первые {n} сущностей ==")
    for i, ent in enumerate(ents[:n]):
        pos = m.f32x3(ent + ENTITY_POS)
        kn = m.klass_name(ent) or "?"
        strs = []
        for off in ENTITY_STRINGS:
            s = m.cstr(m.u64(ent + off))
            if s:
                strs.append(f"+0x{off:X}={s!r}")
        cand = []
        for off in CANDIDATE_U32:
            v = m.u32(ent + off)
            if v:
                cand.append(f"0x{off:X}={v}")
        line = f"[{i:03d}] 0x{ent:x} {kn:16} pos="
        line += f"({pos[0]:.1f},{pos[1]:.1f},{pos[2]:.1f})" if pos else "nan"
        print(line)
        if strs:
            print("      str:", " ".join(strs))
        if cand:
            print("      id :", " ".join(cand))


if __name__ == "__main__":
    main()
