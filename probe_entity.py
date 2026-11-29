#!/usr/bin/env python3
"""
probe_entity.py — РАЗОВЫЙ read-only зонд для поиска оффсета configID на сущности.

Ничего не пишет в игру. Только читает /proc/<pid>/mem.

Идея: тип сущности в 7.2 не лежит полем — он синтезируется конфиг-менеджером
(см. OLIJPCCOHKP) из configID. ActorInfoData.get_configID = mov 0x28(rcx),eax
(RVA 0x42BA0), но сам ActorInfoData достаётся из менеджера *(arena+0xBB70),
а не полем сущности. Поэтому быстрее всего — один раз снять кандидатов
uint32 со всех сущностей и глазами найти тот оффсет, что совпадает с
известным configID (сундук/моб под носом).

Запуск (когда разрешишь чтение):
    python3 probe_entity.py --pid <PID>
    python3 probe_entity.py            # найдёт GenshinImpact.exe сам
    python3 probe_entity.py --max 40 --width 0x200 --start 0x300
"""
import argparse, os, re, struct, sys

ARENA_SLOT   = 0x586B480
OFF_PLAYER   = 0x33C38
OFF_LIST     = 0x34F00
ENTITY_POS   = 0x354
OFF_MANAGER  = 0xBB70
LIST_ITEMS   = 0x10
LIST_SIZE    = 0x18
ARR_LEN      = 0x18
ARR_DATA     = 0x20
# оффсеты-кандидаты из дампа (uint) — печатаем отдельно
CANDIDATE_U32 = [0x344,0x37C,0x3D4,0x3FC,0x420,0x458,0x484,0x488,0x48C,0x4C4,0x4DC]

def die(m): print("ERR:", m, file=sys.stderr); sys.exit(1)

def find_pid():
    for p in os.listdir("/proc"):
        if not p.isdigit(): continue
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
                start = int(ln.split("-")[0], 16)
                # берём первое отображение модуля (база образа)
                return start
        die("не нашёл GenshinImpact.exe в maps")
    def u64(self, addr):
        try:
            self.f.seek(addr)
            b = self.f.read(8)
            return struct.unpack("<Q", b)[0] if len(b)==8 else None
        except (OSError, ValueError):
            return None
    def u32(self, addr):
        try:
            self.f.seek(addr)
            b = self.f.read(4)
            return struct.unpack("<I", b)[0] if len(b)==4 else None
        except (OSError, ValueError):
            return None
    def f32x3(self, addr):
        try:
            self.f.seek(addr)
            b = self.f.read(12)
            return struct.unpack("<fff", b) if len(b)==12 else None
        except (OSError, ValueError):
            return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int)
    ap.add_argument("--max", type=int, default=25, help="сколько сущностей печатать")
    ap.add_argument("--start", type=lambda x:int(x,0), default=0x300)
    ap.add_argument("--width", type=lambda x:int(x,0), default=0x200)
    a = ap.parse_args()

    pid = a.pid or find_pid()
    if not pid: die("процесс GenshinImpact.exe не найден")
    m = Mem(pid)
    print(f"pid={pid} base=0x{m.base:x}")

    arena = m.u64(m.base + ARENA_SLOT)
    if not arena: die("arena == 0 (не тот base/смещение)")
    print(f"arena=0x{arena:x}")

    player = m.u64(arena + OFF_PLAYER)
    mgr    = m.u64(arena + OFF_MANAGER)
    lst    = m.u64(arena + OFF_LIST)
    print(f"player=0x{player or 0:x}  manager(+0xBB70)=0x{mgr or 0:x}  list=0x{lst or 0:x}")
    ready = m.u32(m.base + 0x57E9E6D)
    conf  = m.u64(arena + 0x19C508) if arena else 0
    if player:
        p = m.f32x3(player + ENTITY_POS)
        if p: print(f"player.pos = ({p[0]:.1f}, {p[1]:.1f}, {p[2]:.1f})")
    if not lst:
        print("\n>>> МИР НЕ ЗАГРУЖЕН в статиках арены:")
        print(f"    player=0x{player or 0:x}  list=0x0  config=0x{conf or 0:x}  ready_flag={ready}")
        print("    Это НЕ баг: класс списка сущностей ещё не инициализирован.")
        print("    Зайди в открытый мир (ходишь, видно HUD), затем запусти снова.")
        sys.exit(2)

    items = m.u64(lst + LIST_ITEMS)
    size  = m.u32(lst + LIST_SIZE)
    alen  = m.u32(items + ARR_LEN) if items else None
    print(f"list.items=0x{items or 0:x} size={size} arrLen={alen}")
    if not items: die("items == 0")

    n = min(size or 0, alen or 0, a.max)
    print(f"\n== кандидаты configID по {n} сущностям ==")
    print("(ищи значение, совпадающее с известным configID у сущности под носом)\n")
    for i in range(n):
        ent = m.u64(items + ARR_DATA + i*8)
        if not ent: continue
        pos = m.f32x3(ent + ENTITY_POS) or (0,0,0)
        # явные кандидаты из дампа
        cand = []
        for off in CANDIDATE_U32:
            v = m.u32(ent + off)
            if v is not None: cand.append(f"0x{off:X}={v}")
        # скан окна
        hits = []
        for off in range(a.start, a.start + a.width, 4):
            v = m.u32(ent + off)
            if v is None: continue
            if 0 < v < 0x4000000:
                if off not in CANDIDATE_U32:
                    hits.append(f"0x{off:X}={v}")
        print(f"[{i:02d}] ent=0x{ent:x} pos=({pos[0]:.0f},{pos[2]:.0f})")
        if cand: print("     cand:", " ".join(cand))
        if hits: print("     win :", " ".join(hits))

if __name__ == "__main__":
    main()
