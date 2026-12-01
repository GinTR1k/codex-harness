from collections import defaultdict


def _empty_balance():
    return dict(opening=0, received=0, issued=0, transfer_in=0, transfer_out=0)


def calculate(period, stock):
    """Возвращает отсортированные остатки и движения по площадке и артикулу."""
    start, end = period["start"], period["end"]
    selected = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        event_id = event["id"]
        previous = selected.get(event_id)
        if previous is None or event["rev"] > previous["rev"]:
            selected[event_id] = event

    current = {
        event_id: event
        for event_id, event in selected.items()
        if start <= event["day"] < end
    }
    reversals = {}
    for event_id, event in current.items():
        if event["kind"] != "reverse":
            continue
        target_id = event["target"]
        target = current.get(target_id)
        if target is None or target["kind"] == "reverse":
            continue
        order = (event["day"], event_id)
        reversals[target_id] = min(reversals.get(target_id, order), order)

    balances = defaultdict(_empty_balance)
    for opening in stock["openings"]:
        balances[opening["site"], opening["sku"]]["opening"] = opening["qty"]

    for event_id, event in current.items():
        kind = event["kind"]
        if kind == "reverse":
            continue
        sku = event["sku"]
        source = balances[event["site"], sku]
        # Сторно обнуляет оборот, сохраняя ключи движения в отчёте.
        quantity = 0 if event_id in reversals else event["qty"]
        if kind == "receive":
            source["received"] += quantity
        elif kind == "issue":
            source["issued"] += quantity
        else:
            source["transfer_out"] += quantity
            balances[event["to_site"], sku]["transfer_in"] += quantity

    rows = []
    for site, sku in sorted(balances):
        balance = balances[site, sku]
        closing = (
            balance["opening"]
            + balance["received"]
            - balance["issued"]
            + balance["transfer_in"]
            - balance["transfer_out"]
        )
        rows.append(dict(site=site, sku=sku, **balance, closing=closing))
    return rows
