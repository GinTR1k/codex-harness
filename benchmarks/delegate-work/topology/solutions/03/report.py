import argparse
import json
from pathlib import Path

import billing
import stock


NUMERIC_FIELDS = (
    "opening", "received", "issued", "transfer_in", "transfer_out", "closing",
    "billed", "amount", "invoices", "unpriced", "difference",
)


def build_report(data):
    """Объединяет складские обороты и начисления по площадке и артикулу."""
    period = {field: data["period"][field] for field in ("start", "end")}
    by_key = {}
    for rows in (
        stock.calculate(period, data["stock"]),
        billing.calculate(period, data["billing"]),
    ):
        for row in rows:
            key = row["site"], row["sku"]
            if key not in by_key:
                by_key[key] = dict.fromkeys(NUMERIC_FIELDS, 0)
            by_key[key].update(row)

    rows = []
    totals = dict.fromkeys(NUMERIC_FIELDS, 0)
    totals["mismatch_count"] = 0
    for key in sorted(by_key):
        row = by_key[key]
        row["difference"] = row["billed"] - row["issued"]
        rows.append(row)
        for field in NUMERIC_FIELDS:
            totals[field] += row[field]
        totals["mismatch_count"] += int(row["difference"] != 0)

    return {"period": period, "rows": rows, "totals": totals}


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("input", type=Path, metavar="INPUT.json")
    args = parser.parse_args()
    with args.input.open(encoding="utf-8") as input_file:
        data = json.load(input_file)
    print(json.dumps(build_report(data), ensure_ascii=False))


if __name__ == "__main__":
    main()
