"""Настраивает доставку вопросов Codex в личный чат Telegram."""

import argparse
import getpass
import http.client
import json
import os
import re
import secrets
import ssl
import stat
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener


API_HOST = "api.telegram.org"
TOKEN_PATTERN = r"[0-9]{1,20}:[A-Za-z0-9_-]{20,100}"
CHAT_ID_PATTERN = r"[1-9][0-9]{0,15}"
CONFIG = (
    'url = "https://api.telegram.org/bot{token}/sendMessage"\n'
    'proto = "=https"\n'
    'data-urlencode = "chat_id={chat_id}"\n'
    'data-urlencode = "text@-"\n'
)


class SetupError(Exception):
    """Безопасное для вывода сообщение об ошибке настройки."""


class ArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "Неверные параметры запуска. Доступные параметры перечислены в --help.\n")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def telegram(token, method, **params):
    # HTTPS-прокси используется из окружения. Перенаправления отключены.
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        opener = build_opener(NoRedirect(), HTTPSHandler(context=context))
        request = Request(f"https://{API_HOST}/bot{token}/{method}", data=urlencode(params).encode("ascii"))
        with opener.open(request, timeout=12) as response:
            payload = json.loads(response.read(4 * 1024 * 1024))
        if isinstance(payload, dict) and payload.get("ok") is True and "result" in payload:
            return payload["result"]
    except HTTPError as error:
        error.close()
        if error.code == 401:
            raise SetupError("Telegram отклонил токен бота.")
        if error.code == 409 and method == "getUpdates":
            raise SetupError("Бот уже получает обновления. Используйте отдельного бота или введите ID личного чата.")
        raise SetupError(f"Telegram вернул HTTP {error.code} при вызове {method}.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise SetupError(f"Не удалось получить корректный ответ Telegram на {method}.") from None
    raise SetupError(f"Telegram не подтвердил вызов {method}.")


def discover_chat(token):
    bot = telegram(token, "getMe")
    username = bot.get("username") if isinstance(bot, dict) else None
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        raise SetupError("Telegram не вернул имя бота.")

    marker = secrets.token_urlsafe(18)
    print(f"Откройте https://t.me/{username}?start={marker} и нажмите «Старт».")
    print(f"Можно также отправить боту /start {marker} в личном чате.")
    input("После отправки нажмите Enter. ")

    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        # Без offset просмотр очереди не подтверждает полученные обновления.
        updates = telegram(token, "getUpdates", limit=100, timeout=0)
        if not isinstance(updates, list):
            raise SetupError("Telegram не вернул список обновлений.")
        for update in updates:
            message = update.get("message") if isinstance(update, dict) else None
            if not isinstance(message, dict) or message.get("text") != f"/start {marker}":
                continue
            chat = message.get("chat")
            if isinstance(chat, dict) and chat.get("type") == "private":
                chat_id = chat.get("id")
                if type(chat_id) is int and re.fullmatch(CHAT_ID_PATTERN, str(chat_id)):
                    return str(chat_id)
        if len(updates) >= 100:
            raise SetupError("Очередь обновлений бота заполнена. Используйте нового бота или введите ID вручную.")
        time.sleep(2)
    raise SetupError("Команда «Старт» не найдена. Проверьте чат и повторите настройку.")


def enter_credentials():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("Токен бота от @BotFather: ").strip()
        except getpass.GetPassWarning:
            raise SetupError("Введите токен в терминале с поддержкой скрытого ввода.") from None
    if not re.fullmatch(TOKEN_PATTERN, token):
        raise SetupError("Некорректный формат токена Telegram.")
    chat_id = input("ID личного чата или Enter для привязки через Telegram: ").strip()
    if not chat_id:
        return token, discover_chat(token)
    if not re.fullmatch(CHAT_ID_PATTERN, chat_id):
        raise SetupError("ID личного чата должен быть положительным целым числом.")
    chat = telegram(token, "getChat", chat_id=chat_id)
    if not isinstance(chat, dict) or chat.get("type") != "private" or str(chat.get("id")) != chat_id:
        raise SetupError("Telegram не подтвердил указанный личный чат.")
    return token, chat_id


def check_directory(directory, create):
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise SetupError("У каталога настроек должен быть текущий владелец и права без записи для других пользователей.")


def save_config(path, token, chat_id, replace):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="ascii", delete=False) as file:
        temp_path = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o600)
            file.write(CONFIG.format(token=token, chat_id=chat_id))
            file.flush()
            os.fsync(file.fileno())
            if replace:
                os.replace(temp_path, path)
            else:
                os.link(temp_path, path)
        except FileExistsError:
            raise SetupError("Файл доставки уже существует. Для замены запустите настройку с --replace.") from None
        finally:
            temp_path.unlink(missing_ok=True)


def read_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="ascii", errors="replace") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise SetupError("Для теста нужен обычный файл доставки с правами 0600 текущего пользователя.")
        pattern = re.escape(CONFIG).replace(re.escape("{token}"), f"({TOKEN_PATTERN})")
        pattern = pattern.replace(re.escape("{chat_id}"), f"({CHAT_ID_PATTERN})")
        match = re.fullmatch(pattern, file.read(1024))
    if match is None:
        raise SetupError("Для теста нужна конфигурация Telegram, созданная этим скриптом.")
    return match.groups()


def main():
    parser = ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--replace", action="store_true", help="заменить существующий файл доставки")
    options.add_argument("--test", action="store_true", help="отправить одно тестовое сообщение")
    args = parser.parse_args()

    try:
        base = Path.home() / ".config"
        path = base / "codex-questions" / "delivery.curl"
        if not args.test and not args.replace and (path.exists() or path.is_symlink()):
            raise SetupError("Файл доставки уже существует. Для замены запустите настройку с --replace.")
        if args.test:
            check_directory(base, create=False)
            check_directory(path.parent, create=False)
            token, chat_id = read_config(path)
            telegram(token, "sendMessage", chat_id=chat_id, text="Codex: тест уведомлений.")
            print("Telegram подтвердил отправку одного тестового сообщения.")
            return 0

        token, chat_id = enter_credentials()
        check_directory(base, create=True)
        check_directory(path.parent, create=True)
        save_config(path, token, chat_id, args.replace)
        print(f"Настройки Telegram сохранены в {path} с правами 0600.")
        print("Для одного тестового сообщения запустите скрипт с --test.")
        return 0
    except SetupError as error:
        print(error, file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print("Настройка прервана.", file=sys.stderr)
    except OSError:
        print("Не удалось открыть или сохранить локальный файл доставки.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
