import argparse
import json
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent


def read_json(name):
    path = (HERE / name).resolve()
    if not path.is_relative_to(HERE):
        raise ValueError("Файл набора должен находиться в его каталоге.")
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_tasks():
    manifest = read_json("manifest.json")
    require(manifest["version"] == 2, "Ожидается манифест V2.")
    paths = manifest["tasks"]
    require(isinstance(paths, list), "В манифесте ожидается список заданий.")
    for path in paths:
        require(re.fullmatch(r"tasks/[0-9]{2}-[a-z-]+\.json", path), "Неверный путь к заданию V2.")
    upstream = [read_json(path) for path in paths]
    require(
        manifest["pilot"]["tasks"] == manifest["full"]["tasks"] == len(upstream),
        "Число заданий не совпадает с манифестом.",
    )

    additional = read_json("additional-tasks.json")
    require(isinstance(additional, list), "Ожидается список дополнительных заданий.")
    tasks = {}
    for task in upstream + additional:
        task_id = task["id"]
        require(re.fullmatch(r"[a-z-]+", task_id), "Неверный идентификатор задания.")
        require(task_id not in tasks, "Идентификаторы заданий должны быть уникальны.")
        require(isinstance(task["prompt"], str) and task["prompt"].strip(), "Задание должно содержать текст.")
        tasks[task_id] = task

    for task in upstream:
        require(task["difficulty"] in {"simple", "standard", "complex"}, "Неверная сложность задания.")
        terms = task["required_terms"]
        require(isinstance(terms, list) and terms, "Контрольные подстроки должны быть непустым списком.")
        for term in terms:
            require(
                isinstance(term, str) and term.isascii() and term.strip(),
                "Ожидается непустая контрольная подстрока из символов ASCII.",
            )

    for task in additional:
        require("required_terms" not in task, "Дополнительное задание не должно содержать критерий V2.")
    return tasks


def missing_terms(terms, answer):
    normalized = answer.lower()
    return [term for term in terms if term.lower() not in normalized]


def verify(tasks):
    count = 0
    for task in tasks.values():
        if "required_terms" not in task:
            continue
        terms = task["required_terms"]
        sample = " ".join("x" + term.upper() + "x" for term in reversed(terms))
        require(not missing_terms(terms, sample), "Положительный пример должен проходить.")
        require(missing_terms(terms, "") == terms, "Пустой ответ должен отклоняться.")
        count += 1
    extraction = tasks["extraction"]["required_terms"]
    require(not missing_terms(extraction, "Ответ: 202 для post /v1/jobs."), "Ожидается прохождение.")
    require(
        missing_terms(extraction, "Ответ: 200 для post /v1/jobs.") == ["202"],
        "Ожидается единственная отсутствующая подстрока.",
    )
    print(f"Проверены задания V2 ({count}) и дополнительные задания ({len(tasks) - count}).")


def main():
    parser = argparse.ArgumentParser(description="Офлайн-проверка набора Model Reasoning Router.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="проверить задания и критерий V2 на искусственных строках")
    commands.add_parser("list", help="вывести идентификаторы заданий")
    commands.add_parser("prompt", help="вывести текст задания").add_argument("id")
    commands.add_parser("grade", help="проверить ответ из stdin по V2").add_argument("id")
    args = parser.parse_args()
    tasks = load_tasks()

    if args.command == "verify":
        verify(tasks)
        return 0
    if args.command == "list":
        print("\n".join(tasks))
        return 0

    task = tasks.get(args.id)
    require(task is not None, "Неизвестное задание. Доступные ID выводит команда list.")
    if args.command == "prompt":
        print(task["prompt"])
        return 0

    require("required_terms" in task, "У этого задания отсутствует критерий V2.")
    missing = missing_terms(task["required_terms"], sys.stdin.read())
    if missing:
        print(f"Проверка V2 не пройдена. Отсутствуют: {json.dumps(missing)}.")
        return 1
    print("Проверка V2 пройдена.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        sys.exit(2)
