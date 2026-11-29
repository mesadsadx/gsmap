import importlib.util
import pathlib
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bridge_agent", ROOT / "bridge_agent.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class BridgeTests(unittest.TestCase):
    def test_read_file_cannot_escape_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "ok.txt").write_text("hello", encoding="utf-8")
            self.assertEqual(bridge.perform({"action": "read_file", "path": "ok.txt"},
                                            root, lambda _: False), "hello")
            for name in ("../other", "/etc/passwd", ".git/config", ".env"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    bridge.safe_file(root, name)

    def test_arbitrary_execution_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                bridge.perform({"action": "shell", "command": "whoami"},
                               pathlib.Path(directory), lambda _: True)

    def test_tests_require_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            result = bridge.perform({"action": "run_tests"},
                                    pathlib.Path(directory), lambda _: False)
            self.assertIn("DECLINED", result)


if __name__ == "__main__":
    unittest.main()
