"""Сопоставление обезличенных результатов без подключения к сети."""

import json
import re
import sys


STAGES = ("dns", "route", "tcp", "tls", "http")
MARKS = {"ok": "✓", "fail": "×", "unknown": "?", "na": "—"}


def table(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError
    seen = set()
    lines = ["| Точка | Семейство | VPN | DNS | Путь | TCP | TLS | HTTP | Первый сбой |",
             "|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"point", "family", "vpn", *STAGES}:
            raise ValueError
        point, family, vpn = row["point"], row["family"], row["vpn"]
        if not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9_-]{1,24}", point):
            raise ValueError
        key = point, family, vpn
        if key in seen or family not in ("IPv4", "IPv6") or vpn not in ("on", "off", "na"):
            raise ValueError
        seen.add(key)
        marks = [MARKS[row.get(stage, "unknown")] for stage in STAGES]
        failed = next((stage.upper() for stage in STAGES if row.get(stage) == "fail"), "—")
        lines.append("| " + " | ".join([point, family, vpn, *marks, failed]) + " |")
    return "\n".join(lines)


def main():
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError
        print(table(json.loads(raw)))
    except (ValueError, KeyError, TypeError, RecursionError):
        print("Проверьте строки измерений, уникальность и размер до 64 КиБ.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
