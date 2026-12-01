def calculate(period, stock):
    """Возвращает отсортированные остатки и движения по площадке и артикулу."""
    start, end = period["start"], period["end"]
    latest = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        current = latest.get(event["id"])
        if current is None or event["rev"] > current["rev"]:
            latest[event["id"]] = event

    events = [
        event for event in latest.values() if start <= event["day"] < end
    ]
    # Все действующие сторно одной цели дают одинаковый эффект, и отчёт
    # не содержит идентификатор применённого сторно.
    reversed_ids = {event["target"] for event in events if event["kind"] == "reverse"}

    rows = {}

    def row(site, sku):
        key = site, sku
        if key not in rows:
            rows[key] = {
                "site": site,
                "sku": sku,
                "opening": 0,
                "received": 0,
                "issued": 0,
                "transfer_in": 0,
                "transfer_out": 0,
            }
        return rows[key]

    for opening in stock["openings"]:
        row(opening["site"], opening["sku"])["opening"] = opening["qty"]

    for event in events:
        kind = event["kind"]
        if kind == "reverse":
            continue
        sku = event["sku"]
        source = row(event["site"], sku)
        qty = 0 if event["id"] in reversed_ids else event["qty"]
        if kind == "receive":
            source["received"] += qty
        elif kind == "issue":
            source["issued"] += qty
        else:
            source["transfer_out"] += qty
            row(event["to_site"], sku)["transfer_in"] += qty

    result = [rows[key] for key in sorted(rows)]
    for balances in result:
        balances["closing"] = (
            balances["opening"] + balances["received"] - balances["issued"]
            + balances["transfer_in"] - balances["transfer_out"]
        )
    return result
