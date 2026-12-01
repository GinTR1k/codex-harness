"""Проверка обеих CLI сбора метрик на синтетических событиях, включая копии ответов."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent


def write_log(directory, role, parent, children, start, end):
    rows = []
    turn = f"turn-{role}"
    paths = {"leader": "/test", "stock": "/test/stock", "billing": "/test/stock/billing"}

    def event(second, category, **payload):
        rows.append({"timestamp": f"2030-01-01T00:00:{second:02d}Z", "type": category, "payload": payload})

    event(start, "session_meta", id=role, parent_thread_id=parent, agent_path=paths[role])
    event(start, "event_msg", type="task_started", turn_id=turn)
    event(start, "turn_context", turn_id=turn, model="gpt-6.2-sol", effort="medium")
    event(start, "response_item", type="message", role="user",
          content=[{"text": "<INSTRUCTIONS>Синтетическое задание</INSTRUCTIONS>"}])
    for child in children:
        event(start, "response_item", type="function_call", name="spawn_agent", call_id="launch",
              arguments=json.dumps({"fork_turns": "none"}))
        event(start, "event_msg", type="item_completed", turn_id=turn, thread_id=role, item={
            "type": "SubAgentActivity", "kind": "started", "agent_thread_id": child, "agent_path": paths[child],
            "id": "launch", "model": "gpt-6.2-sol", "reasoning_effort": "medium"})
    event(5, "response_item", type="custom_tool_call", name="exec", call_id="work")
    usage = {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 10, "total_tokens": 50}
    for _ in range(2):
        event(6, "token_usage_record", thread_id=role, turn_id=turn, response_id="sample-response",
              usage=usage, thread_token_usage=usage)
    event(end, "event_msg", type="task_complete", turn_id=turn)
    path = directory / (role + ".jsonl")
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


class MeasurementTest(unittest.TestCase):
    def test_nested_team(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            paths = [write_log(directory, *args) for args in [
                ("leader", "organizer", ["stock"], 1, 10),
                ("stock", "leader", ["billing"], 2, 9),
                ("billing", "stock", [], 3, 8),
            ]]
            for command in ([ROOT / "measure.py"], [ROOT / "topology/telemetry.py", "nested"]):
                with self.subTest(command=command):
                    run = subprocess.run([sys.executable, "-B", *command, *paths],
                                         check=True, capture_output=True, text=True)
                    data = json.loads(run.stdout)
                    self.assertEqual((data["threads"], data["depth"]), (3, 2))
                    self.assertEqual(data["leader"]["total_tokens"], 50)
                    self.assertEqual(data["team"]["total_tokens"], 150)
                    self.assertEqual(data["team"]["uncached_input_tokens"], 30)
                    self.assertEqual(data["leader"]["work_calls"], 1)
                    if "variant" in data:
                        self.assertEqual(data["active_turn_overlap_seconds"], 5)
                        self.assertEqual(data["leader"]["duration_seconds"], 9)
                    else:
                        self.assertEqual(data["elapsed_seconds"], 9)
                    self.assertNotIn("thread_id", run.stdout)
                    self.assertNotIn("sample-response", run.stdout)


if __name__ == "__main__":
    unittest.main()
