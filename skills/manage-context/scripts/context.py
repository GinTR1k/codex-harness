#!/usr/bin/env python3
"""Собирает ограниченную сводку из локального журнала или JSON."""

import argparse
from collections import deque
import json
import os
import re
import stat
import sys


DEFAULT_INPUT_BYTES = 1 << 20
MAX_INPUT_BYTES = 8 << 20
MAX_LINE_CHARS = 160
MAX_VALUE_BYTES = 4096
ERROR_MARKER = re.compile(
    rb"\b(?:ERROR|FATAL|PANIC|FAILED)\b"
    rb"|(?i:\b(?:error|fatal|panic|fail(?:ed)?)\b\s*:)"
    rb"|^\s*(?:Traceback \(most recent call last\)|[\w.]+(?:Error|Exception):)"
)


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "context.py: недопустимые аргументы. Справка доступна через --help.\n")


class InputError(Exception):
    """Фиксированная диагностика для недопустимого ввода."""


def bounded_int(minimum, maximum):
    def parse(value):
        number = int(value)
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError("число вне допустимого диапазона")
        return number

    return parse


def arguments():
    parser = ArgumentParser(prog="context.py", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    logs = commands.add_parser("logs", help="сводка журнала из stdin", allow_abbrev=False)
    logs.add_argument("--context", type=bounded_int(0, 5), default=2, help="строк с каждой стороны (0–5)")
    logs.add_argument("--show-text", action="store_true", help="показать фрагмент очищенного журнала")
    json_file = commands.add_parser("json", help="сводка по явному пути в JSON", allow_abbrev=False)
    json_file.add_argument("--show-value", action="store_true", help="показать выбранное очищенное значение")
    json_file.add_argument("file", help="локальный JSON-файл")
    json_file.add_argument("path", nargs="+", help="ключ объекта или индекс массива на каждом шаге")
    for command in (logs, json_file):
        command.add_argument(
            "--max-input-bytes", type=bounded_int(1, MAX_INPUT_BYTES), default=DEFAULT_INPUT_BYTES,
            help="предел чтения в байтах (по умолчанию 1 МиБ, максимум 8 МиБ)",
        )
    return parser.parse_args()


def excerpt_line(line):
    text = line.decode("utf-8", errors="replace").rstrip("\r\n")
    if len(text) > MAX_LINE_CHARS:
        return text[:MAX_LINE_CHARS - 1] + "…"
    return text


def summarize_logs(stream, args):
    previous = deque(maxlen=args.context)
    excerpt = []
    remaining = args.max_input_bytes
    lines = 0
    markers = 0
    first_error = None

    while remaining:
        line = stream.readline(remaining)
        if not line:
            break
        remaining -= len(line)
        lines += 1
        if ERROR_MARKER.search(line):
            markers += 1
            if first_error is None:
                first_error = lines
                excerpt.extend(previous)
        if args.show_text:
            if first_error is None:
                if args.context:
                    previous.append(excerpt_line(line))
            elif lines - first_error <= args.context:
                excerpt.append(excerpt_line(line))

    result = {
        "lines_seen": lines,
        "error_markers": markers,
        "first_error_line": first_error,
        "input_truncated": remaining == 0 and bool(stream.read(1)),
    }
    if first_error is not None:
        result["context_start"] = max(1, first_error - args.context)
        result["context_end"] = min(lines, first_error + args.context)
        if args.show_text:
            result["excerpt"] = excerpt
    return result


def read_json(path, limit):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise InputError("ожидается обычный локальный JSON-файл")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise InputError("JSON-файл превышает предел чтения")
    try:
        return json.loads(data)
    except json.JSONDecodeError as error:
        raise InputError(f"некорректный JSON, строка {error.lineno}, столбец {error.colno}") from None
    except (ValueError, RecursionError):
        raise InputError("некорректный JSON или неподдерживаемая структура") from None


def select_value(value, path):
    for step in path:
        if isinstance(value, dict) and step in value:
            value = value[step]
        elif isinstance(value, list) and step.isascii() and step.isdecimal():
            try:
                value = value[int(step)]
            except (IndexError, ValueError):
                raise InputError("путь в JSON отсутствует") from None
        else:
            raise InputError("путь в JSON отсутствует")
    return value


def summarize_json(args):
    value = select_value(read_json(args.file, args.max_input_bytes), args.path)
    result = {"type": type(value).__name__}
    if isinstance(value, (list, dict, str)):
        result["length"] = len(value)
    if args.show_value:
        try:
            encoded = json.dumps(value, separators=(",", ":"), allow_nan=False)
        except (ValueError, RecursionError):
            result["value_omitted"] = "encoding"
        else:
            if len(encoded) <= MAX_VALUE_BYTES:
                result["value"] = value
            else:
                result["value_omitted"] = "output_limit"
    return result


def main():
    args = arguments()
    try:
        if args.command == "logs":
            result = summarize_logs(sys.stdin.buffer, args)
        else:
            result = summarize_json(args)
    except InputError as error:
        print(f"context.py: {error}", file=sys.stderr)
        return 1
    except OSError:
        print("context.py: не удалось прочитать входные данные", file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
