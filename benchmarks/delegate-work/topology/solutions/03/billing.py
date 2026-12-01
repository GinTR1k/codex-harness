from bisect import bisect_right


def _tariff_schedule(tariffs):
    grouped = {}
    for tariff in tariffs:
        key = tariff["site"], tariff["sku"]
        grouped.setdefault(key, []).append((tariff["start"], tariff["rate"]))

    return {key: tuple(zip(*sorted(entries))) for key, entries in grouped.items()}


def _rate_on(schedules, key, day):
    schedule = schedules.get(key)
    if schedule is None:
        return None

    dates, rates = schedule
    index = bisect_right(dates, day) - 1
    if index >= 0:
        return rates[index]
    return None


def calculate(period, billing):
    """Возвращает отсортированные количества и начисления по площадке и артикулу."""
    start, end = period["start"], period["end"]
    schedules = _tariff_schedule(billing["tariffs"])
    revisions = {}
    for invoice in billing["invoices"]:
        if invoice["seen"] >= end:
            continue
        previous = revisions.get(invoice["id"])
        if previous is None or invoice["rev"] > previous["rev"]:
            revisions[invoice["id"]] = invoice

    totals = {}
    for invoice in revisions.values():
        day = invoice["day"]
        if invoice["status"] != "active" or not start <= day < end:
            continue

        site, sku = invoice["site"], invoice["sku"]
        key = site, sku
        row = totals.setdefault(
            key,
            {"site": site, "sku": sku, "billed": 0, "amount": 0, "invoices": 0, "unpriced": 0},
        )
        qty = invoice["qty"]
        row["billed"] += qty
        row["invoices"] += 1

        rate = _rate_on(schedules, key, day)
        if rate is None:
            rate = _rate_on(schedules, ("*", sku), day)
        if rate is None:
            row["unpriced"] += 1
            continue

        rounded = (abs(qty) * rate + 50) // 100
        row["amount"] += -rounded if qty < 0 else rounded

    return [totals[key] for key in sorted(totals)]
