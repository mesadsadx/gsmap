import importlib.util
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("diagnose_player", ROOT / "diagnose_player.py")
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


class MotionTests(unittest.TestCase):
    def test_accumulates_movement(self):
        prev = {"tracked": {100: (90000006, (1., 2., 3.))}}
        curr = {"tracked": {100: (90000006, (4., 2., 3.))}}
        motion = {}
        changed = diag.update_motion(motion, prev, curr)
        self.assertEqual(len(changed), 1)
        self.assertEqual(motion[100]["meters"], 3.)
        self.assertEqual(motion[100]["moves"], 1)

    def test_does_not_match_reused_pointer(self):
        prev = {"tracked": {100: (90000006, (1., 2., 3.))}}
        curr = {"tracked": {100: (20000001, (400., 2., 3.))}}
        motion = {}
        self.assertEqual(diag.update_motion(motion, prev, curr), [])
        self.assertEqual(motion, {})


if __name__ == "__main__":
    unittest.main()
