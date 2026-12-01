import argparse
import json
from pathlib import Path

import billing
import stock


STOCK_FIELDS = (
    "opening",
    "received",
    "issued",
    "transfer_in",
    "transfer_out",
    "closing",
)
BILLING_FIELDS = ("billed", "amount", "invoices", "unpriced")
ROW_DEFAULTS = dict.fromkeys((*STOCK_FIELDS, *BILLING_FIELDS), 0)
TOTAL_FIELDS = (*ROW_DEFAULTS, "difference")


def build_report(period, stock_data, billing_data):
    """Объединяет складские обороты и начисления по площадке и артикулу."""
    stock_rows = {
        (row["site"], row["sku"]): row for row in stock.calculate(period, stock_data)
    }
    billing_rows = {
        (row["site"], row["sku"]): row
        for row in billing.calculate(period, billing_data)
    }

    rows = []
    totals = dict.fromkeys(TOTAL_FIELDS, 0)
    totals["mismatch_count"] = 0
    for key in sorted(stock_rows.keys() | billing_rows.keys()):
        row = {**ROW_DEFAULTS, **stock_rows.get(key, {}), **billing_rows.get(key, {})}
        row["difference"] = row["billed"] - row["issued"]
        for field in TOTAL_FIELDS:
            totals[field] += row[field]
        totals["mismatch_count"] += int(row["difference"] != 0)
        rows.append(row)

    return {
        "period": {"start": period["start"], "end": period["end"]},
        "rows": rows,
        "totals": totals,
    }


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description="Формирует складской отчёт за период.")
    parser.add_argument("input", type=Path, help="Путь к входному JSON-файлу.")
    args = parser.parse_args()

    with args.input.open(encoding="utf-8") as input_file:
        data = json.load(input_file)
    report = build_report(data["period"], data["stock"], data["billing"])
    print(json.dumps(report))


if __name__ == "__main__":
    main()
