"""Запрашивает оценку профиля при поступлении сообщения в основной чат Codex."""

import json
import re
import sys


def main():
    try:
        event = json.load(sys.stdin)
    except (ValueError, UnicodeError, RecursionError):
        return
    if not isinstance(event, dict) or event.get("hook_event_name") != "UserPromptSubmit":
        return
    if event.get("agent_type") or event.get("agent_id"):
        return

    prompt = event.get("prompt")
    if not isinstance(prompt, str) or prompt.split(maxsplit=1)[:1] != ["$model-reasoning-router"]:
        return
    model = event.get("model")
    context = "Примени model-reasoning-router по запросу о профиле Codex."
    if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9_./:-]{1,120}", model):
        context += f" Codex запустил этот ход на модели {model}."
    turn_id = event.get("turn_id")
    if isinstance(turn_id, str) and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", turn_id):
        context += f" ID этого хода для проверки профиля: {turn_id}."
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": context,
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
