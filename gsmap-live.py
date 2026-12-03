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
import argparse, json, math, os, struct, subprocess, sys, tempfile, threading, time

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

# ---- квесты (снято с живой сборки 2026-12-02) ----
# QuestProxy этой сборки разложен НЕ по Dump/: _questId живёт на +0x24, а не на
# +0x100. Сверка: ключ словаря квест-актёров совпал с полем questId у 120 из 120.
OFF_GLOBAL       = 0x6DA8     # вторая половина реестра менеджеров
MGR_QUEST        = "ActorManager"
QUEST_DIC        = 0x30       # ActorManager -> Dictionary<uint, QuestActor>
DICT_ENTRIES     = 0x30       # Dictionary этой сборки: entries/count сдвинуты
DICT_COUNT       = 0x38
ENTRY_STRIDE     = 24
ENTRY_KEY        = 0x08
ENTRY_VAL        = 0x10
ACTOR_QUEST      = 0x118      # QuestActor._quest
Q_CONFIG_ID      = 0x20       # questId*100 + номер шага
Q_STATE          = 0x2C       # QuestState; 3/4 удаляют актёра, живьём не встречались
Q_FINISH         = 0xB0       # DKHEEHDOEIK<uint>: +0x10 UInt32[], +0x18 count
Q_FAIL           = 0xD0
Q_STATES         = {0: "none", 1: "unstarted", 2: "unfinished", 3: "finished", 4: "failed"}

# Контейнер сохранений: на него нет ссылок из кучи (живёт только через статику,
# а static_fields недоступны), поэтому адрес берётся сканом по имени класса.
ULD_CLASS        = "UserLocalDataItem"
ULD_TRACKED      = 0xD8       # List<uint> trackingMainQuestIDList — фокус в HUD
PROGRESS_CLASS   = "DKHEEHDOEIK"
PROGRESS_ARRAY   = 0x10
PROGRESS_COUNT   = 0x18
QUEST_MS         = 1.0        # квесты меняются раз в минуты; 1 Гц с запасом
QUEST_CACHE      = os.path.join(tempfile.gettempdir(), "gsmap-quest-cache.json")
QUEST_SCAN_CAP   = 512 << 20  # регионы больше — резервации, там объектов нет
RICH_MIN         = 8          # столько живых коллекций отличают контейнер от шаблона

# Имя квеста. В памяти лежит только хеш текстмапа, а сам текстмап в этой сборке
# нативный — снаружи его не разобрать. Зато HUD-панель игры держит уже готовую
# строку рядом с mainQuestId, и достаёт её gtextmap (Rust): скан класса 30 с на
# холодную, 12 мс по кешу. Питон только запускает его и читает JSON.
QNAME_MS         = 4.0        # панель обновляется раз в несколько секунд
QNAME_COLD_S     = 90.0       # холодный скан; дольше — убиваем и пробуем позже

HERE = os.path.dirname(os.path.abspath(__file__))
WEB  = os.path.join(HERE, "web")
QNAME_BIN = os.path.join(HERE, "gtextmap")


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
        self.fd = self.f.fileno()
        self.base = self._base()

    def _base(self):
        for ln in open(f"/proc/{self.pid}/maps"):
            if "GenshinImpact.exe" in ln:
                return int(ln.split("-")[0], 16)
        raise RuntimeError("GenshinImpact.exe не найден в maps")

    def rd(self, addr, n):
        # os.pread, а не seek+read: у файла один общий курсор, и поток квестов
        # сдвигал бы его под основным циклом позиции.
        if not addr or addr < 0x10000:
            return b""
        try:
            return os.pread(self.fd, n, addr)
        except (OSError, ValueError, OverflowError):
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

    def list_u32(self, lst, cap=4096):
        """List<uint>: элементы по 4 байта, а не указатели."""
        items = self.u64(lst + LIST_ITEMS)
        size = self.i32(lst + LIST_SIZE)
        if not items or size is None or not (0 <= size <= cap):
            return []
        b = self.rd(items + ARR_DATA, size * 4)
        if len(b) != size * 4:
            return []
        return list(struct.unpack("<%dI" % size, b))

    def array_u32(self, arr, cap=4096):
        """Массив-объект UInt32[]: длина на +0x18, данные на +0x20.

        Это не List<T>: у массива +0x10 — указатель на bounds, а не на элементы,
        поэтому list_u32 на массиве читает мусор.
        """
        size = self.i32(arr + 0x18)
        if size is None or not (0 <= size <= cap):
            return []
        b = self.rd(arr + ARR_DATA, size * 4)
        if len(b) != size * 4:
            return []
        return list(struct.unpack("<%dI" % size, b))

    def dict_pairs(self, dic, cls, cap=4000):
        """Dictionary<uint, T> этой сборки: entries +0x30, count +0x38, шаг 24.

        Не по Dump/: там entries на +0x18, и на живой памяти это даёт мусорный
        счётчик (695203840 вместо 388).
        """
        entries = self.u64(dic + DICT_ENTRIES)
        count = self.i32(dic + DICT_COUNT)
        if not entries or count is None or not (0 <= count <= cap):
            return []
        out = []
        for i in range(count):
            e = entries + ARR_DATA + i * ENTRY_STRIDE
            key = self.u32(e + ENTRY_KEY)
            val = self.u64(e + ENTRY_VAL)
            if key and val and self.klass_name(val) == cls:
                out.append((key, val))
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


class QuestWatch:
    """Фокус квеста в отдельном потоке.

    Скан кучи за контейнером сохранений стоит ~30 с на первый запуск игры.
    В основном цикле его делать нельзя — маркер игрока замрёт на полминуты.
    Поэтому поток свой: позиция идёт как шла, а web/quest.json появляется,
    когда скан закончился. Дальше чтение занимает миллисекунды.

    Поток безопасен: Mem.rd работает через os.pread, курсора у файла нет.
    """

    def __init__(self, m, pid):
        self.m = m
        self.pid = pid
        self.save = None
        self.klass = None
        self.hint = None          # {"id","name","objective",...} из gtextmap
        self._qp = None           # живой процесс gtextmap --qname
        self._qp_started = 0.0
        self._qname_next = 0.0
        self._stop = threading.Event()
        self._thread = None

    # ---- кеш адреса контейнера ----
    def _starttime(self):
        """starttime процесса: адреса кучи действительны только внутри него."""
        try:
            with open(f"/proc/{self.pid}/stat") as fh:
                return fh.read().rsplit(") ", 1)[1].split()[19]
        except (OSError, IndexError):
            return None

    def _cache_load(self):
        try:
            with open(QUEST_CACHE, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return None
        if d.get("pid") != self.pid or d.get("start") != self._starttime():
            return None
        if not self._verify(d.get("save"), d.get("klass")):
            return None
        return d

    def _cache_save(self):
        try:
            with open(QUEST_CACHE, "w", encoding="utf-8") as fh:
                json.dump({"pid": self.pid, "start": self._starttime(),
                           "klass": self.klass, "save": self.save,
                           # hint не привязан к запуску: адрес класса стабилен
                           "hint": self.klass}, fh)
        except OSError:
            pass

    def _verify(self, obj, klass):
        """Адрес из кеша/скана: объект ещё тот, класс тот и данные на месте."""
        if not obj or not klass:
            return False
        m = self.m
        if m.u64(obj) != klass:
            return False
        if m.klass_name(obj) != ULD_CLASS:
            return False
        lst = m.u64(obj + ULD_TRACKED)
        if not lst:
            return False
        if m.i32(lst + LIST_SIZE) is None:
            return False
        # Пустых шаблонов класса в куче несколько. Настоящий контейнер отличаем
        # по заполненным полям: у шаблона вокруг ни одной живой коллекции.
        return self._richness(obj) >= RICH_MIN

    def _klass_ok(self, k, name):
        return bool(k) and self.m.cstr(self.m.u64(k + KLASS_NAME)) == name

    def _hint_load(self):
        """Адрес класса из прошлого запуска: у 64-битного зеркала метаданных он
        стабилен между запусками игры, и поиск по имени (46 с) можно пропустить."""
        try:
            with open(QUEST_CACHE, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return None
        k = d.get("hint")
        return k if isinstance(k, int) and self._klass_ok(k, ULD_CLASS) else None

    def _richness(self, obj):
        """Сколько полей объекта реально заполнено (0..RICH_MIN+).

        Обход идёт по первым 0x1400 байтам: у шаблона там пусто, у живого
        контейнера — десятки списков и словарей.
        """
        m = self.m
        score = 0
        for off in range(0x8, 0x1400, 8):
            p = m.u64(obj + off)
            if not p:
                continue
            kn = m.klass_name(p)
            if kn == "List`1":
                if m.list_u32(p, cap=256):
                    score += 1
            elif kn == "Dictionary`2":
                c = m.i32(p + DICT_COUNT)
                if c and c < 100000:
                    score += 1
            if score >= RICH_MIN:
                break
        return score

    # ---- поиск класса и объектов ----
    def _regions(self):
        out = []
        for ln in open(f"/proc/{self.pid}/maps"):
            p = ln.split()
            if len(p) < 2:
                continue
            a, b = (int(x, 16) for x in p[0].split("-"))
            out.append((a, b, p[1], p[5] if len(p) > 5 else ""))
        return out

    def _scan_qword(self, value):
        """Все адреса, где лежит qword == value (анонимная RW-куча)."""
        m = self.m
        needle = struct.pack("<Q", value)
        hits = []
        for a, b, perms, path in self._regions():
            if "rw" not in perms or path.startswith("/") or (b - a) > QUEST_SCAN_CAP:
                continue
            off = a
            while off < b:
                d = m.rd(off, min(1 << 25, b - off))
                if len(d) < 8:
                    break
                i = d.find(needle)
                while i != -1:
                    if i % 8 == 0:
                        hits.append(off + i)
                    i = d.find(needle, i + 1)
                off += len(d) - 7
        return hits

    def _find_klass(self, name):
        """klass по имени класса: строка имени -> указатель на неё."""
        m = self.m
        needle = name.encode() + b"\0"
        strs = []
        for a, b, perms, path in self._regions():
            if "r" not in perms or (b - a) > (256 << 20):
                continue
            d = m.rd(a, b - a)
            if not d:
                continue
            i = d.find(needle)
            while i != -1:
                strs.append(a + i)
                i = d.find(needle, i + 1)
        best = None
        # В процессе два зеркала метаданных (64 и 32 бита), и обе структуры
        # валидны по имени. Живые объекты принадлежат верхней куче — берём
        # класс с наибольшим адресом.
        for s in sorted(set(strs), reverse=True)[:6]:
            for h in self._scan_qword(s):
                k = h - KLASS_NAME
                if m.cstr(m.u64(k + KLASS_NAME)) == name:
                    best = max(best or 0, k)
        return best

    def _resolve(self):
        """Найти контейнер сохранений: кеш, иначе скан кучи по имени класса."""
        d = self._cache_load()
        if d:
            self.save, self.klass = d["save"], d["klass"]
            return True
        # Адрес класса переживает перезапуск игры — тогда скан по имени не нужен.
        klass = self._hint_load() or self._find_klass(ULD_CLASS)
        if not klass:
            return False
        m = self.m
        best, best_score = None, -1
        for obj in self._scan_qword(klass):
            if m.klass_name(obj) != ULD_CLASS:
                continue
            lst = m.u64(obj + ULD_TRACKED)
            if not lst:
                continue
            tracked = m.list_u32(lst)
            # Отслеживание весит больше всего: даже пустой контейнер отличается
            # от шаблона заполненными полями вокруг.
            score = len(tracked) * 100 + self._richness(obj)
            if score > best_score or (score == best_score and obj > (best or 0)):
                best, best_score = obj, score
        if best is None:
            return False
        self.save, self.klass = best, klass
        self._cache_save()
        return True

    # ---- чтение ----
    def _managers(self):
        m = self.m
        arena = m.u64(m.base + ARENA_SLOT)
        out = {}
        if not arena:
            return out
        for off in (OFF_INLEVEL, OFF_GLOBAL):
            lst = m.u64(arena + off)
            if not lst:
                continue
            for obj in m.list_of(lst):
                n = m.klass_name(obj)
                if n:
                    out.setdefault(n, obj)
        return out

    def _progress(self, dk):
        """DKHEEHDOEIK<uint>: массив UInt32[] на +0x10, счётчик на +0x18."""
        m = self.m
        if not dk or m.klass_name(dk) != PROGRESS_CLASS:
            return []
        arr = m.u64(dk + PROGRESS_ARRAY)
        n = m.i32(dk + PROGRESS_COUNT)
        if not arr or n is None or not (0 <= n <= 200):
            return []
        return m.array_u32(arr)[:n]

    # ---- имя квеста ----
    def _qname_start(self):
        """Запустить gtextmap --qname, если прошлый уже отработал.

        Имя берётся из HUD-панели самой игры: там рядом с mainQuestId лежит уже
        переведённая строка. Разбирать нативный текстмап снаружи нельзя, а панель
        отдаёт готовое. Бинарь не обязателен: без него панель просто без имён.
        """
        if self._qp or time.monotonic() < self._qname_next:
            return
        if not (os.path.isfile(QNAME_BIN) and os.access(QNAME_BIN, os.X_OK)):
            self._qname_next = time.monotonic() + 60.0
            return
        try:
            self._qp = subprocess.Popen(
                [QNAME_BIN, "--qname", "--pid", str(self.pid)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace")
        except OSError:
            self._qp = None
            self._qname_next = time.monotonic() + 60.0
            return
        self._qp_started = time.monotonic()

    def _qname_poll(self):
        """Забрать результат, не блокируя поток квестов.

        Холодный скан класса — до полуминуты, и ждать его здесь нельзя: шаг
        квеста всё это время стоял бы на месте.
        """
        p = self._qp
        if not p:
            return
        rc = p.poll()
        if rc is None:
            if time.monotonic() - self._qp_started > QNAME_COLD_S:
                p.kill()
                try:
                    p.communicate(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                self._qp = None
                self._qname_next = time.monotonic() + 60.0
            return
        out = ""
        try:
            if p.stdout:
                out = p.stdout.read() or ""
                p.stdout.close()
        except (OSError, ValueError):
            out = ""
        self._qp = None
        # Ошибку тоже откладываем: битый бинарь не должен дёргаться каждую секунду.
        self._qname_next = time.monotonic() + QNAME_MS
        try:
            d = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return
        if isinstance(d, dict) and d.get("ok"):
            self.hint = d

    def read(self):
        m = self.m
        tracked = []
        lst = m.u64(self.save + ULD_TRACKED) if self.save else None
        if lst:
            tracked = m.list_u32(lst)
        # Ключ словаря — это questId; значения — QuestActor'ы текущей сцены.
        proxies = {}
        am = self._managers().get(MGR_QUEST)
        if am:
            for k, actor in m.dict_pairs(m.u64(am + QUEST_DIC), "QuestActor"):
                proxies[k] = m.u64(actor + ACTOR_QUEST)
        rows = []
        for qid in tracked:
            q = proxies.get(qid)
            if not q or m.klass_name(q) != "QuestProxy":
                rows.append({"id": qid, "present": False})
                continue
            rows.append({
                "id": qid,
                "present": True,
                "config": m.u32(q + Q_CONFIG_ID),
                "state": m.u32(q + Q_STATE),
                "finish": self._progress(m.u64(q + Q_FINISH)),
                "fail": self._progress(m.u64(q + Q_FAIL)),
            })
        # Имя короткое и относится к квесту, а не к актёру сцены: подмешиваем его
        # к строке, даже если актёр уже ушёл из словаря (квест могли сменить).
        h = self.hint or {}
        if isinstance(h.get("id"), int):
            for r in rows:
                if r["id"] == h["id"]:
                    r["name"] = h.get("name") or None
                    r["objective"] = h.get("objective") or None
        return rows

    def emit(self, status, rows=None):
        write_json("quest.json", {"ts": now_ms(), "status": status,
                                  "tracked": rows if rows is not None else []})

    # ---- поток ----
    def loop(self):
        while not self._stop.is_set():
            t0 = time.monotonic()
            ok = False
            try:
                self._qname_poll()
                self._qname_start()
                if self.save or self._resolve():
                    self.emit("ok", self.read())
                    ok = True
                else:
                    self.emit("no_container")
            except (FileNotFoundError, ProcessLookupError):
                self.emit("offline")
                return
            except OSError:
                self.emit("read_error")
            except Exception as e:
                print("quest error:", e, file=sys.stderr)
            # Скан кучи — 30 с и 5 ГБ чтения. Если контейнера нет, повторять его
            # раз в секунду нельзя: ждём в десять раз реже, пока мир не появится.
            dt = (QUEST_MS if ok else 10.0) - (time.monotonic() - t0)
            if dt > 0:
                self._stop.wait(dt)

    def start(self):
        self._thread = threading.Thread(target=self.loop, name="quest", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._qp:
            try:
                self._qp.kill()
            except OSError:
                pass
            self._qp = None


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
    ap.add_argument("--no-quest", action="store_true", help="не читать квесты")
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
        if not a.no_quest:
            # В разовом прогоне только кеш: первичный скан — 30 с, это режим --loop.
            qw = QuestWatch(m, pid)
            d = qw._cache_load()
            if d:
                qw.save, qw.klass = d["save"], d["klass"]
                for r in qw.read():
                    print("quest:", r)
            else:
                print("quest: адрес контейнера не в кеше (первый скан делает --loop)")
        return

    qw = None
    if m:
        print(f"pid={pid} base=0x{m.base:x}")
    every = max(1, a.markers_every or 1)
    print(f"loop every {a.interval:.4f}s ({1.0 / max(a.interval, 1e-9):.0f} Гц) -> "
          f"{WEB}/player.json"
          + (f", markers.json каждый {every}-й тик" if every > 1 else ", markers.json")
          + ("" if a.no_quest else ", quest.json 1 Гц"))
    if m and not a.no_quest:
        qw = QuestWatch(m, pid).start()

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
            # Поток квестов держал старый дескриптор и старые адреса кучи:
            # после рестарта игры его надо собрать заново, иначе он мёртв.
            if qw:
                qw.stop()
            if not a.no_quest:
                qw = QuestWatch(m, pid).start()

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
