#!/usr/bin/env python3
"""Повторяет только указанную команду чтения статуса до ожидаемого ответа."""

import argparse
import math
import subprocess
import sys
import time


def seconds(text):
    value = float(text)
    if not math.isfinite(value) or not 0 < value <= 86400:
        raise argparse.ArgumentTypeError("Нужен положительный интервал до суток")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready", required=True, help="ожидаемая строка stdout")
    parser.add_argument("--pending", action="append", required=True, help="промежуточная строка, можно повторить")
    parser.add_argument("--timeout", type=seconds, required=True, help="общий срок в секундах")
    parser.add_argument("--interval", type=seconds, default=5, help="пауза в секундах, по умолчанию 5")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="после -- укажи команду и аргументы")
    args = parser.parse_args()
    if args.command[:1] != ["--"] or len(args.command) < 2:
        parser.error("укажите команду после --")
    if args.ready in args.pending or any(not v or v != v.strip() for v in [args.ready, *args.pending]):
        parser.error("нужны разные непустые состояния без пробелов по краям")
    deadline = time.monotonic() + args.timeout
    while (left := deadline - time.monotonic()) > 0:
        try:
            result = subprocess.run(args.command[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=left, check=False)
            status = result.stdout.decode("utf-8").strip()
        except subprocess.TimeoutExpired:
            break
        except (OSError, UnicodeError):
            print("Не удалось получить состояние.", file=sys.stderr)
            return 1
        if time.monotonic() >= deadline:
            break
        if result.returncode:
            print(f"Проверка вернула код {result.returncode}.", file=sys.stderr)
            return 1
        if status == args.ready:
            print("ready")
            return 0
        if status not in args.pending:
            print("Неожиданное состояние.", file=sys.stderr)
            return 1
        time.sleep(max(0, min(args.interval, deadline - time.monotonic())))
    print("Срок ожидания истёк.", file=sys.stderr)
    return 124


if __name__ == "__main__":
    sys.exit(main())
