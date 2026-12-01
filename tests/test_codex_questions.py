"""Регрессионные проверки уведомлений о карточках вопросов Codex."""

from html import unescape
import importlib.util
import io
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "adapters/codex/codex_questions.py"
SESSION_ID = "12345678-1234-1234-1234-123456789abc"


class CodexQuestionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("codex_questions", SCRIPT)
        self.hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.hook)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.codex_home = Path(temp.name) / "profile"
        self.index = self.codex_home / "session_index.jsonl"
        self.index.parent.mkdir()
        self.delivery = self.home / ".config/codex-questions/delivery.curl"
        self.delivery.parent.mkdir(parents=True)
        self.delivery.touch()
        self.event = {
            "session_id": SESSION_ID,
            "hook_event_name": "PreToolUse",
            "tool_name": "request_user_input",
            "tool_input": {"questions": [{"question": "Какой порт открыть?"}]},
        }

    def invoke_hook(self, *, custom_home=True, include_text=True, expect_delivery=True):
        env = {"HOME": str(self.home)}
        if custom_home:
            env["CODEX_HOME"] = str(self.codex_home)
        args = [str(SCRIPT)]
        if include_text:
            args.append("--include-text")
        with patch.dict(os.environ, env, clear=True), \
                patch("sys.stdin", io.StringIO(json.dumps(self.event))), \
                patch("sys.argv", args), \
                patch.object(self.hook.subprocess, "run", return_value=CompletedProcess([], 0, b"200")) as curl:
            self.assertEqual(self.hook.main(), 0)
        if not expect_delivery:
            curl.assert_not_called()
            return
        curl.assert_called_once()
        self.curl_command = curl.call_args.args[0]
        config = self.curl_command.index("--config")
        self.assertEqual(self.curl_command[config + 1], str(self.delivery))
        return curl.call_args.kwargs["input"].decode("utf-8")

    def test_blocking_card_uses_latest_matching_session_title(self):
        self.index.write_text("\n".join([
            json.dumps({"id": SESSION_ID, "thread_name": "Старое название"}),
            json.dumps({"id": SESSION_ID, "thread_name": "Настройка VPN"}),
            "{повреждённая строка",
            "[]",
            json.dumps({"id": "other", "thread_name": "Другой чат"}),
        ]), encoding="utf-8")

        self.assertEqual(
            self.invoke_hook(),
            "[Codex] <b>Настройка VPN</b>\n\nКакой порт открыть?",
        )

    def test_published_async_card_uses_default_codex_home(self):
        default_index = self.home / ".codex/session_index.jsonl"
        default_index.parent.mkdir()
        default_index.write_text(json.dumps({"id": SESSION_ID, "thread_name": "Развёртывание"}), encoding="utf-8")
        self.event.update({
            "hook_event_name": "PostToolUse",
            "tool_name": "request_user_input_async",
            "tool_response": {"accepted": True},
            "tool_input": {"questions": [{"title": "Первый вопрос"}, {"title": "Второй вопрос"}]},
        })

        self.assertEqual(
            self.invoke_hook(custom_home=False),
            "[Codex] <b>Развёртывание</b>\n\nПервый вопрос\nВторой вопрос",
        )

        self.event["tool_response"] = {"accepted": False}
        self.invoke_hook(custom_home=False, expect_delivery=False)

    def test_unavailable_title_preserves_question(self):
        expected = "[Codex]\n\nКакой порт открыть?"
        self.assertEqual(self.invoke_hook(), expected)
        for record in ("{битая строка", json.dumps({"id": "other", "thread_name": "Другой чат"})):
            with self.subTest(record=record):
                self.index.write_text(record, encoding="utf-8")
                self.assertEqual(self.invoke_hook(), expected)

    def test_long_title_leaves_room_for_question(self):
        self.index.write_text(json.dumps({"id": SESSION_ID, "thread_name": "Заголовок " * 1000}), encoding="utf-8")

        message = self.invoke_hook()
        self.assertTrue(message.splitlines()[0].startswith("[Codex] <b>Заголовок "))
        self.assertTrue(message.splitlines()[0].endswith("…</b>"))
        self.assertTrue(message.endswith("\n\nКакой порт открыть?"))

    def test_title_and_question_escape_html_and_preserve_emoji(self):
        self.index.write_text(json.dumps({
            "id": SESSION_ID,
            "thread_name": "VPN 🧪 </b><b>опасный заголовок &",
        }), encoding="utf-8")
        self.event["tool_input"]["questions"][0]["question"] = "🔒 Открыть https://example.org/?a=1&b=2 и нажать <Подтвердить>?"

        self.assertEqual(
            self.invoke_hook(),
            "[Codex] <b>VPN 🧪 &lt;/b&gt;&lt;b&gt;опасный заголовок &amp;</b>\n\n"
            "🔒 Открыть https://example.org/?a=1&amp;b=2 и нажать &lt;Подтвердить&gt;?",
        )

    def test_invalid_session_id_preserves_question(self):
        self.event["session_id"] = 'не UUID"><a href="https://example.org">'

        self.assertEqual(self.invoke_hook(), "[Codex]\n\nКакой порт открыть?")

    def test_without_include_text_sends_only_heading(self):
        self.index.write_text(json.dumps({"id": SESSION_ID, "thread_name": "Настройка VPN"}), encoding="utf-8")

        self.assertEqual(self.invoke_hook(include_text=False), "[Codex] <b>Настройка VPN</b>")
        self.event.pop("session_id")
        self.assertEqual(self.invoke_hook(include_text=False), "[Codex]")

    def test_long_question_obeys_visible_text_limit(self):
        self.index.write_text(json.dumps({"id": SESSION_ID, "thread_name": "Настройка VPN"}), encoding="utf-8")
        question = ("Порт 🔒 <&> " * 1000).strip()
        self.event["tool_input"]["questions"][0]["question"] = question

        message = self.invoke_hook()
        heading, escaped_question = message.split("\n\n")
        self.assertEqual(heading, "[Codex] <b>Настройка VPN</b>")
        visible_question = unescape(escaped_question)
        self.assertTrue(visible_question.endswith("…"))
        self.assertTrue(question.startswith(visible_question[:-1]))
        self.assertNotRegex(escaped_question, r"&(?!lt;|gt;|amp;)")
        visible_message = f"[Codex] Настройка VPN\n\n{visible_question}"
        self.assertLessEqual(len(visible_message.encode("utf-8")), 3900)
        self.assertGreater(len(message.encode("utf-8")), 3900)

    def test_curl_uses_telegram_html_and_disables_link_preview(self):
        self.invoke_hook()
        fields = dict(
            value.split("=", 1)
            for flag, value in zip(self.curl_command, self.curl_command[1:])
            if flag == "--data-urlencode"
        )

        self.assertEqual(fields["parse_mode"], "HTML")
        self.assertIs(json.loads(fields["link_preview_options"])["is_disabled"], True)


if __name__ == "__main__":
    unittest.main()
