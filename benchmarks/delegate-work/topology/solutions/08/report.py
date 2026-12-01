import argparse
import json
import sys
from pathlib import Path

import billing
import stock


STOCK_FIELDS = ("opening", "received", "issued", "transfer_in", "transfer_out", "closing")
BILLING_FIELDS = ("billed", "amount", "invoices", "unpriced")
TOTAL_FIELDS = STOCK_FIELDS + BILLING_FIELDS + ("difference",)


def build_report(data):
    period = {field: data["period"][field] for field in ("start", "end")}
    stock_rows = stock.calculate(period, data["stock"])
    billing_rows = billing.calculate(period, data["billing"])

    by_key = {}
    for side_rows in (stock_rows, billing_rows):
        for row in side_rows:
            key = (row["site"], row["sku"])
            by_key.setdefault(key, dict.fromkeys(TOTAL_FIELDS, 0)).update(row)

    rows = []
    totals = dict.fromkeys(TOTAL_FIELDS, 0)
    totals["mismatch_count"] = 0
    for key in sorted(by_key):
        row = by_key[key]
        row["difference"] = row["billed"] - row["issued"]
        rows.append(row)
        for field in TOTAL_FIELDS:
            totals[field] += row[field]
        totals["mismatch_count"] += int(row["difference"] != 0)

    return {"period": period, "rows": rows, "totals": totals}


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("input", type=Path, metavar="INPUT.json")
    args = parser.parse_args()
    # Начисления в отчёте могут иметь больше цифр, чем допускает лимит Python.
    if hasattr(sys, "set_int_max_str_digits"):
        sys.set_int_max_str_digits(0)
    with args.input.open(encoding="utf-8") as source:
        data = json.load(source)
    print(json.dumps(build_report(data), ensure_ascii=False))


if __name__ == "__main__":
    main()
