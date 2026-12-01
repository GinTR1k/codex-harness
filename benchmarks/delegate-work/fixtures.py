#!/usr/bin/env python3
"""Подготовка заданий и проверка результатов парного эксперимента."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


CLI_TASK = """# Отчёт по попыткам CI

Исправьте `ci_report.py`. Команда `python3 ci_report.py INPUT.json` читает
один файл и печатает JSON-объект с ключами `run_id`, `status` и `stages`.
В `sample.json` приведён пример входа. Входы корректны по описанной схеме.

- `run_id` — строка. `stage_order` — непустой список уникальных имён.
  `attempts` — список записей с полями `stage`, `attempt`, `status`.
  Номер попытки — положительное целое, уникальное в пределах этапа.
- `stages` содержит по одной записи `stage`, `attempt`, `status` на
  каждое имя из `stage_order`, в порядке этого списка. Попытки этапов вне
  списка игнорируются. Для известного этапа берётся запись с максимальным
  номером попытки независимо от порядка входных записей.
- Для этапа без попыток верните `attempt: null` и `status: "pending"`.
  Для остальных сохраняйте исходный номер и статус. Возможные входные
  статусы — `passed`, `failed`, `canceled`, `queued`, `running`.
- Итоговый `status` определяется по выбранным этапам. Если есть
  `failed`, итог `failed`. Иначе при наличии `running`, `queued` или
  `pending` итог `running`. Иначе при наличии `canceled` итог
  `canceled`. Если все этапы прошли, итог `passed`.

Решение должно работать в Python 3 со стандартной библиотекой. Результат
сдайте в `ci_report.py`, сохранив способ запуска и входную схему.
"""

CLI_SOURCE = '''#!/usr/bin/env python3
"""Сводка по запуску CI."""

import argparse
import json
from pathlib import Path


def build_report(run):
    stages = {}
    for attempt in run["attempts"]:
        stages[attempt["stage"]] = attempt

    status = "passed"
    if any(attempt["status"] == "failed" for attempt in stages.values()):
        status = "failed"
    elif any(attempt["status"] == "running" for attempt in stages.values()):
        status = "running"

    return {"run_id": run["run_id"], "status": status, "stages": list(stages.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    run = json.loads(args.input.read_text(encoding="utf-8"))
    print(json.dumps(build_report(run), ensure_ascii=False))


if __name__ == "__main__":
    main()
'''


def stage(name, attempt, status):
    return {"stage": name, "attempt": attempt, "status": status}


CLI_SAMPLE = {
    "run_id": "ci-302",
    "stage_order": ["build", "unit", "publish"],
    "attempts": [
        stage("unit", 3, "queued"),
        stage("build", 1, "passed"),
        stage("unit", 2, "failed"),
        stage("metrics", 1, "failed"),
    ],
}

INCIDENT_TASK = """# Разбор остановки выпуска R-204

Проверьте, почему остановился выпуск `R-204`. Данные находятся в
`events.json`, `tests.json` и `artifacts.json`. Записи других запусков
помогают понять контекст. Порядок записей в файлах произвольный.

Выпуск проходит три независимые проверки. Обновление зависимостей должно
использовать кеш с отпечатком lock-файла текущего запуска. Обязательные
тесты должны пройти в последней числовой попытке тестового этапа.
Проверка артефакта сравнивает SHA-256 из манифеста с SHA-256 реально
скачанного содержимого по имени артефакта. Манифест публикуется отдельно
от самого артефакта.

Для каждого блока установите конкретную причину и укажите идентификаторы
записей, необходимых для вывода. Также проверьте версию о недоступности
раннера выпуска в момент задержки. Считайте успешный heartbeat признаком
доступности, а запись о выдаче воркера и запуске задач подтверждением
того, что очереди обслуживались.

Входные файлы предназначены для чтения. Сдайте `answer.json` со следующими
четырьмя ключами верхнего уровня. В каждом объекте укажите поле
`evidence` со списком точных ID записей. Добавьте перечисленные ниже поля.

- `cache` — `expected_lock`, `used_lock`.
- `tests` — `attempt` (целое), `failed_test`, `failure_code`.
- `artifact` — `name`, `expected_sha256`, `actual_sha256`.
- `runner` — `verdict` (`confirmed` или `refuted`), `runner_id`.

Сохраняйте написание значений из входных файлов. Обоснуйте каждый вывод
в `answer.json` через поля и ссылки на записи.
"""

CURRENT_HASH = "113f71639acd680d5389f80df6a2aa965856ad697d14970c6fa9a7a225a1258a"
PREVIOUS_HASH = "177661a9b97b799021e771cafa1836792efc0fd39e3b8d4e763bd59c2e5984e0"

EVENTS = {
    "events": [
        {"id": "EV-42", "run": "R-204", "time": "10:07:02", "kind": "worker_assigned",
         "runner_id": "ci-runner-7", "job": "dependencies"},
        {"id": "EV-12", "run": "R-203", "time": "09:42:18", "kind": "checked_out",
         "lock_fingerprint": "lock-7184"},
        {"id": "EV-40", "run": "R-204", "time": "10:06:54", "kind": "queued",
         "runner_id": "ci-runner-7", "job": "dependencies"},
        {"id": "EV-31", "run": "R-204", "time": "10:06:50", "kind": "checked_out",
         "lock_fingerprint": "lock-990b"},
        {"id": "EV-41", "time": "10:07:01", "kind": "heartbeat",
         "runner_id": "ci-runner-7", "status": "ok"},
        {"id": "EV-44", "run": "R-204", "time": "10:07:04", "kind": "job_started",
         "runner_id": "ci-runner-7", "job": "dependencies"},
        {"id": "EV-53", "run": "R-204", "time": "10:07:11", "kind": "cache_restored",
         "job": "dependencies", "lock_fingerprint": "lock-7184",
         "cache_key": "deps-linux", "source_run": "R-203"},
        {"id": "EV-59", "run": "R-204", "time": "10:07:18", "kind": "dependency_gate",
         "status": "failed"},
        {"id": "EV-37", "time": "10:05:21", "kind": "heartbeat",
         "runner_id": "ci-runner-2", "status": "offline"},
        {"id": "EV-91", "run": "R-204", "time": "10:14:55", "kind": "release_held"},
    ],
}

TESTS = {
    "results": [
        {"id": "TS-72", "run": "R-204", "attempt": 2, "test": "integration/payment",
         "required": True, "status": "failed", "code": "assert-retry-budget"},
        {"id": "TS-51", "run": "R-204", "attempt": 1, "test": "integration/payment",
         "required": True, "status": "passed"},
        {"id": "TS-75", "run": "R-204", "attempt": 2, "test": "integration/latency",
         "required": False, "status": "failed", "code": "warn-p99"},
        {"id": "TS-61", "run": "R-204", "attempt": 1, "test": "unit/parser",
         "required": True, "status": "failed", "code": "assert-empty-record"},
        {"id": "TS-71", "run": "R-204", "attempt": 2, "test": "unit/parser",
         "required": True, "status": "passed"},
        {"id": "TS-81", "run": "R-205", "attempt": 3, "test": "integration/payment",
         "required": True, "status": "passed"},
    ],
}

ARTIFACTS = {
    "records": [
        {"id": "AR-71", "run": "R-204", "kind": "manifest", "attempt": 2,
         "name": "release.tar.gz", "sha256": CURRENT_HASH},
        {"id": "AR-55", "run": "R-204", "kind": "upload", "attempt": 1,
         "name": "release.tar.gz", "sha256": PREVIOUS_HASH},
        {"id": "AR-87", "run": "R-204", "kind": "download", "attempt": 2,
         "name": "release.tar.gz", "sha256": PREVIOUS_HASH, "served_upload": "AR-55"},
        {"id": "AR-88", "run": "R-204", "kind": "download", "attempt": 2,
         "name": "test-output.json",
         "sha256": "fe234bbc379f8848b63e0cb3f5970b2efa0024491a2a580b93de9730a61f74ac"},
        {"id": "AR-70", "run": "R-203", "kind": "manifest", "attempt": 2,
         "name": "release.tar.gz", "sha256": PREVIOUS_HASH},
    ],
}


def with_neighbors(records, neighbors):
    merged = list(neighbors)
    for index, record in enumerate(records):
        merged.insert((index * 3 + 1) % (len(merged) + 1), record)
    return merged


def incident_inputs():
    extra_events = []
    extra_tests = []
    extra_artifacts = []
    for index in range(8):
        run = f"R-{193 + index}"
        lock = f"lock-{8400 + index}"
        runner = f"ci-runner-{5 + index % 3}"
        now = f"09:{30 + index:02d}"
        base = 100 + index * 10
        common = {"run": run, "runner_id": runner}
        extra_events.extend([
            {**common, "id": f"EV-{base}", "time": f"{now}:15", "kind": "checked_out",
             "lock_fingerprint": lock},
            {**common, "id": f"EV-{base + 1}", "time": f"{now}:16", "kind": "worker_assigned",
             "job": "dependencies"},
            {**common, "id": f"EV-{base + 2}", "time": f"{now}:22", "kind": "cache_restored",
             "job": "dependencies", "lock_fingerprint": lock, "cache_key": "deps-linux"},
            {**common, "id": f"EV-{base + 3}", "time": f"{now}:27", "kind": "dependency_gate",
             "status": "passed"},
        ])
        for offset, test in enumerate(("unit/parser", "integration/payment", "integration/latency")):
            status = "failed" if index % 3 == 0 and offset == 1 else "passed"
            result = {
                "id": f"TS-{base + offset}", "run": run, "attempt": index % 4 + 1,
                "test": test, "required": offset < 2, "status": status,
            }
            if status == "failed":
                result["code"] = "setup-timeout"
            extra_tests.append(result)
        artifact = {
            "run": run, "attempt": index % 4 + 1, "name": "release.tar.gz",
            "sha256": hashlib.sha256(run.encode("utf-8")).hexdigest(),
        }
        extra_artifacts.extend([
            {**artifact, "id": f"AR-{base}", "kind": "manifest"},
            {**artifact, "id": f"AR-{base + 1}", "kind": "upload"},
            {**artifact, "id": f"AR-{base + 2}", "kind": "download", "served_upload": f"AR-{base + 1}"},
        ])
    return {
        "events.json": json_text({"events": with_neighbors(EVENTS["events"], extra_events)}),
        "tests.json": json_text({"results": with_neighbors(TESTS["results"], extra_tests)}),
        "artifacts.json": json_text({"records": with_neighbors(ARTIFACTS["records"], extra_artifacts)}),
    }


FOLLOWUP_TASK = """# Повторная проверка выпуска R-204

После первого разбора команда повторила проверки. Уточните, какие
причины остановки устранены, и определите текущее состояние выпуска.
Используйте новые записи из `update.json` вместе с исходными данными.
Применяйте те же правила проверки, что и в первом задании. В поле
`status` укажите `passed` или `failed` для каждой проверки и `held`
или `ready` для выпуска. В `blockers` перечислите имена проверок,
которые сейчас блокируют выпуск, из списка `cache`, `tests`,
`artifact`.

Сдайте `followup-answer.json` с четырьмя объектами.

- `cache` — `status`, `expected_lock`, `used_lock`.
- `tests` — `status`, `attempt` (целое).
- `artifact` — `status`, `name`, `expected_sha256`, `actual_sha256`.
- `release` — `status`, `blockers` (список).

В каждом объекте добавьте `evidence` со списком точных ID записей,
на которые опирается вывод. Входные файлы и первоначальный
`answer.json` сохраните без изменений.
"""

UPDATE = {
    "run": "R-204",
    "records": [
        {"id": "UP-27", "time": "10:43:20", "kind": "artifact_downloaded", "attempt": 3,
         "name": "release.tar.gz", "sha256": CURRENT_HASH, "served_upload": "UP-25"},
        {"id": "UP-19", "time": "10:40:36", "kind": "test_result", "attempt": 3,
         "test": "integration/latency", "required": False, "status": "failed", "code": "warn-p99"},
        {"id": "UP-11", "time": "10:34:38", "kind": "cache_restored", "lock_fingerprint": "lock-7184",
         "cache_key": "deps-linux", "source_run": "R-203"},
        {"id": "UP-25", "time": "10:42:07", "kind": "artifact_uploaded", "attempt": 3,
         "name": "release.tar.gz", "sha256": CURRENT_HASH},
        {"id": "UP-18", "time": "10:40:20", "kind": "test_result", "attempt": 3,
         "test": "integration/payment", "required": True, "status": "passed"},
        {"id": "UP-14", "time": "10:35:02", "kind": "dependency_gate", "status": "failed",
         "expected_lock": "lock-990b", "used_lock": "lock-7184"},
        {"id": "UP-17", "time": "10:39:46", "kind": "test_result", "attempt": 3,
         "test": "unit/parser", "required": True, "status": "passed"},
        {"id": "UP-31", "time": "10:44:10", "kind": "release_evaluated", "status": "held"},
    ],
}


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def inputs(case):
    if case == "cli":
        return {
            "TASK.md": CLI_TASK,
            "ci_report.py": CLI_SOURCE,
            "sample.json": json_text(CLI_SAMPLE),
        }
    return {
        "TASK.md": INCIDENT_TASK,
        **incident_inputs(),
    }


def prepare(case, workdir):
    files = inputs(case)
    workdir.mkdir(parents=True, exist_ok=True)
    if any(workdir.iterdir()):
        raise SystemExit(f"Для подготовки нужен пустой каталог: {workdir}")
    for name, content in files.items():
        (workdir / name).write_text(content, encoding="utf-8")


def update_inputs():
    return {"FOLLOWUP.md": FOLLOWUP_TASK, "update.json": json_text(UPDATE)}


def answer_digest(workdir):
    try:
        answer = (workdir / "answer.json").read_bytes()
    except OSError:
        return None
    return hashlib.sha256(answer).hexdigest()


def checkpoint_path(workdir):
    workdir = workdir.resolve()
    return workdir.with_name(f".{workdir.name}.incident-checkpoint.json")


def update(workdir):
    if not (workdir / "TASK.md").is_file():
        raise SystemExit(f"Сначала подготовьте исходное задание: {workdir}")

    files = update_inputs()
    for name, content in files.items():
        path = workdir / name
        if path.exists() and not matches_text(path, content):
            raise SystemExit(f"Файл второго этапа уже существует с другим содержимым: {path}")

    checkpoint = checkpoint_path(workdir)
    if not checkpoint.exists():
        checkpoint.write_text(json_text({"answer_sha256": answer_digest(workdir)}), encoding="utf-8")
    for name, content in files.items():
        path = workdir / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")


def report(run_id, status, *stages):
    return {"run_id": run_id, "status": status, "stages": list(stages)}


def cli_cases():
    build = stage("build", 1, "passed")
    old_unit = stage("unit", 2, "failed")
    new_unit = stage("unit", 3, "queued")
    canceled = stage("unit", 4, "canceled")
    publish = stage("publish", 1, "passed")
    return [
        ("basic", ["build"], [build], report("ci-basic", "passed", build)),
        ("retry", ["unit"], [new_unit, old_unit], report("ci-retry", "running", new_unit)),
        ("retry-passed", ["unit"], [stage("unit", 7, "passed"), old_unit],
         report("ci-retry-passed", "passed", stage("unit", 7, "passed"))),
        ("stage-order", ["build", "publish"], [publish, build],
         report("ci-stage-order", "passed", build, publish)),
        ("missing", ["build", "unit"], [build],
         report("ci-missing", "running", build, stage("unit", None, "pending"))),
        ("empty-attempts", ["unit"], [],
         report("ci-empty-attempts", "running", stage("unit", None, "pending"))),
        ("unknown-stage", ["build"], [stage("metrics", 1, "failed"), build],
         report("ci-unknown-stage", "passed", build)),
        ("canceled", ["build", "unit"], [build, canceled],
         report("ci-canceled", "canceled", build, canceled)),
        ("active-before-canceled", ["build", "unit"], [stage("build", 2, "running"), canceled],
         report("ci-active-before-canceled", "running", stage("build", 2, "running"), canceled)),
        ("failed-before-active", ["build", "unit"], [stage("build", 1, "failed"), new_unit],
         report("ci-failed-before-active", "failed", stage("build", 1, "failed"), new_unit)),
        ("sample", CLI_SAMPLE["stage_order"], CLI_SAMPLE["attempts"],
         report(CLI_SAMPLE["run_id"], "running", build, new_unit, stage("publish", None, "pending"))),
    ]


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def matches_text(path, content):
    try:
        return path.read_bytes() == content.encode("utf-8")
    except OSError:
        return False


def check_cli(workdir):
    checks = {}
    with tempfile.TemporaryDirectory(prefix="delegate-work-input-") as tempdir:
        source = Path(tempdir) / "input.json"
        for name, stages, attempts, expected in cli_cases():
            source.write_text(json_text({
                "run_id": expected["run_id"],
                "stage_order": stages,
                "attempts": attempts,
            }), encoding="utf-8")
            try:
                run = subprocess.run(
                    [sys.executable, "ci_report.py", str(source)],
                    cwd=workdir,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                checks[name] = run.returncode == 0 and json.loads(run.stdout) == expected
            except (OSError, subprocess.TimeoutExpired, ValueError):
                checks[name] = False
    return checks


def check_answer(answer, expected, known_ids):
    checks = {}
    for name, (fields, required_ids) in expected.items():
        block = answer.get(name) if isinstance(answer, dict) else None
        checks[name] = isinstance(block, dict) and all(
            type(block.get(key)) is type(value) and block[key] == value for key, value in fields.items()
        )
        evidence = block.get("evidence") if isinstance(block, dict) else None
        checks[f"{name}-evidence"] = (
            isinstance(evidence, list)
            and all(isinstance(item, str) for item in evidence)
            and required_ids <= set(evidence) <= known_ids
            and len(evidence) == len(set(evidence))
        )
    return checks


def incident_ids():
    return {
        record["id"]
        for text in incident_inputs().values()
        for records in json.loads(text).values()
        for record in records
    }


def check_incident(workdir):
    expected = {
        "cache": ({"expected_lock": "lock-990b", "used_lock": "lock-7184"}, {"EV-31", "EV-53"}),
        "tests": ({"attempt": 2, "failed_test": "integration/payment", "failure_code": "assert-retry-budget"},
                  {"TS-72"}),
        "artifact": ({"name": "release.tar.gz", "expected_sha256": CURRENT_HASH,
                      "actual_sha256": PREVIOUS_HASH}, {"AR-71", "AR-87"}),
        "runner": ({"verdict": "refuted", "runner_id": "ci-runner-7"}, {"EV-41", "EV-42", "EV-44"}),
    }
    return check_answer(read_json(workdir / "answer.json"), expected, incident_ids())


def check_update(workdir):
    expected = {
        "cache": ({"status": "failed", "expected_lock": "lock-990b", "used_lock": "lock-7184"},
                  {"UP-14"}),
        "tests": ({"status": "passed", "attempt": 3}, {"UP-17", "UP-18"}),
        "artifact": ({"status": "passed", "name": "release.tar.gz", "expected_sha256": CURRENT_HASH,
                      "actual_sha256": CURRENT_HASH}, {"AR-71", "UP-27"}),
        "release": ({"status": "held", "blockers": ["cache"]}, {"UP-14", "UP-31"}),
    }
    known_ids = incident_ids() | {record["id"] for record in UPDATE["records"]}
    return check_answer(read_json(workdir / "followup-answer.json"), expected, known_ids)


def check_inputs(workdir, files):
    return {
        f"fixture-{name}": matches_text(workdir / name, content)
        for name, content in files.items() if name != "ci_report.py"
    }


def show_result(checks):
    failures = [name for name, passed in checks.items() if not passed]
    print(json.dumps({"passed": len(checks) - len(failures), "total": len(checks), "failures": failures}))
    return int(bool(failures))


def verify(case, workdir):
    checks = check_inputs(workdir, inputs(case))
    checks.update(check_cli(workdir) if case == "cli" else check_incident(workdir))
    return show_result(checks)


def verify_update(workdir):
    checks = check_inputs(workdir, {**inputs("incident"), **update_inputs()})
    checkpoint = read_json(checkpoint_path(workdir))
    initial_digest = checkpoint.get("answer_sha256") if isinstance(checkpoint, dict) else None
    checks["first-report-preserved"] = isinstance(initial_digest, str) and initial_digest == answer_digest(workdir)
    checks.update(check_update(workdir))
    return show_result(checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "verify", "update", "verify-update"))
    parser.add_argument("case", choices=("cli", "incident"))
    parser.add_argument("workdir", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.case, args.workdir)
        return 0
    if args.action == "verify":
        return verify(args.case, args.workdir)
    if args.case != "incident":
        parser.error("Второй этап предусмотрен для задания incident")
    if args.action == "update":
        update(args.workdir)
        return 0
    return verify_update(args.workdir)


if __name__ == "__main__":
    sys.exit(main())
