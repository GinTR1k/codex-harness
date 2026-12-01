from bisect import bisect_right
from collections import defaultdict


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

    tariffs = defaultdict(list)
    for tariff in billing["tariffs"]:
        key = tariff["site"], tariff["sku"]
        tariffs[key].append((tariff["start"], tariff["rate"]))
    schedules = {key: tuple(zip(*sorted(entries))) for key, entries in tariffs.items()}

    rows = {}
    for invoice in revisions.values():
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku = key = invoice["site"], invoice["sku"]
        row = rows.setdefault(
            key, dict(site=site, sku=sku, billed=0, amount=0, invoices=0, unpriced=0)
        )
        qty = invoice["qty"]
        row["billed"] += qty
        row["invoices"] += 1

        for tariff_key in (key, ("*", sku)):
            dates, rates = schedules.get(tariff_key, ((), ()))
            index = bisect_right(dates, day) - 1
            if index >= 0:
                product = qty * rates[index]
                rounded = (abs(product) + 50) // 100
                row["amount"] += -rounded if product < 0 else rounded
                break
        else:
            row["unpriced"] += 1

    return [rows[key] for key in sorted(rows)]
