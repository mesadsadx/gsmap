"""Регрессии фронтенда карты.

Две части:

1. web/logic.js прогоняется в node (tests/logic_test.js) — присутствие объекта
   с учётом типа и высоты, устойчивость состояния, автоотметка только после
   «видели -> исчезло», курс.
2. Статические проверки index.html на то, что легко откатить правкой:
   частота опроса, защита от перекрывающихся запросов, один кадр на тик,
   отсутствие пересборки панели «рядом» через innerHTML.
"""
import pathlib
import re
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
NODE = shutil.which("node")


class LogicTest(unittest.TestCase):
    def test_logic_module(self):
        if not NODE:
            self.skipTest("node не найден")
        proc = subprocess.run([NODE, str(ROOT / "tests" / "logic_test.js")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        self.assertIn("failed 0", proc.stdout)


class IndexHtmlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")

    def test_poll_is_fast(self):
        """Позиция опрашивается под частоту монитора, сущности и «рядом» — реже."""
        for name, limit in (("PLAYER_POLL_MS", 40), ("MARKERS_POLL_MS", 200),
                            ("NEAR_MS", 250)):
            m = re.search(r"const %s\s*= (\d+);" % name, self.html)
            self.assertIsNotNone(m, name + " не найден")
            self.assertLessEqual(int(m.group(1)), limit,
                                 "%s должен быть не больше %d мс" % (name, limit))
        # циклы самопланирующиеся: второй запрос уходит после ответа на первый
        self.assertIn("function pollLoop(){", self.html)
        self.assertIn("function markersLoop(){", self.html)
        self.assertNotIn("setInterval(pollPlayer,", self.html)
        self.assertNotIn("setInterval(loadMarkers,", self.html)
        # тяжёлый пересчёт привязан к NEAR_MS, а не к каждому опросу позиции
        body = self.html[self.html.index("async function pollPlayer(){"):]
        body = body[:body.index("\n}")]
        self.assertIn("now - lastNearAt >= NEAR_MS", body)
        self.assertNotIn("updateNear();\n  computeTracers();\n  if($(\"diagpanel\")", body)

    def test_player_smoothing(self):
        """Между выборками позиция интерполируется, а не дёргается."""
        self.assertIn("function playerSmooth(){", self.html)
        # отрисовка игрока и трейсеров берёт сглаженную точку
        draw = self.html[self.html.index("if(showPlayer && player){"):]
        draw = draw[:draw.index("headingScreen(sp")]
        self.assertIn("playerSmooth()", draw)
        self.assertIn("playerSmooth()", self.html[self.html.index("function drawTracers(){"):])
        # экстраполяции нет: t ограничен единицей
        body = self.html[self.html.index("function playerSmooth(){"):]
        body = body[:body.index("\n}")]
        self.assertIn("Math.min(1,", body)
        self.assertIn("> 120", body)   # телепорт не сглаживаем

    def test_no_overlapping_requests(self):
        self.assertIn("let playerBusy = false, markersBusy = false;", self.html)
        self.assertIn("if(playerBusy) return;", self.html)
        self.assertIn("if(markersBusy) return;", self.html)

    def test_render_is_one_frame_per_tick(self):
        self.assertIn("function requestDraw(){", self.html)
        self.assertIn("requestAnimationFrame(", self.html)
        # данные не рисуют напрямую: в pollPlayer/loadMarkers только requestDraw
        for fn in ("async function pollPlayer(){", "async function loadMarkers(){"):
            start = self.html.index(fn)
            body = self.html[start:start + 2000].split("\n}")[0]
            self.assertNotIn("draw();", body, fn)

    def test_near_panel_reuses_nodes(self):
        self.assertIn("let nearRows = new Map();", self.html)
        self.assertNotIn('$("nearlist").innerHTML', self.html)
        self.assertNotIn("nearSig", self.html)

    def test_collected_kills_marker(self):
        self.assertIn("if(m.pointId != null && collected.has(m.pointId)) continue;",
                      self.html)

    def test_logic_loaded_before_inline(self):
        self.assertIn('<script src="logic.js"></script>', self.html)
        self.assertLess(self.html.index('<script src="logic.js"></script>'),
                        self.html.index('const MAP_SRC'))

    def test_logic_is_used_not_duplicated(self):
        self.assertIn("GSLogic.findMatch(", self.html)
        self.assertIn("GSLogic.observe(", self.html)
        self.assertIn("GSLogic.canAutoCollect(", self.html)
        self.assertIn("GSLogic.screenDir(", self.html)
        # второй копии пересчёта курса быть не должно
        self.assertNotIn("Math.sin(a)", self.html)

    def test_global_category_filter(self):
        """Фильтр категорий применяется ко всем слоям, а не только к статике."""
        self.assertIn("function catOn(cat){ return GSLogic.catShown(filtCats, cat, showUnknown); }",
                      self.html)
        # статика и обзорный битмап
        self.assertIn("if(!catOn(p.cat)) return;", self.html)
        # каждый слой отдельно спрашивает catOn
        for fn in ("function renderPins(){", "function computeTracers(){"):
            body = self.html[self.html.index(fn):]
            body = body[:body.index("\n}")]
            self.assertIn("if(!catOn(p.cat)) continue;", body, fn)
        # живые маркеры
        self.assertIn("if(!catOn(m.cat)) continue;", self.html)
        self.assertIn("m.cat = best.cat;", self.html)
        self.assertIn("m.pointId = null; m.icon = null; m.cat = null;", self.html)
        # панель «рядом»
        self.assertIn("if(!catOn(p.cat)) continue;", self.html)
        # кеш слоя пинов зависит от фильтра
        pins_key = self.html[self.html.index("function pinsKeyNow(){"):]
        pins_key = pins_key[:pins_key.index("\n}")]
        self.assertIn("filtCats", pins_key)

    def test_quest_panel(self):
        """Квест идёт отдельным потоком и отдельным файлом, не внутри player.json."""
        m = re.search(r"const QUEST_POLL_MS\s*= (\d+);", self.html)
        self.assertIsNotNone(m, "QUEST_POLL_MS не найден")
        self.assertGreaterEqual(int(m.group(1)), 200, "квест не чаще 5 Гц")
        self.assertIn("function questLoop(){", self.html)
        self.assertIn("async function loadQuest(){", self.html)
        self.assertIn("if(questBusy) return;", self.html)
        self.assertNotIn("setInterval(loadQuest,", self.html)
        # форматирование строки квеста живёт в logic.js, а не в разметке
        self.assertIn("GSLogic.questLine(r)", self.html)
        self.assertIn("GSLogic.questStateLabel(q.state)", self.html)
        # панель пересобирается только при изменении данных
        self.assertIn("if(box.dataset.sig !== sig){", self.html)
        self.assertNotIn('$("qbox").innerHTML', self.html)

    def test_map_tile_pyramid(self):
        """Карта рисуется пирамидой тайлов, а не растяжением одного файла."""
        self.assertIn("const TILE_INDEX = \"tiles/index.json\";", self.html)
        self.assertIn("function tileLevelFor(s){", self.html)
        self.assertIn("function drawTiles(){", self.html)
        self.assertIn("function drawMapBackground(){", self.html)
        # размеры карты берутся из index.json, а не из 25%-фона
        self.assertIn("IW = idx.base.w; IH = idx.base.h;", self.html)
        self.assertIn("if(!tileIdx){ IW = img.naturalWidth; IH = img.naturalHeight; }",
                      self.html)
        # прямого растяжения всего файла в draw() больше нет
        draw = self.html[self.html.index("function draw(){"):]
        draw = draw[:draw.index("function ageStr(ts){")]
        self.assertNotIn("ctx.drawImage(img, view.ox", draw)

    def test_unknown_toggle(self):
        """«Неизвестные объекты» — отдельный переключатель, не часть списка категорий."""
        self.assertIn('id="l-showunknown"', self.html)
        self.assertIn("let showUnknown = true;", self.html)
        self.assertIn("function setShowUnknown(on){", self.html)
        # массовое отключение категорий гасит и неизвестные
        off = self.html[self.html.index('$("l-allcats-off").onclick'):]
        off = off[:off.index("};")]
        self.assertIn("setShowUnknown(false);", off)
        on = self.html[self.html.index('$("l-allcats-on").onclick'):]
        on = on[:on.index("};")]
        self.assertIn("setShowUnknown(true);", on)

    def test_tile_fallback_and_queue(self):
        """Дыр на глубоком зуме нет: слои рисуются снизу вверх, очередь режется."""
        self.assertIn("function drawCachedLevel(lp, rect){", self.html)
        self.assertIn("drawBaseImage(rect);", self.html)
        # все уровни ниже текущего рисуются до текущего
        body = self.html[self.html.index("function drawTiles(){"):]
        body = body[:body.index("function drawMapBackground(){")]
        self.assertIn("if(lp.scale >= l.scale) break;", body)
        self.assertIn("drawCachedLevel(lp, rect);", body)
        # приоритет, отмена устаревших, дедупликация, предел кеша
        self.assertIn("tileQueue.sort((a, b) => a.prio - b.prio);", self.html)
        self.assertIn("GSLogic.jobWanted(tileQueue[i], tileWanted)", self.html)
        self.assertIn("tilePending.has(key)", self.html)
        self.assertIn("tileCache.size > TILE_CACHE_MAX", self.html)
        # битый тайл не повторяется бесконечно
        self.assertIn("GSLogic.TILEP.maxAttempts", self.html)
        self.assertIn("tileRetryAt.set(job.key", self.html)
        # крайний тайл обрезается по источнику, а не растягивается
        self.assertIn("ctx.drawImage(im, 0, 0, sw, sh, sp.x, sp.y, w, h);", self.html)

    def test_chest_recognition_is_strict(self):
        """Сундук опознаётся только объектом на точке, доказанным двумя тиками."""
        self.assertIn("eid", self.html)
        self.assertIn("GSLogic.findChestMatch(", self.html)
        self.assertIn("GSLogic.observeChest(", self.html)
        self.assertIn("GSLogic.isChestGroup(", self.html)
        self.assertIn("GSLogic.canAutoLootChest(", self.html)
        self.assertNotIn("GSLogic.canVisitEmptyChest(", self.html)
        # выученная таблица cid живёт в localStorage и переживает перезагрузку
        self.assertIn('const CHESTIDS_KEY = "gsmap.chestids.v1";', self.html)
        self.assertIn("GSLogic.learnChestCid(", self.html)
        # старый нестрогий путь удалён
        self.assertNotIn("canAutoVisitChest", self.html)
        self.assertNotIn("chestMinNearby", self.html)

    def test_reader_reports_entity_id(self):
        """Без eid фронт не отличит «тот же сундук» от «рядом другой gadget»."""
        src = (ROOT / "gsmap-live.py").read_text(encoding="utf-8")
        self.assertIn('"eid": e,', src)

    def test_auto_mark_needs_observation(self):
        self.assertIn("GSLogic.canAutoCollect(c.rec, c.d, group)", self.html)
        # старый счётчик «нет подряд» без памяти наблюдений — удалён
        self.assertNotIn("nearStrikes", self.html)


if __name__ == "__main__":
    unittest.main()
