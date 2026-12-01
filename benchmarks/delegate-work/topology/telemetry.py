#!/usr/bin/env python3
"""Сверяет топологию и нагрузку команды по собственным событиям журналов Codex V2."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from measure import AUXILIARY, COORDINATION, USAGE_FIELDS, events, locate, log_index


PROFILE = ["gpt-6.2-sol", "medium"]
METRICS = (*USAGE_FIELDS, "uncached_input_tokens")
CALLS = {"function_call", "custom_tool_call", "web_search_call"}
WAITS = {"clock.sleep", "collaboration.wait_agent"}
TASK_EVENTS = {"task_started", "task_complete", "turn_aborted"}


def time_at(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def seconds(start, end):
    return round((end - start).total_seconds(), 6)


def intersection(intervals):
    start, end = max(pair[0] for pair in intervals), min(pair[1] for pair in intervals)
    return max(0, seconds(start, end))


def text_of(payload):
    return "".join(item.get("text", "") for item in payload.get("content", []))


def instructions_hash(payload):
    match = re.search(r"<INSTRUCTIONS>(.*?)</INSTRUCTIONS>", text_of(payload), re.S)
    return hashlib.sha256(match[1].encode()).hexdigest() if match else None


def totals(counters):
    result = {key: counters.get(key, 0) for key in USAGE_FIELDS}
    result["uncached_input_tokens"] = result["input_tokens"] - result["cached_input_tokens"]
    return result


def inspect(path, thread_id, issues):
    records = list(events(path))
    metadata = [r for r in records if r["type"] == "session_meta" and r["payload"].get("id") == thread_id]
    meta = metadata[-1]["payload"] if metadata else {}
    if "parent_thread_id" not in meta:
        issues.append(f"{thread_id}: отсутствует собственный session_meta.parent_thread_id")
    created = metadata[0]["timestamp"] if metadata else ""
    owners = defaultdict(set)
    for r in records:
        p = r["payload"]
        if p.get("thread_id") and p.get("turn_id"):
            owners[p["turn_id"]].add(p["thread_id"])

    turns = defaultdict(lambda: defaultdict(list))
    profiles, launches, calls, outputs, messages = {}, [], {}, {}, {}
    touched = defaultdict(set)
    counters, responses = Counter(), set()
    last_usage, peak, current, fingerprint = None, 0, None, None
    for r in records:
        p = r["payload"]
        category, kind = r["type"], p.get("type")
        turn = p.get("turn_id")
        if r["timestamp"] < created or p.get("thread_id", thread_id) != thread_id:
            continue
        if turn and owners[turn] and thread_id not in owners[turn]:
            continue
        if category == "event_msg" and kind == "item_completed" and p.get("thread_id") == thread_id:
            item = p["item"]
            if item.get("type") == "SubAgentActivity":
                child = item.get("agent_thread_id")
                if item.get("kind") == "started" and child:
                    launches.append(dict(id=child, path=item.get("agent_path"), call_id=item.get("id"),
                                         profile=[item.get("model"), item.get("reasoning_effort")],
                                         at=r["timestamp"]))
                if item.get("id") and child:
                    touched[item["id"]].add(child)
        if category == "token_usage_record" and p.get("thread_id") == thread_id:
            # Последний накопительный снимок независим от дедупликации строк ответа.
            last_usage = p.get("thread_token_usage")
            response_id = p["response_id"]
            if response_id not in responses:
                responses.add(response_id)
                counters.update({key: p["usage"][key] for key in USAGE_FIELDS})
                peak = max(peak, p["usage"]["input_tokens"])
        if category == "event_msg" and kind in TASK_EVENTS and turn:
            turns[turn][kind].append(r["timestamp"])
            current = turn if kind == "task_started" else None
        if category == "turn_context" and turn:
            profile = [p.get("model"), p.get("effort")]
            if turn in profiles and profiles[turn] != profile:
                issues.append(f"{thread_id}: профиль поменялся в ходе {turn}")
            profiles[turn] = profile
        if category != "response_item" or current is None:
            continue
        if kind == "message" and p.get("role") in {"user", "developer"} and not responses and not fingerprint:
            fingerprint = instructions_hash(p)
        if kind in CALLS:
            name = p.get("name", kind)
            call_id = p.get("call_id") or p.get("id") or r["timestamp"]
            args = json.loads(p.get("arguments") or "{}") if name in COORDINATION else {}
            namespace = p.get("namespace")
            qualified = f"{namespace}.{name}" if namespace else name
            calls[call_id] = dict(name=name, arguments=args, at=time_at(r["timestamp"]),
                                  wait=qualified in WAITS or (not namespace and name == "wait_agent"))
        if kind in {"function_call_output", "custom_tool_call_output"} and p.get("call_id"):
            outputs[p["call_id"]] = time_at(r["timestamp"])
        if kind == "agent_message":
            match = re.search(r"(?m)^Message Type: (FINAL_ANSWER|MESSAGE)\s*$", text_of(p))
            if match:
                messages[p.get("id") or r["timestamp"]] = (p.get("author"), match[1])

    if len(turns) != 1:
        issues.append(f"{thread_id}: собственных ходов {len(turns)}, ожидался один")
    completed = []
    for turn, edges in turns.items():
        start, end = edges["task_started"], edges["task_complete"]
        if len(start) == len(end) == 1 and start[0] < end[0] and not edges["turn_aborted"]:
            completed.append((time_at(start[0]), time_at(end[0])))
        else:
            issues.append(f"{thread_id}: неполный интервал task_started → task_complete для {turn}")
        if profiles.get(turn) != PROFILE:
            issues.append(f"{thread_id}: профиль хода {turn} отличается от {' / '.join(PROFILE)}")
    if set(profiles) - set(turns):
        issues.append(f"{thread_id}: обнаружен turn_context вне собственных интервалов")
    measured = totals(counters)
    snapshot = {key: last_usage.get(key) for key in USAGE_FIELDS} if last_usage is not None else None
    if not responses or snapshot != {key: measured[key] for key in USAGE_FIELDS}:
        issues.append(f"{thread_id}: расход по ответам не подтверждён последним thread_token_usage")
    for launch in launches:
        call = calls.get(launch["call_id"])
        launch["fork_turns"] = (call["arguments"].get("fork_turns", "all")
                                if call and call["name"] == "spawn_agent" else None)
    return dict(
        id=thread_id, path=meta.get("agent_path") or ("/root" if meta else None),
        parent_thread_id=meta.get("parent_thread_id"), launches=launches,
        profiles=profiles, turns={key: dict(edges) for key, edges in turns.items()},
        counts=measured, thread_token_usage=snapshot, responses=len(responses), peak_input=peak,
        instructions_sha256=fingerprint, completed=completed,
        calls=calls, outputs=outputs, messages=list(messages.values()), touched=touched,
    )


def leader_load(leader, members):
    paths = {m["path"] for m in members.values() if m["path"]}
    direct_paths = {item["path"] for item in leader["launches"] if item["path"]}
    coordination = work = external = incoming_calls = 0
    for member in members.values():
        for call_id, call in member["calls"].items():
            name, args = call["name"], call["arguments"]
            targets = [args["target"]] if args.get("target") else args.get("targets", [])
            resolved = {posixpath.normpath(posixpath.join(member["path"] or "", target)) for target in targets}
            touched = member["touched"].get(call_id, set())
            if member is not leader:
                if name == "send_message" and (leader["path"] in resolved or leader["id"] in touched):
                    incoming_calls += 1
                continue
            if name in COORDINATION:
                if (resolved or touched) and not (paths & resolved or members.keys() & touched):
                    external += 1
                else:
                    coordination += 1
            elif name not in AUXILIARY:
                work += 1
    child_paths = paths - {leader["path"]}
    return dict(
        **leader["counts"], responses=leader["responses"], work_calls=work,
        team_coord_calls=coordination, external_coord_calls=external, peak_input=leader["peak_input"],
        incoming_messages=sum(kind == "MESSAGE" and author in child_paths for author, kind in leader["messages"]),
        incoming_send_calls=incoming_calls,
        direct_auto_finals=sum(kind == "FINAL_ANSWER" and author in direct_paths
                               for author, kind in leader["messages"]),
    )


def measure_run(paths, leader_id, variant):
    issues = []
    members, depth, origins = {}, {leader_id: 0}, {}
    pending = [leader_id]
    while pending:
        thread_id = pending.pop()
        try:
            path = locate(paths, thread_id)
        except ValueError as error:
            issues.append(str(error))
            continue
        member = inspect(path, thread_id, issues)
        members[thread_id] = member
        for launch in member["launches"]:
            child = launch["id"]
            if child in depth:
                issues.append(f"{thread_id}: повторный старт потока {child}")
                continue
            depth[child] = depth[thread_id] + 1
            origins[child] = member
            pending.append(child)

    roles = defaultdict(list)
    for member in members.values():
        thread_id, path = member["id"], member["path"]
        member["role"] = "leader" if thread_id == leader_id else posixpath.basename(path or "")
        roles[member["role"]].append(thread_id)
        if parent := origins.get(thread_id):
            if member["parent_thread_id"] != parent["id"]:
                issues.append(f"{thread_id}: session_meta.parent_thread_id отличается от источника старта")
            if member["completed"] and parent["completed"]:
                child_start = member["completed"][0][0]
                if not any(start <= child_start <= end for start, end in parent["completed"]):
                    issues.append(f"{thread_id}: собственный ход начался вне хода родителя")
    expected = {"stock": "leader", "billing": "leader" if variant == "flat" else "stock"}
    max_depth = max(depth.values())
    if len(depth) != 3 or len(members) != 3 or max_depth != (1 if variant == "flat" else 2):
        issues.append(f"Топология {variant}: стартовало {len(depth)} потоков, найдено журналов {len(members)}, глубина {max_depth}")
    for role, parent_role in expected.items():
        if len(roles[role]) != 1 or len(roles[parent_role]) != 1:
            issues.append(f"Топология {variant}: ожидается одна роль {role} с родителем {parent_role}")
        elif origins[roles[role][0]]["id"] != roles[parent_role][0]:
            issues.append(f"Топология {variant}: родитель роли {role} должен иметь роль {parent_role}")

    launches = [launch for member in members.values() for launch in member["launches"]]
    fork_modes = Counter(launch["fork_turns"] or "unknown" for launch in launches)
    if fork_modes != {"none": 2}:
        issues.append("Ожидались два подтверждённых запуска с fork_turns=none")
    for launch in launches:
        if launch["id"] in members and launch["path"] != members[launch["id"]]["path"]:
            issues.append(f"{launch['id']}: путь из события старта отличается от собственного session_meta")

    overlap, wait_overlap = None, None
    overlap_work_calls = {}
    leader = members.get(leader_id)
    load = leader_load(leader, members) if leader else {}
    waits = [(call["at"], leader["outputs"][call_id]) for call_id, call in leader["calls"].items()
             if call["wait"] and call_id in leader["outputs"]] if leader else []
    if len(members) == 3 and all(len(m["turns"]) == len(m["completed"]) == 1 for m in members.values()):
        leader_interval = leader["completed"][0]
        child_intervals = [m["completed"][0] for m in members.values() if m is not leader]
        intervals = [leader_interval, *child_intervals]
        overlap = intersection(intervals)
        if overlap:
            common_start = max(start for start, _ in intervals)
            common_end = min(end for _, end in intervals)
            for member in members.values():
                overlap_work_calls[member["role"]] = sum(
                    common_start <= call["at"] <= common_end and
                    call["name"] not in COORDINATION and call["name"] not in AUXILIARY
                    for call in member["calls"].values()
                )
        if leader_interval[1] < max(end for _, end in child_intervals):
            issues.append("Ведущий завершил ход раньше участника команды")
        wait_overlap = max((intersection([wait, leader_interval, child])
                            for wait in waits for child in child_intervals), default=0)
    if not overlap:
        issues.append("Нет подтверждённого положительного пересечения трёх собственных ходов")
    if leader and not leader["instructions_sha256"]:
        issues.append("В стартовом контексте ведущего не обнаружен фрагмент <INSTRUCTIONS>")
    if leader:
        load["duration_seconds"] = (seconds(leader["completed"][0][0], leader["completed"][-1][1])
                                    if leader["completed"] else None)
        load["wait_intervals"] = [[start.isoformat(), finish.isoformat()] for start, finish in waits]

    team = totals(sum((Counter(m["counts"]) for m in members.values()), Counter()))
    verified = all(m["thread_token_usage"] is not None and
                   all(m["thread_token_usage"][field] is not None for field in USAGE_FIELDS)
                   for m in members.values()) and len(members) == len(depth)
    snapshot = (totals(sum((Counter(m["thread_token_usage"]) for m in members.values()), Counter()))
                if verified else None)
    if team != snapshot:
        issues.append("Сумма команды по ответам отличается от суммы последних thread_token_usage")

    internal = {"completed", "calls", "outputs", "messages", "touched"}
    return dict(
        leader_id=leader_id, variant=variant, issues=issues, depth=max_depth, threads=len(depth),
        active_turn_overlap_seconds=overlap, leader_wait_overlap_seconds=wait_overlap,
        work_calls_during_overlap=overlap_work_calls,
        leader=load, team=dict(**team, thread_token_usage=snapshot, forks=len(launches), fork_modes=fork_modes),
        instructions_sha256=leader["instructions_sha256"] if leader else None,
        members=[{key: value for key, value in member.items() if key not in internal}
                 | {"depth": depth[member["id"]]} for member in members.values()],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=("flat", "nested"))
    parser.add_argument("logs", nargs="+", type=Path, help="JSONL ведущего, затем журналы stock и billing")
    args = parser.parse_args()
    paths = log_index(args.logs)
    data = measure_run(paths, next(iter(paths)), args.variant)
    if len(paths) != data["threads"]:
        parser.error("Набор переданных файлов отличается от состава команды")
    if data["issues"]:
        parser.error(f"Нарушены условия протокола. Число замечаний: {len(data['issues'])}")
    summary = {k: data[k] for k in ("variant", "depth", "threads", "active_turn_overlap_seconds",
                                     "work_calls_during_overlap", "leader", "team")}
    summary["leader"].pop("wait_intervals", None)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
