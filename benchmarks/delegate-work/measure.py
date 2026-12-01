#!/usr/bin/env python3
"""Считает нагрузку ведущего и его команды по собственным событиям Codex V2."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import posixpath


COORDINATION = {
    "spawn_agent", "followup_task", "send_message", "list_agents", "wait_agent",
    "interrupt_agent", "resume_agent", "close_agent",
}
AUXILIARY = {"wait", "sleep", "request_user_input", "request_user_input_async",
             "send_message_to_user_async"}
USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")


def events(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def log_index(files):
    """Каждый переданный JSONL описывает один поток, включая его последнюю session_meta."""
    paths = {}
    for path in files:
        own_id = None
        for record in events(path):
            if record["type"] == "session_meta":
                own_id = record["payload"]["id"]
        if not own_id or own_id in paths:
            raise ValueError("У файла отсутствует session_meta или поток передан дважды")
        paths[own_id] = path
    return paths


def locate(paths, thread_id):
    if thread_id not in paths:
        raise ValueError("Отсутствует явно указанный журнал участника команды")
    return paths[thread_id]


def measure_thread(path, thread_id):
    turns = set()
    children = set()
    responses = set()
    counters = Counter(dict.fromkeys(USAGE_FIELDS, 0))
    peak_input = 0
    agent_path = None
    for event in events(path):
        payload = event["payload"]
        if event["type"] == "session_meta" and payload.get("id") == thread_id:
            agent_path = payload.get("agent_path") or "/root"
        if payload.get("thread_id") != thread_id:
            continue
        if event["type"] == "token_usage_record":
            turns.add(payload["turn_id"])
            response_id = payload["response_id"]
            if response_id in responses:
                continue
            responses.add(response_id)
            usage = payload["usage"]
            counters.update({field: usage[field] for field in USAGE_FIELDS})
            peak_input = max(peak_input, usage["input_tokens"])
        elif event["type"] == "event_msg" and payload.get("type") == "item_completed":
            turns.add(payload["turn_id"])
            item = payload["item"]
            if item["type"] == "SubAgentActivity" and item["kind"] == "started":
                children.add(item["agent_thread_id"])

    current = None
    start, finish = None, None
    profiles = set()
    recipients = Counter()
    for event in events(path):
        payload = event["payload"]
        kind = payload.get("type")
        timestamp = event["timestamp"]
        if event["type"] == "event_msg" and kind == "task_started":
            current = payload.get("turn_id")
            if current in turns:
                start = min(start or timestamp, timestamp)
        if event["type"] == "turn_context":
            current = payload.get("turn_id")
            if current in turns:
                profiles.add((payload["model"], payload["effort"]))
        if current not in turns:
            continue
        if event["type"] == "event_msg" and kind in ("task_complete", "turn_aborted"):
            finish = max(finish or timestamp, timestamp)
        if event["type"] != "response_item" or kind not in (
            "function_call", "custom_tool_call", "web_search_call",
        ):
            continue
        name = payload.get("name", kind)
        if name in COORDINATION:
            counters["coord_calls"] += 1
            counters[name] += 1
            args = json.loads(payload.get("arguments", "{}"))
            if name == "spawn_agent":
                counters[f"fork_{args.get('fork_turns', 'all')}"] += 1
            elif name == "send_message" and agent_path:
                recipients[posixpath.normpath(posixpath.join(agent_path, args["target"]))] += 1
        elif name not in AUXILIARY:
            counters["work_calls"] += 1

    if not responses or start is None or finish is None:
        raise ValueError(f"Нет полного интервала или замера токенов потока {thread_id}")
    counters["uncached_input_tokens"] = counters["input_tokens"] - counters["cached_input_tokens"]
    counters["responses"] = len(responses)
    return dict(id=thread_id, path=agent_path, children=sorted(children), counts=dict(counters),
                recipients=recipients, profiles=sorted(profiles), peak_input=peak_input,
                start=start, finish=finish)


def measure_run(paths, leader_id):
    depth = {leader_id: 0}
    pending = [leader_id]
    threads = []
    team = Counter()
    while pending:
        thread_id = pending.pop()
        item = measure_thread(locate(paths, thread_id), thread_id)
        threads.append(item)
        team.update(item["counts"])
        for child in item["children"]:
            if child in depth:
                raise ValueError(f"Повторный старт потока {child}")
            depth[child] = depth[thread_id] + 1
            pending.append(child)
    leader = threads[0]
    member_paths = {t["path"] for t in threads}
    external_messages = sum(n for target, n in leader["recipients"].items() if target not in member_paths)
    start = datetime.fromisoformat(leader["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(max(t["finish"] for t in threads).replace("Z", "+00:00"))
    return dict(leader_id=leader_id, threads=len(threads), depth=max(depth.values()),
                leader=leader["counts"], team=dict(team), leader_peak_input=leader["peak_input"],
                leader_team_coord_calls=leader["counts"].get("coord_calls", 0) - external_messages,
                leader_external_messages=external_messages,
                leader_incoming_messages=sum(t["recipients"][leader["path"]] for t in threads[1:]),
                elapsed_seconds=round((end - start).total_seconds(), 1),
                profiles=sorted({p for t in threads for p in t["profiles"]}),
                members=[t["id"] for t in threads])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="сначала JSONL ведущего, затем JSONL каждого исполнителя")
    args = parser.parse_args()
    paths = log_index(args.logs)
    result = measure_run(paths, next(iter(paths)))
    if set(result["members"]) != set(paths):
        parser.error("Переданы журналы за пределами команды")
    result.pop("members")
    result.pop("leader_id")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
