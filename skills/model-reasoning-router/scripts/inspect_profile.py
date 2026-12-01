"""Показывает сохранённый профиль чата и профиль запроса указанного хода в локальном Codex."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import UUID


MODEL = r"[a-zA-Z0-9_./:-]{1,120}"
EFFORT = r"none|minimal|low|medium|high|xhigh|max|ultra"


def read_rows(path, query, params):
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            return db.execute(query, params).fetchall()
    except sqlite3.Error:
        return []


def inspect_profile(home, thread_id, turn_id):
    saved = read_rows(home / "state_5.sqlite", "SELECT model, reasoning_effort FROM threads WHERE id=?", (thread_id,))
    result = {"turn_id": turn_id, "saved": None, "observed": None}
    if saved:
        model, effort = saved[0]
        if isinstance(model, str) and re.fullmatch(MODEL, model) and isinstance(effort, str) and re.fullmatch(EFFORT, effort):
            result["saved"] = {"model": model, "effort": effort}

    rows = read_rows(home / "logs_2.sqlite", """
        SELECT feedback_log_body FROM logs
        WHERE thread_id=? AND target='codex_core::stream_events_utils'
          AND instr(feedback_log_body, ?) > 0 AND instr(feedback_log_body, 'handle_responses{') > 0
        ORDER BY id DESC LIMIT 8
    """, (thread_id, turn_id))
    for (body,) in rows:
        sampling = re.search(r"\brun_sampling_request\{([^{}]*)\}", body)
        response = re.search(r"\bhandle_responses\{([^{}]*)\}", body)
        if not sampling or not response:
            continue
        fields = sampling[1]
        if not re.search(rf'\bturn_id="?{re.escape(turn_id)}"?(?=\s|$)', fields):
            continue
        model = re.search(rf'\bmodel="?({MODEL})"?(?=\s|$)', fields)
        effort = re.search(rf'\breasoning_effort="?({EFFORT})"?(?=\s|$)', response[1])
        if model and effort:
            result["observed"] = {"model": model[1], "effort": effort[1]}
            break
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turn-id", type=UUID, required=True, help="ID хода из UserPromptSubmit")
    args = parser.parse_args()
    try:
        thread = UUID(os.environ.get("CODEX_THREAD_ID", ""))
    except ValueError:
        parser.exit(1, "Codex не передал ID текущего чата.\n")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    print(json.dumps(inspect_profile(home, str(thread), str(args.turn_id))))


if __name__ == "__main__":
    main()
