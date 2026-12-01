// Файл вычисляется в functions.exec, где доступны tools, ALL_TOOLS, store, load и notify.
(async function watch(options) {
  const { waitId, kind, timeoutMs, pollMs = 15000 } = options;
  if (typeof waitId !== "string" || !waitId.trim()) throw new Error("Требуется waitId");
  const saved = load(waitId);
  if (saved?.wait_id === waitId) return saved;

  const deadline = timeoutMs === undefined ? Infinity : Date.now() + timeoutMs;
  const terminal = ["success", "failed", "canceled", "manual", "skipped"];
  const error = reason => ({ status: "error", reason });
  const pending = { status: "pending" };
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

  const hasTool = name => ALL_TOOLS.some(tool => tool.name === name);

  async function read(name, args) {
    if (Date.now() >= deadline) throw new Error();
    const reply = await tools[name](args);
    if (!reply || reply.isError) throw reply;
    if (reply.structuredContent != null) return reply.structuredContent;
    if (Array.isArray(reply.content)) return JSON.parse(reply.content[0].text);
    return reply;
  }

  async function pipeline() {
    const { projectId, pipelineId } = options;
    const names = ["mcp__gitlab__get_pipeline", "mcp__codex_apps__gitlab_get_pipeline"];
    const name = names.find(hasTool);
    if (!name) return error("tool_unavailable");
    if (projectId == null || pipelineId == null) return error("invalid_pipeline");
    const data = await read(name, { project_id: projectId, pipeline_id: pipelineId });
    const status = (data.data ?? data.pipeline ?? data).status;
    if (terminal.includes(status)) return { status, pipeline_id: pipelineId };
    const ongoing = ["created", "waiting_for_resource", "preparing", "pending", "running",
      "scheduled", "canceling", "waiting_for_callback"];
    return ongoing.includes(status) ? pending : error("unknown_pipeline_status");
  }

  const allOthers = options.threadIds === undefined;
  const remaining = new Set();
  let threadOutcome = { status: "success" };
  let owner = options.ownerThreadId;
  async function prepareThreads() {
    if (!allOthers && (!Array.isArray(options.threadIds) || !options.threadIds.length ||
        options.threadIds.some(id => typeof id !== "string" || !id.trim()))) {
      return error("invalid_threads");
    }
    if (!hasTool("mcp__codex_app__wait_threads") ||
        (allOthers && !hasTool("mcp__codex_app__list_threads"))) {
      return error("tool_unavailable");
    }
    if (!owner && !hasTool("exec_command")) return error("owner_unavailable");
    if (!owner) {
      const result = await tools.exec_command({ cmd: "printenv CODEX_THREAD_ID" });
      if (result.exit_code !== 0 || !result.output.trim()) return error("owner_unavailable");
      owner = result.output.trim();
    }
    for (const id of options.threadIds ?? []) if (id !== owner) remaining.add(id);
    if (!allOthers && !remaining.size) return error("self_target");
  }

  async function discover() {
    let cursor;
    const seen = new Set();
    const active = new Set();
    do {
      const args = { mode: "history", source: "codex", archived: false, limit: 50 };
      if (options.hostId) args.hostId = options.hostId;
      if (cursor) args.cursor = cursor;
      const page = await read("mcp__codex_app__list_threads", args);
      if (!Array.isArray(page.threads)) throw new Error();
      for (const thread of page.threads) {
        if (thread.id === owner) continue;
        const type = threadType(thread.status);
        if (!type || typeof thread.id !== "string" || !thread.id) return error("unknown_thread_status");
        if (type === "active") active.add(thread.id);
      }
      cursor = page.nextCursor;
      if (cursor && seen.has(cursor)) throw new Error();
      seen.add(cursor);
    } while (cursor);
    for (const id of active) remaining.add(id);
  }

  function threadType(status) {
    const type = typeof status === "string" ? status : status?.type;
    return ["active", "idle", "notLoaded", "systemError"].includes(type) ? type : null;
  }

  function threadStatus(poll, snapshot) {
    const type = threadType(poll.thread.status);
    if (!type) return "error";
    const activeFlags = poll.thread.status.activeFlags ?? [];
    const turn = poll.latestTurn?.status;
    if (activeFlags.includes("waitingOnApproval") || activeFlags.includes("waitingOnUserInput")) {
      return allOthers ? "pending" : "manual";
    }
    if (type === "systemError") return "failed";
    if (type === "active") return "pending";
    if (turn === "failed") return "failed";
    if (turn === "interrupted") return "canceled";
    if (turn === "inProgress") return "pending";
    if (turn === "completed") return "success";
    if (poll.activityComplete === false || snapshot.activityComplete === false) return "pending";
    if (turn == null) return "success";
    return "error";
  }

  async function threads() {
    if (allOthers && !remaining.size) {
      const problem = await discover();
      if (problem) return problem;
    }
    const ids = [...remaining];
    for (let i = 0; i < ids.length; i += 8) {
      const targets = ids.slice(i, i + 8).map(threadId =>
        options.hostId ? { threadId, hostId: options.hostId } : { threadId });
      // wait_threads может вернуть лишь часть группы. Остальные остаются в remaining.
      const snapshot = await read("mcp__codex_app__wait_threads", { targets, timeoutMs: 0 });
      if (Object.keys(snapshot.errors ?? {}).length) {
        const reason = failureReason(snapshot.errors);
        if (reason === "probe_failed") return error("thread_unavailable");
        throw snapshot.errors;
      }
      if (!Array.isArray(snapshot.polls)) return error("invalid_snapshot");
      for (const poll of snapshot.polls) {
        const id = poll.thread.id;
        if (!remaining.has(id)) continue;
        const status = threadStatus(poll, snapshot);
        if (status === "pending") continue;
        if (status === "error") return error("unknown_thread_status");
        if (status === "manual") return { status, thread_id: id };
        if ((status === "failed" && threadOutcome.status !== "failed") ||
            (status === "canceled" && threadOutcome.status === "success")) {
          threadOutcome = { status, thread_id: id };
        }
        remaining.delete(id);
      }
    }
    if (allOthers && !remaining.size) {
      const problem = await discover();
      if (problem) return problem;
    }
    return remaining.size ? pending : threadOutcome;
  }

  function failureReason(cause) {
    const message = [cause?.message, cause?.cause?.code, JSON.stringify(cause)].join(" ");
    const http = [cause?.response?.status, cause?.structuredContent?.status, cause?.statusCode,
      cause?.status, message.match(/\bHTTP(?:\/[\d.]+)?(?:\s+status)?\s*[:=]?\s*(\d{3})\b/i)?.[1]]
      .find(value => /^\d{3}$/.test(value));
    if (http) {
      if (/^(401|403)$/.test(http)) return "access_denied";
      return /^(408|425|429|5\d\d)$/.test(http) ? "temporary_source_error" : "probe_failed";
    }
    if (/\b(EACCES|unauthorized|forbidden|permission denied|access denied)\b/i.test(message)) return "access_denied";
    if (/\b(ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|timeout|timed out|fetch failed|network error|socket hang up|temporarily unavailable|too many requests)\b/i.test(message)) {
      return "temporary_source_error";
    }
    return "probe_failed";
  }

  async function condition() {
    const status = await options.check();
    return status === "pending" || terminal.includes(status) ? { status } : error("unknown_condition_status");
  }

  async function once() {
    return { status: "success", result: await options.run() };
  }

  async function run() {
    const checks = { pipeline, threads, condition, once };
    if (!Object.hasOwn(checks, kind) ||
        (kind === "condition" && typeof options.check !== "function") ||
        (kind === "once" && typeof options.run !== "function") ||
        !Number.isSafeInteger(pollMs) || pollMs <= 0 ||
        (timeoutMs !== undefined && (!Number.isSafeInteger(timeoutMs) || timeoutMs < 0))) {
      return error("invalid_options");
    }
    if (Date.now() >= deadline) return { status: "timeout" };
    if (kind === "threads") {
      const problem = await prepareThreads();
      if (problem) return problem;
    }
    let nextBackoff = pollMs;
    while (Date.now() < deadline) {
      let result;
      let delay = pollMs;
      try {
        result = await checks[kind]();
        nextBackoff = pollMs;
      } catch (cause) {
        const reason = failureReason(cause);
        if (kind === "once" || reason !== "temporary_source_error") return error(reason);
        delay = nextBackoff;
        nextBackoff = Math.min(delay * 2, Math.max(pollMs, 60000));
        result = pending;
      }
      if (Date.now() >= deadline) break;
      if (result.status !== "pending") return result;
      await pause(Math.min(delay, deadline - Date.now(), 2147483647));
    }
    return { status: "timeout" };
  }

  // Общий срок действует и во время зависшего вызова инструмента.
  let timer;
  function alarm(resolve) {
    const left = deadline - Date.now();
    if (left <= 0) resolve({ status: "timeout" });
    else timer = setTimeout(() => alarm(resolve), Math.min(left, 2147483647));
  }
  let result;
  try {
    const work = run();
    result = Number.isSafeInteger(timeoutMs) && timeoutMs >= 0
      ? await Promise.race([work, new Promise(alarm)]) : await work;
  } catch {
    result = Date.now() >= deadline ? { status: "timeout" } : error("probe_failed");
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
  const delivered = load(waitId);
  if (delivered?.wait_id === waitId) return delivered;
  const event = { wait_id: waitId, ...result };
  store(waitId, event);
  notify(event);
  return event;
})
