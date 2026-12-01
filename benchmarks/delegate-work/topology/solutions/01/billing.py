from bisect import bisect_right
from collections import defaultdict


def _tariff_rate(tariffs, site, sku, day):
    dates, rates = tariffs.get((site, sku), ((), ()))
    index = bisect_right(dates, day) - 1
    return rates[index] if index >= 0 else None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    start, end = period["start"], period["end"]
    revisions = {}
    for invoice in billing["invoices"]:
        if invoice["seen"] >= end:
            continue
        invoice_id = invoice["id"]
        current = revisions.get(invoice_id)
        if current is None or invoice["rev"] > current["rev"]:
            revisions[invoice_id] = invoice

    tariff_groups = defaultdict(list)
    for tariff in billing["tariffs"]:
        key = (tariff["site"], tariff["sku"])
        tariff_groups[key].append((tariff["start"], tariff["rate"]))
    tariffs = {key: tuple(zip(*sorted(entries))) for key, entries in tariff_groups.items()}

    rows = {}
    for invoice in revisions.values():
        day = invoice["day"]
        if not start <= day < end or invoice["status"] != "active":
            continue

        site, sku, qty = invoice["site"], invoice["sku"], invoice["qty"]
        row = rows.setdefault(
            (site, sku),
            {"site": site, "sku": sku, "billed": 0, "amount": 0, "invoices": 0, "unpriced": 0},
        )
        row["billed"] += qty
        row["invoices"] += 1

        rate = _tariff_rate(tariffs, site, sku, day)
        if rate is None:
            rate = _tariff_rate(tariffs, "*", sku, day)
        if rate is None:
            row["unpriced"] += 1
            continue

        amount = (abs(qty) * rate + 50) // 100
        row["amount"] += amount if qty > 0 else -amount

    return [rows[key] for key in sorted(rows)]
