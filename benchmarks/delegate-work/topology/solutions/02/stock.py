from collections import defaultdict


_MOVEMENT_FIELDS = {
    "receive": "received",
    "issue": "issued",
    "transfer": "transfer_out",
}
_TOTAL_FIELDS = ("opening", "received", "issued", "transfer_in", "transfer_out")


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

    movements = {}
    reversals = {}
    for event_id, event in selected.items():
        if not start <= event["day"] < end:
            continue
        if event["kind"] == "reverse":
            target = event["target"]
            order = (event["day"], event_id)
            previous = reversals.get(target)
            if previous is None or order < previous:
                reversals[target] = order
        else:
            movements[event_id] = event

    totals_by_key = defaultdict(lambda: dict.fromkeys(_TOTAL_FIELDS, 0))
    for opening in stock["openings"]:
        key = (opening["site"], opening["sku"])
        totals_by_key[key]["opening"] = opening["qty"]

    for event_id, event in movements.items():
        site, sku, kind = event["site"], event["sku"], event["kind"]
        # Сторно обнуляет текущий эффект, сохраняя ключи движения в отчёте.
        qty = 0 if event_id in reversals else event["qty"]
        totals_by_key[(site, sku)][_MOVEMENT_FIELDS[kind]] += qty
        if kind == "transfer":
            totals_by_key[(event["to_site"], sku)]["transfer_in"] += qty

    rows = []
    for site, sku in sorted(totals_by_key):
        totals = totals_by_key[(site, sku)]
        closing = (
            totals["opening"]
            + totals["received"]
            - totals["issued"]
            + totals["transfer_in"]
            - totals["transfer_out"]
        )
        rows.append({"site": site, "sku": sku, **totals, "closing": closing})
    return rows
