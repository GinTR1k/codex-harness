from collections import defaultdict


MOVEMENT_FIELDS = {
    "receive": "received",
    "issue": "issued",
    "transfer": "transfer_out",
}


def _empty_balance():
    return {
        "opening": 0,
        "received": 0,
        "issued": 0,
        "transfer_in": 0,
        "transfer_out": 0,
    }


def calculate(period, stock):
    """Возвращает отсортированные остатки и движения по площадке и артикулу."""
    start, end = period["start"], period["end"]
    latest = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        event_id = event["id"]
        previous = latest.get(event_id)
        if previous is None or event["rev"] > previous["rev"]:
            latest[event_id] = event

    events_in_period = [
        event for event in latest.values() if start <= event["day"] < end
    ]
    # Все действующие сторно одной цели дают одинаковый эффект, который учитывается один раз.
    reversed_ids = {
        event["target"] for event in events_in_period if event["kind"] == "reverse"
    }

    balances = defaultdict(_empty_balance)
    for opening in stock["openings"]:
        balances[opening["site"], opening["sku"]]["opening"] = opening["qty"]

    for event in events_in_period:
        kind = event["kind"]
        if kind == "reverse":
            continue
        # Нулевое движение сохраняет ключи операции, включая обе площадки перевода.
        qty = 0 if event["id"] in reversed_ids else event["qty"]
        sku = event["sku"]
        balances[event["site"], sku][MOVEMENT_FIELDS[kind]] += qty
        if kind == "transfer":
            balances[event["to_site"], sku]["transfer_in"] += qty

    rows = []
    for (site, sku), balance in sorted(balances.items()):
        closing = (
            balance["opening"]
            + balance["received"]
            - balance["issued"]
            + balance["transfer_in"]
            - balance["transfer_out"]
        )
        rows.append(dict(balance, site=site, sku=sku, closing=closing))
    return rows
