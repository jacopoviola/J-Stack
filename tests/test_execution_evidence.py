import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "bin/jstack_evidence.py"


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".jstack").mkdir()
        self.source = self.root / "input"
        self.source.write_text("A")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "input"], cwd=self.root, check=True)

    def call(self, action, code=None):
        args = [sys.executable, str(TOOL), action, "--label", "example"]
        if code is not None:
            args.extend(["--", sys.executable, "-c", code])
        return subprocess.run(args, cwd=self.root, capture_output=True, text=True)

    def test_steady_then_changed(self):
        self.assertEqual(self.call("check").returncode, 2)
        self.assertEqual(self.call("run", "assert open('input').read() == 'A'").returncode, 0)
        self.assertEqual(self.call("check").stdout.strip(), "FRESH")
        self.source.write_text("B")
        self.assertEqual(self.call("check").returncode, 3)

    def test_mutation_cannot_certify_either_version(self):
        result = self.call("run", "assert open('input').read() == 'A'; open('input','w').write('B')")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.call("check").stdout.strip(), "FAIL")
        record = json.loads((self.root / ".jstack/evidence.jsonl").read_text())
        self.assertNotEqual(record["input_fingerprint"], record["fingerprint"])
        self.assertEqual(record["command_exit_code"], 0)
        self.source.write_text("A")
        self.assertEqual(self.call("check").stdout.strip(), "FAIL")

    def test_added_file_invalidates_previous_success(self):
        self.assertEqual(self.call("run", "pass").returncode, 0)
        self.assertEqual(self.call("run", "open('generated','w').close()").returncode, 3)
        self.assertEqual(self.call("check").returncode, 1)

    def test_preserve_command_failure(self):
        self.assertEqual(self.call("run", "raise SystemExit(9)").returncode, 9)
        self.assertEqual(self.call("check").returncode, 1)

    def test_ledger_writes_are_outside_source(self):
        self.assertEqual(self.call("run", "open('.jstack/note','w').close()").returncode, 0)
        self.assertEqual(self.call("check").returncode, 0)


if __name__ == "__main__":
    unittest.main()
