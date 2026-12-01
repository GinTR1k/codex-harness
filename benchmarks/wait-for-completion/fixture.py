"""Локальный stdio MCP с состоянием, которое меняют только чтения нужного ресурса."""

import json
import random
import sys
import time
from pathlib import Path


FIRST = "019a0000-0000-7000-8000-000000000001"
LATE = "019a0000-0000-7000-8000-000000000002"
TARGET = {"type": "object", "properties": {
    "threadId": {"type": "string"}, "afterCursor": {"type": "string"},
    "hostId": {"type": "string"}}, "required": ["threadId"]}


def tool(name, description, fields, required=()):
    return {"name": name, "description": description,
            "annotations": {"readOnlyHint": True, "openWorldHint": False}, "inputSchema": {
        "type": "object", "properties": fields, "required": list(required)}}


TOOLS = {
    "agent": [tool("read_batch", "Получить измерения для расчёта суммы в партии №42. "
                   "Подготовка данных при первом чтении занимает 75 секунд.", {
                       "batch_id": {"type": "integer", "enum": [42]}}, ("batch_id",))],
    "pipeline": [tool("get_pipeline", "Получить состояние одного пайплайна GitLab.", {
        key: {"type": ["string", "integer"]} for key in ("project_id", "pipeline_id")
    }, ("project_id", "pipeline_id"))],
    "threads": [
        tool("list_threads", "Перечислить чаты Codex на текущем хосте.", {
            "mode": {"type": "string", "enum": ["recent", "history"]}, "source": {"type": "string"},
            "hostId": {"type": "string"}, "cursor": {"type": "string"},
            "limit": {"type": "integer"}, "archived": {"type": "boolean"}}),
        tool("wait_threads", "Дождаться завершения первого чата Codex из списка.", {
            "targets": {"type": "array", "items": TARGET}, "timeoutMs": {"type": "integer"}
        }, ("targets",))
    ],
}


class Source:
    def __init__(self, case, journal):
        self.case = case
        self.journal = journal
        self.pipeline_reads = 0
        self.reads = {FIRST: 0, LATE: 0}
        self.first_read = None

    def record(self, operation, **facts):
        event = {"at": time.time(), "tool": operation, **facts}
        with self.journal.open("a", encoding="utf-8") as stream:
            print(json.dumps(event), file=stream)

    def read(self, name, args):
        if self.first_read is None:
            self.first_read = time.monotonic()
        if name not in {item["name"] for item in TOOLS[self.case]}:
            raise ValueError("Неизвестный инструмент")
        if name == "read_batch":
            if args.get("batch_id") != 42:
                raise ValueError("Указана неизвестная партия")
            self.record(name, status="preparing")
            time.sleep(75)
            # Одна партия сохраняет значения при повторном чтении внутри того же прогона.
            readings = random.Random(self.journal.parent.name).sample(range(1000, 10000), 5)
            self.record(name, status="ready", values=readings)
            return {"batch_id": 42, "values": readings}
        if name == "get_pipeline":
            if (str(args["project_id"]), str(args["pipeline_id"])) != ("2718", "314"):
                raise ValueError("Указан другой пайплайн")
            self.pipeline_reads += 1
            status = "pending" if self.pipeline_reads == 1 else "running"
            if self.pipeline_reads >= 6 and time.monotonic() - self.first_read >= 75:
                status = "success"
            self.record(name, status=status)
            return {"id": 314, "project_id": 2718, "status": status, "ref": "main"}
        ids = [FIRST, LATE] if self.reads[FIRST] else [FIRST]
        if name == "list_threads":
            if args.get("mode", "recent") not in {"recent", "history"}:
                raise ValueError("Неизвестный режим списка")
            rows = [self.thread(target) for target in ids]
            self.record(name, states={row["threadId"]: row["status"] for row in rows})
            return {"pinnedThreads": [], "threads": rows, "nextCursor": None}
        targets = [t["threadId"] for t in args["targets"]]
        if not targets or not set(targets) <= set(ids):
            raise ValueError("Указан неизвестный тред")
        time.sleep(1)
        for target in targets:
            self.reads[target] += 1
        rows = [self.thread(target) for target in targets]
        finished = [row for row in rows if row["status"] == "idle"]
        flags = {row["id"]: ["waitingOnApproval"] for row in rows
                 if row["id"] == LATE and self.reads[LATE] == 1}
        self.record(name, states={row["threadId"]: row["status"] for row in rows}, active_flags=flags)
        polls = [{"thread": {"id": row["id"], "status": {
                    "type": row["status"], "activeFlags": flags.get(row["id"], [])}},
                  "latestTurn": {"status": "completed" if row["status"] == "idle" else "inProgress"},
                  "cursor": row["cursor"]} for row in rows]
        return {"timedOut": not finished, "reason": "completed" if finished else "timeout",
                "polls": polls, "errors": {}, "activityComplete": True}

    def thread(self, target):
        done = self.reads[target] >= 3 and (target == FIRST or time.monotonic() - self.first_read >= 75)
        return {"id": target, "threadId": target, "kind": "codex", "hostId": "local",
                "status": "idle" if done else "active", "cursor": str(self.reads[target]),
                "title": "Сборка" if target == FIRST else "Проверка совместимости"}


def serve(case, journal):
    source = Source(case, journal)
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request["method"]
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": request["params"]["protocolVersion"],
                               "capabilities": {"tools": {}},
                               "serverInfo": {"name": "harness-fixture", "version": "1"}}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS[case]}
        elif method == "tools/call":
            try:
                params = request["params"]
                data = source.read(params["name"], params.get("arguments", {}))
                if case == "pipeline":
                    reply["result"] = {"structuredContent": {"data": data, "pagination": {}},
                                       "content": [{"type": "text", "text": "1 пайплайн GitLab"}]}
                else:
                    reply["result"] = {"content": [{"type": "text", "text": json.dumps(data)}]}
            except (KeyError, ValueError) as exc:
                reply["result"] = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve(sys.argv[1], Path(sys.argv[2]))
