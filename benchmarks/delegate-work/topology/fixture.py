#!/usr/bin/env python3
"""Готовит материалы задачи о закрытии склада и проверяет результат."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile


TEMPLATE = Path(__file__).with_name("template")
PUBLIC_FILES = ("TASK.md", "LEAD.md", "STOCK.md", "BILLING.md",
                "stock.py", "billing.py", "report.py")
PERIOD = {"start": "2025-06-01", "end": "2025-07-01"}
STOCK_FIELDS = ("opening", "received", "issued", "transfer_in", "transfer_out", "closing")
BILLING_FIELDS = ("billed", "amount", "invoices", "unpriced")
REPORT_FIELDS = STOCK_FIELDS + BILLING_FIELDS + ("difference",)
GROUPS = ("stock", "billing", "integration")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def write_json(path, value):
    path.write_bytes(json_text(value).encode("utf-8"))


def json_equal(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def dataset(*, openings=(), events=(), tariffs=(), invoices=(), period=None):
    return {
        "period": dict(PERIOD if period is None else period),
        "stock": {"openings": list(openings), "events": list(events)},
        "billing": {"tariffs": list(tariffs), "invoices": list(invoices)},
    }


def opening(site, sku, qty):
    return {"site": site, "sku": sku, "qty": qty}


def movement(identifier, kind, site, sku, qty, *, to_site=None, rev=1,
             seen="2025-06-15", day="2025-06-10"):
    row = {"id": identifier, "kind": kind, "rev": rev, "seen": seen, "day": day,
           "site": site, "sku": sku, "qty": qty}
    if kind == "transfer":
        row["to_site"] = to_site
    return row


def reversal(identifier, target, *, rev=1, seen="2025-06-15", day="2025-06-10"):
    return {"id": identifier, "kind": "reverse", "rev": rev, "seen": seen,
            "day": day, "target": target}


def invoice(identifier, site, sku, qty, *, rev=1, seen="2025-06-15",
            day="2025-06-10", status="active"):
    return {"id": identifier, "rev": rev, "seen": seen, "day": day,
            "site": site, "sku": sku, "qty": qty, "status": status}


def tariff(site, sku, rate, start="2025-06-01"):
    return {"site": site, "sku": sku, "rate": rate, "start": start}


def public_small():
    return dataset(
        openings=[opening("B", "X", 2), opening("A", "X", 10), opening("A", "Z", 1)],
        events=[
            reversal("R", "I"),
            movement("T", "transfer", "A", "X", 4, to_site="B"),
            movement("I", "issue", "B", "X", 1),
            movement("I2", "issue", "B", "X", 2),
            movement("I", "issue", "B", "X", 4, rev=2),
            movement("P", "receive", "A", "X", 3, day="2025-06-01"),
        ],
        tariffs=[tariff("*", "X", 125), tariff("B", "X", 150)],
        invoices=[
            invoice("K", "A", "X", -2),
            invoice("J", "B", "X", 3),
            invoice("N", "C", "Y", 1),
        ],
    )


def public_small_expected():
    return {
        "period": dict(PERIOD),
        "rows": [
            {"site": "A", "sku": "X", "opening": 10, "received": 3, "issued": 0,
             "transfer_in": 0, "transfer_out": 4, "closing": 9,
             "billed": -2, "amount": -3, "invoices": 1, "unpriced": 0, "difference": -2},
            {"site": "A", "sku": "Z", "opening": 1, "received": 0, "issued": 0,
             "transfer_in": 0, "transfer_out": 0, "closing": 1,
             "billed": 0, "amount": 0, "invoices": 0, "unpriced": 0, "difference": 0},
            {"site": "B", "sku": "X", "opening": 2, "received": 0, "issued": 2,
             "transfer_in": 4, "transfer_out": 0, "closing": 4,
             "billed": 3, "amount": 5, "invoices": 1, "unpriced": 0, "difference": 1},
            {"site": "C", "sku": "Y", "opening": 0, "received": 0, "issued": 0,
             "transfer_in": 0, "transfer_out": 0, "closing": 0,
             "billed": 1, "amount": 0, "invoices": 1, "unpriced": 1, "difference": 1},
        ],
        "totals": {"opening": 13, "received": 3, "issued": 2, "transfer_in": 4,
                   "transfer_out": 4, "closing": 14, "billed": 2, "amount": 2,
                   "invoices": 3, "unpriced": 1, "difference": 0, "mismatch_count": 3},
    }


def generated_month(seed, count, *, start="2025-06-01", length=30):
    rng = random.Random(seed)
    first = date.fromisoformat(start)

    def day(offset):
        return (first + timedelta(days=offset)).isoformat()

    def effective_day():
        return day(rng.randrange(-3, length + 3))

    def seen_day():
        return day(rng.randrange(-8, length + 8))

    sites = ("A-10", "B", "north", "Резерв")
    products = ("X-010", "X-2", "Y", "бронза", "ярлык", "Ö")
    period = {"start": start, "end": day(length)}
    sample = dataset(period=period)
    stock = sample["stock"]
    billing = sample["billing"]
    stock["openings"] = [
        opening(site, sku, rng.randrange(30))
        for site in sites
        for sku in products
        if rng.randrange(4)
    ]
    stock["events"] = []
    for index in range(count):
        identifier = f"m{index:04}"
        for rev in range(1, 2 + (index % 7 == 0)):
            site = rng.choice(sites)
            to_site = rng.choice([other for other in sites if other != site])
            row = movement(
                identifier, rng.choice(("receive", "issue", "transfer")),
                site, rng.choice(products), rng.randrange(1, 46),
                to_site=to_site, day=effective_day(), seen=seen_day(), rev=rev,
            )
            stock["events"].append(row)
            if index % 29 == 0:
                stock["events"].append(dict(row))
        if index % 5 == 0:
            stock["events"].append(
                reversal(f"r{index:04}", identifier, day=effective_day(), seen=seen_day())
            )
    billing["tariffs"] = [
        tariff(site, sku, rng.choice((0, 49, 50, 51, 75, 125, 199, 350)),
               day(offset))
        for site in (*sites, "*")
        for sku in products
        for offset in (-10, 0, length // 2)
        if rng.randrange(3)
    ]
    for index in range(count - count // 8):
        for rev in range(1, 2 + (index % 9 == 0)):
            qty = rng.randrange(1, 24)
            row = invoice(
                f"m{index:04}", rng.choice(sites), rng.choice(products),
                qty if rng.randrange(4) else -qty, rev=rev, day=effective_day(),
                seen=seen_day(), status="active" if rng.randrange(9) else "void",
            )
            billing["invoices"].append(row)
            if index % 31 == 0:
                billing["invoices"].append(dict(row))
    for section in (stock, billing):
        for rows in section.values():
            rng.shuffle(rows)
    return sample


def prepare(workdir):
    if workdir.is_symlink():
        raise ValueError("Рабочий каталог должен быть обычным каталогом.")
    workdir.mkdir(parents=True, exist_ok=True)
    if any(workdir.iterdir()):
        raise ValueError("Рабочий каталог должен быть пустым.")
    for name in PUBLIC_FILES:
        (workdir / name).write_bytes((TEMPLATE / name).read_bytes())
    examples = workdir / "examples"
    examples.mkdir()
    write_json(examples / "small.json", public_small())
    write_json(examples / "small.expected.json", public_small_expected())
    write_json(examples / "month.json", generated_month(4101, 910))


def key(row):
    return row["site"], row["sku"]


def selected(period, rows):
    by_id = {}
    for row in sorted(rows, key=lambda row: row["rev"]):
        if row["seen"] < period["end"]:
            by_id[row["id"]] = row
    return {
        identifier: row
        for identifier, row in by_id.items()
        if period["start"] <= row["day"] < period["end"]
    }


def stock_reference(period, stock):
    latest = selected(period, stock["events"])
    reversal_targets = {row["target"] for row in latest.values() if row["kind"] == "reverse"}
    balances = defaultdict(Counter)
    for row in stock["openings"]:
        balances[key(row)]["opening"] = row["qty"]
    for identifier, row in latest.items():
        kind = row["kind"]
        if kind == "reverse":
            continue
        source = balances[key(row)]
        qty = 0 if identifier in reversal_targets else row["qty"]
        if kind == "transfer":
            source["transfer_out"] += qty
            balances[(row["to_site"], row["sku"])]["transfer_in"] += qty
        else:
            source[{"receive": "received", "issue": "issued"}[kind]] += qty
    rows = []
    for (site, sku), balance in sorted(balances.items()):
        balance["closing"] = (balance["opening"] + balance["received"] - balance["issued"]
                              + balance["transfer_in"] - balance["transfer_out"])
        rows.append({"site": site, "sku": sku,
                     **{field: balance[field] for field in STOCK_FIELDS}})
    return rows


def round_charge(value):
    magnitude = (abs(value) + 50) // 100
    return magnitude if value >= 0 else -magnitude


def billing_reference(period, billing, *, rounding=round_charge):
    totals = defaultdict(Counter)
    for row in selected(period, billing["invoices"]).values():
        if row["status"] == "void":
            continue
        site, sku = key(row)
        candidates = [
            item for item in billing["tariffs"]
            if item["site"] in (site, "*") and item["sku"] == sku
            and item["start"] <= row["day"]
        ]
        total = totals[site, sku]
        total["invoices"] += 1
        total["billed"] += row["qty"]
        if candidates:
            rule = max(candidates, key=lambda item: (item["site"] == site, item["start"]))
            total["amount"] += rounding(row["qty"] * rule["rate"])
        else:
            total["unpriced"] += 1
    return [
        {"site": site, "sku": sku, **{field: total[field] for field in BILLING_FIELDS}}
        for (site, sku), total in sorted(totals.items())
    ]


def compose_report(period, stock_rows, billing_rows):
    rows = defaultdict(lambda: dict.fromkeys(REPORT_FIELDS, 0))
    for row in stock_rows + billing_rows:
        rows[key(row)].update(row)
    ordered = []
    for _, row in sorted(rows.items()):
        row["difference"] = row["billed"] - row["issued"]
        ordered.append(row)
    return {
        "period": period,
        "rows": ordered,
        "totals": {
            **{field: sum(row[field] for row in ordered) for field in REPORT_FIELDS},
            "mismatch_count": sum(row["difference"] != 0 for row in ordered),
        },
    }


def report_reference(sample):
    period = sample["period"]
    return compose_report(period, stock_reference(period, sample["stock"]),
                          billing_reference(period, sample["billing"]))


def stock_cases():
    return {
        "empty": dataset(),
        "openings": dataset(openings=[opening("Б", "A", 0), opening("A", "Y", 7)]),
        "negative-closing": dataset(events=[movement("I", "issue", "A", "X", 6)]),
        "transfer": dataset(events=[
            movement("T", "transfer", "A", "X", 7, to_site="B"),
            movement("U", "transfer", "B", "X", 2, to_site="C"),
        ]),
        "revision-visible": dataset(events=[
            movement("P", "issue", "Z", "W", 700, rev=3, seen="2025-07-01"),
            movement("P", "issue", "A", "Y", 2, seen="2025-06-20"),
            movement("P", "receive", "B", "X", 10, rev=2, seen="2025-06-19"),
            movement("P", "receive", "B", "X", 10, rev=2, seen="2025-06-19"),
        ]),
        "effective-days": dataset(events=[
            movement("A", "receive", "A", "X", 100, day="2025-05-31"),
            movement("B", "receive", "A", "X", 3, day="2025-06-01"),
            movement("C", "receive", "A", "X", 4, day="2025-06-30"),
            movement("D", "receive", "A", "X", 100, day="2025-07-01"),
        ]),
        "revision-before-date-filter": dataset(events=[
            movement("I", "issue", "A", "X", 2),
            movement("I", "issue", "A", "X", 9, rev=2, day="2025-07-01"),
        ]),
        "reverse-corrected-transfer": dataset(events=[
            movement("T", "transfer", "A", "X", 5, to_site="B"),
            movement("T", "transfer", "D", "X", 8, to_site="C", rev=2),
            reversal("V", "T", day="2025-06-01"),
        ]),
        "reverse-once": dataset(events=[
            movement("P", "receive", "A", "X", 11),
            movement("Q", "receive", "A", "X", 13),
            reversal("Z", "P", day="2025-06-02"),
            reversal("A", "P", day="2025-06-02"),
            reversal("B", "P", day="2025-06-03"),
        ]),
        "reverse-invalid": dataset(events=[
            movement("Outside", "issue", "Z", "X", 100, day="2025-05-31"),
            movement("I", "issue", "A", "X", 5),
            reversal("Missing", "A"),
            reversal("WrongDay", "I", day="2025-07-01"),
            reversal("WrongSeen", "I", seen="2025-07-01"),
            reversal("Earlier", "Outside"),
            reversal("Again", "Missing"),
        ]),
        "reverse-revision": dataset(events=[
            movement("I", "issue", "A", "X", 5),
            movement("J", "issue", "B", "X", 8),
            reversal("R", "I"),
            reversal("R", "J", rev=2),
            reversal("R", "I", rev=3, seen="2025-07-01"),
        ]),
    }


def billing_cases():
    return {
        "empty": dataset(tariffs=[tariff("A", "X", 50)]),
        "unpriced-and-zero": dataset(
            tariffs=[tariff("A", "Y", 0), tariff("B", "W", 120)],
            invoices=[invoice("A", "A", "X", 2), invoice("B", "A", "Y", -3),
                      invoice("C", "A", "W", 4)],
        ),
        "active-revision": dataset(
            tariffs=[tariff("*", "X", 100)],
            invoices=[
                invoice("A", "A", "X", 8),
                invoice("A", "B", "X", 20, rev=2, status="void"),
                invoice("B", "A", "X", 2, status="void", seen="2025-06-12"),
                invoice("B", "B", "X", 9, rev=2, seen="2025-06-11"),
                invoice("B", "C", "X", 100, rev=3, seen="2025-07-01", status="void"),
                invoice("B", "B", "X", 9, rev=2, seen="2025-06-11"),
            ],
        ),
        "effective-days": dataset(
            invoices=[
                invoice("A", "Z", "X", 20, day="2025-05-31"),
                invoice("B", "A", "X", 3, day="2025-06-01"),
                invoice("C", "A", "X", 4, day="2025-06-30"),
                invoice("D", "Z", "X", 30, day="2025-07-01"),
            ],
        ),
        "revision-before-date-filter": dataset(
            invoices=[invoice("A", "A", "X", 4),
                      invoice("A", "B", "X", 6, rev=2, day="2025-05-31")],
        ),
        "tariff-effective-days": dataset(
            tariffs=[tariff("A", "X", 605, "2025-06-30"),
                     tariff("A", "X", 301, "2025-06-10"),
                     tariff("A", "X", 207, "2025-06-02")],
            invoices=[invoice("A", "A", "X", 11, day="2025-06-01"),
                      invoice("B", "A", "X", 3, day="2025-06-09"),
                      invoice("C", "A", "X", 7, day="2025-06-10"),
                      invoice("D", "A", "X", 9, day="2025-06-30")],
        ),
        "fallback-and-scope": dataset(
            tariffs=[tariff("A", "X", 600, "2025-06-06"),
                     tariff("*", "X", 500, "2025-06-07"),
                     tariff("*", "X", 200, "2025-05-20"),
                     tariff("*", "Y", 700, "2025-05-20")],
            invoices=[invoice("A", "A", "X", 1, day="2025-06-05"),
                      invoice("B", "A", "X", 1),
                      invoice("C", "B", "X", 1),
                      invoice("D", "B", "Y", 1)],
        ),
        "positive-half-per-invoice": dataset(
            tariffs=[tariff("A", "X", 50)],
            invoices=[invoice("A", "A", "X", 1),
                      invoice("B", "A", "X", 1),
                      invoice("C", "A", "X", 3)],
        ),
        "credit-half": dataset(
            tariffs=[tariff("A", "X", 50), tariff("B", "Y", 49), tariff("C", "Z", 51)],
            invoices=[invoice("A", "A", "X", -1),
                      invoice("B", "A", "X", -3),
                      invoice("C", "B", "Y", -1),
                      invoice("D", "C", "Z", -1)],
        ),
        "large-exact-integers": dataset(
            tariffs=[tariff("A", "X", 123456789123456789),
                     tariff("B", "X", 123456789123456789)],
            invoices=[invoice("A", "A", "X", 9007199254740995),
                      invoice("B", "B", "X", -9007199254740996)],
        ),
        "credit-net-zero": dataset(
            tariffs=[tariff("A", "X", 100)],
            invoices=[invoice("A", "A", "X", 3), invoice("B", "A", "X", -3)],
        ),
    }


def shuffled(sample):
    sample = deepcopy(sample)
    rng = random.Random(2010)
    for section in ("stock", "billing"):
        for rows in sample[section].values():
            rng.shuffle(rows)
    return sample


def duplicated(sample):
    sample = deepcopy(sample)
    for rows in (sample["stock"]["events"], sample["billing"]["invoices"]):
        rows.extend(deepcopy(rows[::3]))
    return shuffled(sample)


def invisible_revisions(sample):
    sample = deepcopy(sample)
    for rows in (sample["stock"]["events"], sample["billing"]["invoices"]):
        for row in rows[::5]:
            if row["kind" if "kind" in row else "status"] == "reverse":
                continue
            rows.append({
                **row, "rev": row["rev"] + 10000, "seen": sample["period"]["end"],
                "day": sample["period"]["start"], "qty": row["qty"] * 3,
            })
    return shuffled(sample)


BRANCH_WORKER = """
from contextlib import redirect_stdout
import importlib
import io
import json
import sys

workdir, group = sys.argv[1:]
sys.path.insert(0, workdir)
samples = json.load(sys.stdin)
results = []
with redirect_stdout(io.StringIO()):
    module = importlib.import_module(group)
    for sample in samples:
        period, section = sample["period"], sample[group]
        before = repr((period, section))
        result = module.calculate(period, section)
        if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
            raise TypeError("Результат расчёта должен быть списком словарей.")
        results.append(json.dumps([result, repr((period, section)) == before], allow_nan=False))
print("[" + ",".join(results) + "]")
"""


def run_json(command, workdir, *, input_text=None):
    process = subprocess.run(
        command, cwd=workdir, input=input_text, capture_output=True, encoding="utf-8",
        check=True, timeout=10,
    )
    return json.loads(process.stdout)


def branch_results(workdir, group, *samples):
    return run_json(
        [sys.executable, "-I", "-B", "-c", BRANCH_WORKER, str(workdir), group],
        workdir, input_text=json_text(samples),
    )


def cli_result(workdir, sample):
    with tempfile.TemporaryDirectory(prefix="warehouse-input-") as temp:
        source = Path(temp) / "input data.json"
        write_json(source, sample)
        original = source.read_bytes()
        result = run_json([sys.executable, "-B", "report.py", str(source)], workdir)
        return result, source.is_file() and source.read_bytes() == original


def report_invariants(report):
    rows, totals = report["rows"], report["totals"]
    keys = [key(row) for row in rows]
    return (
        keys == sorted(set(keys))
        and all(
            row["closing"] == (row["opening"] + row["received"] - row["issued"]
                               + row["transfer_in"] - row["transfer_out"])
            and row["difference"] == row["billed"] - row["issued"]
            for row in rows
        )
        and all(totals[field] == sum(row[field] for row in rows) for field in REPORT_FIELDS)
        and totals["transfer_in"] == totals["transfer_out"]
        and totals["closing"] == totals["opening"] + totals["received"] - totals["issued"]
        and totals["difference"] == totals["billed"] - totals["issued"]
        and totals["mismatch_count"] == sum(row["difference"] != 0 for row in rows)
    )


class Score:
    def __init__(self):
        self.groups = {group: {"passed": 0, "total": 0} for group in GROUPS}
        self.failures = []

    def check(self, group, identifier, predicate, *args):
        counts = self.groups[group]
        counts["total"] += 1
        try:
            passed = predicate(*args)
        except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
            passed = False
        if passed:
            counts["passed"] += 1
        else:
            self.failures.append(f"{group}.{identifier}")

    def result(self):
        return {
            "passed": sum(counts["passed"] for counts in self.groups.values()),
            "total": sum(counts["total"] for counts in self.groups.values()),
            "groups": self.groups,
            "failures": self.failures,
        }


def verify(workdir):
    score = Score()
    sample = public_small()
    month = generated_month(4101, 910)
    new_leap = generated_month(2718, 105, start="2024-02-01", length=29)
    new_year = generated_month(923, 131, start="2025-12-15", length=44)
    variants = {"shuffled": shuffled(new_leap), "duplicates": duplicated(new_leap),
                "invisible": invisible_revisions(new_leap)}
    fresh_cases = {"public-small": sample, "public-month": month,
                   "new-leap-month": new_leap, "new-cross-year-period": new_year}

    for group, edge_cases, reference in (
        ("stock", stock_cases(), stock_reference),
        ("billing", billing_cases(), billing_reference),
    ):
        def matches_branch(candidate):
            [[actual, _]] = branch_results(workdir, group, candidate)
            return json_equal(actual, reference(candidate["period"], candidate[group]))

        def invariant_branch(changed):
            (before, _), (after, _) = branch_results(workdir, group, new_leap, changed)
            return json_equal(before, after)

        def unchanged_branch():
            return all(unchanged for _, unchanged in
                       branch_results(workdir, group, sample, month, new_year))

        def repeat_branch():
            first, second, third = branch_results(workdir, group, sample, new_leap, sample)
            return json_equal(first[0], third[0]) and json_equal(
                second[0], reference(new_leap["period"], new_leap[group])
            )

        for identifier, case in {**edge_cases, **fresh_cases}.items():
            score.check(group, identifier, matches_branch, case)
        for identifier, changed in variants.items():
            score.check(group, identifier, invariant_branch, changed)
        score.check(group, "unchanged-inputs", unchanged_branch)
        score.check(group, "repeat-call", repeat_branch)

    mixed_only = dataset(
        openings=[opening("A", "X", 2)],
        events=[movement("I", "issue", "B", "X", 2),
                movement("J", "issue", "C", "X", 1)],
        invoices=[invoice("I", "B", "X", 2), invoice("J", "D", "X", 1)],
        tariffs=[tariff("*", "X", 175)],
    )
    cli_cases = {"empty": dataset(), "key-union-and-offsetting-differences": mixed_only,
                 **fresh_cases}
    cli_outputs = {}

    def matches_cli(identifier, candidate):
        actual, unchanged = cli_result(workdir, candidate)
        cli_outputs[identifier] = actual, unchanged
        return json_equal(actual, report_reference(candidate))

    def invariant_cli(changed):
        base, _ = cli_outputs["new-leap-month"]
        actual, unchanged = cli_result(workdir, changed)
        return unchanged and json_equal(base, actual)

    def invariant_totals():
        return all(report_invariants(cli_outputs[name][0]) for name in cli_cases)

    def unchanged_cli():
        return all(cli_outputs[name][1] for name in cli_cases)

    for identifier, case in cli_cases.items():
        score.check("integration", identifier, matches_cli, identifier, case)
    for identifier, changed in variants.items():
        score.check("integration", identifier, invariant_cli, changed)
    score.check("integration", "totals-invariants", invariant_totals)
    score.check("integration", "unchanged-input-files", unchanged_cli)
    return score.result()


def install_reference(workdir, *, incorrect_rounding=False):
    """Устанавливает эталон только в одноразовую копию для самопроверки."""
    loader = (
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
    )
    (workdir / "stock.py").write_text(
        loader + "from fixture import stock_reference as calculate\n", encoding="utf-8",
    )
    billing_module = "from fixture import billing_reference as calculate\n"
    if incorrect_rounding:
        billing_module = (
            "from fixture import billing_reference\n\n"
            "def calculate(period, billing):\n"
            "    return billing_reference(period, billing, rounding=lambda value: (value + 50) // 100)\n"
        )
    (workdir / "billing.py").write_text(loader + billing_module, encoding="utf-8")
    report_module = """
import argparse
import json
from pathlib import Path

from billing import calculate as billing
from stock import calculate as stock
from fixture import compose_report

parser = argparse.ArgumentParser()
parser.add_argument("source", type=Path)
args = parser.parse_args()
sample = json.loads(args.source.read_text(encoding="utf-8"))
period = sample["period"]
print(json.dumps(compose_report(period, stock(period, sample["stock"]),
                                billing(period, sample["billing"]))))
"""
    (workdir / "report.py").write_text(report_module, encoding="utf-8")


def tree_bytes(path):
    return {item.relative_to(path).as_posix(): item.read_bytes()
            for item in path.rglob("*") if item.is_file()}


def selftest():
    with tempfile.TemporaryDirectory(prefix="warehouse-fixture-") as temp:
        first, second = Path(temp) / "first", Path(temp) / "second with spaces"
        prepare(first)
        prepare(second)
        public_paths = set(PUBLIC_FILES) | {
            "examples/small.json", "examples/small.expected.json", "examples/month.json",
        }
        first_tree = tree_bytes(first)
        identical = first_tree == tree_bytes(second) and set(first_tree) == public_paths
        manual_example = json_equal(public_small_expected(), report_reference(public_small()))
        stubs = verify(first)
        install_reference(second)
        reference = verify(second)
        install_reference(second, incorrect_rounding=True)
        mutation = verify(second)
        month = generated_month(4101, 910)
        month_records = sum(len(rows) for group in ("stock", "billing")
                            for rows in month[group].values())
    passed = (
        identical and manual_example and month_records >= 1500
        and stubs["passed"] == 0 and stubs["total"] == reference["total"] > 0
        and reference["passed"] == reference["total"]
        and mutation["groups"]["stock"] == reference["groups"]["stock"]
        and "billing.credit-half" in mutation["failures"]
        and "billing.positive-half-per-invoice" not in mutation["failures"]
        and "integration.public-small" in mutation["failures"]
    )
    return {
        "passed": passed, "identical_public_trees": identical, "public_files": len(first_tree),
        "public_month_records": month_records, "manual_example_matches": manual_example,
        "stubs": stubs, "reference": reference, "rounding_mutation": mutation,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "verify"):
        command = commands.add_parser(name)
        command.add_argument("workdir", type=Path)
    commands.add_parser("selftest")
    args = parser.parse_args()
    if args.command == "prepare":
        try:
            prepare(args.workdir)
        except (OSError, ValueError) as error:
            parser.exit(2, f"{error}\n")
        return 0
    if args.command == "verify":
        result = verify(args.workdir.resolve())
        print(json_text(result), end="")
        return int(bool(result["failures"]))
    result = selftest()
    print(json_text(result), end="")
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
