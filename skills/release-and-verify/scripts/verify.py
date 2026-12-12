"""Проверка соответствия выпуска без доступа к Git, CI и серверам."""

import json
import re
import sys


def positive(value):
    return type(value) is int and value > 0


def check(data):
    expected = data["target"]
    sha, ref = expected["sha"], expected["ref"]
    project = expected["project_id"]
    env = expected["environment"]
    if not (positive(project) and isinstance(sha, str) and
            re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha) and
            all(isinstance(s, str) and s.strip() for s in (ref, env))):
        raise ValueError
    requested = expected.get("pipeline_id")
    if requested is not None and not positive(requested):
        raise ValueError
    matches = [p for p in data["pipelines"] if positive(p.get("project_id"))
               and p["project_id"] == project and p.get("ref") == ref and p.get("sha") == sha
               and positive(p.get("id")) and (requested is None or requested == p["id"])]
    if not matches:
        return {"result": "not_found"}
    if len(matches) != 1:
        return {"result": "ambiguous"}
    pipeline = matches[0]
    result = {"project_id": project, "pipeline_id": pipeline["id"]}
    if pipeline.get("status") != "success":
        status = pipeline.get("status")
        if status in ("running", "pending", "created", "preparing", "waiting_for_resource", "scheduled"):
            return dict(result, result="wait")
        return dict(result, result="ci_unconfirmed")

    def same_release(observation):
        if observation.get("sha") != sha or observation.get("environment") != env:
            return False
        if observation.get("ref", ref) != ref:
            return False
        for key, expected_id in result.items():
            value = observation.get(key, expected_id)
            if not positive(value) or value != expected_id:
                return False
        return True

    deployed = data.get("deployed") or {}
    if not same_release(deployed):
        return dict(result, result="deployment_unconfirmed")
    smoke = data.get("scenario") or {}
    if smoke.get("passed") is not True or not same_release(smoke):
        return dict(result, result="scenario_unconfirmed")
    return dict(result, result="verified")


def main():
    try:
        raw = sys.stdin.buffer.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError
        data = json.loads(raw)
        if not isinstance(data["pipelines"], list):
            raise ValueError
        result = check(data)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        print("Проверьте обезличенные данные выпуска, формат и размер до 1 МиБ.", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0 if result["result"] == "verified" else 2


if __name__ == "__main__":
    sys.exit(main())
