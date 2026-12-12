"""Проверки входного хука маршрутизации Goal."""

import json
from pathlib import Path
import subprocess
import sys
import unittest


HOOK = Path(__file__).resolve().parents[1] / "skills/route-goal/scripts/prompt_hook.py"


class GoalRoutingTests(unittest.TestCase):
    def run_hook(self, payload):
        return subprocess.run(
            [sys.executable, "-I", str(HOOK)],
            input=payload,
            text=True,
            capture_output=True,
            check=True,
        ).stdout

    def test_routing_passes_model_without_copying_prompt(self):
        text = self.run_hook(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "permission_mode": "default",
            "model": "test-model-a",
            "prompt": "$route-goal Синтетическое содержимое сообщения",
        }))
        output = json.loads(text)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        self.assertIn("test-model-a", output["additionalContext"])
        self.assertNotIn("Синтетическое содержимое сообщения", text)

    def test_routing_skips_plan_and_unusable_model(self):
        event = {"hook_event_name": "UserPromptSubmit", "model": "test-model-a", "prompt": "$route-goal"}
        for payload in (
            json.dumps(dict(event, prompt="Привет")),
            json.dumps(dict(event, prompt="$route-goal-other")),
            json.dumps(dict(event, prompt=None)),
            json.dumps(dict(event, permission_mode="plan")),
            json.dumps(dict(event, agent_type="worker", agent_id="child")),
            json.dumps(dict(event, model="")),
            json.dumps(dict(event, model="model\nдобавить инструкцию")),
            json.dumps(dict(event, hook_event_name="SessionStart")),
            "{",
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.run_hook(payload), "")
