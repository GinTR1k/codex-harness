from bisect import bisect_right
from collections import defaultdict


def _rate_on_day(tariff_index, site, sku, day):
    starts, rates = tariff_index.get((site, sku), ((), ()))
    position = bisect_right(starts, day)
    if position:
        return rates[position - 1]
    return None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    tariffs_by_key = defaultdict(list)
    for tariff in billing["tariffs"]:
        key = (tariff["site"], tariff["sku"])
        tariffs_by_key[key].append((tariff["start"], tariff["rate"]))
    tariff_index = {
        key: tuple(zip(*sorted(tariffs)))
        for key, tariffs in tariffs_by_key.items()
    }

    start, end = period["start"], period["end"]
    latest_invoices = {}
    for invoice in billing["invoices"]:
        if invoice["seen"] >= end:
            continue
        previous = latest_invoices.get(invoice["id"])
        if previous is None or invoice["rev"] > previous["rev"]:
            latest_invoices[invoice["id"]] = invoice

    rows = {}
    for invoice in latest_invoices.values():
        day = invoice["day"]
        if not start <= day < end or invoice["status"] != "active":
            continue
        site, sku = invoice["site"], invoice["sku"]
        key = (site, sku)
        if key not in rows:
            rows[key] = {
                "site": site,
                "sku": sku,
                "billed": 0,
                "amount": 0,
                "invoices": 0,
                "unpriced": 0,
            }
        row = rows[key]
        quantity = invoice["qty"]
        row["billed"] += quantity
        row["invoices"] += 1

        rate = _rate_on_day(tariff_index, site, sku, day)
        if rate is None:
            rate = _rate_on_day(tariff_index, "*", sku, day)
        if rate is None:
            row["unpriced"] += 1
            continue
        charge = (abs(quantity) * rate + 50) // 100
        row["amount"] += charge if quantity > 0 else -charge

    return [rows[key] for key in sorted(rows)]
