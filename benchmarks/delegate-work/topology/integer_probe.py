#!/usr/bin/env python3
"""Проверяет округление больших ставок через CLI после основной серии измерений."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def check(workdir, digits):
    # При ставке 10**(digits-1) + 50 сумма после округления равна ±(10**(digits-3) + 1).
    rate = "1" + "0" * (digits - 3) + "50"
    amount = "1" + "0" * (digits - 4) + "1"
    start = "2025-06-01"
    invoices = [
        dict(id=site, site=site, sku="X", rev=1, seen=start, day=start, qty=qty, status="active")
        for site, qty in (("A", 1), ("B", -1))
    ]
    data = {
        "period": {"start": start, "end": "2025-07-01"},
        "stock": {"openings": [], "events": []},
        "billing": {"tariffs": [dict(site="*", sku="X", start=start, rate="__RATE__")],
                    "invoices": invoices},
    }
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "sample.json"
        source.write_text(json.dumps(data).replace('"__RATE__"', rate), encoding="utf-8")
        try:
            result = subprocess.run([sys.executable, "-B", "report.py", str(source)], cwd=workdir,
                                    capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired:
            return "timeout"
    if result.returncode:
        return "integer_text_limit" if "integer string conversion" in result.stderr else "cli_error"
    try:
        # Пара «тип, цифры» отличает JSON-число от строки и сохраняет все цифры в проверяющем процессе.
        report = json.loads(result.stdout, parse_int=lambda value: ("int", value))
        amounts = [(row["site"], row["amount"]) for row in report["rows"]]
        expected = [("A", ("int", amount)), ("B", ("int", "-" + amount))]
        correct = amounts == expected and report["totals"]["amount"] == ("int", "0")
    except (ValueError, KeyError, TypeError):
        correct = False
    return "pass" if correct else "wrong_output"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path)
    args = parser.parse_args()
    results = {str(size): check(args.workdir, size) for size in (40, 5000)}
    print(json.dumps(results, ensure_ascii=False))
    return int(any(status != "pass" for status in results.values()))


if __name__ == "__main__":
    sys.exit(main())
