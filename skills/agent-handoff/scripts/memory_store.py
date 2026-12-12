#!/usr/bin/env python3
"""Локальные решения проекта, общие для его рабочих деревьев Git."""

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys


KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY
MAX_TEXT_BYTES = 4 * 1024
HOOK_BYTES = 16 * 1024
TRUNCATED = "Часть решений не поместилась. Для полного списка выполните show."


def project_id(cwd):
    cwd = Path(cwd).resolve(strict=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    git = ["git"]
    # Явная привязка к ближайшей метке позволяет обнаружить повреждённый
    # вложенный репозиторий, даже если Git смог бы найти исправный родительский.
    for parent in (cwd, *cwd.parents):
        marker = parent / ".git"
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        git.append(f"--git-dir={marker}")
        break
    result = subprocess.run(
        [*git, "rev-parse", "--git-common-dir"], cwd=cwd, env=env,
        capture_output=True, stdin=subprocess.DEVNULL,
    )
    if result.returncode == 0:
        raw = result.stdout.removesuffix(b"\n")
        common = (cwd / os.fsdecode(raw)).resolve(strict=True)
        if not raw or not common.is_dir():
            raise ValueError("Общий каталог Git недоступен")
        identity = b"git\0" + os.fsencode(common)
    elif len(git) == 1 and result.stderr.startswith(b"fatal: not a git repository"):
        identity = b"directory\0" + os.fsencode(cwd)
    else:
        raise ValueError("Не удалось определить общий каталог Git")
    return hashlib.sha256(identity).hexdigest()


@contextmanager
def record_directory(root, components, create):
    if create:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with ExitStack() as stack:
        try:
            fd = os.open(root, DIRECTORY)
            stack.callback(os.close, fd)
            for name in components:
                if create:
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                fd = os.open(name, DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, fd)
        except FileNotFoundError:
            if create:
                raise
            fd = None
        yield fd


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def read_record(directory, name):
    if not regular(os.stat(name, dir_fd=directory, follow_symlinks=False)):
        return None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as record:
        if not regular(os.fstat(fd)):
            return None
        data = record.read(MAX_TEXT_BYTES + 2)
    if len(data) > MAX_TEXT_BYTES + 1 or not data.endswith(b"\n"):
        return None
    try:
        text = data[:-1].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if valid_line(text) else None


def valid_line(text):
    return bool(text.strip()) and text.isprintable()


def update_record(directory, name, text):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        if text is None:
            return
    else:
        if not regular(info):
            raise ValueError("Запись должна быть обычным файлом без ссылок")
    if text is None:
        os.unlink(name, dir_fd=directory)
    else:
        temp = f".tmp-{secrets.token_hex(16)}"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as record:
                record.write(text.encode("utf-8") + b"\n")
                record.flush()
                os.fsync(fd)
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
    os.fsync(directory)


def show(directory, for_hook):
    remaining = HOOK_BYTES - len((TRUNCATED + "\n").encode())
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or not KEY.fullmatch(name[:-3]):
            continue
        value = read_record(directory, name)
        if value is None:
            continue
        line = f"- {name[:-3]}: {value}"
        if for_hook:
            remaining -= len((line + "\n").encode())
            if remaining < 0:
                print(TRUNCATED)
                break
        print(line)


def run(args, namespace):
    key = getattr(args, "key", None)
    text = getattr(args, "text", None)
    if key is not None and not KEY.fullmatch(key):
        raise ValueError("Ключ должен соответствовать [a-z0-9][a-z0-9_-]{0,63}")
    if text is not None and (not valid_line(text) or len(text.encode()) > MAX_TEXT_BYTES):
        raise ValueError("Нужна одна непустая строка до 4 КиБ без управляющих символов")
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not root.is_absolute():
        raise ValueError("XDG_STATE_HOME должен быть абсолютным путём")
    components = (namespace, "projects", project_id(args.cwd))
    command = args.command
    with record_directory(root, components, command == "set") as directory:
        if command == "path":
            print(root.joinpath(*components))
        elif directory is not None:
            if command == "show":
                fcntl.flock(directory, fcntl.LOCK_SH)
                show(directory, args.for_hook)
            else:
                fcntl.flock(directory, fcntl.LOCK_EX)
                update_record(directory, key + ".md", text)


def main(namespace):
    """Профиль задаёт отдельный каталог для решений проекта."""
    if not KEY.fullmatch(namespace):
        raise ValueError("Недопустимое имя каталога профиля")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", default=".", help="рабочий каталог проекта")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("path", help="показать путь хранилища")
    display = commands.add_parser("show", help="показать действующие решения")
    display.add_argument("--for-hook", action="store_true", help="ограничить вывод для начала сессии")
    save = commands.add_parser("set", help="сохранить или заменить решение")
    save.add_argument("key", metavar="KEY")
    save.add_argument("text", metavar="TEXT")
    commands.add_parser("forget", help="забыть решение").add_argument("key", metavar="KEY")
    try:
        run(parser.parse_args(), namespace)
    except (OSError, ValueError) as error:
        print(f"Ошибка памяти проекта: {error}", file=sys.stderr)
        return 1
    return 0
