"""Уведомляет о карточках вопросов в локальных чатах Codex."""

import argparse
import json
import os
import shlex
import subprocess
import sys
from html import escape
from pathlib import Path
from uuid import UUID


def hook_settings(include_text):
    script = shlex.quote(str(Path(__file__).resolve()))
    command = f"{shlex.quote(sys.executable)} -I {script}"
    if include_text:
        command += " --include-text"
    handler = {"type": "command", "command": command, "async": True, "timeout": 20}
    return {"hooks": {
        "PostToolUse": [{"matcher": "^request_user_input_async$", "hooks": [handler]}],
        "PreToolUse": [{"matcher": "^request_user_input$", "hooks": [handler]}],
    }}


def get_questions(event):
    name = event.get("tool_name")
    phase = event.get("hook_event_name")
    if (name, phase) == ("request_user_input_async", "PostToolUse"):
        response = event.get("tool_response")
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except ValueError:
                return []
        if not isinstance(response, dict) or response.get("accepted") is not True:
            return []
        field = "title"
    elif (name, phase) == ("request_user_input", "PreToolUse"):
        field = "question"
    else:
        return []
    questions = event["tool_input"]["questions"]
    return [q[field].strip() for q in questions
            if isinstance(q, dict) and isinstance(q.get(field), str) and q[field].strip()]


def chat_name(thread_id):
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    name = ""
    try:
        with (codex_home / "session_index.jsonl").open("rb") as index:
            # Переименование добавляет новую запись с тем же ID.
            for line in index:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("id") == thread_id:
                    value = entry.get("thread_name")
                    if isinstance(value, str):
                        name = " ".join(value.splitlines()).strip()
    except OSError:
        return ""
    # Оставляем место для вопроса даже при очень длинном названии.
    return name if len(name) <= 256 else name[:255].rstrip() + "…"


def telegram_message(session_id, questions, include_text):
    header = "[Codex]"
    try:
        thread_id = UUID(session_id) if isinstance(session_id, str) else None
    except ValueError:
        thread_id = None
    name = chat_name(str(thread_id)) if thread_id else ""
    if name:
        header += f" <b>{escape(name, quote=False)}</b>"
    if not include_text:
        return header
    body = "\n".join(questions)
    # Лимит учитывает видимый текст до его экранирования для Telegram.
    fixed_text = "[Codex]" + (" " + name if name else "") + "\n\n"
    budget = 3900 - len(fixed_text.encode("utf-8", errors="replace"))
    encoded = body.encode("utf-8", errors="replace")
    if len(encoded) > budget:
        body = encoded[:budget - len("…".encode())].decode("utf-8", errors="ignore") + "…"
    return f"{header}\n\n{escape(body, quote=False)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hooks", action="store_true", help="напечатать настройки Codex")
    parser.add_argument("--include-text", action="store_true", help="включить формулировки вопросов")
    args = parser.parse_args()
    if args.hooks:
        print(json.dumps(hook_settings(args.include_text), ensure_ascii=False, indent=2))
        return 0

    event = json.load(sys.stdin)
    questions = get_questions(event)
    if not questions:
        return 0
    destination = Path.home() / ".config" / "codex-questions" / "delivery.curl"
    if not destination.is_file():
        return 0

    message = telegram_message(event.get("session_id"), questions, args.include_text)
    result = subprocess.run(
        ["/usr/bin/curl", "--disable", "--config", str(destination), "--silent", "--fail",
         "--data-urlencode", "parse_mode=HTML", "--data-urlencode", 'link_preview_options={"is_disabled":true}',
         "--max-time", "12", "--output", "/dev/null", "--write-out", "%{http_code}"],
        input=message.encode("utf-8", errors="replace"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    if result.returncode or not result.stdout.startswith(b"2"):
        print("Доставка уведомления не удалась. Проверьте сеть и delivery.curl.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
