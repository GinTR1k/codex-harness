from bisect import bisect_right
from collections import defaultdict


def _rate_at(tariffs, key, day):
    dates, rates = tariffs.get(key, ((), ()))
    index = bisect_right(dates, day) - 1
    if index >= 0:
        return rates[index]
    return None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    start, end = period["start"], period["end"]
    latest = {}
    for invoice in billing["invoices"]:
        if invoice["seen"] >= end:
            continue
        invoice_id = invoice["id"]
        previous = latest.get(invoice_id)
        if previous is None or invoice["rev"] > previous["rev"]:
            latest[invoice_id] = invoice

    tariff_entries = defaultdict(list)
    for tariff in billing["tariffs"]:
        key = tariff["site"], tariff["sku"]
        tariff_entries[key].append((tariff["start"], tariff["rate"]))
    tariffs = {key: tuple(zip(*sorted(entries))) for key, entries in tariff_entries.items()}

    rows = {}
    for invoice in latest.values():
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku, qty = invoice["site"], invoice["sku"], invoice["qty"]
        key = site, sku
        if key not in rows:
            rows[key] = dict(site=site, sku=sku, billed=0, amount=0, invoices=0, unpriced=0)
        row = rows[key]
        row["billed"] += qty
        row["invoices"] += 1

        rate = _rate_at(tariffs, key, day)
        if rate is None:
            rate = _rate_at(tariffs, ("*", sku), day)
        if rate is None:
            row["unpriced"] += 1
        else:
            # Половина округляется от нуля для каждого документа отдельно.
            amount = (abs(qty) * rate + 50) // 100
            row["amount"] += amount if qty > 0 else -amount

    return [rows[key] for key in sorted(rows)]
