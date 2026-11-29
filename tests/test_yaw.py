"""Регрессии курса (yaw) в gsmap-live.py.

Знак проверяется геометрией на четырёх направлениях и — главное — сверкой с
направлением реального шага: персонаж бежит туда, куда смотрит камера, поэтому
yaw из фокуса камеры обязан совпадать с yaw из смещения между тиками.

Ловушка, которую эти тесты держат закрытой: фокус камеры (+0x20C) стоит ПЕРЕД
персонажем, и вектор «персонаж - фокус» даёт разворот на 180°.
"""
import importlib.util
import math
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gsmap_live", ROOT / "gsmap-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)

CAM = 4.75          # расстояние до фокуса камеры, ед.


def forward(yaw_deg):
    """Единичный вектор мира для курса: 0° = +Z, 90° = +X."""
    a = math.radians(yaw_deg)
    return math.sin(a), math.cos(a)


def focus_point(player, yaw_deg, dist=CAM):
    """Точка +0x20C: стоит впереди персонажа по линии взгляда."""
    dx, dz = forward(yaw_deg)
    return (player[0] + dx * dist, player[1], player[2] + dz * dist)


def wrap(a):
    return (a + 540.0) % 360.0 - 180.0


class YawFromCameraTest(unittest.TestCase):
    PLAYER = (-1500.0, 250.0, 2900.0)

    def test_four_directions(self):
        for yaw in (0.0, 90.0, 180.0, 270.0):
            with self.subTest(yaw=yaw):
                got = live.yaw_from_camera(self.PLAYER,
                                           focus_point(self.PLAYER, yaw))
                self.assertIsNotNone(got)
                self.assertAlmostEqual(wrap(got - yaw), 0.0, places=4)

    def test_diagonals(self):
        for yaw in (45.0, 135.0, -45.0, -135.0, 33.3, 201.7):
            with self.subTest(yaw=yaw):
                got = live.yaw_from_camera(self.PLAYER,
                                           focus_point(self.PLAYER, yaw))
                self.assertAlmostEqual(wrap(got - yaw), 0.0, places=4)

    def test_focus_behind_flips_by_180(self):
        """Если точку поставить позади, получится разворот — это и был баг."""
        for yaw in (0.0, 90.0, 180.0, 270.0):
            with self.subTest(yaw=yaw):
                behind = focus_point(self.PLAYER, yaw + 180.0)
                got = live.yaw_from_camera(self.PLAYER, behind)
                self.assertAlmostEqual(abs(wrap(got - yaw)), 180.0, places=4)

    def test_matches_walking_direction(self):
        """Главная регрессия: курс согласован с реальным шагом."""
        for yaw in (0.0, 60.0, 120.0, 180.0, 240.0, 300.0):
            with self.subTest(yaw=yaw):
                p0 = self.PLAYER
                dx, dz = forward(yaw)
                p1 = (p0[0] + dx * 2.0, p0[1], p0[2] + dz * 2.0)
                walk = live.yaw_from_delta(p0, p1)
                cam = live.yaw_from_camera(p1, focus_point(p1, yaw))
                self.assertAlmostEqual(wrap(walk - cam), 0.0, places=4)

    def test_degenerate_returns_none(self):
        self.assertIsNone(live.yaw_from_camera(self.PLAYER, self.PLAYER))
        self.assertIsNone(live.yaw_from_camera(None, self.PLAYER))
        self.assertIsNone(live.yaw_from_camera(self.PLAYER, None))
        near = (self.PLAYER[0] + 0.1, self.PLAYER[1], self.PLAYER[2])
        self.assertIsNone(live.yaw_from_camera(self.PLAYER, near))

    def test_distance_does_not_matter(self):
        """Угол не зависит от того, насколько камера отъехала."""
        for dist in (1.0, 2.5, 4.75, 12.0):
            with self.subTest(dist=dist):
                got = live.yaw_from_camera(self.PLAYER,
                                           focus_point(self.PLAYER, 77.0, dist))
                self.assertAlmostEqual(wrap(got - 77.0), 0.0, places=4)


class YawFromDeltaTest(unittest.TestCase):
    def test_cardinal(self):
        base = (0.0, 0.0, 0.0)
        for yaw in (0.0, 90.0, 180.0, 270.0):
            dx, dz = forward(yaw)
            with self.subTest(yaw=yaw):
                got = live.yaw_from_delta(base, (dx, 0.0, dz))
                self.assertAlmostEqual(wrap(got - yaw), 0.0, places=4)

    def test_dead_zone_keeps_previous(self):
        live._HOLD["yaw"] = 123.0
        try:
            got = live.yaw_from_delta((0.0, 0.0, 0.0), (0.05, 0.0, 0.0))
            self.assertEqual(got, 123.0)
        finally:
            live._HOLD["yaw"] = None

    def test_none_inputs(self):
        self.assertIsNone(live.yaw_from_delta(None, (1.0, 0.0, 1.0)))


if __name__ == "__main__":
    unittest.main()
