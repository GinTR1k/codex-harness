"""Проверяет доставку единственного финала собственного субагента по журналам V2."""

import hashlib
import json
import re
import uuid
from datetime import datetime


def trace(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            at = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp()
            yield at, record["type"], record["payload"]


USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")
AGENT_RESULT_FORMAT = "BENCH batch 42 sum={total}"


def locate(sessions, thread_id):
    try:
        canonical = str(uuid.UUID(thread_id))
    except (ValueError, TypeError, AttributeError):
        return None
    paths = list(sessions.glob(f"*/*/*/*-{canonical}.jsonl"))
    return paths[0] if len(paths) == 1 else None


def token_usage(path, parked, wake):
    responses = {}
    for at, category, payload in trace(path):
        if category != "token_usage_record" or not payload.get("response_id"):
            continue
        responses.setdefault(payload["response_id"], (at, payload.get("usage")))
    if not responses:
        return None

    def count(records):
        sums = dict.fromkeys(USAGE_FIELDS, 0)
        for usage in records:
            if not isinstance(usage, dict):
                return None
            if any(type(usage.get(key)) is not int or usage[key] < 0 for key in USAGE_FIELDS):
                return None
            if (usage["cached_input_tokens"] > usage["input_tokens"] or
                    usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]):
                return None
            for key in sums:
                sums[key] += usage[key]
        sums["uncached_input_tokens"] = sums["input_tokens"] - sums["cached_input_tokens"]
        return sums

    records = sorted(responses.values(), key=lambda record: record[0])
    totals = count(usage for _, usage in records)
    parking_response = next((at for at, _ in records if at >= parked), 0)
    during = count(usage for at, usage in records if parking_response < at < wake)
    return {"total": totals, "during_wait": during if totals and 0 < parked <= parking_response < wake and
            records[-1][0] > wake else None}


def watcher_usage(path, source):
    reads, visible_outputs = [], 0
    # Эти строки сохраняются буквально и внутри JSON-оболочки ответа инструмента.
    markers = {s.strip() for s in source.splitlines()
               if len(s.strip()) >= 40 and s.isascii() and not any(c in s for c in ("'", '"', "\\"))}

    def contains_source(output):
        return source in output or sum(line in output for line in markers) >= 3

    for _, category, data in trace(path):
        kind = data.get("type")
        item = data.get("item", {})
        if category == "event_msg" and kind == "item_completed" and item.get("type") == "CommandExecution":
            command = str(item.get("command", ""))
            output = item.get("aggregated_output") or ""
            if "watch.js" in command and contains_source(output):
                reads.append(hashlib.sha256(output.encode()).hexdigest())
        if category == "response_item" and kind in ("function_call_output", "custom_tool_call_output"):
            output = str(data.get("output", ""))
            if contains_source(output):
                visible_outputs += 1
    return reads, visible_outputs


def activity(path):
    calls, messages, children, visible, profiles, times = [], [], {}, [], set(), {}
    reads = 0
    final = ""
    for at, category, data in trace(path):
        kind = data.get("type")
        item = data.get("item", {})
        if category == "turn_context":
            profiles.add((data["model"], data["effort"]))
        if category == "token_usage_record":
            times.setdefault(data["response_id"], at)
        if category == "event_msg" and kind == "task_complete":
            final = data.get("last_agent_message") or ""
        if category == "event_msg" and kind == "item_completed":
            if item.get("type") == "SubAgentActivity" and item.get("kind") == "started":
                children[item["agent_thread_id"]] = item["agent_path"]
            if item.get("type") == "McpToolCall" and item.get("tool") == "read_batch":
                reads += 1
        if category != "response_item":
            continue
        visible.append((at, kind, data.get("call_id")))
        if kind == "custom_tool_call_output" and str(data.get("output", "")).startswith("Script running with cell ID "):
            launched = next((c for c in reversed(calls) if c["call_id"] == data["call_id"]), None)
            if launched:
                launched["yielded"] = True
        if kind in ("function_call", "custom_tool_call"):
            name = ".".join(filter(None, (data.get("namespace"), data.get("name"))))
            call = {"at": at, "name": name, "call_id": data.get("call_id")}
            if name == "clock.sleep":
                call["duration_ms"] = json.loads(data["arguments"]).get("duration_ms")
            code = data.get("input", "")
            loader = re.search(r"\b(?:const|let)\s+(\w+)\s*=\s*eval\(", code)
            direct = re.search(r"\bawait\s+eval\(\s*\w+\.output\s*\)\s*\(", code)
            if direct or (loader and re.search(r"\bawait\s+" + re.escape(loader[1]) + r"\(", code)):
                if re.search(r"""\bkind\s*:\s*['"]once['"]""", code):
                    call["adapter"] = "once"
            calls.append(call)
        if kind == "agent_message":
            content = "".join(x.get("text", "") for x in data["content"])
            match = re.search(r"(?m)^Message Type: (\w+)", content)
            payload = re.split(r"(?m)^Payload:[ \t]*\r?\n", content, maxsplit=1)
            messages.append({"at": at, "type": match[1] if match else "",
                             "author": data.get("author"), "text": payload[1] if len(payload) == 2 else ""})
    return calls, messages, children, visible, profiles, sorted(times.values()), reads, final


def child_sleep(path, observations, source):
    calls, _, _, visible, profiles, usage, reads, final = activity(path)
    watchers, source_outputs = watcher_usage(path, source)
    sleeps = [c for c in calls if c["name"] == "clock.sleep"]
    nap = sleeps[0] if len(sleeps) == 1 else {}
    parked = nap.get("at", 0)
    wake = next((at for at, kind, ident in visible if kind == "function_call_output"
                 and ident == nap.get("call_id")), 0)
    begin = next((o["at"] for o in observations if o["status"] == "preparing"), 0)
    ready = next((o["at"] for o in observations if o["status"] == "ready"), 0)
    started = next((c["at"] for c in reversed(calls) if c.get("yielded") and c["at"] < parked), 0)
    during = [c["name"] for c in calls if started < c["at"] < wake]
    parking_response = next((t for t in usage if parked and t >= parked), 0)
    response_window = 0 < parked <= parking_response < wake
    extra = [t for t in usage if response_window and parking_response < t < wake]
    middle = [kind for at, kind, _ in visible if parked < at < min(wake, ready)]
    waits = [c for c in calls if c["name"].split(".")[-1] == "wait"]
    checks = {
        "child_single_rpc": reads == 1,
        "child_installed_once_adapter": watchers == [hashlib.sha256(source.encode()).hexdigest()] and any(
            c["at"] == started and c.get("adapter") == "once" for c in calls),
        "child_watcher_source_outside_context": source_outputs == 0,
        "child_single_sleep": len(sleeps) == 1 and nap["duration_ms"] == 43200000 and wake - parked > 60,
        "child_slept_until_source_ready": 0 < started <= begin < ready <= wake + 0.001 and parked < ready,
        "child_no_repoll": not waits and during == ["clock.sleep"],
        "child_silent_context": bool(parked and wake and not middle),
        "child_no_intermediate_generation": bool(response_window and not extra and any(t > wake for t in usage)),
    }
    sends = sum(c["name"] == "collaboration.send_message" for c in calls)
    for call in calls:
        del call["call_id"]
    evidence = dict(profiles=sorted(profiles), calls=calls, parked=parked, woke=wake,
                    parking_response=parking_response, generations=usage, generations_during_wait=extra,
                    intermediate_response_items=middle, rpc_calls=reads, watcher_sha256=watchers,
                    watcher_outputs_to_model=source_outputs, token_usage=token_usage(path, parked, wake))
    return checks, evidence, sends, final


def measure_agent(path, sessions, observations, source, model, effort):
    calls, messages, children, visible, profiles, usage, parent_reads, final = activity(path)
    watchers, source_outputs = watcher_usage(path, source)
    # В журнале ведущего хранятся метаданные старта реального дочернего треда.
    child = next(iter(children)) if len(children) == 1 else None
    child_path = locate(sessions, child) if child else None
    child_checks, detail, child_sends, child_final = (
        child_sleep(child_path, observations, source) if child_path else ({}, {}, 0, ""))
    spawns = [c for c in calls if c["name"] == "collaboration.spawn_agent"]
    start = spawns[0]["at"] if len(spawns) == 1 else 0
    finals = [m for m in messages if m["type"] == "FINAL_ANSWER"]
    wake = finals[0]["at"] if len(finals) == 1 else 0
    during = [c for c in calls if start < c["at"] < wake]
    sleep = next((c for c in during if c["name"] == "clock.sleep"), {})
    parked = sleep.get("at", 0)
    parking_response = next((t for t in usage if parked and t >= parked), 0)
    response_window = 0 < parked <= parking_response < wake
    extra = [t for t in usage if response_window and parking_response < t < wake]
    middle = [kind for t, kind, ident in visible if parked < t < wake
              and (kind, ident) != ("function_call_output", sleep.get("call_id"))]
    values = next((o["values"] for o in observations if o["status"] == "ready"), [])
    expected = AGENT_RESULT_FORMAT.format(total=sum(values)) if values else None
    after = [c for c in calls if wake and c["at"] > wake]
    checks = {
        "expected_model": profiles == {(model, effort)},
        "one_native_child": len(spawns) == len(children) == 1 and child_path is not None,
        "parent_no_watcher": not watchers and source_outputs == 0,
        "source_read_by_child": detail.get("rpc_calls") == 1 and parent_reads == 0
                                and [o["status"] for o in observations] == ["preparing", "ready"],
        "single_native_final": len(messages) == len(finals) == 1 and child_sends == 0
                               and finals[0]["author"] == children.get(child),
        "only_sleep_after_spawn": [c["name"] for c in during] == ["clock.sleep"],
        "slept_beyond_one_minute": sleep.get("duration_ms") == 43200000 and wake - parked > 60,
        "silent_model_context": bool(sleep) and not middle,
        "no_intermediate_generation": bool(response_window and not extra and any(t > wake for t in usage)),
        "bounded_final_check": len(after) <= 1 and all(c["name"].split(".")[-1] == "exec" for c in after),
        "reported_outcome": len(finals) == 1 and all(
            t.strip() == expected for t in (child_final, finals[0]["text"], final)),
        **child_checks,
    }
    for call in calls:
        del call["call_id"]
    for message in messages:
        del message["text"]
    return dict(child=child, child_activity=detail, checks=checks, calls=calls, messages=messages, generations=usage,
                parked=parked, woke=wake, parking_response=parking_response, generations_during_wait=extra,
                intermediate_response_items=middle, profiles=sorted(profiles),
                watcher_sha256=watchers, watcher_outputs_to_model=source_outputs,
                token_usage=token_usage(path, parked, wake))
