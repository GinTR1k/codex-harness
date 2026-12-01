# /// script
# requires-python = ">=3.10"
# dependencies = ["websockets>=15,<17"]
# ///

"""Применяет профиль к активному ходу текущего основного чата Codex."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from websockets.sync.client import ClientConnection


TIMEOUT_SECONDS = 15
CLIENT_INFO = {"name": "codex-harness-profile-router", "version": "1"}
UPDATE_METHOD = "turn/settings/update"
FEATURE_REQUIRED_MESSAGE = "turn settings updates require the step_model_switching feature"
Profile = tuple[str, str]


class ProfileError(Exception):
    """Безопасная для вывода диагностика применения профиля."""


class ConfirmationRequired(ProfileError):
    """Перед применением рекомендации нужно решение пользователя."""

    def __init__(self, selected: Profile, recommended: Profile, *, stale_confirmation: bool = False) -> None:
        self.selected = selected
        self.recommended = recommended
        self.stale_confirmation = stale_confirmation
        reason = "Выбранный профиль изменился. " if stale_confirmation else ""
        super().__init__(
            f"{reason}В чате выбран профиль {selected[0]!r} / {selected[1]!r}. "
            f"Рекомендация {recommended[0]!r} / {recommended[1]!r}. Нужно решение пользователя."
        )


class UnknownSelectedProfile(ProfileError):
    """App Server вернул неполную пару модели и уровня рассуждений."""


class OwnerUnavailable(ProfileError):
    """Сокет доступен, но активный ход у этого сервера отсутствует."""


class SocketAccessDenied(ProfileError):
    """Проверка прав остановила подключение до изменения профиля."""


class AppServer:
    """Последовательно отправляет запросы по одному соединению App Server."""

    def __init__(self, connection: ClientConnection, deadline: float) -> None:
        self.connection = connection
        self.deadline = deadline
        self.next_id = 1
        self.pending_method: str | None = None

    def unconfirmed_outcome(self) -> str:
        if self.pending_method == UPDATE_METHOD:
            return " Исход применения профиля не подтверждён."
        return ""

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def initialize(self) -> None:
        self(
            "initialize",
            {"clientInfo": CLIENT_INFO, "capabilities": {"experimentalApi": True}},
        )
        self.connection.send(json.dumps({"method": "initialized"}))

    def __call__(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        try:
            self._remaining()
            self.pending_method = method
            self.connection.send(json.dumps({"id": request_id, "method": method, "params": params}))
            while True:
                response = json.loads(self.connection.recv(timeout=self._remaining()))
                if not isinstance(response, dict):
                    raise ValueError
                if "method" not in response and response.get("id") == request_id:
                    break
        except TimeoutError:
            raise ProfileError(
                f"Истекло время ожидания ответа {method}.{self.unconfirmed_outcome()}"
            ) from None
        except ValueError:
            raise ProfileError(
                f"App Server прислал некорректный ответ на {method}.{self.unconfirmed_outcome()}"
            ) from None

        error = response.get("error")
        if isinstance(error, dict):
            self.pending_method = None
            code = error.get("code")
            if code == -32601:
                raise ProfileError(f"App Server не поддерживает метод {method}.")
            if (
                method == UPDATE_METHOD
                and code == -32600
                and error.get("message") == FEATURE_REQUIRED_MESSAGE
            ):
                raise ProfileError("Смена профиля требует поддержки step_model_switching в App Server текущего чата.")
            suffix = f" (код {code})" if type(code) is int else ""
            raise ProfileError(f"App Server отклонил {method}{suffix}.")
        result = response.get("result")
        if "error" in response or not isinstance(result, dict):
            raise ProfileError(
                f"App Server прислал некорректный ответ на {method}.{self.unconfirmed_outcome()}"
            )
        self.pending_method = None
        return result


def _check_catalog(
    rpc: Callable[[str, dict[str, Any]], dict[str, Any]],
    model: str,
    effort: str,
    provider: str | None,
) -> None:
    params: dict[str, Any] = {"includeHidden": False, "limit": 100}
    if provider:
        params["modelProvider"] = provider

    seen_cursors: set[str] = set()
    model_found = False
    while True:
        page = rpc("model/list", params.copy())
        entries = page.get("data")
        if not isinstance(entries, list):
            raise ProfileError("App Server прислал некорректный каталог моделей.")
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("model") != model:
                continue
            model_found = True
            efforts = entry.get("supportedReasoningEfforts")
            if not isinstance(efforts, list):
                raise ProfileError("В каталоге отсутствуют уровни рассуждений выбранной модели.")
            if any(isinstance(item, dict) and item.get("reasoningEffort") == effort for item in efforts):
                return

        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ProfileError("App Server прислал некорректный курсор каталога моделей.")
        seen_cursors.add(cursor)
        params["cursor"] = cursor

    if model_found:
        raise ProfileError("Выбранная модель не поддерживает указанный уровень рассуждений.")
    raise ProfileError("Выбранная модель отсутствует в каталоге App Server.")


def _read_active_thread(
    rpc: Callable[[str, dict[str, Any]], dict[str, Any]],
    thread_id: str,
) -> tuple[dict[str, Any], Profile]:
    result = rpc("thread/read", {"threadId": thread_id, "includeTurns": False})
    thread = result.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        raise ProfileError("App Server не подтвердил ID текущего чата.")
    source = thread.get("source")
    if (
        thread.get("parentThreadId") is not None
        or thread.get("attachedToThreadId") is not None
        or (isinstance(source, dict) and "subAgent" in source)
    ):
        raise ProfileError("Для переключения профиля нужен активный ход основного чата.")
    status = thread.get("status")
    if not isinstance(status, dict) or status.get("type") != "active":
        raise OwnerUnavailable("Подключённый App Server не владеет активным ходом текущего чата.")
    model = thread.get("model")
    effort = thread.get("reasoningEffort")
    if not isinstance(model, str) or not model.strip() or not isinstance(effort, str) or not effort.strip():
        raise UnknownSelectedProfile("App Server не подтвердил модель и уровень рассуждений, выбранные в чате.")
    return thread, (model, effort)


def apply_profile(
    rpc: Callable[[str, dict[str, Any]], dict[str, Any]],
    *,
    thread_id: str,
    model: str,
    effort: str,
    confirmed_from: Profile | None = None,
    restore_selected: str | None = None,
) -> str:
    """Применяет пару к последующим шагам активного хода и возвращает ID хода."""
    if not thread_id or thread_id != thread_id.strip():
        raise ProfileError("Среда Codex не передала корректный CODEX_THREAD_ID.")
    if not model.strip() or not effort.strip():
        raise ProfileError("Укажи непустые значения модели и уровня рассуждений.")
    if confirmed_from is not None and restore_selected is not None:
        raise ProfileError("Для подтверждения и возврата к выбранному профилю нужны отдельные вызовы.")

    recommended = (model, effort)
    thread, selected = _read_active_thread(rpc, thread_id)
    if confirmed_from is not None and selected != confirmed_from:
        raise ConfirmationRequired(selected, recommended, stale_confirmation=True)
    if selected != recommended and confirmed_from is None:
        raise ConfirmationRequired(selected, recommended)
    if restore_selected is not None and selected != recommended:
        raise ProfileError("Возврат возможен к профилю, который сейчас выбран в чате.")

    # Выбранный профиль может измениться после начала хода. Даже совпавшую пару
    # нужно передать активному ходу, чтобы её получили следующие шаги.
    if thread.get("ephemeral") is True:
        raise ProfileError("App Server не предоставляет ID текущего хода для временных чатов.")

    result = rpc(
        "thread/turns/list",
        {"threadId": thread_id, "limit": 1, "itemsView": "notLoaded"},
    )
    turns = result.get("data")
    if not isinstance(turns, list) or len(turns) != 1 or not isinstance(turns[0], dict):
        raise ProfileError("App Server не подтвердил текущий ход чата.")
    turn = turns[0]
    turn_id = turn.get("id")
    if turn.get("status") != "inProgress" or not isinstance(turn_id, str) or not turn_id:
        raise ProfileError("Последний ход текущего чата уже не выполняется.")
    if restore_selected is not None and turn_id != restore_selected:
        raise ProfileError("Ход, указанный для возврата к выбранному профилю, уже не выполняется.")

    provider = thread.get("modelProvider")
    if provider is not None and not isinstance(provider, str):
        raise ProfileError("App Server прислал некорректный провайдер моделей чата.")
    _check_catalog(rpc, model, effort, provider)

    latest_thread, latest_selected = _read_active_thread(rpc, thread_id)
    if latest_selected != selected:
        raise ConfirmationRequired(latest_selected, recommended, stale_confirmation=True)
    if latest_thread.get("modelProvider") != provider:
        raise ProfileError("Провайдер моделей текущего чата изменился во время проверки.")

    result = rpc(
        UPDATE_METHOD,
        {"threadId": thread_id, "turnId": turn_id, "model": model, "effort": effort},
    )
    if result.get("status") == "targetUnavailable":
        raise ProfileError("Активный ход завершился до применения профиля.")
    if result.get("status") != "applied":
        raise ProfileError("App Server не подтвердил применение профиля к активному ходу.")
    return turn_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True, help="Unix-сокет App Server текущего чата")
    parser.add_argument("--model", required=True, help="Имя модели в каталоге App Server")
    parser.add_argument("--effort", required=True, help="Уровень рассуждений модели")
    profile_options = parser.add_mutually_exclusive_group()
    profile_options.add_argument(
        "--confirmed-from",
        nargs=2,
        metavar=("MODEL", "EFFORT"),
        help="Выбранная пара, от которой пользователь подтвердил переход к рекомендации",
    )
    profile_options.add_argument(
        "--restore-selected",
        metavar="TURN_ID",
        help="ID текущего хода, в котором уже применялось переключение и нужен возврат к выбранной паре",
    )
    args = parser.parse_args(argv)
    confirmed_from = None if args.confirmed_from is None else (args.confirmed_from[0], args.confirmed_from[1])

    try:
        thread_id = os.environ.get("CODEX_THREAD_ID", "")
        if not thread_id or thread_id != thread_id.strip():
            raise ProfileError("Среда Codex не передала корректный CODEX_THREAD_ID.")
        if os.name != "posix":
            raise ProfileError("Для подключения к App Server требуется Unix-сокет на macOS или Linux.")

        socket_path = args.socket.expanduser()
        if not socket_path.is_absolute():
            raise ProfileError("Путь к Unix-сокету App Server должен быть абсолютным.")
        try:
            socket_mode = socket_path.lstat().st_mode
        except FileNotFoundError:
            raise ProfileError("Путь к Unix-сокету App Server отсутствует. Проверь транспорт текущего чата.") from None
        except PermissionError:
            raise SocketAccessDenied("Среда выполнения не разрешила проверку пути к Unix-сокету App Server.") from None
        socket_is_link = stat.S_ISLNK(socket_mode)
        if not socket_is_link and not stat.S_ISSOCK(socket_mode):
            raise ProfileError("Путь к App Server должен указывать на Unix-сокет.")

        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import unix_connect
        except ImportError:
            raise ProfileError("Для этого помощника требуется Python-окружение с websockets 15 или 16.") from None

        deadline = time.monotonic() + TIMEOUT_SECONDS
        rpc = None
        try:
            with unix_connect(
                os.fspath(socket_path),
                uri="ws://localhost/rpc",
                proxy=None,
                open_timeout=TIMEOUT_SECONDS,
                close_timeout=1,
                ping_interval=None,
            ) as connection:
                rpc = AppServer(connection, deadline)
                rpc.initialize()
                turn_id = apply_profile(
                    rpc,
                    thread_id=thread_id,
                    model=args.model,
                    effort=args.effort,
                    confirmed_from=confirmed_from,
                    restore_selected=args.restore_selected,
                )
        except TimeoutError:
            raise ProfileError("Истекло время подключения к Unix-сокету App Server.") from None
        except FileNotFoundError:
            suffix = rpc.unconfirmed_outcome() if rpc is not None else ""
            if socket_is_link:
                raise ProfileError(f"Цель существующей ссылки на Unix-сокет App Server недоступна.{suffix}") from None
            raise ProfileError(f"Unix-сокет App Server стал недоступен.{suffix}") from None
        except PermissionError:
            suffix = rpc.unconfirmed_outcome() if rpc is not None else ""
            message = f"Среда выполнения не разрешила доступ к Unix-сокету App Server.{suffix}"
            if rpc is not None:
                raise ProfileError(message) from None
            raise SocketAccessDenied(message) from None
        except (OSError, WebSocketException):
            suffix = rpc.unconfirmed_outcome() if rpc is not None else ""
            raise ProfileError(f"Соединение с App Server недоступно или было прервано.{suffix}") from None
    except ConfirmationRequired as error:
        print(f"confirmation_required {error}", file=sys.stderr)
        return 3
    except UnknownSelectedProfile as error:
        print(f"profile_unknown {error}", file=sys.stderr)
        return 4
    except SocketAccessDenied as error:
        print(f"socket_access_denied {error}", file=sys.stderr)
        return 5
    except OwnerUnavailable as error:
        print(f"owner_unavailable {error}", file=sys.stderr)
        return 6
    except (ProfileError, OSError) as error:
        message = str(error) if isinstance(error, ProfileError) else "Не удалось проверить Unix-сокет App Server."
        print(message, file=sys.stderr)
        return 1

    print(f"applied Codex принял профиль {args.model} / {args.effort} для следующих шагов хода {turn_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
