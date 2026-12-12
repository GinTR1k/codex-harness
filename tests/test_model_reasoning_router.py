"""Регрессионные проверки смены профиля активного хода Codex."""

from contextlib import redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills/model-reasoning-router/scripts/apply_profile.py"
)
THREAD_ID = "11111111-1111-4111-8111-111111111111"
OTHER_THREAD_ID = "22222222-2222-4222-8222-222222222222"
TURN_ID = "33333333-3333-4333-8333-333333333333"
DEFAULT_MODEL = "test-model-default"
DEFAULT_EFFORT = "medium"
MODEL = "test-model-recommended"
EFFORT = "high"


class ModelReasoningRouterTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("apply_profile", SCRIPT)
        self.router = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.router)
        self.thread = {
            "id": THREAD_ID,
            "parentThreadId": None,
            "source": "cli",
            "status": {"type": "active", "activeFlags": []},
            "modelProvider": "openai",
            "model": DEFAULT_MODEL,
            "reasoningEffort": DEFAULT_EFFORT,
        }
        self.turn = {"id": TURN_ID, "status": "inProgress"}
        self.model = {
            "id": MODEL,
            "model": MODEL,
            "supportedReasoningEfforts": [{"reasoningEffort": EFFORT}],
        }
        self.replies = {
            "thread/read": {"thread": self.thread},
            "thread/turns/list": {"data": [self.turn], "nextCursor": None},
            "model/list": {"data": [self.model], "nextCursor": None},
            "turn/settings/update": {"status": "applied"},
        }
        self.rpc = Mock(side_effect=lambda method, params: self.replies[method])

    def apply_profile(self, *, model=MODEL, effort=EFFORT, **kwargs):
        return self.router.apply_profile(
            self.rpc, thread_id=THREAD_ID, model=model, effort=effort, **kwargs,
        )

    def assert_failed_after(self, *expected_methods):
        with self.assertRaises(self.router.ProfileError):
            self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT))
        actual_methods = [rpc_call.args[0] for rpc_call in self.rpc.call_args_list]
        self.assertEqual(actual_methods, list(expected_methods))

    def test_updates_only_profile_of_current_main_turn(self):
        self.assertEqual(self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT)), TURN_ID)
        self.assertEqual(self.rpc.call_args_list[:2], [
            call("thread/read", {"threadId": THREAD_ID, "includeTurns": False}),
            call("thread/turns/list", {
                "threadId": THREAD_ID, "limit": 1, "itemsView": "notLoaded",
            }),
        ])
        catalog_call = self.rpc.call_args_list[2]
        self.assertEqual(catalog_call.args[0], "model/list")
        self.assertEqual(catalog_call.args[1]["modelProvider"], "openai")
        self.assertEqual(self.rpc.call_args_list[3:], [
            call("thread/read", {"threadId": THREAD_ID, "includeTurns": False}),
            call("turn/settings/update", {
                "threadId": THREAD_ID, "turnId": TURN_ID,
                "model": MODEL, "effort": EFFORT,
            }),
        ])

    def test_matching_selected_profile_applies_without_confirmation(self):
        self.replies["model/list"]["data"].append({
            "model": DEFAULT_MODEL,
            "supportedReasoningEfforts": [{"reasoningEffort": DEFAULT_EFFORT}],
        })
        for model, effort in ((DEFAULT_MODEL, DEFAULT_EFFORT), (MODEL, EFFORT)):
            with self.subTest(model=model, effort=effort):
                self.thread.update(model=model, reasoningEffort=effort)
                self.rpc.reset_mock()

                self.assertEqual(self.apply_profile(model=model, effort=effort), TURN_ID)

                self.assertEqual([entry.args[0] for entry in self.rpc.call_args_list], [
                    "thread/read", "thread/turns/list", "model/list", "thread/read",
                    "turn/settings/update",
                ])
                self.rpc.assert_called_with("turn/settings/update", {
                    "threadId": THREAD_ID, "turnId": TURN_ID, "model": model, "effort": effort,
                })

    def test_manual_selection_requires_confirmation_for_model_effort_or_both(self):
        for selected in (
            (DEFAULT_MODEL, DEFAULT_EFFORT), (DEFAULT_MODEL, EFFORT),
            (MODEL, DEFAULT_EFFORT), ("test-model-efficient", "low"),
        ):
            with self.subTest(selected=selected):
                self.thread.update(model=selected[0], reasoningEffort=selected[1])
                self.rpc.reset_mock()

                with self.assertRaises(self.router.ConfirmationRequired) as error:
                    self.apply_profile()

                self.assertEqual(error.exception.selected, selected)
                self.assertEqual(error.exception.recommended, (MODEL, EFFORT))
                self.assertFalse(error.exception.stale_confirmation)
                self.rpc.assert_called_once_with(
                    "thread/read", {"threadId": THREAD_ID, "includeTurns": False},
                )

    def test_incomplete_selected_profile_forbids_update_even_with_confirmation(self):
        for fields in (
            {},
            {"model": DEFAULT_MODEL},
            {"reasoningEffort": DEFAULT_EFFORT},
            {"model": DEFAULT_MODEL, "reasoningEffort": ""},
        ):
            with self.subTest(fields=fields):
                thread = self.thread.copy()
                del thread["model"], thread["reasoningEffort"]
                self.replies["thread/read"]["thread"] = thread | fields
                self.rpc.reset_mock()

                with self.assertRaises(self.router.UnknownSelectedProfile):
                    self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT))

                self.rpc.assert_called_once_with(
                    "thread/read", {"threadId": THREAD_ID, "includeTurns": False},
                )

    def test_confirmation_applies_only_to_current_selected_pair(self):
        selected = ("test-model-efficient", "low")
        self.thread.update(model=selected[0], reasoningEffort=selected[1])

        self.assertEqual(self.apply_profile(confirmed_from=selected), TURN_ID)
        self.rpc.assert_called_with("turn/settings/update", {
            "threadId": THREAD_ID, "turnId": TURN_ID, "model": MODEL, "effort": EFFORT,
        })

        for model, effort in (
            ("test-model-efficient", DEFAULT_EFFORT),
            ("test-model-alternate", "low"),
            (DEFAULT_MODEL, DEFAULT_EFFORT),
            (MODEL, EFFORT),
        ):
            with self.subTest(model=model, effort=effort):
                self.thread.update(model=model, reasoningEffort=effort)
                self.rpc.reset_mock()

                with self.assertRaises(self.router.ConfirmationRequired) as error:
                    self.apply_profile(confirmed_from=selected)

                self.assertEqual(error.exception.selected, (model, effort))
                self.assertTrue(error.exception.stale_confirmation)
                self.rpc.assert_called_once_with(
                    "thread/read", {"threadId": THREAD_ID, "includeTurns": False},
                )

    def test_selection_changed_during_turn_replaces_previously_applied_profile(self):
        selected_model, selected_effort = "test-model-alternate", "medium"
        self.replies["model/list"]["data"].append({
            "model": selected_model,
            "supportedReasoningEfforts": [{"reasoningEffort": selected_effort}],
        })

        self.assertEqual(self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT)), TURN_ID)
        self.thread.update(model=selected_model, reasoningEffort=selected_effort)
        self.assertEqual(
            self.apply_profile(model=selected_model, effort=selected_effort), TURN_ID,
        )

        writes = [entry for entry in self.rpc.call_args_list if entry.args[0] == "turn/settings/update"]
        self.assertEqual(writes, [
            call("turn/settings/update", {
                "threadId": THREAD_ID, "turnId": TURN_ID, "model": MODEL, "effort": EFFORT,
            }),
            call("turn/settings/update", {
                "threadId": THREAD_ID, "turnId": TURN_ID,
                "model": selected_model, "effort": selected_effort,
            }),
        ])

    def test_selected_pair_changed_during_catalog_lookup_forbids_update(self):
        def change_selection(method, params):
            if method == "model/list":
                self.thread["reasoningEffort"] = "low"
            return self.replies[method]

        self.rpc.side_effect = change_selection

        with self.assertRaises(self.router.ConfirmationRequired) as error:
            self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT))

        self.assertEqual(error.exception.selected, (DEFAULT_MODEL, "low"))
        self.assertEqual([entry.args[0] for entry in self.rpc.call_args_list], [
            "thread/read", "thread/turns/list", "model/list", "thread/read",
        ])

    def test_reapplies_changed_recommendation_to_same_turn_after_confirmation(self):
        next_model = "test-model-alternate"
        self.replies["model/list"]["data"].append({
            "model": next_model,
            "supportedReasoningEfforts": [{"reasoningEffort": EFFORT}],
        })

        self.assertEqual(self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT)), TURN_ID)
        self.assertEqual(self.apply_profile(model=next_model, confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT)), TURN_ID)

        writes = [entry for entry in self.rpc.call_args_list if entry.args[0] == "turn/settings/update"]
        self.assertEqual(writes, [
            call("turn/settings/update", {
                "threadId": THREAD_ID, "turnId": TURN_ID, "model": MODEL, "effort": EFFORT,
            }),
            call("turn/settings/update", {
                "threadId": THREAD_ID, "turnId": TURN_ID, "model": next_model, "effort": EFFORT,
            }),
        ])

    def test_can_restore_selected_profile_in_same_active_turn_after_switching(self):
        applied_turn_id = self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT))
        self.replies["model/list"]["data"].append({
            "model": DEFAULT_MODEL,
            "supportedReasoningEfforts": [{"reasoningEffort": DEFAULT_EFFORT}],
        })
        self.rpc.reset_mock()

        restored_turn_id = self.apply_profile(
            model=DEFAULT_MODEL, effort=DEFAULT_EFFORT, restore_selected=applied_turn_id,
        )

        self.assertEqual(restored_turn_id, TURN_ID)
        self.assertEqual([entry.args[0] for entry in self.rpc.call_args_list], [
            "thread/read", "thread/turns/list", "model/list", "thread/read", "turn/settings/update",
        ])
        self.rpc.assert_called_with("turn/settings/update", {
            "threadId": THREAD_ID, "turnId": TURN_ID,
            "model": DEFAULT_MODEL, "effort": DEFAULT_EFFORT,
        })

    def test_stale_restore_is_rejected_before_updating_current_turn(self):
        self.replies["thread/turns/list"]["data"] = [self.turn | {"id": "new-active-turn"}]

        with self.assertRaises(self.router.ProfileError):
            self.apply_profile(model=DEFAULT_MODEL, effort=DEFAULT_EFFORT, restore_selected=TURN_ID)

        self.assertEqual([entry.args[0] for entry in self.rpc.call_args_list], [
            "thread/read", "thread/turns/list",
        ])

    def test_rejects_foreign_idle_and_child_threads_before_reading_turns(self):
        for attributes in (
            {"id": OTHER_THREAD_ID},
            {"status": {"type": "idle"}},
            {"ephemeral": True},
            {"parentThreadId": OTHER_THREAD_ID},
            {"attachedToThreadId": OTHER_THREAD_ID},
            {"source": {"subAgent": "review"}},
        ):
            with self.subTest(attributes=attributes):
                self.rpc.reset_mock()
                self.replies["thread/read"] = {"thread": self.thread | attributes}
                self.assert_failed_after("thread/read")

    def test_rejects_missing_or_inactive_turn_before_querying_models(self):
        for turns in (
            [],
            [self.turn | {"id": ""}],
            [self.turn | {"status": "completed"}],
            [self.turn | {"status": "interrupted"}],
            [self.turn | {"status": "completed"}, self.turn],
        ):
            with self.subTest(turns=turns):
                self.rpc.reset_mock()
                self.replies["thread/turns/list"]["data"] = turns
                self.assert_failed_after("thread/read", "thread/turns/list")

    def test_rejects_model_or_effort_missing_from_catalog_before_update(self):
        for attributes in (
            {"id": "test-model-efficient", "model": "test-model-efficient"},
            {"supportedReasoningEfforts": [{"reasoningEffort": "low"}]},
        ):
            with self.subTest(attributes=attributes):
                self.rpc.reset_mock()
                self.replies["model/list"]["data"] = [self.model | attributes]
                self.assert_failed_after("thread/read", "thread/turns/list", "model/list")

    def test_finds_pair_on_next_page_of_same_provider_catalog(self):
        def read_catalog(method, params):
            if method != "model/list":
                return self.replies[method]
            if params.get("cursor") == "next-page":
                return self.replies[method]
            return {"data": [], "nextCursor": "next-page"}

        self.rpc.side_effect = read_catalog
        self.assertEqual(self.apply_profile(confirmed_from=(DEFAULT_MODEL, DEFAULT_EFFORT)), TURN_ID)
        calls = self.rpc.call_args_list
        self.assertEqual([entry.args[0] for entry in calls], [
            "thread/read", "thread/turns/list", "model/list", "model/list", "thread/read",
            "turn/settings/update",
        ])
        self.assertEqual(calls[2].args[1]["modelProvider"], "openai")
        self.assertEqual(calls[3].args[1]["modelProvider"], "openai")
        self.assertEqual(calls[3].args[1]["cursor"], "next-page")

    def test_rejects_unconfirmed_updates_without_retrying_or_changing_other_settings(self):
        for result in ({"status": "targetUnavailable"}, {"status": "unexpected"}, {}):
            with self.subTest(result=result):
                self.rpc.reset_mock()
                self.replies["turn/settings/update"] = result
                self.assert_failed_after(
                    "thread/read", "thread/turns/list", "model/list", "thread/read",
                    "turn/settings/update",
                )

    def test_propagates_server_rejection_without_retrying_or_changing_other_settings(self):
        def reject_update(method, params):
            if method == "turn/settings/update":
                raise self.router.ProfileError("Сервер отклонил смену профиля")
            return self.replies[method]

        self.rpc.side_effect = reject_update
        self.assert_failed_after(
            "thread/read", "thread/turns/list", "model/list", "thread/read",
            "turn/settings/update",
        )

    def test_rpc_reports_receive_timeout_without_resending_request(self):
        connection = Mock()
        connection.recv.side_effect = TimeoutError
        app_server = self.router.AppServer(connection, deadline=time.monotonic() + 15)

        with self.assertRaises(self.router.ProfileError):
            app_server("thread/read", {"threadId": THREAD_ID, "includeTurns": False})

        connection.send.assert_called_once()
        connection.recv.assert_called_once()

    def test_rpc_requires_current_response_to_confirm_update(self):
        connection = Mock()
        connection.recv.side_effect = [
            json.dumps({"method": "thread/settings/updated", "params": {}}),
            json.dumps({"id": 7, "result": {"status": "applied"}}),
            json.dumps({"id": 1, "result": {"status": "targetUnavailable"}}),
        ]
        app_server = self.router.AppServer(connection, deadline=time.monotonic() + 15)

        result = app_server("turn/settings/update", {
            "threadId": THREAD_ID, "turnId": TURN_ID, "model": MODEL, "effort": EFFORT,
        })

        self.assertEqual(result, {"status": "targetUnavailable"})
        connection.send.assert_called_once()

    def test_cli_requires_thread_from_environment_before_contacting_app_server(self):
        stderr = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr), \
                patch.object(self.router.Path, "lstat") as stat_socket:
            self.assertEqual(self.router.main([
                "--socket", "/tmp/test-app-server.sock", "--model", MODEL, "--effort", EFFORT,
            ]), 1)

        stat_socket.assert_not_called()
        self.assertIn("CODEX_THREAD_ID", stderr.getvalue())

    def test_non_owner_cannot_update_even_if_the_stored_profile_is_default(self):
        self.thread["status"] = {"type": "notLoaded"}
        with self.assertRaises(self.router.OwnerUnavailable):
            self.apply_profile()
        self.rpc.assert_called_once_with("thread/read", {"threadId": THREAD_ID, "includeTurns": False})

    def test_cli_requires_explicit_socket_path(self):
        with patch.object(self.router.Path, "lstat") as stat_socket, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                self.router.main(["--model", MODEL, "--effort", EFFORT])
        self.assertEqual(error.exception.code, 2)
        stat_socket.assert_not_called()

    def test_relative_socket_is_rejected_before_connection(self):
        stderr = io.StringIO()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": THREAD_ID}), redirect_stderr(stderr), \
                patch.object(self.router.Path, "lstat") as stat_socket:
            self.assertEqual(self.router.main([
                "--socket", "relative.sock", "--model", MODEL, "--effort", EFFORT,
            ]), 1)
        self.assertIn("абсолютным", stderr.getvalue())
        stat_socket.assert_not_called()

    def test_installed_prompt_hook_only_handles_explicit_requests(self):
        root = SCRIPT.parents[3]
        settings = json.loads((root / "adapters/codex/hooks.json").read_text())
        commands = [h["command"] for group in settings["hooks"]["UserPromptSubmit"] for h in group["hooks"]]
        command, = [cmd for cmd in commands if "model-reasoning-router" in cmd]
        with tempfile.TemporaryDirectory() as directory:
            skills = Path(directory) / ".agents/skills"
            skills.mkdir(parents=True)
            (skills / "model-reasoning-router").symlink_to(SCRIPT.parents[1], target_is_directory=True)
            def invoke(event):
                return subprocess.run(
                    ["sh", "-c", command], input=json.dumps(event), text=True, capture_output=True,
                    env={**os.environ, "HOME": directory}, check=True,
                ).stdout
            event = {"hook_event_name": "UserPromptSubmit", "model": DEFAULT_MODEL}
            for prompt in ("Привет, как дела?", "Сколько лет Бараку Обаме?", "Проверь Git"):
                with self.subTest(prompt=prompt):
                    self.assertEqual(invoke(event | {"prompt": prompt}), "")
            event["prompt"] = "$model-reasoning-router пример"
            context = json.loads(invoke(event))["hookSpecificOutput"]
            self.assertEqual(context["hookEventName"], "UserPromptSubmit")
            self.assertIn("model-reasoning-router", context["additionalContext"])
            self.assertIn(DEFAULT_MODEL, context["additionalContext"])
            self.assertNotIn("пример", context["additionalContext"])
            self.assertEqual(invoke(event | {"hook_event_name": "SessionStart"}), "")
            self.assertEqual(invoke(event | {"agent_type": "worker", "agent_id": "child"}), "")
            self.assertIn(TURN_ID, invoke(event | {"turn_id": TURN_ID}))
            invalid_model = "private\ntext"
            context = json.loads(invoke(event | {"model": invalid_model}))["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn(invalid_model, context)

    def test_observation_is_bound_to_request_thread_and_turn(self):
        spec = importlib.util.spec_from_file_location("inspect_profile", SCRIPT.with_name("inspect_profile.py"))
        inspector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inspector)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(inspector.inspect_profile(home, THREAD_ID, TURN_ID),
                             {"turn_id": TURN_ID, "saved": None, "observed": None})
            self.assertEqual(list(home.iterdir()), [])
            state = sqlite3.connect(home / "state_5.sqlite")
            state.execute("CREATE TABLE threads (id, model, reasoning_effort)")
            state.execute("INSERT INTO threads VALUES (?, ?, ?)", (THREAD_ID, MODEL, "max"))
            state.commit()
            state.close()
            logs = sqlite3.connect(home / "logs_2.sqlite")
            logs.execute("CREATE TABLE logs (id INTEGER PRIMARY KEY, thread_id, target, feedback_log_body)")
            def request(turn, model, effort):
                return (f"turn{{model={MODEL} reasoning_effort=max}} "
                        f"run_sampling_request{{turn_id={turn} model={model} cwd=/tmp}} "
                        f"handle_responses{{reasoning_effort={effort}}}")
            target = "codex_core::stream_events_utils"
            logs.executemany("INSERT INTO logs(thread_id, target, feedback_log_body) VALUES (?, ?, ?)", [
                (THREAD_ID, target, request(TURN_ID, DEFAULT_MODEL, "medium")),
                (THREAD_ID, target, request(TURN_ID, DEFAULT_MODEL, "low")),
                (OTHER_THREAD_ID, target, request(TURN_ID, MODEL, "high")),
                (THREAD_ID, target, f"outer={TURN_ID} " + request(OTHER_THREAD_ID, MODEL, "high")),
                (THREAD_ID, "other-target", request(TURN_ID, MODEL, "ultra")),
            ])
            logs.commit()
            logs.close()
            result = inspector.inspect_profile(home, THREAD_ID, TURN_ID)
            self.assertEqual(result["saved"], {"model": MODEL, "effort": "max"})
            self.assertEqual(result["observed"], {"model": DEFAULT_MODEL, "effort": "low"})
            missing = inspector.inspect_profile(home, THREAD_ID, "44444444-4444-4444-8444-444444444444")
            self.assertIsNone(missing["observed"])


if __name__ == "__main__":
    unittest.main()
