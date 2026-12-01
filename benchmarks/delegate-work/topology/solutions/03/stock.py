from collections import defaultdict


TURNOVER_FIELDS = {
    "receive": "received",
    "issue": "issued",
    "transfer": "transfer_out",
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

    movements = {}
    reversed_ids = set()
    for event_id, event in latest.items():
        if start <= event["day"] < end:
            if event["kind"] == "reverse":
                reversed_ids.add(event["target"])
            else:
                movements[event_id] = event

    balances = defaultdict(
        lambda: dict.fromkeys(("opening", "received", "issued", "transfer_in", "transfer_out"), 0)
    )
    for opening in stock["openings"]:
        balances[opening["site"], opening["sku"]]["opening"] = opening["qty"]

    for event_id, event in movements.items():
        kind = event["kind"]
        sku = event["sku"]
        # Первое действующее сторно полностью гасит оборот цели. Ключи сохраняются.
        qty = 0 if event_id in reversed_ids else event["qty"]
        balances[event["site"], sku][TURNOVER_FIELDS[kind]] += qty
        if kind == "transfer":
            balances[event["to_site"], sku]["transfer_in"] += qty

    rows = []
    for (site, sku), balance in sorted(balances.items()):
        closing = (
            balance["opening"] + balance["received"] - balance["issued"]
            + balance["transfer_in"] - balance["transfer_out"]
        )
        rows.append({"site": site, "sku": sku, **balance, "closing": closing})
    return rows
