"""Android через adb: тестовые источники местоположения (Android 12+).

На телефон ничего не устанавливается. Нужны «Отладка по USB» (или по Wi-Fi) и adb на компьютере.
Команды: `cmd location providers …` из LocationShellCommand (AOSP).
"""

import asyncio
import contextlib
import os
import shutil
from pathlib import Path

PREFIX = "android:"  # так UDID Android-устройств отличаются от Apple
MIN_SDK = 31  # Android 12: раньше команд для тестовых источников нет
SHELL_PACKAGE = "com.android.shell"
REQUIRED_PROVIDER = "gps"
OPTIONAL_PROVIDERS = ("network", "fused")  # поддерживаются не на всех прошивках
HOMEBREW_ADB = ("/opt/homebrew/bin/adb", "/usr/local/bin/adb")

HINT_ADB = (
    "Не найден adb. Установите Android platform-tools:\n"
    "  macOS: brew install android-platform-tools\n"
    "  Windows: winget install Google.PlatformTools\n"
    "Или задайте путь переменной окружения ADB."
)
HINT_SETUP = (
    "Проверьте на телефоне: Настройки → О телефоне → 7 раз нажмите «Номер сборки», затем в разделе "
    "«Для разработчиков» включите «Отладку по USB». Подключите кабель и разрешите отладку этому компьютеру."
)


class AdbError(Exception):
    """Ошибка adb с понятным текстом."""


def find_adb() -> str | None:
    """Путь к adb: переменная ADB, PATH, затем стандартные папки Android SDK."""
    if os.environ.get("ADB"):
        return os.environ["ADB"]
    found = shutil.which("adb")
    if found:
        return found
    exe = "adb.exe" if os.name == "nt" else "adb"
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk"))
    roots += [Path.home() / "Library" / "Android" / "sdk", Path.home() / "Android" / "Sdk"]
    for root in roots:
        if root and (candidate := Path(root) / "platform-tools" / exe).is_file():
            return str(candidate)
    # программа, запущенная из Finder, не видит PATH терминала: смотрим папки Homebrew
    for candidate in HOMEBREW_ADB:
        if Path(candidate).is_file():
            return candidate
    return None


async def adb(*args: str, serial: str | None = None, timeout: float = 15) -> str:
    exe = find_adb()
    if exe is None:
        raise AdbError(HINT_ADB)
    command = [exe, *(["-s", serial] if serial else []), *args]
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except OSError as e:
        raise AdbError(f"Не удалось запустить adb ({e}).\n{HINT_ADB}")
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise AdbError("Android не отвечает. Проверьте кабель или сеть и разблокируйте телефон.")
    text = out.decode(errors="replace")
    if process.returncode != 0:
        message = (err.decode(errors="replace") or text).strip()
        raise AdbError(f"adb: {message.splitlines()[0] if message else 'неизвестная ошибка'}")
    return text


async def shell(serial: str, *args: str) -> str:
    # аргументы склеиваются в командную строку на телефоне: передаём только свои константы и числа
    return await adb("shell", *args, serial=serial)


def parse_devices(output: str) -> list[dict]:
    """Разобрать вывод `adb devices -l`."""
    devices = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2 or line.startswith(("List of devices", "*", "adb server")):
            continue
        serial, state = parts[0], parts[1]
        extra = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        wireless = ":" in serial or "._adb-tls-" in serial
        devices.append({
            "serial": serial,
            "state": state,
            "model": extra.get("model", "").replace("_", " ") or None,
            "via": "Wi-Fi" if wireless else "USB",
        })
    return devices


async def list_devices() -> list[dict]:
    """Android-устройства. Без adb список пуст: пользователям только iPhone он не нужен."""
    if find_adb() is None:
        return []
    return parse_devices(await adb("devices", "-l"))


async def find_device(serial: str) -> dict | None:
    return next((d for d in await list_devices() if d["serial"] == serial), None)


def state_error(device: dict | None) -> str | None:
    """Почему с устройством нельзя работать (None — можно)."""
    if device is None:
        return f"Android не найден.\n{HINT_SETUP}"
    if device["state"] == "unauthorized":
        return "На телефоне не разрешена отладка: разблокируйте его и нажмите «Разрешить» в окне отладки."
    if device["state"] != "device":
        return f"Android сейчас не на связи (состояние «{device['state']}»). Переподключите его."
    return None


async def properties(serial: str) -> dict:
    """Имя, модель и версия Android."""
    async def prop(name: str) -> str:
        return (await shell(serial, "getprop", name)).strip()

    name = (await shell(serial, "settings", "get", "global", "device_name")).strip()
    model = await prop("ro.product.model")
    sdk = await prop("ro.build.version.sdk")
    return {
        "name": name if name and name != "null" else model,
        "model": model,
        "release": await prop("ro.build.version.release"),
        "sdk": int(sdk) if sdk.isdigit() else 0,
    }


class AndroidLocation:
    """Подмена местоположения: тот же интерфейс set/clear, что у iOS-сервиса."""

    def __init__(self, serial: str):
        self.serial = serial
        self.providers: list[str] = []

    async def _provider(self, *args: str) -> None:
        await shell(self.serial, "cmd", "location", "providers", *args)

    async def _permission(self, mode: str) -> None:
        await shell(self.serial, "appops", "set", SHELL_PACKAGE, "android:mock_location", mode)

    async def _start(self) -> None:
        await self._permission("allow")
        for name in (REQUIRED_PROVIDER, *OPTIONAL_PROVIDERS):
            try:
                await self._provider("add-test-provider", name)
                await self._provider("set-test-provider-enabled", name, "true")
            except AdbError:
                if name == REQUIRED_PROVIDER:
                    raise
                continue
            self.providers.append(name)

    async def set(self, latitude: float, longitude: float) -> None:
        if not self.providers:
            await self._start()
        for name in self.providers:
            await self._provider(
                "set-test-provider-location", name,
                "--location", f"{latitude:.7f},{longitude:.7f}", "--accuracy", "5",
            )

    async def clear(self) -> None:
        """Убрать тестовые источники и вернуть разрешение. Работает и после перезапуска программы."""
        # без разрешения источник не убрать; если телефон недоступен, ошибка будет уже здесь
        await self._permission("allow")
        for name in (REQUIRED_PROVIDER, *OPTIONAL_PROVIDERS):
            # источника может и не быть: это не ошибка
            with contextlib.suppress(AdbError):
                await self._provider("remove-test-provider", name)
        self.providers = []
        await self._permission("default")
