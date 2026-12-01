#!/usr/bin/env python3
"""Пересчитывает парные сравнения по опубликованным счётчикам и проверяет отпечатки входов и решений."""

from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median


ROOT = Path(__file__).resolve().parent
TOKEN_FIELDS = ("cached_input_tokens", "uncached_input_tokens", "output_tokens", "total_tokens")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def verify_digest(path, expected):
    check(hashlib.sha256(path.read_bytes()).hexdigest() == expected, f"Неверный SHA-256: {path.name}")


def change(first, second):
    return round(100 * (second - first) / first, 2)


def paired(trials, pairs, variants):
    eligible = {t["number"]: t for t in trials if t.get("eligible", True)}
    numbers = [n for pair in pairs for n in pair]
    check(len(set(numbers)) == len(numbers) == len(eligible) and set(numbers) == set(eligible),
          "Прогоны должны входить ровно в одну сопоставимую пару")
    rows = []
    for order in pairs:
        pair = {eligible[n]["variant"]: eligible[n] for n in order}
        check(set(pair) == set(variants), f"Неполная пара {order}")
        first, second = (pair[v] for v in variants)
        check(first.get("task") == second.get("task"), f"Разные задания в паре {order}")
        rows.append({
            "order": order,
            "leader_change_percent": change(first["leader"]["total_tokens"], second["leader"]["total_tokens"]),
            "team_change_percent": change(first["team"]["total_tokens"], second["team"]["total_tokens"]),
        })
    return rows


def quality_total(rows):
    score = Counter()
    for quality in rows:
        check(0 <= quality["passed"] <= quality["total"], "Ошибочный счётчик качества")
        score.update({k: quality[k] for k in ("passed", "total")})
    return dict(score)


def comparisons(totals, variants):
    a, b = (totals[v] for v in variants)
    return {f"{k}_change_percent": change(a[k]["total_tokens"], b[k]["total_tokens"])
            for k in ("leader", "team")}


def policy(data):
    for name, digest in data["policy_sha256"].items():
        verify_digest(ROOT / "policies" / (name + ".txt"), digest)
    variants = ("A", "B")
    pairs = paired(data["trials"], data["pairs"], variants)
    totals = {}
    check(set(data["excluded"]) == {t["number"] for t in data["trials"] if not t["eligible"]},
          "Список исключений не совпадает с флагами в строках")
    for v in variants:
        rows = [t for t in data["trials"] if t["variant"] == v and t["eligible"]]
        leader, team = Counter(), Counter()
        for row in rows:
            leader.update(row["leader"])
            team.update(row["team"])
        leader.update(data["reported_leader_by_variant"][v])
        for counts in (leader, team):
            cached = counts["total_tokens"] - counts["uncached_input_tokens"] - counts["output_tokens"]
            check(cached >= 0, "Отрицательный кешированный вход")
            counts["cached_input_tokens"] = cached
        totals[v] = dict(leader=dict(leader), team=dict(team),
                         quality=quality_total(q for t in rows for q in t["quality"].values()),
                         median_seconds=None)
    return dict(variants=totals, pairs=pairs, excluded=data["excluded"], **comparisons(totals, variants))


def topology(data):
    variants = ("flat", "nested")
    trials = data["trials"]
    pairs = paired(trials, data["protocol"]["pairs"], variants)
    check([[t["number"], t["variant"]] for t in trials] == data["protocol"]["runs"], "Изменился порядок протокола")
    totals = {}
    for v in variants:
        rows = [t for t in trials if t["variant"] == v]
        team, leader_totals = Counter(), Counter()
        digits = Counter()
        for t in rows:
            n = t["number"]
            for name, digest in t["submission_sha256"].items():
                verify_digest(ROOT / "topology" / "solutions" / n / name, digest)
            counts = {m["role"]: m["counts"] for m in t["members"]}
            check(len(counts) == t["threads"] == 3 and not t["protocol_issues"], f"Состав команды {n}")
            for role, counters in counts.items():
                check(counters["input_tokens"] == counters["cached_input_tokens"] + counters["uncached_input_tokens"]
                      and counters["total_tokens"] == counters["input_tokens"] + counters["output_tokens"],
                      f"Разложение токенов {n}, {role}")
            for key in TOKEN_FIELDS:
                check(counts["leader"][key] == t["leader"][key] and
                      sum(c[key] for c in counts.values()) == t["team"][key], f"Сумма {key}, прогон {n}")
                team[key] += t["team"][key]
            check(quality_total(t["quality"]["groups"].values()) ==
                  {k: t["quality"][k] for k in ("passed", "total")}, f"Качество {n}")
            keys = (*TOKEN_FIELDS, "work_calls", "responses", "team_coord_calls", "incoming_messages")
            leader_totals.update({k: t["leader"][k] for k in keys})
            digits.update({k: int(status == "pass") for k, status in t["exploratory_integer_digits"].items()})
        totals[v] = dict(leader=dict(leader_totals), team=dict(team), quality=quality_total(t["quality"] for t in rows),
                         median_seconds=round(median(t["leader"]["duration_seconds"] for t in rows), 4),
                         large_integer_passes=dict(digits))
    return dict(variants=totals, pairs=pairs, **comparisons(totals, variants))


if __name__ == "__main__":
    reports = {}
    for name, aggregate in (("policy", policy), ("topology", topology)):
        reports[name] = aggregate(json.loads((ROOT / "data" / (name + ".json")).read_text(encoding="utf-8")))
    print(json.dumps(reports, ensure_ascii=False, indent=2))
