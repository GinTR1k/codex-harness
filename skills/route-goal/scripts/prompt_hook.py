#!/usr/bin/env python3
"""Передаёт Codex инструкцию выбора Goal и идентификатор основной модели."""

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
    if event.get("permission_mode") == "plan" or event.get("agent_type") or event.get("agent_id"):
        return
    prompt = event.get("prompt")
    if not isinstance(prompt, str) or prompt.split(maxsplit=1)[:1] != ["$route-goal"]:
        return
    model = event.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,120}", model):
        return

    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": (
            f"Активная модель основного чата: {model}. "
            "Оцени необходимость Goal. Запуск требует явного поручения или разрешающей инструкции."
        ),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
