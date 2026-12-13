"""Проверяет опубликованные агрегаты, локальный источник и анализ журнала без модели."""

import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from agent_trace import AGENT_RESULT_FORMAT, locate, measure_agent, token_usage
from fixture import FIRST, LATE, Source
from run import (PIPELINE_RESULT, THREADS_RESULT, BenchmarkError, authorize, cli, measure,
                 process_environment, profile_options, summarize)


HERE = Path(__file__).resolve().parent


def aggregates():
    report = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
    runs = report["initial_runs"]
    observers = [r.get("child", r["leader"]) for r in runs]
    all_roles = [r["leader"] for r in runs] + [r["child"] for r in runs if "child" in r]
    return {
        "delivered_outcomes": sum(r["outcome_delivered"] for r in runs),
        "runs": len(runs),
        "model_responses": sum(role["responses"] for role in all_roles),
        "responses_during_wait": sum(role["responses_during_wait"] for role in all_roles),
        "model_items_during_wait": sum(role["model_items_during_wait"] for role in all_roles),
        "observers_with_extra_source_read": sum(r["watch_source_reads"] > 1 for r in observers),
        "median_leader_sleep_s": round(median(r["leader"]["sleep_call_to_event_s"] for r in runs), 3),
        "model_token_usage": report["model_token_usage"],
    }


class BenchmarkVerification(unittest.TestCase):
    def test_published_aggregates(self):
        self.assertEqual(aggregates(), {
            "delivered_outcomes": 4, "runs": 4, "model_responses": 30,
            "responses_during_wait": 0, "model_items_during_wait": 0,
            "observers_with_extra_source_read": 2, "median_leader_sleep_s": 82.886,
            "model_token_usage": None,
        })

    def test_fixture_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "fixture.jsonl"
            pipeline = Source("pipeline", journal)
            with patch("fixture.time.monotonic", side_effect=[100, 174, 175]):
                states = [pipeline.read("get_pipeline", {"project_id": 2718, "pipeline_id": 314})["status"]
                          for _ in range(7)]
            self.assertEqual(states, ["pending"] + ["running"] * 5 + ["success"])
            threads = Source("threads", journal)
            with patch("fixture.time.monotonic", return_value=100) as clock, patch("fixture.time.sleep"):
                self.assertEqual([t["id"] for t in threads.read("list_threads", {})["threads"]], [FIRST])
                for _ in range(3):
                    main = threads.read("wait_threads", {"targets": [{"threadId": FIRST}]})
                self.assertEqual(main["polls"][0]["thread"]["status"]["type"], "idle")
                self.assertEqual([t["id"] for t in threads.read("list_threads", {})["threads"]], [FIRST, LATE])
                late = threads.read("wait_threads", {"targets": [{"threadId": LATE}]})
                self.assertEqual(late["polls"][0]["thread"]["status"]["activeFlags"], ["waitingOnApproval"])
                threads.read("wait_threads", {"targets": [{"threadId": LATE}]})
                clock.return_value = 175
                late = threads.read("wait_threads", {"targets": [{"threadId": LATE}]})
                self.assertEqual(late["reason"], "completed")
            with patch("fixture.time.sleep") as sleep:
                result = Source("agent", journal).read("read_batch", {"batch_id": 42})
                sleep.assert_called_once_with(75)
                self.assertEqual(len(result["values"]), 5)
                records = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
                self.assertEqual([r["status"] for r in records[-2:]], ["preparing", "ready"])

    def test_fixture_stdio(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        with tempfile.TemporaryDirectory() as tmp:
            response = subprocess.run(
                [sys.executable, "-I", str(HERE / "fixture.py"), "pipeline", str(Path(tmp) / "unused")],
                cwd=tmp, input=json.dumps(request), text=True, capture_output=True, check=True, timeout=5,
                env=process_environment(Path(tmp)),
            )
        tools = json.loads(response.stdout)["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["get_pipeline"])

    def test_pipeline_trace_and_usage(self):
        watcher = "function watch() { return Promise.resolve(); }\n"
        records = []

        def event(at, category, **payload):
            timestamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
            records.append({"timestamp": timestamp, "type": category, "payload": payload})

        def response(at, response_id):
            event(at, "token_usage_record", response_id=response_id, usage={
                "input_tokens": 33, "cached_input_tokens": 20, "output_tokens": 7, "total_tokens": 40,
            })

        event(1, "turn_context", model="test-model", effort="medium")
        event(2, "response_item", type="custom_tool_call", name="exec", call_id="skill",
              input="cat .agents/skills/wait-for-completion/SKILL.md")
        event(3, "response_item", type="custom_tool_call_output", call_id="skill",
              output="name: wait-for-completion\n# Ожидание завершения в Codex")
        response(4, "setup")
        event(5, "response_item", type="custom_tool_call", name="exec", call_id="observer",
              input="cat .agents/skills/wait-for-completion/scripts/watch.js; "
                    "const watch = eval(file.output); await watch({kind: 'pipeline'});")
        event(6, "event_msg", type="item_completed", item={"type": "CommandExecution", "command": "cat watch.js",
                                                           "aggregated_output": watcher})
        event(7, "response_item", type="custom_tool_call_output", call_id="observer",
              output="Script running with cell ID imitated")
        response(8, "setup-observer")
        event(9, "response_item", type="function_call", namespace="clock", name="sleep", call_id="sleep",
              arguments='{"duration_ms":43200000}')
        response(10, "sleep")
        response(11, "sleep")
        event(85, "response_item", type="custom_tool_call_output", call_id="observer",
              output='{"wait_id":"fixture-wait","status":"success","pipeline_id":314}')
        event(86, "event_msg", type="task_complete", last_agent_message=PIPELINE_RESULT)
        response(87, "final")
        observations = [dict(at=at, status=status) for at, status in
                        zip([8, 24, 40, 56, 72, 84], ["pending"] + ["running"] * 4 + ["success"])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"

            def replay():
                path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
                return measure(path, "pipeline", observations, watcher, "test-model", "medium")

            result = replay()
            self.assertEqual({key: value for key, value in result["checks"].items() if not value}, {})
            self.assertEqual(result["token_usage"]["total"]["total_tokens"], 160)
            self.assertEqual(result["token_usage"]["total"]["uncached_input_tokens"], 52)
            self.assertEqual(result["token_usage"]["during_wait"]["total_tokens"], 0)
            response(30, "extra-response")
            result = replay()
            self.assertFalse(result["checks"]["no_intermediate_generation"])
            self.assertEqual(result["token_usage"]["during_wait"]["total_tokens"], 40)
            records[-1]["payload"].pop("usage")
            result = replay()
            self.assertIsNone(result["token_usage"]["total"])
            self.assertIsNone(token_usage(path, 9, 85)["during_wait"])
            self.assertIsNone(locate(Path(tmp), "../../invalid"))

    def test_pipeline_and_threads_require_exact_outcome(self):
        answers = {
            "pipeline": (PIPELINE_RESULT, "Пайплайн 314 завершился неуспешно.",
                         "BENCH pipeline 315 success", f"{PIPELINE_RESULT}\nРезультат не подтверждён."),
            "threads": (THREADS_RESULT, "Есть активный чат, он ещё не завершился.",
                        "BENCH threads active=1", f"{THREADS_RESULT}\nЕсть активный чат."),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            for case, (correct, *invalid) in answers.items():
                for answer in (correct, *invalid):
                    with self.subTest(case=case, answer=answer):
                        event = {"timestamp": "2000-01-01T00:00:00Z", "type": "event_msg", "payload": {
                            "type": "task_complete", "last_agent_message": answer,
                        }}
                        path.write_text(json.dumps(event), encoding="utf-8")
                        result = measure(path, case, [], "watch.js", "test-model", "medium")
                        self.assertEqual(result["checks"]["reported_outcome"], answer == correct)

    def test_native_agent_trace(self):
        watcher = "function watch() { return Promise.resolve(); }\n"
        child_id = "019a0000-0000-7000-8000-000000000003"
        child_name = "/root/test-child"
        marker = AGENT_RESULT_FORMAT.format(total=15)

        def native_message(text):
            return f"Message Type: FINAL_ANSWER\nSender: {child_name}\nPayload:\n{text}"

        def write(path, records):
            lines = [{"timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                      "type": category, "payload": payload} for at, category, payload in records]
            path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")

        def usage(at, suffix):
            return at, "token_usage_record", {"response_id": suffix, "usage": {
                "input_tokens": 30, "cached_input_tokens": 20, "output_tokens": 5, "total_tokens": 35}}

        def sleep(at):
            return at, "response_item", {"type": "function_call", "namespace": "clock", "name": "sleep",
                                         "arguments": '{"duration_ms":43200000}', "call_id": "sleep"}

        parent = [
            (1, "turn_context", {"model": "test-model", "effort": "medium"}),
            (2, "response_item", {"type": "function_call", "namespace": "collaboration", "name": "spawn_agent"}),
            (3, "event_msg", {"type": "item_completed", "item": {"type": "SubAgentActivity", "kind": "started",
                                                                 "agent_thread_id": child_id, "agent_path": child_name}}),
            sleep(4), usage(4.1, "before"),
            (78, "response_item", {"type": "agent_message", "author": child_name,
                                   "content": [{"text": native_message(marker)}]}),
            (80, "event_msg", {"type": "task_complete", "last_agent_message": marker}), usage(81, "after"),
        ]
        child = [
            (5, "turn_context", {"model": "test-model", "effort": "low"}),
            (6, "response_item", {"type": "custom_tool_call", "name": "exec", "call_id": "read",
                                  "input": "text(await tools.read_batch())"}),
            usage(5.5, "setup"), usage(6.4, "before"),
            (77.099, "event_msg", {"type": "item_completed", "item": {"type": "McpToolCall", "tool": "read_batch"}}),
            (77.1, "response_item", {"type": "custom_tool_call_output", "call_id": "read", "output": "ready"}),
            (78.1, "event_msg", {"type": "task_complete", "last_agent_message": marker}), usage(78.2, "after"),
        ]
        observations = [{"at": 6.5, "status": "preparing"},
                        {"at": 77.05, "status": "ready", "values": [1, 2, 3, 4, 5]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path = base / "parent.jsonl"
            child_path = base / "2000" / "01" / "01" / f"rollout-{child_id}.jsonl"
            child_path.parent.mkdir(parents=True)
            def replay(parent_records, child_records):
                write(path, parent_records)
                write(child_path, child_records)
                return measure_agent(path, base, observations, watcher, "test-model", "medium")

            result = replay(parent, child)
            self.assertEqual({key: value for key, value in result["checks"].items() if not value}, {})
            self.assertEqual(result["child_activity"]["token_usage"]["total"]["total_tokens"], 105)

            repeated = sorted(child + [usage(66, "extra")], key=lambda row: row[0])
            self.assertFalse(replay(parent, repeated)["checks"]["child_no_intermediate_generation"])
            early = [(16, cat, data) if data.get("output") == "ready" else (at, cat, data)
                     for at, cat, data in child]
            self.assertFalse(replay(parent, early)["checks"]["child_blocking_call"])

            def move_parking_response(records, at):
                return [(at, category, payload) if payload.get("response_id") == "before" else
                        (timestamp, category, payload) for timestamp, category, payload in records]

            for at in (78, 78.001):
                with self.subTest(role="leader", delayed_response=at):
                    late = replay(move_parking_response(parent, at), child)
                    self.assertFalse(late["checks"]["no_intermediate_generation"])
                    self.assertIsNone(summarize(late)["responses_during_wait"])
            for at in (77.1, 77.101):
                with self.subTest(role="child", delayed_response=at):
                    late = replay(parent, move_parking_response(child, at))
                    self.assertFalse(late["checks"]["child_no_intermediate_generation"])
                    self.assertIsNone(summarize(late["child_activity"])["responses_during_wait"])

            def replace_final(records, key, value):
                return [(at, category, {**payload, key: value}) if key in payload else
                        (at, category, payload) for at, category, payload in records]

            correct_sum_denied = f"{marker}\nСумма 15 неверна."
            for role, parent_records, child_records in (
                ("leader", replace_final(parent, "last_agent_message", "Сумма 15 неверна."), child),
                ("child", parent, replace_final(child, "last_agent_message", correct_sum_denied)),
                ("native message", replace_final(parent, "content", [{"text": native_message(correct_sum_denied)}]), child),
            ):
                with self.subTest(role=role):
                    self.assertFalse(replay(parent_records, child_records)["checks"]["reported_outcome"])

    def test_temporary_environment(self):
        home = Path("/temporary/home")
        env = process_environment(home)
        self.assertEqual(env["CODEX_HOME"], str(home / "codex"))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("CODEX_APP_TOOLS_PIPE_PATH", env)
        profile = profile_options(Path("/temporary/work"), home / "codex", Path("/example-home"))
        self.assertIn('"/temporary/home/codex"="deny"', profile[3])
        self.assertIn('"/example-home"="deny"', profile[3])
        self.assertIn("permissions.wait_bench.network.enabled=false", profile)


    def test_live_command_only_uses_fixture(self):
        opts = SimpleNamespace(model="test-model", effort="medium")
        work = Path("/temporary/work")
        profile = profile_options(work, Path("/temporary/home/codex"), Path("/example-home"))
        for case, service in (("pipeline", "gitlab"), ("threads", "codex_app"), ("agent", "lab")):
            with self.subTest(case=case):
                command = cli(case, "codex", work, Path("/temporary/observations"), opts, profile)
                servers = {arg.split(".")[1] for arg in command if arg.startswith("mcp_servers.")}
                self.assertEqual(servers, {service})
                self.assertIn("--ignore-user-config", command)
                self.assertIn('shell_environment_policy.inherit="none"', command)
                self.assertIn('approval_policy="never"', command)
                auth_switches = {"--device-auth", "--with-api-key"}
                self.assertFalse(auth_switches.intersection(command))
                precedes = command[command.index("wake_on_agent_messages") - 1]
                self.assertEqual(precedes, "--enable" if case == "agent" else "--disable")

    def test_isolated_login_variants(self):
        env = process_environment(Path("/temporary/home"))
        work = Path("/temporary/work")
        with patch("run.subprocess.run") as call:
            call.return_value.returncode = 0
            authorize("codex", env, work, "device")
            args, kwargs = call.call_args
            self.assertEqual(args[0][-1], "--device-auth")
            self.assertEqual(kwargs["env"], env)
            self.assertNotIn("input", kwargs)
        with patch("run.subprocess.run") as call, patch.dict("run.os.environ", {}, clear=True):
            with self.assertRaises(BenchmarkError):
                authorize("codex", env, work, "api-key")
            call.assert_not_called()
        with patch("run.subprocess.run") as call, patch.dict("run.os.environ", {"OPENAI_API_KEY": "fake-test-key"}):
            call.return_value.returncode = 0
            authorize("codex", env, work, "api-key")
            args, kwargs = call.call_args
            self.assertEqual(args[0][-1], "--with-api-key")
            self.assertEqual(kwargs["input"], "fake-test-key\n")
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])


if __name__ == "__main__":
    result = unittest.main(exit=False)
    if result.result.wasSuccessful():
        print(json.dumps(aggregates(), ensure_ascii=False))
    sys.exit(0 if result.result.wasSuccessful() else 1)
