"""Проверки CLI заявок на пути в рабочих деревьях Git."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


CLAIMS = Path(__file__).resolve().parents[1] / "skills/delegate-work/scripts/claims.py"


class ClaimsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "проект с пробелом"
        self.repository.mkdir()
        self.env = {
            "HOME": str(self.root / "home"),
            "PATH": os.environ.get("PATH", os.defpath),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        self.git("init", "--quiet")

    def run_command(self, command, cwd=None):
        return subprocess.run(
            command, cwd=cwd or self.repository, env=self.env, text=True,
            encoding="utf-8", capture_output=True, timeout=10,
        )

    def git(self, *arguments, cwd=None):
        result = self.run_command(["git", *arguments], cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def claim_command(self, session, *arguments):
        return [sys.executable, "-I", str(CLAIMS), "--session-id", session, *arguments]

    def claims(self, session, *arguments, cwd=None, success=True):
        result = self.run_command(self.claim_command(session, *arguments), cwd)
        output = result.stdout + result.stderr
        if success:
            self.assertEqual(result.returncode, 0, output)
        else:
            self.assertNotEqual(result.returncode, 0, output)
        return output

    def test_empty_status_leaves_no_artifacts_and_claim_keeps_git_status_clean(self):
        exclude = self.repository / ".git/info/exclude"
        original_exclude = exclude.read_bytes() if exclude.exists() else None
        original_paths = set(self.root.rglob("*"))
        self.claims("owner-session", "status")
        self.assertEqual(set(self.root.rglob("*")), original_paths)
        self.assertEqual(exclude.read_bytes() if exclude.exists() else None, original_exclude)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

        self.claims("owner-session", "claim", "file with spaces.txt")
        status = self.claims("owner-session", "status")
        self.assertIn("file with spaces.txt", status)
        self.assertIn("owner-session", status)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_conflicts_with_same_path_parent_and_child_from_subdirectory(self):
        nested = self.repository / "src"
        nested.mkdir()
        self.claims("owner-session", "claim", "api", cwd=nested)

        for path in ("src/api", "src", "src/api/client.py"):
            with self.subTest(path=path):
                output = self.claims("other-session", "claim", path, success=False)
                self.assertIn("owner-session", output)
                self.assertIn("src/api", output)

        self.claims("other-session", "claim", "src/api_old")

    def test_conflicting_batch_leaves_every_new_path_available(self):
        self.claims("owner-session", "claim", "blocked")
        output = self.claims(
            "other-session", "claim", "free-first", "blocked", "free-last", success=False,
        )
        self.assertIn("owner-session", output)
        self.assertIn("blocked", output)
        self.claims("third-session", "claim", "free-first", "free-last")

    def test_codex_thread_defaults_to_owner_and_explicit_session_overrides_it(self):
        cli = [sys.executable, "-I", str(CLAIMS)]
        missing = self.run_command([*cli, "claim", "shared"])
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("CODEX_THREAD_ID", missing.stderr)

        self.env["CODEX_THREAD_ID"] = "codex-session"
        self.assertEqual(self.run_command([*cli, "claim", "shared"]).returncode, 0)
        result = self.claims("other-session", "claim", "shared", success=False)
        self.assertIn("codex-session", result)
        self.assertEqual(self.run_command([*cli, "release"]).returncode, 0)
        self.claims("other-session", "claim", "shared")
        self.assertIn("other-session", self.run_command([*cli, "status"]).stdout)

    def test_aliases_of_a_path_conflict_before_the_file_is_created(self):
        self.claims("owner-session", "claim", "Café.txt")
        self.claims("other-session", "claim", "CAFE\u0301.TXT", success=False)

    def test_repeated_claim_is_released_once_and_other_owner_keeps_claim(self):
        self.claims("owner-session", "claim", "shared-path")
        self.claims("owner-session", "claim", "./shared-path")
        self.claims("other-session", "claim", "other-path")

        self.run_command(self.claim_command("other-session", "release", "shared-path"))
        self.claims("third-session", "claim", "shared-path", success=False)

        self.claims("owner-session", "release", "shared-path")
        self.claims("third-session", "claim", "shared-path")
        self.claims("third-session", "claim", "other-path", success=False)

        self.claims("owner-session", "claim", "own-again")
        self.claims("owner-session", "release")
        self.claims("third-session", "claim", "own-again")
        self.claims("third-session", "claim", "other-path", success=False)

    def test_concurrent_requests_have_one_winner(self):
        sessions = ("first-session", "second-session")
        options = {
            "cwd": self.repository,
            "env": self.env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
        }
        first_command, second_command = (
            self.claim_command(session, "claim", "race-path") for session in sessions
        )
        with subprocess.Popen(first_command, **options) as first:
            with subprocess.Popen(second_command, **options) as second:
                results = []
                try:
                    for process in (first, second):
                        stdout, stderr = process.communicate(timeout=10)
                        results.append((process.returncode, stdout + stderr))
                except subprocess.TimeoutExpired:
                    for process in (first, second):
                        process.kill()
                    raise

        successes = [index for index, (code, _) in enumerate(results) if code == 0]
        self.assertEqual(len(successes), 1, results)
        winner, = successes
        _, conflict = results[1 - winner]
        self.assertIn(sessions[winner], conflict)
        self.assertIn("race-path", conflict)

    def test_linked_worktrees_have_independent_claims(self):
        probe = self.run_command(["git", "worktree", "add", "-h"])
        if "--orphan" not in probe.stdout + probe.stderr:
            self.skipTest("Git этой версии не создаёт связанный worktree без коммита")
        worktree = self.repository / "linked-worktree"
        self.git("worktree", "add", "--orphan", "-b", "claims-test", str(worktree))
        status_args = ("status", "--porcelain", "--untracked-files=all")
        original_status = self.git(*status_args)

        self.claims("first-session", "claim", "linked-worktree/new.txt", success=False)
        self.claims("first-session", "claim", "same-path")
        self.claims("second-session", "claim", "same-path", cwd=worktree)
        for cwd, owner, expected_status in (
            (self.repository, "first-session", original_status),
            (worktree, "second-session", ""),
        ):
            with self.subTest(cwd=cwd):
                conflict = self.claims("third-session", "claim", "same-path", cwd=cwd, success=False)
                self.assertIn(owner, conflict)
                self.assertIn("same-path", conflict)
                self.assertEqual(self.git(*status_args, cwd=cwd), expected_status)

    def test_claim_rejects_a_path_outside_worktree(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.repository / "shortcut").symlink_to(outside, target_is_directory=True)

        for path in ("../outside/new.txt", str(outside / "new.txt"), "shortcut/new.txt"):
            with self.subTest(path=path):
                self.claims("owner-session", "claim", "valid.txt", path, success=False)
        self.claims("other-session", "claim", "valid.txt")

    def test_claim_rejects_paths_owned_by_a_nested_repository(self):
        nested = self.repository / "nested"
        nested.mkdir()
        self.git("init", "--quiet", cwd=nested)
        (nested / "existing.txt").touch()

        for path in ("nested", "nested/existing.txt", "nested/new/path.txt"):
            with self.subTest(path=path):
                self.claims("outer-session", "claim", path, success=False)

        self.claims("nested-session", "claim", "existing.txt", "new/path.txt", cwd=nested)

    def test_claim_rejects_harness_directory_symlink(self):
        outside = self.root / "outside"
        outside.mkdir()
        harness = self.repository / ".harness"
        harness.symlink_to(outside, target_is_directory=True)

        self.claims("owner-session", "claim", "valid.txt", success=False)

        self.assertEqual(harness.readlink(), outside)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
