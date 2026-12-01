#!/usr/bin/env python3
"""Кооперативный реестр областей записи в текущем рабочем дереве Git."""

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import unicodedata


SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
RECORD = "claims.json"


def worktree():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], env=env, capture_output=True,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        raise ValueError("Не удалось определить рабочее дерево Git")
    return Path(os.fsdecode(result.stdout.removesuffix(b"\n")))


def path_key(path):
    return tuple(
        unicodedata.normalize("NFC", unicodedata.normalize("NFD", part).casefold())
        for part in Path(path).parts
    )


def checked_path(value):
    path = Path(value)
    if not value or not value.isprintable() or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Нужен относительный путь без '..' и управляющих символов: {value!r}")
    if any(part in (".git", ".harness") for part in path_key(value)):
        raise ValueError(f"Служебный путь: {value}")
    return path


def check_target(root_fd, path):
    # Привязка к открытым каталогам исключает переход через подменённую ссылку.
    with ExitStack() as stack:
        directory = root_fd
        for i, part in enumerate(path.parts):
            try:
                if i == len(path.parts) - 1:
                    info = os.stat(part, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode):
                        raise ValueError(f"Символическая ссылка в пути: {path}")
                    if not stat.S_ISDIR(info.st_mode):
                        return
                directory = os.open(part, DIRECTORY, dir_fd=directory)
                stack.callback(os.close, directory)
            except FileNotFoundError:
                return
            try:
                os.stat(".git", dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            nested_root = Path(*path.parts[:i + 1])
            raise ValueError(f"Зарегистрируй область из вложенного рабочего дерева Git: {nested_root}")


def state_directory(stack, root_fd, create):
    directory = root_fd
    for part in (".harness", "claims"):
        if create:
            try:
                os.mkdir(part, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
        try:
            directory = os.open(part, DIRECTORY, dir_fd=directory)
        except FileNotFoundError:
            if create:
                raise
            return None
        stack.callback(os.close, directory)
    info = os.fstat(directory)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Каталог .harness/claims должен быть доступен только владельцу")
    return directory


def read_file(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Ожидается обычный файл без ссылок: {name}")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "r", encoding="utf-8") as source:
        opened = os.fstat(fd)
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError(f"Файл изменился при открытии: {name}")
        return source.read()


def write_file(directory, name, content):
    tmp = f".tmp-{secrets.token_hex(12)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(content)
            target.flush()
            os.fsync(fd)
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(tmp, dir_fd=directory)
        except FileNotFoundError:
            pass


def load_claims(directory):
    data = read_file(directory, RECORD)
    if data is None:
        return {}
    entries = json.loads(data)
    if not isinstance(entries, list):
        raise ValueError("Повреждён формат реестра")
    claims = {}
    for entry in entries:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError("Повреждена запись реестра")
        path, owner = entry
        if (not isinstance(path, str) or str(checked_path(path)) != path
                or not isinstance(owner, str) or not SESSION.fullmatch(owner)):
            raise ValueError("Повреждена запись реестра")
        key = path_key(path)
        if key in claims:
            raise ValueError(f"Повтор пути в реестре: {path}")
        claims[key] = (path, owner)
    return claims


def overlaps(first, second):
    size = min(len(first), len(second))
    return first[:size] == second[:size]


def update(claims, command, paths, owner):
    if command == "claim":
        for path in paths:
            key = path_key(path)
            for other, (existing, holder) in claims.items():
                if holder != owner and overlaps(key, other):
                    raise ValueError(f"Конфликт: {path} пересекается с {existing} (владелец {holder})")
            claims.setdefault(key, (path, owner))
    else:
        keys = [path_key(path) for path in paths] if paths else [
            key for key, (_, holder) in claims.items() if holder == owner
        ]
        for key in keys:
            if key in claims:
                path, holder = claims[key]
                if holder != owner:
                    raise ValueError(f"Область {path} принадлежит сессии {holder}")
                del claims[key]


def run(args):
    owner = args.session_id if args.session_id is not None else os.getenv("CODEX_THREAD_ID")
    if args.command != "status" and (not owner or not SESSION.fullmatch(owner)):
        raise ValueError("Укажи идентификатор через --session-id или CODEX_THREAD_ID")
    root = worktree()
    prefix = Path.cwd().relative_to(root)
    with ExitStack() as stack:
        root_fd = os.open(root, DIRECTORY)
        stack.callback(os.close, root_fd)
        paths = []
        for value in getattr(args, "paths", []):
            path = checked_path(str(prefix / checked_path(value)))
            if args.command == "claim":
                check_target(root_fd, path)
            paths.append(str(path))
        directory = state_directory(stack, root_fd, args.command == "claim")
        if directory is None:
            if args.command == "status":
                print("Свободно")
            return
        fcntl.flock(directory, fcntl.LOCK_SH if args.command == "status" else fcntl.LOCK_EX)
        claims = load_claims(directory)
        if args.command == "status":
            for path, holder in sorted(claims.values()):
                print(f"{holder}\t{path}")
            if not claims:
                print("Свободно")
            return
        before = claims.copy()
        update(claims, args.command, paths, owner)
        if args.command == "claim":
            ignore = read_file(directory, ".gitignore")
            if ignore is None:
                write_file(directory, ".gitignore", "*\n")
            elif ignore != "*\n":
                raise ValueError("В .harness/claims/.gitignore ожидается строка '*'")
        if claims != before:
            write_file(directory, RECORD, json.dumps(sorted(claims.values()), ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", help="идентификатор владельца области записи")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="показать владельцев и их области записи")
    commands.add_parser("claim", help="занять области").add_argument("paths", nargs="+", metavar="PATH")
    commands.add_parser("release", help="освободить свои области").add_argument("paths", nargs="*", metavar="PATH")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, RecursionError) as error:
        print(f"Ошибка реестра: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
