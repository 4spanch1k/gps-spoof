"""Туннель iOS 17+ из программы: системный запрос прав администратора вместо команды в терминале."""

import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = "/var/log/gps-spoof-tunneld.log"


class TunnelError(Exception):
    """Туннель не запустился; текст можно показывать пользователю."""


def can_start() -> bool:
    return sys.platform in ("darwin", "win32")


def helper_command() -> list[str]:
    """Команда, которая в отдельном процессе поднимает туннель."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "tunneld"]  # собранная программа сама умеет это
    return [sys.executable, str(HERE / "app.py"), "tunneld"]


def applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def macos_script(command: list[str]) -> str:
    # в фоне и с перенаправлением вывода, иначе AppleScript будет ждать завершения туннеля
    line = f"{shlex.join(command)} > {LOG} 2>&1 &"
    return (
        f"do shell script {applescript_string(line)} with administrator privileges "
        'with prompt "GPS Spoof включает туннель для iPhone и iPad."'
    )


def start_elevated() -> None:
    """Показать системный запрос пароля (macOS) или UAC (Windows) и запустить туннель."""
    command = helper_command()
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["osascript", "-e", macos_script(command)], capture_output=True, text=True, timeout=120
            )
        except subprocess.TimeoutExpired:
            raise TunnelError("Пароль не был введён вовремя. Нажмите кнопку ещё раз.")
        if result.returncode != 0:
            if "-128" in result.stderr:
                raise TunnelError("Запуск туннеля отменён.")
            raise TunnelError(f"Не удалось запустить туннель: {result.stderr.strip()}")
    elif sys.platform == "win32":
        import ctypes

        code = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", command[0], subprocess.list2cmdline(command[1:]), None, 0
        )
        if code <= 32:
            raise TunnelError("Запуск туннеля отменён или не разрешён.")
    else:
        raise TunnelError("Запустите туннель вручную: sudo pymobiledevice3 remote tunneld")


def run() -> None:
    """Сам туннель. Вызывается в процессе с правами администратора и работает, пока его не остановят."""
    from pymobiledevice3.remote.common import TunnelProtocol
    from pymobiledevice3.remote.module_imports import verify_tunnel_imports
    from pymobiledevice3.tunneld.api import TUNNELD_DEFAULT_ADDRESS
    from pymobiledevice3.tunneld.server import TunneldRunner

    if not verify_tunnel_imports():
        sys.exit(1)
    host, port = TUNNELD_DEFAULT_ADDRESS
    TunneldRunner.create(host, port, protocol=TunnelProtocol.DEFAULT)
