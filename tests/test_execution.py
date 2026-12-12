"""Проверки на искусственных записях, без сети, push и выкладки."""

import json
from pathlib import Path
import subprocess
import sys
import unittest


SKILLS = Path(__file__).resolve().parents[1] / "skills"
VERIFY = SKILLS / "release-and-verify/scripts/verify.py"
MATRIX = SKILLS / "network-diagnostics/scripts/matrix.py"


def run_cli(script, data, code):
    proc = subprocess.run([sys.executable, "-I", str(script)], input=json.dumps(data),
                          text=True, capture_output=True, timeout=5)
    if proc.returncode != code:
        raise AssertionError((proc.returncode, proc.stderr))
    if "private-marker" in proc.stdout + proc.stderr:
        raise AssertionError("Сценарий раскрыл посторонние данные")
    return proc.stdout


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        target = {"sha": "a" * 40, "ref": "main", "project_id": 7, "environment": "prod"}
        self.job = {"id": 9, "sha": target["sha"], "ref": "main", "project_id": 7, "status": "success"}
        self.deployed = {"environment": "prod", "sha": target["sha"]}
        self.data = {"target": target, "pipelines": [self.job], "deployed": self.deployed,
                     "scenario": {**self.deployed, "passed": True, "extra": "private-marker"}}

    def expect(self, result):
        data = json.loads(run_cli(VERIFY, self.data, 0 if result == "verified" else 2))
        self.assertEqual(data["result"], result)
        return data

    def test_exact_identity_and_rerun(self):
        self.data["pipelines"] = [{**self.job, "sha": "b" * 40}, {**self.job, "ref": "test"},
                                  {**self.job, "project_id": 8}]
        self.expect("not_found")
        self.data["pipelines"].extend([self.job, {**self.job, "id": 10}])
        self.expect("ambiguous")
        self.data["target"]["pipeline_id"] = 9
        self.assertEqual(self.expect("verified")["pipeline_id"], 9)

    def test_reject_contradictory_evidence(self):
        for key, expected in (("deployed", "deployment_unconfirmed"), ("scenario", "scenario_unconfirmed")):
            original = self.data[key]
            for field, value in (("project_id", 8), ("pipeline_id", 11), ("ref", "other"), ("project_id", 7.0)):
                self.data[key] = {**original, field: value}
                self.expect(expected)
            self.data[key] = {**original, "ref": "main", "pipeline_id": 9, "project_id": 7}
            self.expect("verified")

    def test_ci_and_observations(self):
        for status in ("failed", "manual", "skipped", "canceled", "private-marker"):
            self.job["status"] = status
            self.expect("ci_unconfirmed")
        self.job["status"] = "running"
        self.expect("wait")
        self.job["status"] = "success"
        self.data["deployed"] = {"environment": "test", "sha": "a" * 40}
        self.expect("deployment_unconfirmed")
        self.data["deployed"] = self.deployed
        self.data["scenario"]["sha"] = "b" * 40
        self.expect("scenario_unconfirmed")
        self.data["scenario"] = {**self.deployed, "passed": 1}
        self.expect("scenario_unconfirmed")
        del self.data["scenario"]
        self.expect("scenario_unconfirmed")
        self.data["target"]["sha"] = "a" * 8
        run_cli(VERIFY, self.data, 1)


class MatrixTests(unittest.TestCase):
    def test_same_target_different_routes(self):
        row = {"point": "Клиент", "family": "IPv4", "vpn": "on", "dns": "ok", "tcp": "fail"}
        text = run_cli(MATRIX, [row, {**row, "family": "IPv6", "tcp": "ok", "tls": "na"}], 0)
        self.assertIn("✓ | ? | × | ? | ? | TCP", text)
        self.assertIn("IPv6 | on | ✓ | ? | ✓ | — | ?", text)
        for data in ([row, row], [{**row, "http": "private-marker"}], [{**row, "token": "private-marker"}], []):
            run_cli(MATRIX, data, 1)
