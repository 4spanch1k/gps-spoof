"""Запуск из исходников без активации окружения: перезапуск в .venv рядом с программой."""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
IS_WINDOWS = os.name == "nt"
VENV_PYTHON = VENV / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def use_venv() -> None:
    # в собранной программе (PyInstaller) всё уже внутри неё
    if getattr(sys, "frozen", False) or not VENV_PYTHON.exists() or Path(sys.prefix).resolve() == VENV.resolve():
        return
    if not IS_WINDOWS:
        os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), *sys.argv])
    # на Windows execv не заменяет процесс: запускаем дочерний и ждём, пока он сам уберёт подмену
    child = subprocess.Popen([str(VENV_PYTHON), *sys.argv])
    while True:
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:
            continue
