"""Журнал программы и отчёт для разбора проблем без личных данных.

Всё, что программа печатает, пишется в файл (в собранном приложении терминала нет, и иначе
сообщения пропадают). Координаты, номера устройств, адреса и имена вычищаются до записи
и ещё раз при сборке отчёта.
"""

import collections
import datetime
import getpass
import logging
import os
import platform
import re
import sys
import threading
from pathlib import Path

LINES = 300
MAX_FILE = 256 * 1024
TUNNEL_LOG = Path("/var/log/gps-spoof-tunneld.log")

_recent: collections.deque[str] = collections.deque(maxlen=LINES)
_names: set[str] = set()
_lock = threading.Lock()
_file: Path | None = None

_PATTERNS = (
    # имя телефона в наших сообщениях: «  Имя, iOS 26.3.1, соединение…»
    (re.compile(r"^((?:\s*\d\d:\d\d:\d\d)?\s*)(?![^\n,]*<)[^\s,][^\n,]*?(?=, (?:iOS|Android) \d)", re.M), r"\1<телефон>"),
    (re.compile(r"((?:виден в сети|устройства в сети:)\s*\(?)[^)\n]+"), r"\1<телефоны>"),
    (re.compile(r"-?\d{1,3}\.\d{3,}\s*[,;]\s*-?\d{1,3}\.\d{3,}"), "<координаты>"),
    (re.compile(r"-?\b\d{1,3}\.\d{4,}\b"), "<число>"),
    (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}\b"), "<id>"),
    (re.compile(r"\b[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\b"), "<id>"),
    (re.compile(r"\b[0-9A-Fa-f]{40}\b"), "<id>"),
    (re.compile(r"android:\S+"), "android:<id>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<почта>"),
    (re.compile(r"(?<![\w<>])[\w-]+(?:\.[\w-]+)*\.local\b"), "<компьютер>.local"),
    # IPv6 и MAC: не меньше трёх двоеточий, поэтому время 12:34:56 не задевается
    (re.compile(r"\b(?:[0-9A-Fa-f]{0,4}:){3,}[0-9A-Fa-f]{0,4}(?:%\w+)?"), "<адрес>"),
    (re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b"), "<адрес>"),
    (re.compile(r"(/(?:Users|home)/)[^/\s'\"]+"), r"\1<имя>"),
    (re.compile(r"([A-Za-z]:\\Users\\)[^\\\s'\"]+"), r"\1<имя>"),
)


def remember(*values) -> None:
    """Запомнить имена и номера устройств, чтобы вырезать их из журнала и отчёта."""
    for value in values:
        if isinstance(value, str) and len(value.strip()) >= 3:
            _names.add(value.strip())
            if value.startswith("android:"):
                _names.add(value.removeprefix("android:"))


def _computer_names() -> list[str]:
    """Имя компьютера и пользователя: системные журналы пишут их в каждой строке."""
    values = []
    for ask in (platform.node, getpass.getuser):
        try:
            values.append(ask())
        except Exception:
            pass
    values += [v.split(".")[0] for v in values]
    return sorted({v for v in values if len(v) >= 3}, key=len, reverse=True)


def clean(text: str) -> str:
    for name in sorted(_names, key=len, reverse=True):
        text = re.sub(re.escape(name), "<телефон>", text, flags=re.I)
    for name in _computer_names():
        text = re.sub(re.escape(name), "<компьютер>", text, flags=re.I)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def add(line: str) -> None:
    line = clean(line.rstrip())
    if not line.strip():
        return
    stamped = f"{datetime.datetime.now():%H:%M:%S} {line}"
    with _lock:
        _recent.append(stamped)
        if _file is not None:
            try:
                if _file.exists() and _file.stat().st_size > MAX_FILE:
                    _file.replace(_file.with_suffix(".old.log"))
                with _file.open("a", encoding="utf-8") as out:
                    out.write(stamped + "\n")
            except OSError:
                pass  # журнал не должен мешать работе программы


def recent() -> list[str]:
    with _lock:
        return list(_recent)


class _Tee:
    """Поток вывода: пишет как раньше и складывает строки в журнал."""

    def __init__(self, original):
        self.original = original
        self._tail = ""

    def write(self, text: str) -> int:
        if self.original is not None:
            try:
                self.original.write(text)
            except (OSError, ValueError):
                pass
        *lines, self._tail = re.split(r"[\r\n]", self._tail + text)
        for line in lines:
            add(line)
        return len(text)

    def flush(self) -> None:
        if self.original is not None:
            try:
                self.original.flush()
            except (OSError, ValueError):
                pass

    def __getattr__(self, name):
        if self.original is None:
            raise AttributeError(name)
        return getattr(self.original, name)


class _Handler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            add(f"{record.levelname} {record.name}: {record.getMessage()}")
        except Exception:
            pass


def folder() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "GPS Spoof"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GPS Spoof" / "Logs"
    return Path.home() / ".local" / "state" / "gps-spoof"


def install(directory: Path | None = None) -> None:
    """Начать вести журнал. Повторный вызов ничего не делает."""
    global _file
    if isinstance(sys.stdout, _Tee):
        return
    directory = directory or folder()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _file = directory / "gps-spoof.log"
    except OSError:
        _file = None
    sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)
    logging.getLogger().addHandler(_Handler(level=logging.WARNING))


# программа сама спрашивает туннель каждые пару секунд: эти записи ничего не говорят о проблеме
_ROUTINE = re.compile(r'"GET / HTTP/1\.1" 200')


def _tunnel_tail(lines: int = 30) -> list[str]:
    try:
        with TUNNEL_LOG.open("rb") as log:
            log.seek(0, os.SEEK_END)
            log.seek(max(0, log.tell() - 256 * 1024))
            text = log.read().decode(errors="replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if not _ROUTINE.search(line)][-lines:]


def report(checks: dict, version: str) -> str:
    """Текст для того, кто помогает разобраться. Имена, номера и координаты вырезаны."""
    try:
        from importlib.metadata import version as package_version

        library = package_version("pymobiledevice3")
    except Exception:
        library = "неизвестно"
    system = f"macOS {platform.mac_ver()[0]}" if sys.platform == "darwin" else f"{platform.system()} {platform.release()}"
    marks = {"ok": "в порядке", "warn": "внимание", "fail": "ОШИБКА"}
    out = [
        f"GPS Spoof {version}: отчёт от {datetime.datetime.now():%Y-%m-%d %H:%M}",
        f"Система: {system}, {platform.machine()}; Python {platform.python_version()}; pymobiledevice3 {library}",
        f"Запуск: {'приложение' if getattr(sys, 'frozen', False) else 'из исходников'}",
        "",
        "Проверка:",
    ]
    for number, group in enumerate(checks.get("groups", [])):
        # вместо имени телефона только номер
        out.append(f"  {'Компьютер' if group.get('udid') is None else f'Телефон {number}'}")
        out += [f"    [{marks.get(i['status'], i['status'])}] {i['title']}: {i['detail']}" for i in group["items"]]
    out += ["", "Журнал программы:", *(f"  {line}" for line in recent()[-80:])]
    if tail := _tunnel_tail():
        out += ["", "Журнал туннеля:", *(f"  {line}" for line in tail)]
    return clean("\n".join(out)) + "\n"
