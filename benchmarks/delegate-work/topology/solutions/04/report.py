import argparse
import json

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
NUMERIC_FIELDS = STOCK_FIELDS + BILLING_FIELDS + ("difference",)


def build_report(data):
    """Объединяет складские обороты и начисления по площадке и артикулу."""
    period = {field: data["period"][field] for field in ("start", "end")}
    stock_rows = {
        (row["site"], row["sku"]): row
        for row in stock.calculate(period, data["stock"])
    }
    billing_rows = {
        (row["site"], row["sku"]): row
        for row in billing.calculate(period, data["billing"])
    }
    rows = []
    totals = dict.fromkeys(NUMERIC_FIELDS, 0)
    totals["mismatch_count"] = 0
    for site, sku in sorted(stock_rows.keys() | billing_rows.keys()):
        key = (site, sku)
        stock_row = stock_rows.get(key, {})
        billing_row = billing_rows.get(key, {})
        row = {"site": site, "sku": sku}
        row.update({field: stock_row.get(field, 0) for field in STOCK_FIELDS})
        row.update({field: billing_row.get(field, 0) for field in BILLING_FIELDS})
        row["difference"] = row["billed"] - row["issued"]
        rows.append(row)

        for field in NUMERIC_FIELDS:
            totals[field] += row[field]
        if row["difference"] != 0:
            totals["mismatch_count"] += 1
    return {"period": period, "rows": rows, "totals": totals}


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("input", metavar="INPUT.json", help="входной JSON-файл")
    args = parser.parse_args()
    with open(args.input, encoding="utf-8") as input_file:
        data = json.load(input_file)
    print(json.dumps(build_report(data)))


if __name__ == "__main__":
    main()
