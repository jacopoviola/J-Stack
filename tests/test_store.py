import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import jstack_store
from jstack_store import locked


NAME = "execution.json"


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.initial = dict(sequence=7, epoch=2)
        with locked(self.root) as store:
            store.write(NAME, self.initial)

    def child(self, body):
        code = """import os, sys
sys.path.insert(0, sys.argv[1])
from jstack_store import locked
""" + body
        subprocess.run([sys.executable, "-IB", "-c", code,
                        str(Path(jstack_store.__file__).parent), str(self.root)],
                       check=True, timeout=5)

    def test_contention_and_restart(self):
        with locked(self.root) as store:
            store.cas(NAME, 7, 2, dict(sequence=8, epoch=3))
            self.child("""
try:
    with locked(sys.argv[2]):
        raise AssertionError("second owner admitted")
except BlockingIOError:
    pass
""")
        with self.assertRaises(ValueError):
            store.read(NAME)
        self.child("""
with locked(sys.argv[2]) as store:
    store.cas("execution.json", 8, 3, dict(sequence=9, epoch=3))
    os._exit(0)
""")
        with locked(self.root) as store:
            self.assertEqual(store.read(NAME), dict(sequence=9, epoch=3))

    def test_failed_compare_or_bad_transition_never_writes(self):
        with locked(self.root) as store:
            for args in [(6, 2, 7, 2), (7, 1, 8, 2), (7, 2, 7, 2),
                         (7, 2, 9, 2), (7, 2, 8, 1), (7, 2, 8, 4), (7, 2, 8.0, 3)]:
                seq, epoch, new_seq, new_epoch = args
                with self.subTest(args=args), self.assertRaises(ValueError):
                    store.cas(NAME, seq, epoch, dict(sequence=new_seq, epoch=new_epoch))
                self.assertEqual(store.read(NAME), self.initial)

    def test_crash_before_replace_preserves_previous_commit(self):
        self.child("""
with locked(sys.argv[2]) as store:
    os.replace = lambda *a, **k: os._exit(0)
    store.cas("execution.json", 7, 2, dict(sequence=8, epoch=2))
    raise AssertionError("expected simulated crash")
""")
        with locked(self.root) as store:
            self.assertEqual(store.read(NAME), self.initial)

    def test_fsync_failure(self):
        with locked(self.root) as store:
            with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
                store.write(NAME, {})
            self.assertEqual(store.read(NAME), self.initial)
            with patch.object(os, "fsync", side_effect=[None, OSError]), self.assertRaises(OSError):
                store.cas(NAME, 7, 2, dict(sequence=8, epoch=2))
            with self.assertRaises(ValueError):
                store.cas(NAME, 7, 2, dict(sequence=8, epoch=2))

    def test_invalid_json_and_paths(self):
        with locked(self.root) as store:
            for bad in ['{"x":{"z":0,"z":1}}', "NaN", "Infinity", "-Infinity", "1e999"]:
                (self.root / NAME).write_text(bad)
                with self.assertRaises(ValueError):
                    store.read(NAME)
            with self.assertRaises(ValueError):
                store.write(NAME, {"cost": float("inf")})
            with self.assertRaises(ValueError):
                store.read("../other.json")
            (self.root / "alias").symlink_to(NAME)
            with self.assertRaises(OSError):
                store.read("alias")


if __name__ == "__main__":
    unittest.main()
