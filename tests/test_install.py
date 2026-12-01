import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "tools" / "install.py"
SKILLS = {"agent-handoff", "deliver-change", "model-reasoning-router", "route-goal"}


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.checkout = self.root / "отдельный клон"
        self.script = self.checkout / "tools" / "install.py"
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(INSTALLER, self.script)
        for skill in SKILLS:
            source = self.checkout / "skills" / skill / "SKILL.md"
            source.parent.mkdir(parents=True)
            source.write_text(f"# {skill}\n", encoding="utf-8")
        (self.checkout / "AGENTS.md").write_text("# Правила\n", encoding="utf-8")
        self.hooks = self.checkout / "adapters" / "codex" / "hooks.json"
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text('{"hooks": {}}', encoding="utf-8")

        self.project = self.root / "проект"
        self.project.mkdir()
        self.home = self.root / "домашний каталог"
        self.home.mkdir()
        self.codex = self.root / "профиль Codex"
        self.environment = dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.codex))

    def run_installer(self, *args, expected=0, command=None, environment=None):
        result = subprocess.run(
            [sys.executable, *(command or [self.script]), *args],
            cwd=self.project,
            env=environment or self.environment,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def assert_skill_link(self, root, name):
        link = root / ".agents" / "skills" / name
        self.assertEqual(link.readlink(), self.checkout / "skills" / name)
        self.assertTrue((link / "SKILL.md").is_file())

    def test_selected_project_skill_in_another_checkout(self):
        args = ("--project", ".", "--skill", "agent-handoff")
        self.run_installer("plan", *args)
        self.run_installer("status", *args, expected=1)
        self.assertEqual(list(self.project.iterdir()), [])
        self.run_installer("install", *args)
        self.assert_skill_link(self.project, "agent-handoff")
        self.assertEqual({path.name for path in self.project.iterdir()}, {".agents"})
        self.assertEqual({path.name for path in (self.project / ".agents/skills").iterdir()}, {"agent-handoff"})
        self.assertIn("linked", self.run_installer("install", *args).stdout)
        self.run_installer("status", *args)
        self.run_installer("remove", *args)
        self.run_installer("remove", *args)
        self.run_installer("status", *args, expected=1)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertFalse(self.codex.exists())

    def test_default_project_installs_all_skills(self):
        self.run_installer("install")
        skill_directory = self.project / ".agents" / "skills"
        self.assertEqual({path.name for path in skill_directory.iterdir()}, SKILLS)
        for skill in SKILLS:
            self.assert_skill_link(self.project, skill)
        self.assertFalse((self.project / "AGENTS.md").exists())
        self.assertFalse((self.project / "hooks.json").exists())

    def test_global_hooks_install_dependencies_and_profiles(self):
        args = ("--global", "--skill", "deliver-change", "--hooks", "--rules")
        self.run_installer("plan", *args)
        self.assertFalse(self.codex.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        self.run_installer("install", *args)
        for skill in SKILLS:
            self.assert_skill_link(self.home, skill)
        self.assertEqual((self.codex / "AGENTS.md").readlink(), self.checkout / "AGENTS.md")
        self.assertEqual((self.codex / "hooks.json").readlink(), self.hooks)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertFalse((self.home / ".codex").exists())
        self.run_installer("status", *args)
        self.run_installer("remove", "--global", "--skill", "agent-handoff", expected=1)
        self.assert_skill_link(self.home, "agent-handoff")
        self.run_installer("remove", *args)
        self.assertEqual(list(self.codex.iterdir()), [])
        self.assertEqual(list((self.home / ".agents" / "skills").iterdir()), [])

    def test_argument_validation(self):
        for args in (
            ("--hooks",),
            ("--project", ".", "--global"),
            ("--skill", "../agent-handoff"),
        ):
            with self.subTest(args=args):
                self.run_installer("install", *args, expected=2)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_conflict_blocks_the_entire_installation_and_preserves_foreign_links(self):
        rules = self.project / "AGENTS.md"
        foreign = self.root / "чужие правила"
        rules.symlink_to(foreign)
        result = self.run_installer("install", "--rules", expected=1)
        self.assertIn("conflict", result.stdout)
        self.assertFalse((self.project / ".agents").exists())
        self.run_installer("remove", "--rules")
        self.assertEqual(rules.readlink(), foreign)
        self.assertFalse(foreign.exists())

    def test_project_rule_shadowing_does_not_prevent_skill_install_or_rule_removal(self):
        args = ("--skill", "deliver-change")
        self.run_installer("install", "--rules", *args)
        override = self.project / "AGENTS.override.md"
        override.write_text("# Другие правила\n", encoding="utf-8")
        result = self.run_installer("status", "--rules", *args, expected=1)
        self.assertIn("shadowed", result.stdout)
        self.assertIn(str(override), result.stdout)
        self.run_installer("install", *args)
        self.run_installer("remove", "--rules", *args)
        self.assertFalse((self.project / "AGENTS.md").is_symlink())
        self.assertEqual(override.read_text(encoding="utf-8"), "# Другие правила\n")

    def test_symlinked_skill_parent_blocks_access_to_link_even_when_target_matches(self):
        redirect = self.root / "чужой каталог"
        redirect.mkdir()
        skill = redirect / "agent-handoff"
        skill.symlink_to(self.checkout / "skills" / "agent-handoff")
        (self.project / ".agents").mkdir()
        alias = self.project / ".agents" / "skills"
        alias.symlink_to(redirect)
        args = ("--skill", "agent-handoff")
        result = self.run_installer("plan", *args)
        self.assertIn("conflict", result.stdout)
        self.assertIn(str(alias), result.stdout)
        self.run_installer("install", *args, expected=1)
        self.run_installer("remove", *args)
        self.assertTrue(skill.is_symlink())

    def test_explicit_project_root_alias_resolves_to_existing_directory(self):
        alias = self.root / "путь к проекту"
        alias.symlink_to(self.project)
        self.run_installer("install", "--project", alias, "--skill", "agent-handoff")
        self.assert_skill_link(self.project, "agent-handoff")

    def test_default_codex_directory_symlink_is_a_conflict(self):
        self.codex.mkdir()
        (self.home / ".codex").symlink_to(self.codex)
        environment = dict(self.environment)
        del environment["CODEX_HOME"]
        result = self.run_installer("install", "--global", "--rules", expected=1, environment=environment)
        self.assertIn("conflict", result.stdout)
        self.assertEqual(list(self.codex.iterdir()), [])
        self.assertFalse((self.home / ".agents").exists())

    def test_failed_install_rolls_back_only_links_created_by_current_command(self):
        self.run_installer("install", "--skill", "agent-handoff")
        failure = """
import errno
import os
import runpy
import sys

symlink = os.symlink
def fail_on_third_skill(source, name, **kwargs):
    if name == 'model-reasoning-router':
        raise OSError(errno.EIO, 'сбой записи', name)
    symlink(source, name, **kwargs)

os.symlink = fail_on_third_skill
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        result = self.run_installer("install", command=["-c", failure, self.script], expected=1)
        self.assertIn("сбой записи", result.stderr)
        self.assert_skill_link(self.project, "agent-handoff")
        self.assertEqual({path.name for path in (self.project / ".agents/skills").iterdir()}, {"agent-handoff"})


if __name__ == "__main__":
    unittest.main()
