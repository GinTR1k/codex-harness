#!/usr/bin/env python3
"""Подключает навыки, общие инструкции и хуки Codex символическими ссылками."""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import errno
import fcntl
import os
from pathlib import Path
import stat
import sys


ROOT = Path(__file__).resolve().parents[1]
HOOK_SKILLS = frozenset({"agent-handoff", "model-reasoning-router", "route-goal"})
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class UnsafeParent(Exception):
    """Путь назначения проходит через ссылку или объект, отличный от каталога."""


@contextmanager
def open_directory(path, *, create=False):
    """Открывает компоненты физического пути без перехода по ссылкам."""
    parent = Path(path.anchor)
    descriptor = os.open(parent, DIRECTORY_FLAGS)
    try:
        for name in path.parts[1:]:
            parent /= name
            try:
                try:
                    child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            except OSError as error:
                if error.errno in (errno.ENOTDIR, errno.ELOOP):
                    raise UnsafeParent(parent) from error
                raise
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def lock_scope(root):
    with open_directory(root) as directory:
        fcntl.flock(directory, fcntl.LOCK_EX)
        yield


def read_metadata(directory, name):
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Entry:
    destination: Path
    source: Path
    check_override: bool = False

    def inspect(self, directory, *, check_override=True):
        if self.check_override and check_override:
            override = "AGENTS.override.md"
            if read_metadata(directory, override) is not None:
                return "shadowed", self.destination.with_name(override)

        name = self.destination.name
        metadata = read_metadata(directory, name)
        if metadata is None:
            return "missing", None
        if stat.S_ISLNK(metadata.st_mode) and os.readlink(name, dir_fd=directory) == str(self.source):
            return "linked", None
        return "conflict", None

    def state(self):
        try:
            with open_directory(self.destination.parent) as directory:
                return self.inspect(directory)
        except FileNotFoundError:
            return "missing", None
        except UnsafeParent as error:
            return "conflict", error.args[0]

    def unlink(self):
        try:
            with open_directory(self.destination.parent) as directory:
                state, _ = self.inspect(directory, check_override=False)
                if state == "linked":
                    os.unlink(self.destination.name, dir_fd=directory)
                    return True
        except (FileNotFoundError, UnsafeParent):
            pass
        return False


def make_plan(args, parser):
    skills = {path.name: path for path in (ROOT / "skills").iterdir() if (path / "SKILL.md").is_file()}
    names = set(args.skill or skills)
    unknown = names.difference(skills)
    if unknown:
        parser.error(f"неизвестные навыки: {', '.join(sorted(unknown))}")
    if args.hooks:
        absent = HOOK_SKILLS.difference(skills)
        if absent:
            parser.error(f"для хуков не хватает навыков: {', '.join(sorted(absent))}")
        names.update(HOOK_SKILLS)

    codex_home = None
    if args.global_scope:
        root = Path.home().resolve(strict=True)
        if args.rules or args.hooks or (args.action == "remove" and names & HOOK_SKILLS):
            configured_home = os.environ.get("CODEX_HOME")
            codex_home = Path(configured_home).expanduser().resolve() if configured_home else root / ".codex"
    else:
        root = Path(args.project or Path.cwd()).expanduser().resolve(strict=True)
    if not root.is_dir():
        parser.error(f"область установки должна быть каталогом: {root}")

    entries = [Entry(root / ".agents" / "skills" / name, skills[name]) for name in sorted(names)]
    if args.rules:
        rules_dir = codex_home if args.global_scope else root
        entries.append(Entry(rules_dir / "AGENTS.md", ROOT / "AGENTS.md", check_override=True))
    hooks = None
    if codex_home is not None:
        hooks = Entry(codex_home / "hooks.json", ROOT / "adapters" / "codex" / "hooks.json")
        if args.hooks:
            entries.append(hooks)
    return root, names, entries, hooks


def install(entries):
    created = []
    try:
        for entry in entries:
            with open_directory(entry.destination.parent, create=True) as directory:
                state, _ = entry.inspect(directory)
                if state == "linked":
                    continue
                if state != "missing":
                    raise FileExistsError(errno.EEXIST, "путь установки изменился", entry.destination)
                os.symlink(entry.source, entry.destination.name, dir_fd=directory)
                created.append(entry)
    except (OSError, UnsafeParent, KeyboardInterrupt):
        for entry in reversed(created):
            try:
                entry.unlink()
            except OSError as error:
                print(f"Сбой при откате {entry.destination}: {error}", file=sys.stderr)
        raise
    for entry in created:
        print(f"подключено {entry.destination}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "install", "status", "remove"))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--project", metavar="DIR", help="каталог проекта (по умолчанию текущий)")
    scope.add_argument("--global", dest="global_scope", action="store_true", help="глобальная область")
    parser.add_argument("--skill", action="append", metavar="NAME", help="выбрать навык, можно повторять")
    parser.add_argument("--rules", action="store_true", help="подключить AGENTS.md")
    parser.add_argument("--hooks", action="store_true", help="подключить хуки в глобальной области")
    args = parser.parse_args(argv)
    if args.hooks and not args.global_scope:
        parser.error("--hooks требует --global")

    root, names, entries, hooks = make_plan(args, parser)
    write = args.action in ("install", "remove")
    with lock_scope(root) if write else nullcontext():
        states = []
        for entry in entries:
            if args.action != "remove" and not entry.source.exists():
                print(f"Нет источника для {entry.destination}: {entry.source}", file=sys.stderr)
                return 1
            state, detail = entry.state()
            states.append(state)
            print(f"{state:<10} {entry.destination} -> {entry.source}")
            if detail is not None:
                print(f"           {detail}")

        if args.action == "install":
            if any(state in ("conflict", "shadowed") for state in states):
                print("Установка остановлена. Проверьте указанные пути.", file=sys.stderr)
                return 1
            install(entries)
        elif args.action == "remove":
            if hooks and not args.hooks and names & HOOK_SKILLS and hooks.state()[0] == "linked":
                print("Выбранные навыки нужны подключённым хукам. Добавьте --hooks.", file=sys.stderr)
                return 1
            for entry in reversed(entries):
                if entry.unlink():
                    print(f"отключено  {entry.destination}")
        elif args.action == "status" and any(state != "linked" for state in states):
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, UnsafeParent) as error:
        sys.exit(str(error))
