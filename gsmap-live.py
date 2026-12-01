#!/usr/bin/env python3
"""
gsmap-live.py — read-only живой ридер мира Genshin 7.2.0.

Пишет web/player.json и web/markers.json для радара/карты.
Только чтение /proc/<pid>/mem. Никаких записей в игру, инъекций, хуков.

Подтверждённая цепочка (дизасм ManagerController..cctor 0x7153CF0):
    arena            = u64(base + 0x586B480)
    _inLevelManagers = u64(arena + 0x6DA0)      List<InLevelManager>
    entity-manager   = элемент списка с именем класса LFEMMJADHPE
    entity_list      = u64(mgr + 0x188)          List<GCGEJOPPGAE>
    entity.pos       = +0x354 (Vector3)
    entity.rot       = +0x430 (Quaternion, PEBCNOEKHKP)
    entity.configID  = +0x48C (uint)  (HIFGCDAPPNG getter 0x8DA5F60)

Позиция игрока (подтверждена на движении 2026-11-29, 57 ед. хода):
    player-anchor    = один из классов-близнецов (ALBPNDBDGPM / KFINCLCDAJA) + 0x200
                       Vector3, мировая точка персонажа. Какой именно — решается на
                       месте: второй в этом слоте пишет нули (в 7.2.0 это ALBPNDBDGPM).
    camera           = тот же класс + 0x20C == LFEMMJADHPE + 0x2D4, на ~5 ед. позади

    mgr+0x78 (IEICPOPOLNE, cid=90000006) — НЕ игрок: парковочная заглушка
    в фиксированной точке. Из ридера убран совсем.

    Пока открыта карта/инвентарь, мир не симулируется: якорь пишет (0,0,0),
    время мира стоит. Ридер держит последнюю валидную точку (source="hold"),
    чтобы маркер не прыгал на заглушку и не пропадал.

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
OFF_ENTITIES     = 0x188
ENT_POS          = 0x354
ENT_ROT          = 0x430
ENT_CONFIGID     = 0x48C

# Живой якорь персонажа. Слоты +0x200/+0x20C держит один из двух классов-близнецов,
# и после патча движка они меняются местами: до 7.2.0 позицию отдавал ALBPNDBDGPM,
# в 7.2.0 — KFINCLCDAJA, а ALBPNDBDGPM пишет нули. Поэтому класс не зашит: читаем
# оба и берём тот, у которого валидная мировая точка и живая камера.
ANCHOR_CLASSES   = ("ALBPNDBDGPM", "KFINCLCDAJA")
ANCHOR_OFF       = 0x200
ANCHOR_CAM       = 0x20C
CAM_MGR          = MGR_NAME      # второй, независимый источник камеры
CAM_OFF          = 0x2D4
CAM_IDEAL        = 4.75          # типичный вынос камеры от персонажа, ед.
CAM_MIN          = 0.5           # ближе — фокус сел на персонажа, угол мусорный
CAM_MAX          = 60.0
WORLD_MAX_XZ     = 40000.0       # Тейват ~ ±10к; дальше — это уже мусор в памяти
WORLD_MAX_Y      = 10000.0
HOLD_MAX_AGE_S   = 600.0         # дольше — точка с диска уже не «последняя живая»

# Аватары на парковочной точке (cid 1xxxxxxx) висят в 1000 ед. от персонажа и дают
# фантомные метки. Живые аватары всегда рядом — режем по дистанции.
AVATAR_MAX_DIST  = 500.0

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
    if not q:
        return None
    x, y, z, w = q
    # Unity: yaw about +Y
    return math.degrees(math.atan2(2.0 * (w * y + x * z),
                                   1.0 - 2.0 * (y * y + z * z)))


# Курс. Когда якорь живой — берём направление персонаж -> фокус камеры:
# точка +0x20C стоит ПЕРЕД персонажем по линии взгляда (проверено на движении:
# направление шага совпадает с ней, а не с обратным вектором). Вектор
# (фокус - персонаж) и есть куда смотрит камера. Не зависит от того, идёт
# персонаж или стоит. Если фокус недоступен — по смещению между тиками.
# Знак меняется только здесь: экранный вектор строится из этого yaw как есть.
_HOLD = {"pos": None, "yaw": None}


def yaw_from_camera(p, c):
    if not p or not c:
        return None
    dx = c[0] - p[0]
    dz = c[2] - p[2]
    if dx * dx + dz * dz < 0.25:      # фокус сел на персонажа — угол мусорный
        return None
    return math.degrees(math.atan2(dx, dz))


def yaw_from_delta(prev, cur):
    if not prev or not cur:
        return None
    dx = cur[0] - prev[0]
    dz = cur[2] - prev[2]
    if dx * dx + dz * dz < 0.04:      # мёртвая зона 0.2 ед.
        return _HOLD["yaw"]
    return math.degrees(math.atan2(dx, dz))


def is_zero(v):
    return not v or (abs(v[0]) < 1e-3 and abs(v[1]) < 1e-3 and abs(v[2]) < 1e-3)


def valid_world(p):
    """Точка похожа на мировую, а не на мусор из нулей/денормалей."""
    if not p:
        return False
    for v in p:
        if v != v or math.isinf(v):
            return False
    if abs(p[0]) > WORLD_MAX_XZ or abs(p[2]) > WORLD_MAX_XZ:
        return False
    if abs(p[1]) > WORLD_MAX_Y:
        return False
    return not is_zero(p)


def cam_dist(p, c):
    if not valid_world(c):
        return None
    return math.sqrt((c[0] - p[0]) ** 2 + (c[1] - p[1]) ** 2 + (c[2] - p[2]) ** 2)


def pick_anchor(m, by_name):
    """Позиция и фокус камеры из первого класса, который их реально держит.

    Кандидат принимается, только если точка валидна. Из нескольких — тот, у
    которого камера на разумном выносе: у мёртвого класса в +0x20C лежит мусор.
    Возвращает (pos, cam, klass); (None, None, None), если живого якоря нет.
    """
    best = None          # (score, p, c, cls) — камера в допуске
    blind = None         # точка без внятной камеры
    for cls in ANCHOR_CLASSES:
        g = by_name.get(cls)
        if not g:
            continue
        p = m.f3(g + ANCHOR_OFF)
        if not valid_world(p):
            continue
        c = m.f3(g + ANCHOR_CAM)
        d = cam_dist(p, c)
        if d is not None and CAM_MIN <= d <= CAM_MAX:
            score = abs(d - CAM_IDEAL)
            if best is None or score < best[0]:
                best = (score, p, c, cls)
        elif blind is None:
            blind = (p, c, cls)

    if best:
        return best[1], best[2], best[3]
    if blind:
        p, c, cls = blind
        ent = by_name.get(CAM_MGR)          # камера есть и у entity-менеджера
        if ent:
            alt = m.f3(ent + CAM_OFF)
            if cam_dist(p, alt) is not None:
                c = alt
        return p, c, cls
    return None, None, None


def read_world(m, want_markers=True):
    arena = m.u64(m.base + ARENA_SLOT)
    if not arena:
        return None
    mgrs = m.list_of(m.u64(arena + OFF_INLEVEL))
    by_name = {}
    for g in mgrs:
        by_name.setdefault(m.klass_name(g), g)   # первый и единственный на класс
    ent_mgr = by_name.get(MGR_NAME)
    if not ent_mgr:
        return None

    p, cam, anchor_cls = pick_anchor(m, by_name)
    source = None

    if p:
        yaw = yaw_from_camera(p, cam)
        if yaw is None:
            yaw = yaw_from_delta(_HOLD["pos"], p)
        _HOLD["pos"] = p
        _HOLD["yaw"] = yaw
        source = "anchor"
    elif _HOLD["pos"]:
        # мир на паузе (открыта карта/инвентарь): якорь обнулён движком.
        # Держим последнюю живую точку, чтобы маркер не уезжал на заглушку.
        p = _HOLD["pos"]
        yaw = _HOLD["yaw"]
        source = "hold"
    elif not is_zero(cam):
        # холодный старт при паузе: якорь ещё не заполнен, но камера живая.
        # Она висит в 4.75 ед. позади — на карте это доли пикселя.
        p = cam
        yaw = None
        source = "camera"
    else:
        yaw = None

    player = None
    if p:
        player = {
            "wx": round(p[0], 2),
            "wy": round(p[1], 2),
            "wz": round(p[2], 2),
            "yaw": round(yaw, 1) if yaw is not None else None,
            "source": source,
        }

    # На 120 Гц ходить по списку сущностей незачем: маркеры меняются медленно.
    if not want_markers:
        return {"player": player, "markers": None}

    ents = m.list_of(m.u64(ent_mgr + OFF_ENTITIES))
    markers = []
    for e in ents:
        q = m.f3(e + ENT_POS)
        cid = m.u32(e + ENT_CONFIGID)
        if not q or not cid:
            continue
        if is_zero(q) or q[1] < -500.0:
            continue
        typ, color = classify(cid)
        if (typ == "avatar" and p
                and math.dist(q, p) > AVATAR_MAX_DIST):
            continue
        markers.append({
            "wx": round(q[0], 2),
            "wy": round(q[1], 2),
            "wz": round(q[2], 2),
            "configID": cid,
            # eid — адрес объекта в памяти. Пока сущность жива, он не меняется,
            # поэтому фронт отличает «тот же сундук стоит» от «рядом другой gadget».
            "eid": e,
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


def seed_hold():
    """Подхватить последнюю живую точку с диска: если ридер перезапустили, пока
    мир на паузе, якорь ещё нулевой и без этого маркер пропал бы до первого шага."""
    try:
        with open(os.path.join(WEB, "player.json"), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return
    if d.get("status") != "ok" or d.get("wx") is None or d.get("wz") is None:
        return
    if d.get("source") not in ("anchor", "hold"):
        return
    ts = d.get("ts")
    # Протухшую точку не подхватываем: ридер мог стоять сутками, и «последняя
    # живая» утащила бы маркер туда, где персонаж был позавчера.
    if isinstance(ts, (int, float)) and now_ms() - ts > HOLD_MAX_AGE_S * 1000.0:
        return
    _HOLD["pos"] = (float(d["wx"]), float(d.get("wy") or 0.0), float(d["wz"]))
    if isinstance(d.get("yaw"), (int, float)):
        _HOLD["yaw"] = float(d["yaw"])


def now_ms():
    return int(time.time() * 1000)


def write_heartbeat(status):
    write_json("player.json", {"wx": None, "wy": None, "wz": None, "yaw": None,
                               "ts": now_ms(), "status": status})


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


def tick(m, want_markers=True):
    w = read_world(m, want_markers)
    ts = now_ms()
    if not w:
        write_json("player.json", {"wx": None, "wz": None, "yaw": None, "ts": ts,
                                   "status": "no_world"})
        return False
    p = w["player"]
    write_json("player.json", {
        "wx": p["wx"] if p else None,
        "wy": p["wy"] if p else None,
        "wz": p["wz"] if p else None,
        "yaw": p["yaw"] if p else None,
        "ts": ts,
        "status": "ok" if p else "no_player",
        "source": p["source"] if p else None,
    })
    if w["markers"] is not None:
        write_json("markers.json", {"ts": ts, "markers": w["markers"]})
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, help="PID игры; при потере процесса — авто-поиск")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=float, default=0.1,
                    help="интервал опроса позиции в секундах (0.0083 = 120 Гц)")
    ap.add_argument("--markers-every", type=int, default=0,
                    help="писать markers.json каждый N-й тик (0 = в каждом; "
                         "при 120 Гц ставьте 8…15)")
    a = ap.parse_args()

    m, pid = open_game(a.pid)
    seed_hold()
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
    every = max(1, a.markers_every or 1)
    print(f"loop every {a.interval:.4f}s ({1.0 / max(a.interval, 1e-9):.0f} Гц) -> "
          f"{WEB}/player.json"
          + (f", markers.json каждый {every}-й тик" if every > 1 else ", markers.json"))

    # Расписание по монотонному времени: sleep(interval) копил бы отставание,
    # и на 120 Гц оно вылезает уже через секунду.
    next_t = time.monotonic()
    i = 0
    while True:
        if m is None:
            m, pid = open_game(None)
            if m is None:
                write_heartbeat("offline")
                time.sleep(max(1.0, a.interval))
                continue
            print(f"pid={pid} base=0x{m.base:x}")

        try:
            tick(m, want_markers=(i % every == 0))
            i += 1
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
        next_t += a.interval
        dt = next_t - time.monotonic()
        if dt > 0:
            time.sleep(dt)
        elif dt < -0.5:                      # сильно отстали — не догоняем пачкой
            next_t = time.monotonic()


if __name__ == "__main__":
    main()
