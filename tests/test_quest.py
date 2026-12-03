"""Чтение фокуса квеста без живой игры.

Раскладка QuestProxy в работающем клиенте не совпадает с Dump/: _questId живёт
на +0x24, а не на +0x100, а у Dictionary entries/count сдвинуты на +0x30/+0x38.
Эти оффсеты сняты с живой памяти, и именно они — то, что ломается молча при
следующем патче. Здесь они закреплены: собираем слепок памяти по живой
раскладке и проверяем, что ридер достаёт из него отслеживаемые квесты.
"""
import importlib.util
import io
import pathlib
import struct
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gsmap_live", ROOT / "gsmap-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


class Image:
    """Плоская модель памяти: блок по адресу, запись по смещению внутри блока."""

    def __init__(self, base=0x7000000000):
        self.next = base
        self.blocks = {}

    def alloc(self, size=0x400):
        a = self.next
        self.next += (size + 0xFFF) & ~0xFFF
        self.blocks[a] = bytearray(size)
        return a

    def alloc_at(self, addr, size=0x400):
        """Блок по конкретному адресу: статика в образе exe, а не в куче."""
        self.blocks[addr] = bytearray(size)
        return addr

    def at(self, addr):
        for start, buf in self.blocks.items():
            if start <= addr < start + len(buf):
                return start, buf
        raise KeyError(hex(addr))

    def p32(self, addr, val):
        s, buf = self.at(addr)
        buf[addr - s:addr - s + 4] = struct.pack("<I", val)

    def p64(self, addr, val):
        s, buf = self.at(addr)
        buf[addr - s:addr - s + 8] = struct.pack("<Q", val)

    def pstr(self, addr, text):
        s, buf = self.at(addr)
        raw = text.encode() + b"\0"
        buf[addr - s:addr - s + len(raw)] = raw


class FakeMem(live.Mem):
    """Mem с чтением из Image: настоящие u64/u32/list_u32/dict_pairs, без /proc."""

    def __init__(self, img):
        self.img = img
        self.pid = 0
        self.base = 0x140000000

    def rd(self, addr, n):
        if not addr or addr < 0x10000:
            return b""
        try:
            s, buf = self.img.at(addr)
        except KeyError:
            return b""
        off = addr - s
        if off + n > len(buf):
            return b""
        return bytes(buf[off:off + n])


def klass(img, name):
    k = img.alloc(0x100)
    s = img.alloc(0x100)
    img.pstr(s, name)
    img.p64(k + live.KLASS_NAME, s)
    return k


def array_u32(img, values, capacity=None):
    """UInt32[]: длина массива на +0x18, данные на +0x20."""
    cap = capacity if capacity is not None else max(len(values), 1)
    a = img.alloc(0x40 + 4 * cap)
    img.p32(a + 0x18, cap)
    for i, v in enumerate(values):
        img.p32(a + 0x20 + 4 * i, v)
    return a


def list_u32_obj(img, values, cap=None):
    """List<uint>: +0x10 массив, +0x18 размер."""
    lst = img.alloc(0x40)
    img.p64(lst, klass(img, "List`1"))
    img.p64(lst + 0x10, array_u32(img, values, cap))
    img.p32(lst + 0x18, len(values))
    return lst


def progress(img, values):
    """DKHEEHDOEIK<uint>: массив на +0x10, использованный счётчик на +0x18."""
    dk = img.alloc(0x40)
    img.p64(dk, klass(img, live.PROGRESS_CLASS))
    img.p64(dk + live.PROGRESS_ARRAY, array_u32(img, values))
    img.p32(dk + live.PROGRESS_COUNT, len(values))
    return dk


def quest_proxy(img, quest_id, config, state, finish=(), fail=()):
    q = img.alloc(0x180)
    img.p64(q, klass(img, "QuestProxy"))
    img.p32(q + live.Q_CONFIG_ID, config)
    img.p32(q + 0x24, quest_id)          # Q_ID: этого оффсета нет ни в Dump/, ни в live
    img.p32(q + live.Q_STATE, state)
    img.p64(q + live.Q_FINISH, progress(img, finish))
    img.p64(q + live.Q_FAIL, progress(img, fail))
    return q


def actor_manager(img, pairs):
    """ActorManager + словарь Dictionary<uint, QuestActor> живой раскладки."""
    k_actor = klass(img, "QuestActor")
    entries = img.alloc(0x40 + live.ENTRY_STRIDE * max(len(pairs), 1))
    for i, (qid, proxy) in enumerate(pairs):
        actor = img.alloc(0x140)
        img.p64(actor, k_actor)
        img.p64(actor + live.ACTOR_QUEST, proxy)
        e = entries + live.ARR_DATA + i * live.ENTRY_STRIDE
        img.p32(e + live.ENTRY_KEY, qid)
        img.p64(e + live.ENTRY_VAL, actor)
    dic = img.alloc(0x40)
    img.p64(dic, klass(img, "Dictionary`2"))
    img.p64(dic + live.DICT_ENTRIES, entries)
    img.p32(dic + live.DICT_COUNT, len(pairs))
    mgr = img.alloc(0x140)
    img.p64(mgr, klass(img, live.MGR_QUEST))
    img.p64(mgr + live.QUEST_DIC, dic)
    return mgr


def registry(img, managers):
    """List<менеджер> в arena: +0x10 массив, +0x18 размер, элементы по 8 байт."""
    arr = img.alloc(0x40 + 8 * max(len(managers), 1))
    for i, m in enumerate(managers):
        img.p64(arr + live.ARR_DATA + 8 * i, m)
    img.p32(arr + 0x18, len(managers))
    lst = img.alloc(0x40)
    img.p64(lst + live.LIST_ITEMS, arr)
    img.p32(lst + live.LIST_SIZE, len(managers))
    return lst


def save_container(img, tracked):
    """Живой контейнер: список фокуса плюс заполненные поля вокруг.

    Пустых шаблонов этого класса в куче несколько, и отличаются они именно
    этим — у шаблона все коллекции пустые.
    """
    obj = img.alloc(0x400)
    img.p64(obj, klass(img, live.ULD_CLASS))
    img.p64(obj + live.ULD_TRACKED, list_u32_obj(img, tracked))
    for i in range(8):
        img.p64(obj + 0x100 + 8 * i, list_u32_obj(img, [100 + i]))
    return obj


def world(tracked=(23023, 3020), quests=None):
    """Слепок: arena -> менеджеры -> ActorManager -> прокси; плюс контейнер."""
    img = Image()
    quests = quests if quests is not None else {}
    proxies = [(qid, quest_proxy(img, qid, cfg, st, fin, fail))
               for qid, (cfg, st, fin, fail) in quests.items()]
    mgr = actor_manager(img, proxies)
    arena = img.alloc(0x6E00)          # слоты менеджеров живут на +0x6DA0
    img.p64(arena + live.OFF_INLEVEL, registry(img, [mgr]))
    img.p64(arena + live.OFF_GLOBAL, registry(img, []))
    m = FakeMem(img)
    slot = img.alloc_at(m.base + live.ARENA_SLOT, 0x10)
    img.p64(slot, arena)
    qw = live.QuestWatch(m, 0)
    qw.save = save_container(img, list(tracked))
    qw.klass = m.u64(qw.save)
    return qw


class QuestReadTest(unittest.TestCase):
    def test_tracked_quest_fields(self):
        qw = world(quests={23023: (2302301, 2, (), ()), 3020: (302014, 2, (1, 2), (7,))})
        rows = qw.read()
        self.assertEqual([r["id"] for r in rows], [23023, 3020])
        self.assertEqual(rows[0], {"id": 23023, "present": True, "config": 2302301,
                                   "state": 2, "finish": [], "fail": []})
        self.assertEqual(rows[1]["config"], 302014)
        self.assertEqual(rows[1]["finish"], [1, 2])
        self.assertEqual(rows[1]["fail"], [7])

    def test_quest_out_of_scene(self):
        """Отслеживается, но актёра в сцене нет — это не «нет квеста»."""
        qw = world(tracked=(23023, 424242), quests={23023: (2302301, 2, (), ())})
        rows = qw.read()
        self.assertEqual(rows[1], {"id": 424242, "present": False})

    def test_nothing_tracked(self):
        qw = world(tracked=(), quests={23023: (2302301, 2, (), ())})
        self.assertEqual(qw.read(), [])

    def test_foreign_value_ignored(self):
        """Значение словаря не того класса — не квест-актёр, в фокус не попадает."""
        qw = world(quests={23023: (2302301, 2, (), ())})
        m = qw.m
        arena = m.u64(m.base + live.ARENA_SLOT)
        am = m.list_of(m.u64(arena + live.OFF_INLEVEL))[0]
        dic = m.u64(am + live.QUEST_DIC)
        _, actor = m.dict_pairs(dic, "QuestActor")[0]
        m.img.p64(actor, klass(m.img, "NpcActor"))
        self.assertEqual(m.dict_pairs(dic, "QuestActor"), [])
        self.assertEqual(qw.read()[0], {"id": 23023, "present": False})

    def test_stale_dict_layout_is_rejected(self):
        """Словарь, разложенный по Dump/ (+0x18/+0x20), не даёт квестов.

        Живой клиент держит entries на +0x30 и count на +0x38. Если кто-то
        откатит эти оффсеты к дамповым, словарь должен честно не читаться, а
        не отдавать мусор вместо квестов.
        """
        qw = world(quests={23023: (2302301, 2, (), ())})
        m = qw.m
        arena = m.u64(m.base + live.ARENA_SLOT)
        am = m.list_of(m.u64(arena + live.OFF_INLEVEL))[0]
        real = m.u64(am + live.QUEST_DIC)
        entries = m.u64(real + live.DICT_ENTRIES)
        stale = m.img.alloc(0x40)                     # раскладка из Dump/
        m.img.p64(stale + 0x18, entries)
        m.img.p32(stale + 0x20, 1)
        self.assertEqual(m.dict_pairs(stale, "QuestActor"), [])
        # а живая раскладка на тех же данных квест находит
        self.assertEqual(len(m.dict_pairs(real, "QuestActor")), 1)

    def test_progress_of_foreign_class(self):
        """Список прогресса чужого класса не читаем: мусор вместо «1/3» хуже нуля."""
        qw = world(quests={23023: (2302301, 2, (), ())})
        m = qw.m
        arena = m.u64(m.base + live.ARENA_SLOT)
        am = m.list_of(m.u64(arena + live.OFF_INLEVEL))[0]
        _, actor = m.dict_pairs(m.u64(am + live.QUEST_DIC), "QuestActor")[0]
        q = m.u64(actor + live.ACTOR_QUEST)
        self.assertEqual(qw._progress(m.u64(q + live.Q_FINISH)), [])
        m.img.p64(m.u64(q + live.Q_FINISH), klass(m.img, "List`1"))
        self.assertEqual(qw._progress(m.u64(q + live.Q_FINISH)), [])

    def test_absurd_list_size_rejected(self):
        """Счётчик из мусора — пустой список, а не чтение на 4 ГБ."""
        qw = world(quests={})
        m = qw.m
        lst = m.u64(qw.save + live.ULD_TRACKED)
        m.img.p32(lst + live.LIST_SIZE, 0x7FFFFFFF)
        self.assertEqual(m.list_u32(lst), [])
        m.img.p32(lst + live.LIST_SIZE, 0xFFFFFFFF)   # отрицательный int32
        self.assertEqual(m.list_u32(lst), [])

    def test_verify_checks_class(self):
        qw = world(quests={})
        m = qw.m
        self.assertTrue(qw._verify(qw.save, qw.klass))
        self.assertFalse(qw._verify(qw.save, qw.klass + 8))
        self.assertFalse(qw._verify(0, qw.klass))
        self.assertFalse(qw._verify(qw.save, 0))
        # объект по этому адресу перезаписан после рестарта — кеш не годится
        m.img.p64(qw.save, klass(m.img, "SomethingElse"))
        self.assertFalse(qw._verify(qw.save, qw.klass))

    def test_name_merged_by_id(self):
        """Имя из HUD-панели относится к квесту, а не к актёру сцены."""
        qw = world(quests={23023: (2302301, 2, (), ()), 3020: (302014, 2, (), ())})
        qw.hint = {"ok": True, "id": 3020, "name": "Тайна знойной пустыни",
                   "objective": "Войдите в таинственные руины"}
        rows = qw.read()
        self.assertNotIn("name", rows[0])
        self.assertEqual(rows[1]["name"], "Тайна знойной пустыни")
        self.assertEqual(rows[1]["objective"], "Войдите в таинственные руины")

    def test_name_attached_even_out_of_scene(self):
        """Квест сменили — актёра в словаре уже нет, а имя панель всё ещё держит."""
        qw = world(tracked=(424242,), quests={})
        qw.hint = {"ok": True, "id": 424242, "name": "Имя", "objective": None}
        row = qw.read()[0]
        self.assertEqual(row, {"id": 424242, "present": False,
                               "name": "Имя", "objective": None})

    def test_missing_qname_binary_degrades(self):
        """Без gtextmap панель работает без имён: ни исключения, ни спама."""
        qw = world(quests={23023: (2302301, 2, (), ())})
        old = live.QNAME_BIN
        live.QNAME_BIN = str(ROOT / "нет-такого-бинаря")
        try:
            qw._qname_start()
            self.assertIsNone(qw._qp)
            self.assertGreater(qw._qname_next, 0)
            self.assertEqual(qw.read()[0]["id"], 23023)
        finally:
            live.QNAME_BIN = old

    def test_qname_json_parsed_and_rejected(self):
        """Строка не JSON или ok=false — прежнее имя не затирается."""
        qw = world(quests={})
        qw.hint = {"ok": True, "id": 1, "name": "старое"}

        class Proc:
            def __init__(self, out):
                self.stdout = io.StringIO(out)
            def poll(self):
                return 0

        for out in ("не json", '{"ok":false}', ""):
            qw._qp = Proc(out)
            qw._qname_poll()
            self.assertIsNone(qw._qp)
            self.assertEqual(qw.hint["name"], "старое")


if __name__ == "__main__":
    unittest.main()
