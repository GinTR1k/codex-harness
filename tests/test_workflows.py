"""Проверки правил, доступных без дополнительных профилей и сетевых запросов."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"


def read(path):
    return path.read_text(encoding="utf-8")


class WorkflowTests(unittest.TestCase):
    def test_select_context_before_large_reads(self):
        skill = read(SKILLS / "delegate-work/SKILL.md")
        for term in ("Самостоятельно", "Выборочно", "Только сводки",
                     "независимая проверка", "вернись к выборочному чтению"):
            self.assertIn(term, skill)

    def test_isolation_precedes_benchmark(self):
        skill = read(SKILLS / "deliver-change/SKILL.md")
        self.assertLess(skill.index("проверь зависимости и изоляцию"), skill.index("pytest -n 2"))
        for term in ("код выхода", "медианы", "состав тестов", "пропуски", "последовательный"):
            self.assertIn(term, skill)

    def test_technology_selection_is_reachable_without_global_rules(self):
        guide = SKILLS / "deliver-change/technology-selection.md"
        for path in (SKILLS / "deliver-change/SKILL.md", SKILLS / "idea-to-spec/SKILL.md",
                     ROOT / "AGENTS.md", ROOT / "docs/guide.md"):
            with self.subTest(path=path):
                link = read(path).split("](")
                targets = [part.split(")", 1)[0] for part in link[1:]]
                self.assertIn(guide, [(path.parent / s).resolve() for s in targets
                                      if s.endswith("technology-selection.md")])
        for term in ("альтернатив", "первоисточник", "одинаковых", "замер", "без поиска"):
            self.assertIn(term, read(guide))
