from bisect import bisect_right
from collections import defaultdict


def _latest_visible_invoices(invoices, end):
    latest = {}
    for invoice in invoices:
        if invoice["seen"] >= end:
            continue
        invoice_id = invoice["id"]
        prior = latest.get(invoice_id)
        if prior is None or invoice["rev"] > prior["rev"]:
            latest[invoice_id] = invoice
    return latest.values()


def _rate_on_day(rates, tariff_days, key, day):
    days = tariff_days.get(key, ())
    index = bisect_right(days, day)
    if index:
        return rates[key][days[index - 1]]
    return None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    start, end = period["start"], period["end"]
    rates = defaultdict(dict)
    for tariff in billing["tariffs"]:
        key = (tariff["site"], tariff["sku"])
        rates[key][tariff["start"]] = tariff["rate"]
    tariff_days = {key: sorted(by_day) for key, by_day in rates.items()}

    rows = {}
    for invoice in _latest_visible_invoices(billing["invoices"], end):
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku, qty = invoice["site"], invoice["sku"], invoice["qty"]
        key = (site, sku)
        if key not in rows:
            rows[key] = dict(site=site, sku=sku, billed=0, amount=0, invoices=0, unpriced=0)
        row = rows[key]
        row["billed"] += qty
        row["invoices"] += 1

        rate = _rate_on_day(rates, tariff_days, key, day)
        if rate is None:
            rate = _rate_on_day(rates, tariff_days, ("*", sku), day)
        if rate is None:
            row["unpriced"] += 1
        else:
            rounded = (abs(qty) * rate + 50) // 100
            row["amount"] += rounded if qty > 0 else -rounded

    return [rows[key] for key in sorted(rows)]
