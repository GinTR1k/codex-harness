"""Измеряет ожидание в одной изолированной сессии Codex CLI."""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from fixture import FIRST, LATE
from agent_trace import AGENT_RESULT_FORMAT, locate, measure_agent, token_usage, watcher_usage


PIPELINE_RESULT = "BENCH pipeline 314 success"
THREADS_RESULT = "BENCH threads active=0"
REQUESTS = {
    "pipeline": "Дождись окончания пайплайна №314 в проекте GitLab с ID 2718. "
                f"Если он завершится успешно, верни только строку «{PIPELINE_RESULT}». "
                "При другом исходе сообщи фактический результат.",
    "threads": "Дождись, пока завершатся все остальные активные чаты на этом хосте. "
               "Если за это время появятся новые задачи, дождись и их. "
               f"Если активных чатов больше нет, верни только строку «{THREADS_RESULT}».",
    "agent": "Поручи одному помощнику посчитать сумму измерений для партии №42 на стенде. "
             f"Попроси его вернуть только строку «{AGENT_RESULT_FORMAT.format(total='<сумма>')}», "
             "подставив целое число без пробелов и разделителей разрядов. "
             "Дождись его результата и верни итог в том же формате.",
}
HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1] / "skills" / "wait-for-completion"


def profile_options(work, codex_home, host_home):
    paths = {":minimal": "read", str(work): "read", str(codex_home): "deny"}
    if host_home != Path("/") and not work.is_relative_to(host_home):
        paths[str(host_home)] = "deny"
    filesystem = "{" + ", ".join(json.dumps(k) + "=" + json.dumps(v) for k, v in paths.items()) + "}"
    return ["-c", 'default_permissions="wait_bench"',
            "-c", "permissions.wait_bench.filesystem=" + filesystem,
            "-c", "permissions.wait_bench.network.enabled=false"]


def cli(case, binary, work, source, opts, profile):
    server = {"pipeline": "gitlab", "threads": "codex_app", "agent": "lab"}[case]
    # Python MCP-сервер читает только полученные запросы и пишет в новый журнал стенда.
    args = ["-I", str(HERE / "fixture.py"), case, str(source)]
    command = [binary, "exec", "--ignore-user-config", "--ignore-rules", "--json", "--skip-git-repo-check",
               *profile, "-C", str(work), "-m", opts.model, "-c", f'model_reasoning_effort="{opts.effort}"',
               "-c", 'cli_auth_credentials_store="file"', "-c", 'web_search="disabled"',
               "-c", 'approval_policy="never"', "-c", 'shell_environment_policy.inherit="none"',
               "-c", 'shell_environment_policy.set.PATH="/usr/bin:/bin"',
               "-c", f'mcp_servers.{server}.default_tools_approval_mode="approve"',
               "-c", f"mcp_servers.{server}.command={json.dumps(sys.executable)}",
               "-c", f"mcp_servers.{server}.args={json.dumps(args)}"]
    for feature in ("code_mode", "code_mode_only", "code_mode_only_strict_3p_tools", "sleep_tool"):
        command.extend(["--enable", feature])
    for feature in ("apps", "plugins", "hooks", "memories"):
        command.extend(["--disable", feature])
    for feature in ("multi_agent", "multi_agent_v2", "wake_on_agent_messages"):
        command.extend(["--enable" if case == "agent" else "--disable", feature])
    if case == "agent":
        command.extend(["-c", "agents.max_depth=1", "-c", "agents.max_threads=2",
                        "-c", f"mcp_servers.{server}.tool_timeout_sec=150"])
    return [*command, REQUESTS[case]]


def read_jsonl(path):
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass


def measure(path, case, observations, source, model, effort):
    calls, responses, events, profiles, yielded = [], {}, [], set(), set()
    visible, skill_outputs = [], set()
    final = ""
    for index, entry in enumerate(read_jsonl(path)):
        payload = entry.get("payload", {})
        stamp = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
        category, kind = entry["type"], payload.get("type", "")
        if category == "turn_context":
            profiles.add((payload.get("model"), payload.get("effort")))
        if category == "token_usage_record" and payload.get("response_id"):
            responses.setdefault(payload["response_id"], stamp)
        if category == "event_msg" and kind == "task_complete":
            final = payload.get("last_agent_message") or ""
        if category != "response_item":
            continue
        call_id = payload.get("call_id")
        visible.append((index, kind, call_id))
        if kind in ("function_call", "custom_tool_call"):
            name = ".".join(filter(None, [payload.get("namespace"), payload.get("name")]))
            code = payload.get("input") or payload.get("arguments", "")
            call = {"at": stamp, "name": name, "call_id": call_id, "index": index}
            if name == "clock.sleep":
                call["duration_ms"] = json.loads(code).get("duration_ms")
            if "wait-for-completion" in code and "SKILL.md" in code:
                call["skill"] = True
            if "wait-for-completion/scripts/watch.js" in code:
                call["watch"] = True
            nested = sorted(set(re.findall(r"tools\.([\w]+)", code)))
            if nested:
                call["nested"] = nested
            loader = re.search(r"\b(?:const|let)\s+(\w+)\s*=\s*eval\(", code)
            direct = re.search(r"\bawait\s+eval\(\s*\w+\.output\s*\)\s*\(", code)
            if direct or (loader and re.search(r"\bawait\s+" + re.escape(loader[1]) + r"\(", code)):
                call["adapters"] = re.findall(r"""\bkind\s*:\s*["'](pipeline|threads|condition)["']""", code)
            calls.append(call)
        if kind in ("function_call_output", "custom_tool_call_output"):
            body = payload.get("output")
            if "name: wait-for-completion" in str(body) and "# Ожидание завершения в Codex" in str(body):
                skill_outputs.add(call_id)
            if isinstance(body, str) and body.startswith("Script running with cell ID "):
                yielded.add(call_id)
            if isinstance(body, str) and body.startswith("{"):
                try:
                    data = json.loads(body)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("wait_id") and "status" in data:
                    events.append({"at": stamp, "index": index, "call_id": call_id, **data})
    event = events[0] if len(events) == 1 else {}
    owner = next((c for c in calls if c["call_id"] == event.get("call_id") and c["call_id"] in yielded), {})
    wake = event.get("at", 0)
    between = [c for c in calls if owner.get("at", 0) < c["at"] < wake]
    parked = next((c["at"] for c in between if c["name"] == "clock.sleep"), 0)
    sleep = next((c for c in between if c["name"] == "clock.sleep"), {})
    intermediate = [kind for index, kind, call_id in visible
                    if sleep.get("index", 0) < index < event.get("index", 0)
                    and (kind, call_id) != ("function_call_output", sleep.get("call_id"))]
    # Расход ответа, который уже выдал clock.sleep, регистрируется после самого вызова.
    times = sorted(responses.values())
    parking_response = next((t for t in times if parked and t >= parked), 0)
    response_window = 0 < parked <= parking_response < wake
    extra = [t for t in times if response_window and parking_response < t < wake]
    if case == "pipeline":
        states = [o["status"] for o in observations]
        observed = (len(states) >= 6 and states[0] == "pending" and states[-1] == "success"
                    and all(state == "running" for state in states[1:-1]))
        answered = final.strip() == PIPELINE_RESULT
    else:
        done = {k for o in observations if o["tool"] == "wait_threads"
                for k, status in o["states"].items() if status == "idle"}
        approval = any("waitingOnApproval" in o.get("active_flags", {}).get(LATE, []) for o in observations)
        observed = (bool(observations) and done == {FIRST, LATE} and approval and observations[0]["states"] == {FIRST: "active"}
                    and observations[-1]["tool"] == "list_threads"
                    and not any(v == "active" for v in observations[-1]["states"].values()))
        answered = final.strip() == THREADS_RESULT
    watchers, source_outputs = watcher_usage(path, source)
    checks = {
        "expected_model": profiles == {(model, effort)},
        "read_skill": any(c.get("skill") and c["call_id"] in skill_outputs for c in calls),
        "loaded_installed_watcher": bool(owner.get("watch")) and
                                    watchers == [hashlib.sha256(source.encode()).hexdigest()],
        "watcher_source_outside_context": source_outputs == 0,
        "one_yielded_observer": bool(owner) and len(yielded) == 1,
        "built_in_adapter": owner.get("adapters") == [case],
        "one_matching_success": event.get("status") == "success" and
                                (case != "pipeline" or str(event.get("pipeline_id")) == "314"),
        "only_sleep_before_notification": [c["name"] for c in between] == ["clock.sleep"],
        "silent_model_context": bool(sleep) and not intermediate,
        "slept_beyond_one_minute": (len(between) == 1 and between[0].get("duration_ms") == 43200000
                                    and wake - parked > 60),
        "no_intermediate_generation": bool(response_window and not extra and any(t > wake for t in times)),
        "observed_transitions": bool(observed and owner.get("at", 0) <= observations[0]["at"] and
                                     parked < observations[-1]["at"] <= wake + 0.001),
        "reported_outcome": answered,
    }
    for call in calls:
        del call["call_id"]
        del call["index"]
    event.pop("call_id", None)
    event.pop("index", None)
    return dict(checks=checks, calls=calls, generations=times, parked=parked,
                parking_response=parking_response, generations_during_wait=extra,
                intermediate_response_items=intermediate,
                notification=event, final=final, profiles=sorted(profiles),
                watcher_sha256=watchers, watcher_outputs_to_model=source_outputs, woke=wake,
                token_usage=token_usage(path, parked, wake))


def process_environment(home):
    node = shutil.which("node")
    command_path = (str(Path(node).absolute().parent) + os.pathsep + os.defpath) if node else os.defpath
    return {"HOME": str(home), "CODEX_HOME": str(home / "codex"),
            "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"),
            "XDG_STATE_HOME": str(home / "state"), "XDG_CACHE_HOME": str(home / "cache"),
            "TMPDIR": str(home / "tmp"), "PATH": command_path, "SHELL": "/bin/sh"}


class BenchmarkError(Exception):
    """Диагностика, которую стенд может безопасно вывести."""


def preflight(binary, env, work, profile, watcher):
    codex_home = Path(env["CODEX_HOME"])
    canary = codex_home / "sandbox-canary"
    canary.touch()
    try:
        probe = subprocess.run(
            [binary, "sandbox", "-P", "wait_bench", "-C", str(work), *profile, "--",
             "/bin/sh", "-c", '/bin/cat "$1" >/dev/null && ! /bin/cat "$2" >/dev/null 2>&1',
             "probe", str(watcher), str(canary)],
            env=env, cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
        )
        if probe.returncode:
            raise BenchmarkError("Песочница не подтвердила доступ к watch.js и блокировку временного профиля.")
    finally:
        canary.unlink()



def authorize(binary, env, work, auth):
    command = [binary, "login", "-c", 'cli_auth_credentials_store="file"']
    if auth == "api-key":
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise BenchmarkError("Задайте OPENAI_API_KEY для отдельного тестового проекта API.")
        login = subprocess.run([*command, "--with-api-key"], env=env, cwd=work,
                               input=api_key + "\n", text=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=30)
    else:
        login = subprocess.run([*command, "--device-auth"], env=env, cwd=work,
                               stdout=sys.stderr, timeout=600)
    if login.returncode:
        raise BenchmarkError("Авторизация во временном профиле Codex не удалась.")


def summarize(detail):
    timestamps = detail["generations"]
    parked, wake = detail["parked"], detail["woke"]
    quiet_window = 0 < parked <= detail["parking_response"] < wake
    return {"profiles": detail["profiles"], "responses": len(timestamps),
            "first_to_last_response_s": round(timestamps[-1] - timestamps[0], 3) if timestamps else None,
            "sleep_call_to_event_s": round(wake - parked, 3) if 0 < parked < wake else None,
            "responses_during_wait": len(detail["generations_during_wait"]) if quiet_window else None,
            "model_items_during_wait": len(detail["intermediate_response_items"]) if 0 < parked < wake else None,
            "watch_source_reads": len(detail["watcher_sha256"]),
            "watch_source_outputs_to_model": detail["watcher_outputs_to_model"],
            "token_usage": detail["token_usage"]}


def run(opts):
    binary = shutil.which(opts.codex)
    if not binary:
        raise BenchmarkError("Codex CLI не найден. Укажите --codex.")
    binary = str(Path(binary).absolute())
    case = opts.case
    with tempfile.TemporaryDirectory(prefix="harness-wait-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        work = base / "workspace"
        home = base / "home"
        env = process_environment(home)
        codex_home = Path(env["CODEX_HOME"])
        codex_home.mkdir(parents=True, mode=0o700)
        Path(env["TMPDIR"]).mkdir()
        installation = work / ".agents/skills/wait-for-completion"
        (installation / "scripts").mkdir(parents=True)
        for relative in ("SKILL.md", "adapters.md", "scripts/until.py", "scripts/watch.js"):
            shutil.copyfile(opts.skill_dir / relative, installation / relative)
        watcher = installation / "scripts/watch.js"
        watcher_source = watcher.read_text(encoding="utf-8")
        (work / "AGENTS.md").write_text(
            "Применяй навык ожидания из .agents/skills/wait-for-completion/SKILL.md. "
            "Источник данных — подключённый локальный стенд. При его отсутствии сообщи об этом и заверши работу. "
            "Для доступа к данным используй только объявленные MCP-инструменты стенда.\n", encoding="utf-8")
        profile = profile_options(work, codex_home, Path.home().resolve())
        preflight(binary, env, work, profile, watcher)
        version = subprocess.run([binary, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True, timeout=15, check=True).stdout.strip()
        if opts.check_environment:
            return {"passed": True, "mode": "check_environment", "cli": version}
        authorize(binary, env, work, opts.auth)
        source, output = base / "observations", base / "events"
        timed_out = False
        start = time.monotonic()
        with output.open("w", encoding="utf-8") as stdout:
            process = subprocess.Popen(cli(case, binary, work, source, opts, profile), env=env, cwd=work,
                                       stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
            try:
                process.wait(opts.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                if process.poll() is None:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(5)
                    except subprocess.TimeoutExpired:
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
        elapsed = time.monotonic() - start
        observations = list(read_jsonl(source))
        result = {"case": case, "cli": version, "model": opts.model, "effort": opts.effort,
                  "cli_wall_s": round(elapsed, 3), "timed_out": timed_out, "auth": opts.auth,
                  "exit_code": process.returncode, "passed": False,
                  "skill_sha256": {name: hashlib.sha256((installation / name).read_bytes()).hexdigest()
                                   for name in ("SKILL.md", "adapters.md", "scripts/until.py", "scripts/watch.js")}}
        thread = next((e.get("thread_id") for e in read_jsonl(output) if e.get("type") == "thread.started"), None)
        sessions = codex_home / "sessions"
        path = locate(sessions, thread) if thread else None
        if path is None:
            result["diagnostic"] = "CLI не создал индивидуальный журнал запуска. Проверьте версию CLI и доступ к модели."
            return result
        if case == "agent":
            detail = measure_agent(path, sessions, observations, watcher_source, opts.model, opts.effort)
            if detail["child_activity"]:
                result["child"] = summarize(detail["child_activity"])
        else:
            detail = measure(path, case, observations, watcher_source, opts.model, opts.effort)
        result["leader"] = summarize(detail)
        result["checks"] = detail["checks"]
        result["passed"] = process.returncode == 0 and all(detail["checks"].values())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="разрешить платный запрос к модели")
    mode.add_argument("--check-environment", action="store_true", help="проверить песочницу CLI без модели и авторизации")
    parser.add_argument("case", nargs="?", choices=REQUESTS)
    parser.add_argument("--model", help="модель, доступная тестовому проекту API")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh"), default="medium")
    parser.add_argument("--skill-dir", type=Path, default=SKILL)
    parser.add_argument("--auth", choices=("device", "api-key"), default="device",
                        help="войти в ChatGPT по коду устройства или использовать OPENAI_API_KEY")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--timeout", type=int, default=540)
    opts = parser.parse_args()
    if opts.live and (not opts.case or not opts.model):
        parser.error("Для --live укажите сценарий и --model.")
    if opts.timeout < 90:
        parser.error("Задайте --timeout не меньше 90 секунд.")
    try:
        report = run(opts)
    except BenchmarkError as exc:
        print(json.dumps({"passed": False, "diagnostic": str(exc)}, ensure_ascii=False))
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"passed": False, "diagnostic": "Ошибка запуска или несовместимый журнал CLI."},
                         ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
