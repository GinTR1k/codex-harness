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

## Цель и этап

## Критерии приёмки
- [ ] R1 | проверяемый результат | способ проверки

## Репозитории и версии
Путь, ветка, исходная и проверенная версии, локальные изменения.

## Выполнено и проверено
ID критерия, среда, команда, результат, дата, путь к артефакту.

## В работе
Исполнитель, область, ID процесса или пайплайна, способ проверить состояние.

## Решения и исключённые гипотезы
Основания, результаты исследований и ссылки без журналов.

## Блокеры и следующий шаг
Что осталось, какое наблюдение нужно и что можно сделать сейчас.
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


def handoff_path(cwd, session_id, *, create=False, check=False):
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
                if create or check:
                    raise
                return note_path
            opened.callback(os.close, directory)
        check_regular_file(directory, note_path.name)
        if check:
            fd = os.open(note_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 256 * 1024:
                    raise ValueError("Нужна обычная заметка до 256 КиБ")
                return check_criteria(source.read(256 * 1024 + 1).decode("utf-8"))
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


def check_criteria(text):
    """Проверяет заполненность списка. Содержимое доказательств проверяет исполнитель."""
    if len(text.encode()) > 256 * 1024:
        raise ValueError("Заметка больше 256 КиБ")
    heading = "## Критерии приёмки"
    lines = text.splitlines()
    if lines.count(heading) != 1:
        raise ValueError("Нужен один раздел критериев приёмки")
    seen, pending = set(), []
    for line in lines[lines.index(heading) + 1:]:
        if re.match(r"^#{1,2}[ \t]+", line):
            break
        if not line.strip() or re.match(r"^#{3,6}[ \t]+", line):
            continue
        row = re.fullmatch(r"- \[([ xX])\] (R[1-9][0-9]{0,5}) *\|([^|]+)\|(.+)", line)
        if not row:
            raise ValueError("Неверная строка критерия")
        mark, key, goal, proof = row.groups()
        if key in seen or not goal.strip() or not proof.strip():
            raise ValueError("Повтор ID или пустое поле критерия")
        seen.add(key)
        if mark == " " or proof.strip() in {"способ проверки", "—", "?"}:
            pending.append(key)
    if not seen:
        raise ValueError("Нет критериев приёмки")
    return {"total": len(seen), "pending": pending}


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
                "Веди заметку для долгой работы, передачи или риска сжатия контекста.\n\n"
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
    parser.add_argument("command", choices=("init", "path", "check"), help="создать заметку, вывести путь или проверить критерии")
    parser.add_argument("--cwd", help="исходный рабочий каталог задачи")
    parser.add_argument("--session-id", default=os.environ.get("CODEX_THREAD_ID"), help="идентификатор сессии")
    args = parser.parse_args()
    try:
        if args.command == "check":
            result = handoff_path(args.cwd, args.session_id, check=True)
            print(json.dumps(result))
            return 2 if result["pending"] else 0
        print(handoff_path(args.cwd, args.session_id, create=args.command == "init"))
    except (OSError, ValueError) as error:
        print(f"Ошибка заметки: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
