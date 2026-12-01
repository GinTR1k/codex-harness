import argparse
import json

import billing
import stock


NUMERIC_FIELDS = (
    "opening",
    "received",
    "issued",
    "transfer_in",
    "transfer_out",
    "closing",
    "billed",
    "amount",
    "invoices",
    "unpriced",
    "difference",
)


def build_report(data):
    """Объединяет склад и начисления по площадке и артикулу."""
    period = data["period"]
    rows_by_key = {}
    for entries in (
        stock.calculate(period, data["stock"]),
        billing.calculate(period, data["billing"]),
    ):
        for entry in entries:
            key = entry["site"], entry["sku"]
            rows_by_key.setdefault(key, {}).update(entry)

    rows = []
    totals = dict.fromkeys(NUMERIC_FIELDS, 0)
    totals["mismatch_count"] = 0
    for key in sorted(rows_by_key):
        row = dict.fromkeys(NUMERIC_FIELDS, 0)
        row.update(rows_by_key[key])
        row["difference"] = row["billed"] - row["issued"]
        rows.append(row)
        for field in NUMERIC_FIELDS:
            totals[field] += row[field]
        totals["mismatch_count"] += row["difference"] != 0

    return {
        "period": {"start": period["start"], "end": period["end"]},
        "rows": rows,
        "totals": totals,
    }


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("input", metavar="INPUT.json")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as source:
        data = json.load(source)
    print(json.dumps(build_report(data)))


if __name__ == "__main__":
    main()
