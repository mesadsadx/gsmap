import importlib.util
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("probe_vectors", ROOT / "probe_vectors.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def test_detects_changed_field(self):
        prev = {123: (90000006, {0x354: (1., 2., 3.), 0x3C8: (0., 0., 0.)})}
        curr = {123: (90000006, {0x354: (1., 2., 3.), 0x3C8: (3., 0., 0.)})}
        events = probe.changes(prev, curr)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][3], 0x3C8)

    def test_recycled_entity_ignored(self):
        prev = {123: (90000006, {0x354: (1., 2., 3.)})}
        curr = {123: (20000001, {0x354: (8., 2., 3.)})}
        self.assertEqual(probe.changes(prev, curr), [])


if __name__ == "__main__":
    unittest.main()
