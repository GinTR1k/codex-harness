#!/usr/bin/env python3
"""Локальное состояние задачи, привязанное к рабочему каталогу и сессии."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


SESSION_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
START_SOURCES = {"startup", "resume", "compact", "fork"}
NOTE_DIRS = (".harness", "handoff")
TEMPLATE = """# Состояние задачи

## Цель и критерии завершения

## Стадия и границы согласований

## Рабочий каталог, ветка и важные пути

## Изменения и решения

## Команды и фактические результаты

## Отвергнутые гипотезы и основания

## Открытые вопросы и точный следующий шаг
"""


def check_regular_file(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Ожидается обычный файл без ссылок: {name}")


def write_new(directory, name, content):
    try:
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=directory,
        )
    except FileExistsError:
        check_regular_file(directory, name)
        return
    with os.fdopen(fd, "w", encoding="utf-8") as target:
        target.write(content)


def note_location(cwd, session_id):
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise ValueError("Укажи безопасный идентификатор через --session-id или CODEX_THREAD_ID")
    cwd = Path(cwd)
    if cwd.anchor != "/" or ".." in cwd.parts or "\0" in str(cwd):
        raise ValueError("Рабочий каталог должен быть абсолютным путём без '..' и нулевого байта")
    return cwd, cwd.joinpath(*NOTE_DIRS, f"{session_id}.md")


def handoff_path(cwd, session_id, *, create=False):
    cwd, note_path = note_location(Path.cwd() if cwd is None else cwd, session_id)

    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise ValueError("Нужен Python с поддержкой безопасного обхода каталогов")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    # Открытый дескриптор удерживает родительский каталог при обходе.
    with ExitStack() as opened:
        directory = os.open(cwd.anchor, flags)
        opened.callback(os.close, directory)
        for component in cwd.parts[1:]:
            directory = os.open(component, flags, dir_fd=directory)
            opened.callback(os.close, directory)
        for component in NOTE_DIRS:
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            try:
                directory = os.open(component, flags, dir_fd=directory)
            except FileNotFoundError:
                if create:
                    raise
                return note_path
            opened.callback(os.close, directory)
        check_regular_file(directory, note_path.name)
        if create:
            write_new(directory, ".gitignore", "*\n")
            write_new(directory, note_path.name, TEMPLATE)
    return note_path


def project_decisions(cwd):
    helper = Path(__file__).with_name("project_memory.py")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(helper), "--cwd", str(cwd), "show", "--for-hook"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
            check=True, timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return "Не удалось загрузить память решений проекта. Проверь её командой show по навыку agent-handoff."
    decisions = result.stdout.rstrip("\n")
    if not decisions:
        return "Память решений этого проекта пока пуста."
    return (
        "Сохранённые решения текущего проекта. Сверяй их с действующими указаниями. "
        "Разрешения на действия определяются в текущем чате.\n" + decisions
    )


def session_start_hook():
    try:
        event = json.load(sys.stdin.buffer)
        if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
            return
        if event.get("source") not in START_SOURCES or not isinstance(event.get("cwd"), str):
            return
        cwd, path = note_location(event["cwd"], event.get("session_id"))
    except (OSError, ValueError, TypeError, RecursionError):
        return

    path_label = json.dumps(str(path))
    output = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": (
                f"Путь заметки состояния этой сессии (строка JSON) {path_label}. "
                "При продолжении задачи проверь путь командой path из навыка agent-handoff. "
                "Если заметка существует, прочитай её до следующего шага и сверь ветку, рабочее дерево и последний результат. "
                "Для многошаговой разработки веди заметку по навыку agent-handoff.\n\n"
                + project_decisions(cwd)
            ),
        },
    }
    print(json.dumps(output))


def main():
    if sys.argv[1:] == ["hook"]:
        session_start_hook()
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "path"), help="создать заметку или вывести путь")
    parser.add_argument("--cwd", help="исходный рабочий каталог задачи")
    parser.add_argument("--session-id", default=os.environ.get("CODEX_THREAD_ID"), help="идентификатор сессии")
    args = parser.parse_args()
    try:
        print(handoff_path(args.cwd, args.session_id, create=args.command == "init"))
    except (OSError, ValueError) as error:
        print(f"Не удалось подготовить путь заметки: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
