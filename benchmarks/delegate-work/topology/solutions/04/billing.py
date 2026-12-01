from bisect import bisect_right
from collections import defaultdict


def _find_rate(rates, starts, key, day):
    dates = starts.get(key, ())
    index = bisect_right(dates, day) - 1
    if index >= 0:
        return rates[key][dates[index]]
    return None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    start, end = period["start"], period["end"]
    revisions = {}
    for invoice in billing["invoices"]:
        if invoice["seen"] >= end:
            continue
        invoice_id = invoice["id"]
        previous = revisions.get(invoice_id)
        if previous is None or invoice["rev"] > previous["rev"]:
            revisions[invoice_id] = invoice

    rates = defaultdict(dict)
    for tariff in billing["tariffs"]:
        key = tariff["site"], tariff["sku"]
        rates[key][tariff["start"]] = tariff["rate"]
    starts = {key: sorted(dates) for key, dates in rates.items()}

    rows = {}
    for invoice in revisions.values():
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku = invoice["site"], invoice["sku"]
        key = site, sku
        row = rows.setdefault(
            key,
            {"site": site, "sku": sku, "billed": 0, "amount": 0, "invoices": 0, "unpriced": 0},
        )
        qty = invoice["qty"]
        row["billed"] += qty
        row["invoices"] += 1
        rate = _find_rate(rates, starts, key, day)
        if rate is None:
            rate = _find_rate(rates, starts, ("*", sku), day)
        if rate is None:
            row["unpriced"] += 1
            continue

        product = qty * rate
        rounded = (abs(product) + 50) // 100
        row["amount"] += -rounded if product < 0 else rounded

    return [rows[key] for key in sorted(rows)]
