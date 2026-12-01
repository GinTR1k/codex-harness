from bisect import bisect_right


def _rate_on_day(tariffs, key, day):
    """Возвращает действующую ставку или None, если её ещё нет."""
    if key not in tariffs:
        return None

    starts, rates = tariffs[key]
    index = bisect_right(starts, day) - 1
    return rates[starts[index]] if index >= 0 else None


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

    rates_by_key = {}
    for tariff in billing["tariffs"]:
        key = (tariff["site"], tariff["sku"])
        rates_by_key.setdefault(key, {})[tariff["start"]] = tariff["rate"]
    tariffs = {key: (sorted(rates), rates) for key, rates in rates_by_key.items()}

    rows = {}
    for invoice in latest.values():
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku = invoice["site"], invoice["sku"]
        key = (site, sku)
        qty = invoice["qty"]
        row = rows.setdefault(key, {
            "site": site,
            "sku": sku,
            "billed": 0,
            "amount": 0,
            "invoices": 0,
            "unpriced": 0,
        })
        row["billed"] += qty
        row["invoices"] += 1

        rate = _rate_on_day(tariffs, key, day)
        if rate is None:
            rate = _rate_on_day(tariffs, ("*", sku), day)
        if rate is None:
            row["unpriced"] += 1
            continue

        amount_in_hundredths = qty * rate
        rounded = (abs(amount_in_hundredths) + 50) // 100
        row["amount"] += -rounded if amount_in_hundredths < 0 else rounded

    return [rows[key] for key in sorted(rows)]
