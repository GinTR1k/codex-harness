"""Локальная проверка ожидания по состоянию команды."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/wait-for-completion/scripts/until.py"


class UntilTests(unittest.TestCase):
    def run_probe(self, code, timeout=4, *extra):
        with tempfile.TemporaryDirectory() as work:
            return subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--ready", "done", "--pending", "running",
                 "--interval", "0.01", "--timeout", str(timeout), *extra,
                 "--", sys.executable, "-I", "-c", code],
                cwd=work, text=True, capture_output=True, timeout=7)

    def test_waits_until_ready_without_shell(self):
        result = self.run_probe("""
from pathlib import Path
file = Path("state")
i = int(file.read_text()) + 1 if file.exists() else 0
file.write_text(str(i))
print(["queued", "running", "done"][i])
""", 4, "--pending", "queued")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "ready\n", ""))

    def test_wrong_state_and_probe_failure_never_match(self):
        for command in ["print('not done')", "print('private-data')", "print('done');exit(7)",
                        "print('done');print('private-data')"]:
            result = self.run_probe(command)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("private-data", result.stdout + result.stderr)

    def test_deadline_includes_probe_time_and_interval(self):
        for command in ["print('running')", "import time;time.sleep(5);print('done')"]:
            self.assertEqual(self.run_probe(command, 0.25).returncode, 124)

    def test_parameter_validation(self):
        for options in [("--pending", "done"), ("--interval", "nan"), ("--interval", "0")]:
            self.assertEqual(self.run_probe("exit(1)", 4, *options).returncode, 2)
