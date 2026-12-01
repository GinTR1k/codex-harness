"""Регрессионные проверки CLI памяти проекта и установленного SessionStart."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
MEMORY = ROOT / "skills/agent-handoff/scripts/project_memory.py"


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.state = self.root / "state"
        self.storage = self.state / "codex-harness/projects"
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", os.defpath),
            "XDG_STATE_HOME": str(self.state),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }

    def run_command(self, command, *, cwd, expected=0, **options):
        result = subprocess.run(
            command, cwd=cwd, env=self.env, text=True, encoding="utf-8",
            capture_output=True, timeout=10, **options,
        )
        if expected is None:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        else:
            self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def make_folder(self, relative):
        folder = self.root / relative
        folder.mkdir(parents=True)
        return folder

    def make_repository(self, relative):
        folder = self.make_folder(relative)
        self.run_command(["git", "init", "--quiet"], cwd=folder)
        return folder

    def memory(self, cwd, *arguments, expected=0):
        return self.run_command(
            [sys.executable, "-I", str(MEMORY), "--cwd", str(cwd), *arguments],
            cwd=self.root, expected=expected,
        )

    def memory_path(self, cwd):
        path = Path(self.memory(cwd, "path").strip())
        self.assertEqual(path.parent, self.storage)
        return path

    def install_hook(self):
        skill = self.home / ".agents/skills/agent-handoff"
        if not skill.exists():
            skill.parent.mkdir(parents=True, exist_ok=True)
            skill.symlink_to(MEMORY.parents[1], target_is_directory=True)
        config = json.loads((ROOT / "adapters/codex/hooks.json").read_text(encoding="utf-8"))
        definition, = config["hooks"]["SessionStart"]
        self.assertEqual(set(definition["matcher"].split("|")), {"startup", "resume", "compact", "fork"})
        hook, = definition["hooks"]
        self.assertEqual(hook["type"], "command")
        return hook["command"]

    def hook_context(self, command, cwd, source):
        event = {
            "hook_event_name": "SessionStart", "source": source,
            "cwd": str(cwd), "session_id": "memory-test",
        }
        output = self.run_command(command, cwd=self.root, input=json.dumps(event), shell=True)
        response = json.loads(output)["hookSpecificOutput"]
        self.assertEqual(response["hookEventName"], "SessionStart")
        return response["additionalContext"]

    def test_reading_empty_memory_does_not_create_storage(self):
        repository = self.make_repository("проект с пробелом")
        with_explicit_path = self.memory_path(repository)
        from_working_directory = self.run_command(
            [sys.executable, "-I", str(MEMORY), "path"], cwd=repository,
        )
        self.assertEqual(Path(from_working_directory.strip()), with_explicit_path)
        self.assertEqual(self.memory(repository, "show"), "")
        self.assertFalse(self.state.exists())

    def test_set_replaces_one_record_and_forget_preserves_others(self):
        repository = self.make_repository("project")
        storage = self.memory_path(repository)
        old = "Первоначальное решение"
        new = "Действующее решение. Причина замены"
        other = "Независимое решение"
        self.memory(repository, "set", "architecture", old)
        self.memory(repository, "set", "workflow", other)
        self.assertEqual(len(list(storage.glob("*.md"))), 2)
        self.memory(repository, "set", "architecture", new)
        contents = self.memory(repository, "show")
        self.assertIn(new, contents)
        self.assertIn(other, contents)
        self.assertNotIn(old, contents)
        self.assertEqual(len(list(storage.glob("*.md"))), 2)
        self.memory(repository, "forget", "architecture")
        remaining = self.memory(repository, "show")
        self.assertNotIn(new, remaining)
        self.assertIn(other, remaining)
        self.assertEqual(len(list(storage.glob("*.md"))), 1)
        self.memory(repository, "forget", "workflow")
        self.assertEqual(self.memory(repository, "show"), "")
        self.assertEqual(list(storage.glob("*.md")), [])
        self.assertFalse((repository / ".harness").exists())

    def test_set_rejects_multiline_text_and_preserves_existing_record(self):
        repository = self.make_repository("project")
        self.memory(repository, "set", "workflow", "Действующее решение")
        self.memory(repository, "set", "workflow", "Первая строка\nВторая строка", expected=None)
        contents = self.memory(repository, "show")
        self.assertIn("Действующее решение", contents)
        self.assertNotIn("Первая строка", contents)
        self.assertNotIn("Вторая строка", contents)

    def test_git_subdirectories_share_memory_and_same_named_repositories_do_not(self):
        first = self.make_repository("first/project")
        second = self.make_repository("second/project")
        nested = self.make_folder("first/project/docs/examples")
        self.assertEqual(self.memory_path(nested), self.memory_path(first))
        self.assertNotEqual(self.memory_path(first), self.memory_path(second))
        self.memory(nested, "set", "workflow", "Решение первого репозитория")
        self.memory(second, "set", "workflow", "Решение второго репозитория")
        self.assertIn("Решение первого репозитория", self.memory(first, "show"))
        self.assertNotIn("Решение второго репозитория", self.memory(first, "show"))
        self.assertIn("Решение второго репозитория", self.memory(second, "show"))
        self.assertNotIn("Решение первого репозитория", self.memory(second, "show"))

    def test_linked_git_worktree_shares_memory(self):
        repository = self.make_repository("project")
        worktree = self.root / "linked-worktree"
        probe = subprocess.run(
            ["git", "worktree", "add", "-h"], cwd=repository, env=self.env,
            text=True, encoding="utf-8", capture_output=True, timeout=10,
        )
        if "--orphan" not in probe.stdout + probe.stderr:
            self.skipTest("Git этой версии не создаёт связанный worktree без коммита")
        self.run_command(
            ["git", "worktree", "add", "--orphan", "-b", "memory-test", str(worktree)],
            cwd=repository,
        )
        self.memory(worktree, "set", "workflow", "Общее решение рабочих деревьев")
        self.assertEqual(self.memory_path(worktree), self.memory_path(repository))
        self.assertIn("Общее решение рабочих деревьев", self.memory(repository, "show"))

    def test_same_named_non_git_folders_have_separate_memory(self):
        first = self.make_folder("first/project")
        second = self.make_folder("second/project")
        self.assertNotEqual(self.memory_path(first), self.memory_path(second))
        self.memory(first, "set", "workflow", "Решение обычного каталога")
        self.assertIn("Решение обычного каталога", self.memory(first, "show"))
        self.assertEqual(self.memory(second, "show"), "")

    def test_hook_output_limit_preserves_complete_utf8_records(self):
        repository = self.make_repository("project")
        records = [f"Решение {index} " + "я" * 1800 for index in range(5)]
        for index, record in enumerate(records):
            self.memory(repository, "set", f"record-{index}", record)
        full = self.memory(repository, "show")
        limited = self.memory(repository, "show", "--for-hook")
        for record in records:
            self.assertIn(record, full)
        self.assertLessEqual(len(limited.encode("utf-8")), 16 * 1024)
        self.assertIn("выполните show", limited)
        rows = limited.splitlines()[:-1]
        self.assertGreater(len(rows), 0)
        self.assertLess(len(rows), len(records))
        self.assertTrue(set(rows).issubset(full.splitlines()))

    def test_installed_session_start_includes_only_current_project_memory(self):
        repository = self.make_repository("first/project")
        other = self.make_repository("second/project")
        nested = self.make_folder("first/project/docs")
        command = self.install_hook()
        description = "Решение текущего проекта"
        foreign = "Решение соседнего проекта"
        note = nested / ".harness/handoff/memory-test.md"
        note.parent.mkdir(parents=True)
        note.write_text("Содержимое заметки этой сессии", encoding="utf-8")
        self.memory(repository, "set", "workflow", description)
        self.memory(other, "set", "workflow", foreign)
        for source in ("startup", "resume", "compact", "fork"):
            with self.subTest(source=source):
                context = self.hook_context(command, nested, source)
                self.assertIn(json.dumps(str(note)), context)
                self.assertIn(description, context)
                self.assertNotIn(foreign, context)
                self.assertNotIn("Содержимое заметки этой сессии", context)

    def test_installed_session_start_keeps_handoff_when_storage_is_blocked(self):
        repository = self.make_repository("project")
        command = self.install_hook()
        note = repository / ".harness/handoff/memory-test.md"
        context = self.hook_context(command, repository, "startup")
        self.assertIn(json.dumps(str(note)), context)
        self.assertFalse(self.state.exists())
        self.state.write_text("Посторонний файл", encoding="utf-8")
        context = self.hook_context(command, repository, "resume")
        self.assertIn(json.dumps(str(note)), context)
        self.assertFalse(note.exists())
        self.assertEqual(self.state.read_text(encoding="utf-8"), "Посторонний файл")

    def test_linked_record_does_not_expose_or_change_external_file(self):
        repository = self.make_repository("project")
        storage = self.memory_path(repository)
        self.memory(repository, "set", "workflow", "Решение проекта")
        record, = storage.glob("*.md")
        record.unlink()
        external = self.root / "outside.md"
        outside_text = "Данные вне хранилища\n"
        external.write_text(outside_text, encoding="utf-8")
        record.symlink_to(external)
        self.memory(repository, "set", "valid", "Безопасное решение")

        contents = self.memory(repository, "show")
        self.assertIn("Безопасное решение", contents)
        self.assertNotIn(outside_text.strip(), contents)
        command = self.install_hook()
        context = self.hook_context(command, repository, "resume")
        self.assertIn("Безопасное решение", context)
        self.assertNotIn(outside_text.strip(), context)
        self.memory(repository, "set", "workflow", "Новое значение", expected=None)
        self.memory(repository, "forget", "workflow", expected=None)
        self.assertTrue(record.is_symlink())
        self.assertEqual(external.read_text(encoding="utf-8"), outside_text)


if __name__ == "__main__":
    unittest.main()
