from collections import defaultdict


_BALANCE_FIELDS = ("opening", "received", "issued", "transfer_in", "transfer_out")


def calculate(period, stock):
    """Возвращает отсортированные остатки и движения по площадке и артикулу."""
    start, end = period["start"], period["end"]
    revisions = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        event_id = event["id"]
        previous = revisions.get(event_id)
        if previous is None or event["rev"] > previous["rev"]:
            revisions[event_id] = event

    movements = []
    reversals = {}
    for event in revisions.values():
        if not start <= event["day"] < end:
            continue
        if event["kind"] != "reverse":
            movements.append(event)
            continue
        target = event["target"]
        position = (event["day"], event["id"])
        if target not in reversals or position < reversals[target]:
            reversals[target] = position

    balances = defaultdict(lambda: dict.fromkeys(_BALANCE_FIELDS, 0))
    for opening in stock["openings"]:
        balances[opening["site"], opening["sku"]]["opening"] = opening["qty"]

    for event in movements:
        sku = event["sku"]
        balance = balances[event["site"], sku]
        # Нулевой оборот сохраняет в отчёте ключи сторнированного движения.
        qty = 0 if event["id"] in reversals else event["qty"]
        if event["kind"] == "receive":
            balance["received"] += qty
        elif event["kind"] == "issue":
            balance["issued"] += qty
        else:
            balance["transfer_out"] += qty
            balances[event["to_site"], sku]["transfer_in"] += qty

    rows = []
    for (site, sku), balance in sorted(balances.items()):
        closing = (
            balance["opening"] + balance["received"] - balance["issued"]
            + balance["transfer_in"] - balance["transfer_out"]
        )
        rows.append({"site": site, "sku": sku, **balance, "closing": closing})
    return rows
