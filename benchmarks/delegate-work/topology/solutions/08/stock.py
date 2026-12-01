def _empty_row(site, sku, opening=0):
    return {
        "site": site,
        "sku": sku,
        "opening": opening,
        "received": 0,
        "issued": 0,
        "transfer_in": 0,
        "transfer_out": 0,
        "closing": 0,
    }


def calculate(period, stock):
    """Возвращает отсортированные остатки и движения по площадке и артикулу."""
    start, end = period["start"], period["end"]
    latest = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        previous = latest.get(event["id"])
        if previous is None or event["rev"] > previous["rev"]:
            latest[event["id"]] = event

    movements = [
        event for event in latest.values() if start <= event["day"] < end
    ]
    # Все сторно одной цели вычитают один и тот же эффект.
    reversed_ids = {
        event["target"] for event in movements if event["kind"] == "reverse"
    }

    rows = {
        (opening["site"], opening["sku"]): _empty_row(
            opening["site"], opening["sku"], opening["qty"]
        )
        for opening in stock["openings"]
    }

    for event in movements:
        kind = event["kind"]
        if kind == "reverse":
            continue

        site, sku = event["site"], event["sku"]
        qty = 0 if event["id"] in reversed_ids else event["qty"]
        row = rows.setdefault((site, sku), _empty_row(site, sku))

        if kind == "receive":
            row["received"] += qty
        elif kind == "issue":
            row["issued"] += qty
        else:
            row["transfer_out"] += qty
            to_site = event["to_site"]
            destination = rows.setdefault((to_site, sku), _empty_row(to_site, sku))
            destination["transfer_in"] += qty

    result = [rows[key] for key in sorted(rows)]
    for row in result:
        row["closing"] = (
            row["opening"]
            + row["received"]
            - row["issued"]
            + row["transfer_in"]
            - row["transfer_out"]
        )
    return result
