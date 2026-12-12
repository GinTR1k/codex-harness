import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/manage-context/scripts/context.py"


class ContextCliTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def cli(self, *args, data=b""):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args],
            input=data,
            capture_output=True,
            check=False,
            timeout=5,
        )

    def result(self, process):
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, b"")
        return json.loads(process.stdout)

    def test_log_summary_hides_source_text_by_default(self):
        process = self.cli(
            "logs", "--context", "1",
            data=b"start secret-before\nERROR secret-error\nwarning secret-after\nFAILED second\n",
        )
        self.assertEqual(self.result(process), {
            "lines_seen": 4,
            "error_markers": 2,
            "first_error_line": 2,
            "context_start": 1,
            "context_end": 3,
            "input_truncated": False,
        })

    def test_clean_log_excerpt_contains_context_of_first_error(self):
        result = self.result(self.cli(
            "logs", "--context", "1", "--show-text",
            data=b"unrelated\nversion loaded\nAssertionError: expected 2\nexit 1\nERROR retry\n",
        ))
        self.assertEqual(result["excerpt"], ["version loaded", "AssertionError: expected 2", "exit 1"])
        self.assertEqual(result["error_markers"], 2)

    def test_log_input_and_excerpt_are_bounded(self):
        first_line = b"ERROR " + b"x" * 200 + b"\n"
        result = self.result(self.cli(
            "logs", "--show-text", "--max-input-bytes", str(len(first_line)),
            data=first_line + b"FAILED outside range\n",
        ))
        self.assertTrue(result["input_truncated"])
        self.assertEqual(result["lines_seen"], 1)
        self.assertEqual(result["error_markers"], 1)
        self.assertLessEqual(len(result["excerpt"][0]), 160)

    def test_log_limit_at_eof_is_not_reported_as_truncated(self):
        result = self.result(self.cli("logs", "--max-input-bytes", "6", data=b"ready\n"))
        self.assertFalse(result["input_truncated"])
        self.assertIsNone(result["first_error_line"])

    def test_json_selects_keys_and_array_indexes_without_printing_neighbors(self):
        path = self.directory / "result.json"
        path.write_text('{"items":[{"status":"ok","secret":"never-print"}]}', encoding="utf-8")
        args = ("json", str(path), "items", "0", "status")
        self.assertEqual(self.result(self.cli(*args)), {"type": "str", "length": 2})
        self.assertEqual(self.result(self.cli(*args, "--show-value")), {"type": "str", "length": 2, "value": "ok"})

    def test_json_bounds_read_and_selected_value(self):
        path = self.directory / "large.json"
        path.write_text(json.dumps({"large": "x" * 5000}), encoding="utf-8")
        result = self.result(self.cli("json", "--show-value", str(path), "large"))
        self.assertEqual(result, {"type": "str", "length": 5000, "value_omitted": "output_limit"})
        process = self.cli("json", "--max-input-bytes", "20", str(path), "large")
        self.assertEqual(process.returncode, 1)
        self.assertEqual(process.stdout, b"")

    def test_diagnostics_do_not_repeat_paths_arguments_or_input(self):
        path = self.directory / "synthetic-secret-filename.json"
        path.write_text('{"key":"synthetic-secret-value"', encoding="utf-8")
        malformed = self.cli("json", str(path), "key")
        path.write_text('{"key":"synthetic-secret-value"}', encoding="utf-8")
        unknown_path = self.cli("json", str(path), "synthetic-secret-selector")
        command_error = self.cli("logs", "--synthetic-secret-argument")
        missing_file = self.cli("json", str(path.with_suffix(".missing")), "key")
        for process, status in (
            (malformed, 1), (unknown_path, 1), (command_error, 2), (missing_file, 1),
        ):
            with self.subTest(status=status, stderr=process.stderr):
                self.assertEqual(process.returncode, status)
                self.assertEqual(process.stdout, b"")
                self.assertIn(b"context.py:", process.stderr)
                self.assertNotIn(b"synthetic-secret", process.stderr)


if __name__ == "__main__":
    unittest.main()
