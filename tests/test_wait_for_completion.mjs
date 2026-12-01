import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../skills/wait-for-completion/scripts/watch.js", import.meta.url), "utf8");
const gitlab = "mcp__codex_apps__gitlab_get_pipeline";
const list = "mcp__codex_app__list_threads";
const wait = "mcp__codex_app__wait_threads";
const reply = value => ({ content: [{ type: "text", text: JSON.stringify(value) }] });

function fixture(tools, notifyHook) {
  const saved = new Map();
  const events = [];
  const watch = vm.runInNewContext(source, {
    tools, ALL_TOOLS: Object.keys(tools).map(name => ({ name })), setTimeout, clearTimeout,
    load: key => saved.get(key),
    store: (key, value) => saved.set(key, structuredClone(value)),
    notify(event) {
      const stored = saved.get(event.wait_id);
      assert.deepEqual(stored, structuredClone(event));
      events.push(stored);
      notifyHook?.();
    },
  });
  const run = async options => structuredClone(await watch({
    waitId: "wait:test", timeoutMs: 2000, pollMs: 1, ...options,
  }));
  return { run, saved, events };
}

function poll(id, type, status, activeFlags = []) {
  return {
    thread: { id, status: { type, activeFlags } },
    latestTurn: { status },
    latestAssistantMessage: { text: "Закрытый текст треда" },
  };
}

test("GitLab скрывает промежуточные состояния и публикует единственный итог", async () => {
  for (const name of [gitlab, "mcp__gitlab__get_pipeline"]) {
    for (const last of ["success", "failed", "manual", "skipped", "canceled"]) {
      const states = ["created", "preparing", "scheduled", "pending", "waiting_for_resource", "running", "canceling", last];
      const f = fixture({ [name](args) {
        assert.deepEqual(structuredClone(args), { project_id: "team%2Frepo", pipeline_id: "41" });
        assert.equal(f.events.length, 0);
        const value = { id: 41, status: states.shift(), private: "Закрытые данные" };
        return name === gitlab
          ? { structuredContent: { data: value, pagination: {} } }
          : reply(value);
      } });
      const options = { kind: "pipeline", projectId: "team%2Frepo", pipelineId: "41" };
      const expected = { wait_id: "wait:test", status: last, pipeline_id: "41" };
      assert.deepEqual(await f.run(options), expected);
      assert.deepEqual(await f.run(options), expected);
      assert.deepEqual(f.events, [expected]);
      assert.equal(states.length, 0);
    }
  }
});

test("ошибка инструмента, неизвестное состояние и отсутствие источника сохраняются без данных ответа", async () => {
  const cases = [
    [() => ({ isError: true, content: [{ text: "Приватная диагностика" }] }), "probe_failed"],
    [() => reply({ status: "Приватное значение" }), "unknown_pipeline_status"],
    [undefined, "tool_unavailable"],
  ];
  for (const [read, reason] of cases) {
    const f = fixture(read ? { [gitlab]: read } : {});
    await f.run({ kind: "pipeline", projectId: 1, pipelineId: 2 });
    assert.deepEqual(f.events, [{ wait_id: "wait:test", status: "error", reason }]);
  }
});

test("режим чатов проверяет доступность инструментов Codex Desktop", async () => {
  const cases = [
    [{}, { threadIds: ["target"] }, "tool_unavailable"],
    [{ [wait]() { assert.fail(); } }, {}, "tool_unavailable"],
    [{ [wait]() { assert.fail(); } }, { threadIds: ["target"], ownerThreadId: undefined }, "owner_unavailable"],
  ];
  for (const [tools, options, reason] of cases) {
    const f = fixture(tools);
    assert.deepEqual(await f.run({ kind: "threads", ownerThreadId: "owner", ...options }), {
      wait_id: "wait:test", status: "error", reason,
    });
  }
});

test("общий дедлайн прерывает ожидание зависшего источника, включая первый запрос", async () => {
  for (const [kind, callback] of [["condition", "check"], ["once", "run"]]) {
    const f = fixture({});
    let finish;
    const event = await f.run({
      kind, timeoutMs: 15,
      [callback]: () => new Promise(resolve => { finish = resolve; }),
    });
    assert.deepEqual(event, { wait_id: "wait:test", status: "timeout" });
    finish("success");
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.events, [event]);
  }
});

test("однократная операция возвращает подготовленное значение или безопасный код ошибки", async () => {
  for (const failed of [false, true]) {
    const f = fixture({});
    let calls = 0;
    const options = { kind: "once", async run() {
      ++calls;
      if (failed) throw new Error("HTTP 503. Закрытая диагностика");
      return { count: 7 };
    } };
    const expected = failed ? { wait_id: "wait:test", status: "error", reason: "temporary_source_error" }
      : { wait_id: "wait:test", status: "success", result: { count: 7 } };
    assert.deepEqual(await f.run(options), expected);
    assert.deepEqual(await f.run(options), expected);
    assert.equal(calls, 1);
    assert.deepEqual(f.events, [expected]);
  }
});

test("сохранённый итог доступен при сбое уведомления", async () => {
  const f = fixture({}, () => { throw new Error("Сбой доставки"); });
  const options = { kind: "condition", check: () => "success" };
  await assert.rejects(f.run(options), /Сбой доставки/);
  assert.deepEqual(await f.run(options), { wait_id: "wait:test", status: "success" });
  assert.equal(f.events.length, 1);
});

test("повторный запуск во время ожидания публикует одно событие при общем хранилище", async () => {
  const f = fixture({});
  const options = { kind: "condition", check: () => "success" };
  const [first, second] = await Promise.all([f.run(options), f.run(options)]);
  assert.deepEqual(first, second);
  assert.deepEqual(f.events, [first]);
});

test("временные ошибки соединения и API повторяются внутри ожидания", async () => {
  let attempts = 0;
  const f = fixture({ [gitlab]() {
    switch (++attempts) {
      case 1: throw Object.assign(new Error("fetch failed"), { cause: { code: "ECONNRESET" } });
      case 2: return { isError: true, content: [{ text: "Get pipeline 403: HTTP 503 service unavailable" }] };
      case 3: throw new Error("HTTP 502");
      case 4: return { isError: true, structuredContent: { status: 429 } };
      case 5: return reply({ status: "running" });
      default: return reply({ status: "success" });
    }
  } });
  const event = await f.run({ kind: "pipeline", projectId: 1, pipelineId: 2 });
  assert.equal(attempts, 6);
  assert.deepEqual(event, { wait_id: "wait:test", status: "success", pipeline_id: 2 });
  assert.deepEqual(f.events, [event]);
});

test("отказ доступа завершает ожидание сразу", async () => {
  let attempts = 0;
  const f = fixture({ [gitlab]() {
    attempts++;
    return { isError: true, content: [{ text: "Get pipeline 503: HTTP 403. Закрытая диагностика" }] };
  } });
  await f.run({ kind: "pipeline", projectId: 1, pipelineId: 2 });
  assert.deepEqual(f.events, [{ wait_id: "wait:test", status: "error", reason: "access_denied" }]);
  assert.equal(attempts, 1);
});

test("общий дедлайн ограничивает повторы при недоступности API", async () => {
  let attempts = 0;
  const f = fixture({ [gitlab]() {
    attempts++;
    throw new Error("HTTP 503");
  } });
  await f.run({ kind: "pipeline", projectId: 1, pipelineId: 2, timeoutMs: 30 });
  assert.deepEqual(f.events, [{ wait_id: "wait:test", status: "timeout" }]);
  assert.ok(attempts > 1);
});

test("при ожидании всех остальных чужой вопрос остаётся активным до завершения треда", async () => {
  const flags = ["waitingOnApproval", "waitingOnUserInput"];
  let calls = 0;
  const f = fixture({
    [list]: () => reply({ threads: [{ id: "peer", status: calls ? "idle" : "active" }] }),
    [wait]() {
      assert.equal(f.events.length, 0);
      const flag = flags[calls++];
      return reply({ polls: [flag ? poll("peer", "active", "inProgress", [flag]) : poll("peer", "idle", "completed")] });
    },
  });
  await f.run({ kind: "threads", ownerThreadId: "owner" });
  assert.equal(calls, 3);
  assert.deepEqual(f.events, [{ wait_id: "wait:test", status: "success" }]);
});

test("первый сбой или отмена сохраняются, пока второй тред выполняется", async () => {
  for (const allOthers of [false, true]) {
    for (const [turn, status] of [["failed", "failed"], ["interrupted", "canceled"]]) {
      let calls = 0;
      const f = fixture({
        [list]: () => reply({ threads: ["one", "two"].map((id, i) => ({
          id, status: calls <= i ? "active" : "idle",
        })), nextCursor: null }),
        [wait]({ targets }) {
          assert.equal(f.events.length, 0);
          ++calls;
          if (calls === 1) return reply({ polls: [
            poll("one", "idle", turn), poll("two", "active", "inProgress"),
          ] });
          assert.deepEqual(structuredClone(targets), [{ threadId: "two" }]);
          return reply({ polls: [poll("two", "idle", "completed")] });
        },
      });
      const options = { kind: "threads", ownerThreadId: "owner" };
      if (!allOthers) options.threadIds = ["one", "two"];
      await f.run(options);
      assert.equal(calls, 2);
      assert.deepEqual(f.events, [{ wait_id: "wait:test", status, thread_id: "one" }]);
    }
  }
});

test("заданные треды проверяются группами до восьми, владелец исключён", async () => {
  const ids = Array.from({ length: 10 }, (_, i) => String(i));
  const observed = new Set();
  let passes = 0;
  const f = fixture({ [wait]({ targets, timeoutMs }) {
    assert.ok(targets.length <= 8);
    assert.equal(timeoutMs, 0);
    assert.ok(targets.every(t => ids.includes(t.threadId) && t.hostId === "local"));
    if (!passes++) return reply({ timedOut: true, wake: null, polls: [] });
    // Нативный инструмент вправе вернуть только первого победителя в группе.
    const id = targets[0].threadId;
    observed.add(id);
    return reply({ timedOut: false, polls: [poll(id, "idle", "completed")] });
  } });
  const event = await f.run({ kind: "threads", threadIds: ["self", ...ids], ownerThreadId: "self", hostId: "local" });
  assert.deepEqual(event, { wait_id: "wait:test", status: "success" });
  assert.deepEqual(observed, new Set(ids));
});

test("состояния тредов и ошибки отдельных целей", async () => {
  const cases = [
    [poll("x", "active", "inProgress", ["waitingOnApproval"]), "manual"],
    [poll("x", "active", "inProgress", ["waitingOnUserInput"]), "manual"],
    [poll("x", "notLoaded", "interrupted"), "canceled"],
    [poll("x", "idle", "failed"), "failed"],
    [poll("x", "systemError", null), "failed"],
    [poll("x", "notLoaded", "completed"), "success"],
    [{ ...poll("x", "notLoaded", "completed"), activityComplete: false }, "success"],
    [poll("x", "idle", null), "success"],
    [poll("x", "unknown", null), "error"],
    [poll("x", "unknown", "completed"), "error"],
    [null, "error"],
  ];
  for (const [entry, expected] of cases) {
    const f = fixture({ [wait]: () => reply(entry ? { polls: [entry] } : { errors: [{ threadId: "x" }] }) });
    const event = await f.run({ kind: "threads", ownerThreadId: "owner", threadIds: ["x"] });
    assert.equal(event.status, expected);
    assert.ok(!JSON.stringify(event).includes("Закрытый"));
    assert.deepEqual(f.events, [event]);
  }
});

test("неполный снимок без хода ожидает позднего failed, полный пустой тред уже свободен", async () => {
  for (const field of ["poll", "snapshot"]) {
    for (const final of ["failed", "success"]) {
      let calls = 0;
      const f = fixture({ [wait]() {
        const incomplete = ++calls === 1;
        const entry = { thread: { id: "x", status: "idle" }, latestTurn: null };
        if (!incomplete && final === "failed") entry.latestTurn = { status: "failed" };
        const snapshot = { polls: [entry] };
        (field === "poll" ? entry : snapshot).activityComplete = !incomplete;
        return reply(snapshot);
      } });
      const event = await f.run({ kind: "threads", ownerThreadId: "owner", threadIds: ["x"] });
      assert.equal(event.status, final);
      assert.equal(calls, 2);
      assert.deepEqual(f.events, [event]);
    }
  }
});

test("неизвестный статус списка исключает вывод о готовности всех тредов", async () => {
  const f = fixture({
    [list]: () => reply({ threads: [{ id: "x", status: { type: "unknown" } }] }),
    [wait]() { assert.fail(); },
  });
  await f.run({ kind: "threads", ownerThreadId: "owner" });
  assert.deepEqual(f.events, [{ wait_id: "wait:test", status: "error", reason: "unknown_thread_status" }]);
});

test("все остальные — страницы, новый тред при финальной сверке и повторное наблюдение", async () => {
  let scan = 0;
  let checks = 0;
  const owner = { id: "owner", status: "active" };
  const f = fixture({
    exec_command: () => ({ exit_code: 0, output: "owner\n" }),
    [list]({ mode, source, archived, hostId, cursor }) {
      assert.deepEqual([mode, source, archived, hostId], ["history", "codex", false, "local"]);
      if (!cursor) {
        ++scan;
        return reply({ threads: [owner, { id: "finished", status: "idle" }], nextCursor: "p2" });
      }
      assert.equal(cursor, "p2");
      const id = scan === 1 ? "first" : scan === 2 ? "new" : null;
      return reply({ threads: id ? [{ id, status: { type: "active" } }] : [], nextCursor: null });
    },
    [wait]({ targets }) {
      const id = ++checks === 1 ? "first" : "new";
      assert.deepEqual(structuredClone(targets), [{ threadId: id, hostId: "local" }]);
      const active = checks > 1 && checks < 10;
      return reply({ timedOut: active, polls: [poll(id, active ? "active" : "idle", active ? "inProgress" : "completed")] });
    },
  });
  const event = await f.run({ kind: "threads", hostId: "local" });
  assert.deepEqual(event, { wait_id: "wait:test", status: "success" });
  assert.equal(checks, 10);
  assert.equal(scan, 3);
  assert.deepEqual(f.events, [event]);
});
