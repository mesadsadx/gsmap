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
        self.assertIn("const POLL_MS = 200;", self.html)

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

    def test_auto_mark_needs_observation(self):
        self.assertIn("GSLogic.canAutoCollect(c.rec, c.d, groupOf(c.p.cat))",
                      self.html)
        # старый счётчик «нет подряд» без памяти наблюдений — удалён
        self.assertNotIn("nearStrikes", self.html)


if __name__ == "__main__":
    unittest.main()
