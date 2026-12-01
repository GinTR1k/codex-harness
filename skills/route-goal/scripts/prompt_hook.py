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
    model = event.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,120}", model):
        return

    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": (
            f"Активная модель основного чата: {model}. "
            "Для нового поручения с проверяемым результатом и вероятной работой в нескольких ходах "
            "примени навык route-goal. Запускай нативный Goal по прямому поручению пользователя и после "
            "положительного вердикта независимого субагента с другой моделью. Уточнения, вопросы о статусе, "
            "внутренние проверки и сообщения по незавершённой цели обрабатывай в текущем режиме."
        ),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
