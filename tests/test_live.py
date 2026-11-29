"""Regression checks for the live JSON producer; no game process required."""
import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gsmap_live", ROOT / "gsmap-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


class LiveOutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.web_patch = patch.object(live, "WEB", self.tmp.name)
        self.web_patch.start()
        self.addCleanup(self.web_patch.stop)

    def read(self, name):
        return json.loads((pathlib.Path(self.tmp.name) / name).read_text())

    def test_no_world_clears_old_markers(self):
        live.write_json("markers.json", {"ts": 1, "markers": [{"wx": 42}]})
        with patch.object(live, "read_world", return_value=None):
            self.assertFalse(live.tick(object()))
        self.assertEqual(self.read("player.json")["status"], "no_world")
        self.assertIsNone(self.read("player.json")["wy"])
        self.assertEqual(self.read("markers.json")["markers"], [])

    def test_offline_clears_old_markers(self):
        live.write_json("markers.json", {"ts": 1, "markers": [{"wx": 42}]})
        live.write_heartbeat("offline")
        self.assertEqual(self.read("player.json")["status"], "offline")
        self.assertEqual(self.read("markers.json")["markers"], [])

    def test_valid_world_writes_all_positions(self):
        world = {"player": {"wx": 1, "wy": 2, "wz": 3, "yaw": 4},
                 "markers": [{"wx": 5, "wy": 6, "wz": 7}]}
        with patch.object(live, "read_world", return_value=world):
            self.assertTrue(live.tick(object()))
        self.assertEqual(self.read("player.json")["wx"], 1)
        self.assertEqual(self.read("markers.json")["markers"][0]["wy"], 6)

    def test_invalid_vectors(self):
        self.assertTrue(live.valid_pos((0, 0, 0)))
        for vector in (None, (float("nan"), 0, 0),
                       (0, float("inf"), 0), (1e9, 0, 0)):
            self.assertFalse(live.valid_pos(vector))


if __name__ == "__main__":
    unittest.main()
