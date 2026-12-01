#!/usr/bin/env python3
"""Повторяет функциональную проверку сданных решений на тех же открытых и скрытых примерах."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

import fixture
import integer_probe


ROOT = Path(__file__).resolve().parent


def replay(trial, directory, probe, input_hashes):
    fixture.prepare(directory)
    shutil.copyfile(ROOT / "TEAM.md", directory / "TEAM.md")
    shutil.copyfile(ROOT.parent / "policies/B.txt", directory / "POLICY.md")
    for name, digest in input_hashes.items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name}: исходное задание отличается от исторического")
    (directory / "route.txt").write_text(trial["variant"] + "\n", encoding="utf-8")
    source = ROOT / "solutions" / trial["number"]
    for name in ("billing.py", "report.py", "stock.py"):
        path = source / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != trial["submission_sha256"][name]:
            raise ValueError(f"{trial['number']}/{name}: изменился файл решения")
        shutil.copyfile(path, directory / name)
    score = fixture.verify(directory)
    row = {"number": trial["number"], "quality": score, "matches_record": score == trial["quality"]}
    if probe:
        row["integer_digits"] = {str(n): integer_probe.check(directory, n) for n in (40, 5000)}
        row["matches_record"] &= row["integer_digits"] == trial["exploratory_integer_digits"]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="сверить также послесерийный тест 40 и 5000 цифр")
    args = parser.parse_args()
    data = json.loads((ROOT.parent / "data/topology.json").read_text(encoding="utf-8"))
    ok = True
    with tempfile.TemporaryDirectory() as work:
        for trial in data["trials"]:
            row = replay(trial, Path(work) / trial["number"], args.probe, data["common_input_sha256"])
            print(json.dumps(row, ensure_ascii=False))
            ok &= row["matches_record"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
