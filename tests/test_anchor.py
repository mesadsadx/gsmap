"""Выбор якоря персонажа: класс-близнец меняется после патча.

В 7.2.0 позицию держит KFINCLCDAJA, а ALBPNDBDGPM пишет нули — раньше было
наоборот. Ридер больше не зашивает роль класса, а читает оба и проверяет
точку и камеру. Здесь гоняется именно эта проверка, без живой игры.
"""
import importlib.util
import math
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gsmap_live", ROOT / "gsmap-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)

OFF = live.ANCHOR_OFF
CAM = live.ANCHOR_CAM
ENT_CAM = live.CAM_OFF
A, B = live.ANCHOR_CLASSES


class FakeMem:
    """f3(addr) отдаёт заранее заданный Vector3."""

    def __init__(self, table):
        self.table = table

    def f3(self, addr):
        return self.table.get(addr)


def node(cls):
    return {"name": cls, "addr": 0x1000 + len(cls)}


def build(mem, class_addr, ent_addr=0x900):
    by_name = {}
    for cls, addr in class_addr.items():
        by_name[cls] = addr
        mem.table.setdefault(addr + OFF, (0.0, 0.0, 0.0))
        mem.table.setdefault(addr + CAM, (0.0, 0.0, 0.0))
    mem.table.setdefault(ent_addr + ENT_CAM, (0.0, 0.0, 0.0))
    by_name[live.CAM_MGR] = ent_addr
    return mem, by_name


POS = (2622.58, 273.97, -424.52)


def with_cam(pos, back=5.0):
    return (pos[0], pos[1] + 1.0, pos[2] + back)


class PickAnchorTest(unittest.TestCase):
    def test_first_class_live(self):
        m = FakeMem({})
        m, by = build(m, {A: 0xA00})
        m.table[0xA00 + OFF] = POS
        m.table[0xA00 + CAM] = with_cam(POS)
        p, c, cls = live.pick_anchor(m, by)
        self.assertEqual(cls, A)
        self.assertEqual(p, POS)
        self.assertEqual(c, with_cam(POS))

    def test_roles_swapped_after_patch(self):
        """Второй класс держит позицию — должен победить он, а не первый."""
        m = FakeMem({})
        m, by = build(m, {A: 0xA00, B: 0xB00})
        m.table[0xA00 + OFF] = (0.0, 0.0, 5.68e-05)      # мёртвый ALBPNDBDGPM
        m.table[0xB00 + OFF] = POS
        m.table[0xB00 + CAM] = with_cam(POS)
        p, _c, cls = live.pick_anchor(m, by)
        self.assertEqual(cls, B)
        self.assertEqual(p, POS)

    def test_dead_camera_falls_back_to_entity_camera(self):
        m = FakeMem({})
        m, by = build(m, {B: 0xB00})
        m.table[0xB00 + OFF] = POS
        m.table[0xB00 + CAM] = (0.0, 0.0, 0.0)           # камеры в якоре нет
        ent_cam = with_cam(POS, 4.0)
        m.table[0x900 + ENT_CAM] = ent_cam
        p, c, cls = live.pick_anchor(m, by)
        self.assertEqual(cls, B)
        self.assertEqual(p, POS)
        self.assertEqual(c, ent_cam)

    def test_camera_too_close_is_not_trusted(self):
        """Фокус сел на персонажа — вынос меньше CAM_MIN, камера мусорная."""
        m = FakeMem({})
        m, by = build(m, {B: 0xB00})
        m.table[0xB00 + OFF] = POS
        m.table[0xB00 + CAM] = (POS[0], POS[1], POS[2] + 0.1)
        m.table[0x900 + ENT_CAM] = with_cam(POS, 12.0)
        _p, c, _cls = live.pick_anchor(m, by)
        self.assertAlmostEqual(c[2], POS[2] + 12.0, places=3)

    def test_prefers_camera_on_plausible_offset(self):
        """Оба класса валидны — берём того, у кого камера ближе к типичному выносу."""
        m = FakeMem({})
        m, by = build(m, {A: 0xA00, B: 0xB00})
        far = (POS[0], POS[1], POS[2] + 300.0)
        m.table[0xA00 + OFF] = far
        m.table[0xA00 + CAM] = (far[0], far[1], far[2] + 200.0)
        m.table[0xB00 + OFF] = POS
        m.table[0xB00 + CAM] = with_cam(POS)
        p, _c, cls = live.pick_anchor(m, by)
        self.assertEqual(cls, B)
        self.assertEqual(p, POS)

    def test_nothing_live(self):
        m = FakeMem({})
        m, by = build(m, {A: 0xA00, B: 0xB00})
        p, c, cls = live.pick_anchor(m, by)
        self.assertEqual((p, c, cls), (None, None, None))

    def test_garbage_coordinates_rejected(self):
        for bad in [(0.0, 0.0, 0.0), (1e9, 0.0, 0.0), (0.0, 1e9, 0.0),
                    (float("nan"), 0.0, 0.0), (float("inf"), 0.0, 0.0),
                    (0.0, 0.0, 5.68e-05)]:
            m = FakeMem({})
            m, by = build(m, {B: 0xB00})
            m.table[0xB00 + OFF] = bad
            m.table[0xB00 + CAM] = with_cam(POS)
            p, _c, _cls = live.pick_anchor(m, by)
            self.assertIsNone(p, bad)

    def test_hold_expires(self):
        """Протухшая точка с диска не должна подхватываться как «последняя живая»."""
        self.assertTrue(live.HOLD_MAX_AGE_S <= 3600)


if __name__ == "__main__":
    unittest.main()
