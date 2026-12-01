from collections import defaultdict


def _empty_totals():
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
    visible = {}
    for event in stock["events"]:
        if event["seen"] >= end:
            continue
        event_id = event["id"]
        current = visible.get(event_id)
        if current is None or event["rev"] > current["rev"]:
            visible[event_id] = event

    in_period = {
        event_id: event
        for event_id, event in visible.items()
        if start <= event["day"] < end
    }
    movements = {
        event_id: event
        for event_id, event in in_period.items()
        if event["kind"] != "reverse"
    }
    reversals = {}
    for event in in_period.values():
        if event["kind"] != "reverse" or event["target"] not in movements:
            continue
        target = event["target"]
        order = (event["day"], event["id"])
        if target not in reversals or order < reversals[target]:
            reversals[target] = order

    totals = defaultdict(_empty_totals)
    for opening in stock["openings"]:
        totals[opening["site"], opening["sku"]]["opening"] = opening["qty"]

    for event_id, event in movements.items():
        # У сторнированного движения оборот нулевой, но его ключи входят в отчёт.
        qty = 0 if event_id in reversals else event["qty"]
        sku = event["sku"]
        source = totals[event["site"], sku]
        kind = event["kind"]
        if kind == "receive":
            source["received"] += qty
        elif kind == "issue":
            source["issued"] += qty
        else:
            source["transfer_out"] += qty
            totals[event["to_site"], sku]["transfer_in"] += qty

    rows = []
    for (site, sku), amounts in sorted(totals.items()):
        closing = (
            amounts["opening"]
            + amounts["received"]
            - amounts["issued"]
            + amounts["transfer_in"]
            - amounts["transfer_out"]
        )
        rows.append({"site": site, "sku": sku, **amounts, "closing": closing})
    return rows
