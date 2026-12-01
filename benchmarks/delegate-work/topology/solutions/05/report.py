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
    """Объединяет складские движения и начисления по площадке и артикулу."""
    period = data["period"]
    zero_values = dict.fromkeys(NUMERIC_FIELDS, 0)
    by_key = {}
    for results in (
        stock.calculate(period, data["stock"]),
        billing.calculate(period, data["billing"]),
    ):
        for result in results:
            key = result["site"], result["sku"]
            by_key.setdefault(key, zero_values.copy()).update(result)

    rows = [by_key[key] for key in sorted(by_key)]
    totals = zero_values.copy()
    totals["mismatch_count"] = 0
    for row in rows:
        row["difference"] = row["billed"] - row["issued"]
        totals["mismatch_count"] += int(row["difference"] != 0)
        for field in NUMERIC_FIELDS:
            totals[field] += row[field]

    return {
        "period": {"start": period["start"], "end": period["end"]},
        "rows": rows,
        "totals": totals,
    }


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description="Закрытие склада за период")
    parser.add_argument("input", metavar="INPUT.json")
    args = parser.parse_args()
    with open(args.input, encoding="utf-8") as source:
        data = json.load(source)
    print(json.dumps(build_report(data)))


if __name__ == "__main__":
    main()
