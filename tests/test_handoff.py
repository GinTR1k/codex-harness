"""Проверки навыка передачи состояния задачи."""

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HANDOFF = ROOT / "skills" / "agent-handoff" / "scripts" / "handoff.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.handoff = load_module("harness_handoff", HANDOFF)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name).resolve() / "проект"
        self.cwd.mkdir()

    def invoke_hook(self, session_id, source="compact"):
        event = {
            "hook_event_name": "SessionStart", "source": source,
            "cwd": str(self.cwd), "session_id": session_id,
        }
        output = io.StringIO()
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))), \
                patch("sys.stdout", output), \
                patch.object(self.handoff, "project_decisions", return_value=""), \
                patch("os.open", wraps=os.open) as open_file, \
                patch("os.stat", wraps=os.stat) as stat_file:
            self.handoff.session_start_hook()
        open_file.assert_not_called()
        stat_file.assert_not_called()
        return json.loads(output.getvalue())

    def test_compact_points_to_session_path_without_creating_or_reading_note(self):
        note_dir = self.cwd / ".harness/handoff"
        note_dir.mkdir(parents=True)
        secret = "не включать содержимое заметки"
        (note_dir / "session-one.md").write_text(secret, encoding="utf-8")
        response = self.invoke_hook("session-two")
        context = response["hookSpecificOutput"]["additionalContext"]
        expected = str(note_dir / "session-two.md")
        self.assertIn(json.dumps(expected), context)
        self.assertNotIn(secret, context)
        self.assertFalse((note_dir / "session-two.md").exists())
        self.assertEqual(sorted(p.name for p in note_dir.iterdir()), ["session-one.md"])

    def test_init_preserves_existing_content_and_sessions_are_separate(self):
        one = self.handoff.handoff_path(self.cwd, "session-one", create=True)
        one.write_text("сохранить", encoding="utf-8")
        self.assertEqual(self.handoff.handoff_path(self.cwd, "session-one", create=True), one)
        two = self.handoff.handoff_path(self.cwd, "session-two", create=True)
        self.assertNotEqual(one, two)
        self.assertEqual(one.read_text(encoding="utf-8"), "сохранить")
        self.assertIn("Состояние задачи", two.read_text(encoding="utf-8"))

    def test_check_reports_ids_only_and_never_approves_legacy_notes(self):
        def check():
            return subprocess.run([sys.executable, "-I", str(HANDOFF), "check",
                                   "--session-id", "demo"], cwd=self.cwd, capture_output=True, text=True)
        self.assertEqual(check().returncode, 1)
        self.assertFalse((self.cwd / ".harness").exists())
        note = self.handoff.handoff_path(self.cwd, "demo", create=True)
        self.assertEqual(check().returncode, 2)
        complete = "## Критерии приёмки\n- [x] R1 | Cборка | тест на стенде прошёл\n"
        note.write_text(complete + "- [ ] R2 | личный текст | запрос с телефона\n")
        result = check()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"total": 2, "pending": ["R2"]})
        note.write_text(complete + "### Клиент\n- [ ] R2 | Вход | открыть приложение\n")
        self.assertEqual(json.loads(check().stdout)["pending"], ["R2"])
        note.write_text(complete + "#TODO\n- [ ] R2 | Вход | открыть приложение\n")
        self.assertNotEqual(check().returncode, 0)
        note.write_text(complete)
        self.assertEqual(check().returncode, 0)
        for value in ("прежняя заметка", complete + "- [x] R1 | A | B", complete + "- ошибка",
                      complete + "- [x] R3 | A |  ", complete + "я"*140000):
            note.write_text(value)
            self.assertEqual(check().returncode, 1)
            self.assertEqual(note.read_text(), value)
        note.unlink()
        note.symlink_to(HANDOFF)
        self.assertEqual(check().returncode, 1)

    def test_init_rejects_path_escape_and_linked_directory(self):
        with self.assertRaises(ValueError):
            self.handoff.handoff_path(self.cwd, "../другая", create=True)
        elsewhere = self.cwd.parent / "другой-проект"
        elsewhere.mkdir()
        (self.cwd / ".harness").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(OSError):
            self.handoff.handoff_path(self.cwd, "session-one", create=True)
        self.assertEqual(list(elsewhere.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
