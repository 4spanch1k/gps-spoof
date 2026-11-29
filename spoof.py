#!/usr/bin/env python3
"""Подмена GPS на iPhone, iPad и Android с macOS и Windows.

iOS — через pymobiledevice3, Android 12+ — через adb.

    spoof.py set <lat> <lon>        поставить локацию
    spoof.py preset <название>      быстрая точка из presets.json (--list: показать все)
    spoof.py route <файл.gpx>       проиграть маршрут из GPX (--speed км/ч)
    spoof.py clear                  вернуть реальную локацию
    spoof.py status                 проверить iPhone, Developer Mode, туннель и сеть
    spoof.py wifi-enable            по кабелю включить подключение по Wi-Fi (один раз)
    spoof.py devices                список подключённых iPhone и iPad
    spoof.py serve                  локальная страница с картой (клик = поставить локацию)

Несколько устройств: -d "имя" (можно повторять) или --all.

На iOS 17+ локация держится, пока работает процесс (set/preset/route/serve).
Ctrl+C — вернуть реальную локацию и выйти.
"""

import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bootstrap
from bootstrap import IS_WINDOWS

# консоль Windows может не уметь некоторые символы: заменяем их, а не падаем
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="replace")

if __name__ == "__main__":
    bootstrap.use_venv()

import argparse
import asyncio
import concurrent.futures
import contextlib
import json
import math
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import android
import diagnose
import geo
import journal
import tunnel

try:
    from defusedxml import ElementTree as DefusedET
    from pymobiledevice3 import exceptions as pmd_exc
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
    from pymobiledevice3.services.simulate_location import DtSimulateLocation
    from pymobiledevice3.tunneld.api import (
        TUNNELD_DEFAULT_ADDRESS,
        get_tunneld_device_by_udid,
        get_tunneld_tunnels,
    )
    from pymobiledevice3.usbmux import list_devices
except ImportError as e:
    sys.exit(
        f"Не найден pymobiledevice3 ({e}).\n"
        f"Установите: python -m venv .venv, затем pip из .venv: install -r requirements.txt"
    )

PRESETS_FILE = HERE / "presets.json"
MAP_FILE = HERE / "map.html"
_PMD3_PATH = str(Path(sys.executable).parent / "pymobiledevice3")
PMD3 = subprocess.list2cmdline([_PMD3_PATH]) if IS_WINDOWS else shlex.quote(_PMD3_PATH)
TUNNELD_URL = "http://{}:{}".format(*TUNNELD_DEFAULT_ADDRESS)
# пределы ожидания: соединение с пропавшим из сети телефоном само по себе «висит» больше минуты
OPEN_TIMEOUT = 20.0
COMMAND_TIMEOUT = 15.0
CLOSE_TIMEOUT = 5.0
TUNNELD_CMD = f"{PMD3} remote tunneld --wifi" if IS_WINDOWS else f"sudo {PMD3} remote tunneld --wifi"
TUNNEL_WHERE = (
    "ОТДЕЛЬНОЕ окно PowerShell «от имени администратора»" if IS_WINDOWS
    else "ОТДЕЛЬНОЕ окно терминала (нужен пароль Mac)"
)


class UserError(Exception):
    """Ошибка, которую можно показать пользователю как есть (без traceback)."""


# ---------- понятные ошибки ----------

HINT_TRUST = (
    "Разблокируйте iPhone, подключите кабелем и нажмите «Доверять» (Trust) в окне "
    "«Доверять этому компьютеру?», затем введите код-пароль. Потом запустите команду ещё раз."
)
HINT_DEVMODE = (
    "Включите Developer Mode: Настройки → Конфиденциальность и безопасность → Режим разработчика → "
    "вкл, затем перезагрузите iPhone и подтвердите включение.\n"
    "Если пункта «Режим разработчика» нет в списке, выполните:\n"
    f"    {PMD3} amfi reveal-developer-mode\n"
    "и откройте настройки снова."
)
HINT_TUNNEL = (
    f"Для iOS 17+ нужен туннель. Откройте {TUNNEL_WHERE} и запустите:\n"
    f"    {TUNNELD_CMD}\n"
    "Оставьте его работать и повторите команду здесь."
)
HINT_NETWORK = (
    "Проверьте по порядку:\n"
    "  1. iPhone разблокирован (по сети заблокированный телефон часто не отвечает).\n"
    "  2. iPhone и Mac в одной Wi-Fi сети (не гостевая, не «изоляция клиентов», не VPN).\n"
    "  3. На iPhone включено «Подключаться по сети»: в Finder выберите iPhone → «Показывать этот iPhone при "
    "подключении по Wi-Fi». Или выполните один раз по кабелю: ./spoof.py wifi-enable\n"
    "  4. macOS: Настройки → Конфиденциальность и безопасность → Локальная сеть → разрешите Terminal "
    "(или программу, из которой запускаете).\n"
    f"  5. Работает туннель с поддержкой Wi-Fi:\n       {TUNNELD_CMD}\n"
    "  6. Если по кабелю всё работало, а по Wi-Fi нет: переподключите кабель, подождите минуту, "
    "потом отключите."
)
HINT_MOUNT = (
    "Не удаётся открыть сервис разработчика. Обычно это значит, что Developer Mode выключен "
    "или не смонтирован Developer Disk Image. Попробуйте:\n"
    f"    {PMD3} mounter auto-mount\n"
    "(туннель при этом должен работать) и проверьте Developer Mode."
)


def explain(e: BaseException) -> str:
    """Перевести исключение pymobiledevice3 в понятное сообщение."""
    if isinstance(e, (UserError, android.AdbError, tunnel.TunnelError)):
        return str(e)
    if isinstance(e, (pmd_exc.NoDeviceConnectedError, pmd_exc.ConnectionFailedToUsbmuxdError)):
        return (
            "iPhone не найден. Подключите его кабелем (кабель должен передавать данные, а не только "
            "заряжать) или настройте подключение по Wi-Fi.\n" + HINT_NETWORK
        )
    if isinstance(e, pmd_exc.PasswordRequiredError):
        return "iPhone заблокирован код-паролем. Разблокируйте его и повторите.\n" + HINT_TRUST
    if isinstance(e, pmd_exc.UserDeniedPairingError):
        return "На iPhone нажато «Не доверять».\n" + HINT_TRUST
    if isinstance(e, (pmd_exc.PairingDialogResponsePendingError, pmd_exc.NotPairedError, pmd_exc.InvalidHostIDError)):
        return "iPhone не доверяет этому Mac (не нажато «Доверять»).\n" + HINT_TRUST
    if isinstance(e, pmd_exc.PairingError):
        return f"Не удалось связать Mac с iPhone: {e}\n" + HINT_TRUST
    if isinstance(e, pmd_exc.DeveloperModeIsNotEnabledError):
        return "На iPhone выключен Developer Mode.\n" + HINT_DEVMODE
    if isinstance(e, pmd_exc.TunneldConnectionError):
        return "Туннель (tunneld) не запущен.\n" + HINT_TUNNEL
    if isinstance(e, (pmd_exc.InvalidServiceError, pmd_exc.NotMountedError)):
        return HINT_MOUNT
    if isinstance(e, pmd_exc.ConnectionTerminatedError):
        return "Связь с iPhone оборвалась: он ушёл из этой Wi-Fi сети, отключили кабель или телефон уснул."
    if isinstance(e, TimeoutError):
        return "Телефон не отвечает. Проверьте, что он в той же сети (или подключён кабелем) и разблокирован."
    return f"{type(e).__name__}: {e}"


# ---------- туннель ----------


def tunneld_running() -> bool:
    try:
        with urllib.request.urlopen(TUNNELD_URL, timeout=2) as r:
            json.load(r)
        return True
    except Exception:
        return False


def tunnel_via(tunnel: list[dict]) -> str:
    return "USB" if "USB" in tunnel[0].get("interface", "") else "Wi-Fi"


# ---------- поиск iPhone по сети (Bonjour) ----------


async def _paired_names(timeout: float, udid: str | None) -> list[str]:
    from pymobiledevice3.lockdown import get_mobdev2_lockdowns

    names = []
    async for _, lockdown in get_mobdev2_lockdowns(only_paired=True, timeout=timeout):
        async with lockdown:
            if udid and lockdown.udid != udid:
                continue
            with contextlib.suppress(Exception):
                names.append(await lockdown.get_value(key="DeviceName"))
    return names


async def probe_network(udid: str | None = None, timeout: float = 4.0) -> tuple[list[str], int]:
    """Поиск по Bonjour. Возвращает (ваши iPhone, число чужих устройств без имён).

    «Ваши» — только те, что уже сопряжены с этим Mac (есть pair-запись). Чужие не показываем."""
    from pymobiledevice3.bonjour import browse_mobdev2

    mine, total = await asyncio.gather(
        _paired_names(timeout, udid), browse_mobdev2(timeout), return_exceptions=True
    )
    mine = [] if isinstance(mine, BaseException) else mine
    total = 0 if isinstance(total, BaseException) else len(total)
    return mine, max(total - len(mine), 0)


def others_note(others: int) -> str:
    return f" (ещё устройств в сети: {others}, не ваши, не показываю)" if others else ""


async def no_device_error(udid: str | None = None) -> UserError:
    """iPhone не найден ни по USB, ни через usbmux: ищем по сети и подсказываем, что проверить."""
    print("По USB iPhone не найден, ищу в сети (Bonjour)…")
    found, others = await probe_network(udid)
    if found and tunneld_running():
        return UserError(
            f"Ваш iPhone виден в сети ({', '.join(found)}), но его нет в туннеле. "
            "Разблокируйте iPhone и подождите 10–30 секунд (по Wi-Fi туннель поднимается не сразу); "
            "если указывали --udid, проверьте его: ./spoof.py status\n" + HINT_NETWORK
        )
    if found:
        return UserError(
            f"Ваш iPhone виден в сети ({', '.join(found)}), но подключиться не удалось: не запущен туннель.\n"
            f"Откройте {TUNNEL_WHERE} и запустите:\n    {TUNNELD_CMD}\n"
            "Подождите 10–20 секунд и повторите команду."
        )
    return UserError(
        f"Ваш iPhone не найден ни по кабелю, ни по сети{others_note(others)}.\n" + HINT_NETWORK
        + "\nПодключаете Android? " + android.HINT_SETUP
    )


# ---------- подключение к iPhone ----------


class Spoofer:
    """Держит соединение с iPhone и умеет ставить/сбрасывать локацию."""

    refresh = 15.0  # как часто `set` повторяет точку, сек
    tick = 3.0  # как часто serve проверяет связь, сек
    heartbeat = 3  # раз в сколько проверок повторять точку
    offline_hint = ("iPhone не на связи: его нет в туннеле. Проверьте, что он в той же Wi-Fi сети "
                    "(или подключён кабелем) и разблокирован.")

    def __init__(self, udid: str | None = None):
        self.wanted_udid = udid
        self.info: dict = {}
        self.current: tuple[float, float] | None = None  # что реально стоит на iPhone
        self.desired: tuple[float, float] | None = None  # что пользователь хочет (для serve)
        self.connected = False
        self.last_error = ""
        self._stack: contextlib.AsyncExitStack | None = None
        self._sim = None
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "Spoofer":
        await self.open()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    @property
    def label(self) -> str:
        return self.info.get("name") or self.wanted_udid or "iPhone"

    async def open(self) -> None:
        stack = contextlib.AsyncExitStack()
        try:
            await self._open(stack)
        except BaseException:
            await dispose(stack)
            raise
        self._stack = stack
        self.connected = True

    async def _open(self, stack: contextlib.AsyncExitStack) -> None:
        # 1) iOS 17+: tunneld сам находит iPhone и по USB, и по Wi-Fi (Bonjour), кабель не нужен
        if await self._open_via_tunneld(stack):
            return
        # 2) иначе usbmux: USB или Wi-Fi-устройство, которое видит usbmuxd (и iOS ниже 17)
        await self._open_via_usbmux(stack)

    async def _open_via_tunneld(self, stack: contextlib.AsyncExitStack) -> bool:
        if not tunneld_running():
            return False
        tunnels = await get_tunneld_tunnels()
        udids = [u for u, t in tunnels.items() if t and (not self.wanted_udid or u == self.wanted_udid)]
        if not udids:
            return False
        udid = udids[0]
        print("Подключаюсь к iPhone через туннель…")
        try:
            rsd = await get_tunneld_device_by_udid(udid)
        except IndexError:  # туннель помнит телефон, а подключиться к нему библиотека не смогла
            raise UserError(self.offline_hint)
        if rsd is None:
            return False
        stack.push_async_callback(rsd.close)
        name = "iPhone"
        if rsd.lockdown is not None:
            with contextlib.suppress(Exception):
                name = await rsd.lockdown.get_value(key="DeviceName")
        via = tunnel_via(tunnels[udid])
        self.info = {
            "name": name, "udid": udid, "ios": rsd.product_version,
            "model": getattr(rsd, "product_type", None), "via": via,
        }
        if rsd.lockdown is not None:
            try:
                dev_mode_off = rsd.lockdown.has_developer_mode and not await rsd.lockdown.get_developer_mode_status()
            except Exception:
                dev_mode_off = False  # не смогли спросить: пусть решает сам DVT-сервис
            if dev_mode_off:
                raise pmd_exc.DeveloperModeIsNotEnabledError()
        print(f"  {name}, iOS {rsd.product_version}, соединение: {via}")
        dvt = await stack.enter_async_context(DvtProvider(rsd))
        self._sim = await stack.enter_async_context(LocationSimulation(dvt))
        return True

    async def _open_via_usbmux(self, stack: contextlib.AsyncExitStack) -> None:
        devices = await list_devices()
        if self.wanted_udid:
            devices = [d for d in devices if d.serial == self.wanted_udid]
        # USB надёжнее Wi-Fi, поэтому предпочитаем его
        devices.sort(key=lambda d: d.connection_type != "USB")
        if not devices:
            raise await no_device_error(self.wanted_udid)

        print("Подключаюсь к iPhone… (если появится окно «Доверять этому компьютеру?», нажмите «Доверять»)")
        lockdown = await create_using_usbmux(serial=devices[0].serial, autopair=True, pair_timeout=60)
        stack.push_async_callback(lockdown.close)

        version = lockdown.product_version
        major = int(version.split(".")[0])
        try:
            name = await lockdown.get_value(key="DeviceName")
        except Exception:
            name = "iPhone"
        via = "USB" if devices[0].connection_type == "USB" else "Wi-Fi"
        self.info = {
            "name": name, "udid": lockdown.udid, "ios": version,
            "model": getattr(lockdown, "product_type", None), "via": via,
        }

        if lockdown.has_developer_mode and not await lockdown.get_developer_mode_status():
            raise pmd_exc.DeveloperModeIsNotEnabledError()

        if major < 17:
            self._sim = DtSimulateLocation(lockdown)
            return

        if not tunneld_running():
            raise pmd_exc.TunneldConnectionError()
        raise UserError(
            "Туннель запущен, но iPhone в нём не виден. Разблокируйте iPhone и подождите 10–20 секунд "
            "(tunneld подхватывает устройство сам, по Wi-Fi это дольше).\n"
            + (HINT_NETWORK if via == "Wi-Fi" else f"Если не помогло, перезапустите туннель:\n    {TUNNELD_CMD}")
        )

    async def close(self) -> None:
        self.connected = False
        self.current = None  # соединение закрыто: iOS сама сняла подмену
        if self._stack is not None:
            stack, self._stack = self._stack, None
            await dispose(stack)

    async def reopen(self) -> None:
        await self.close()
        await self.open()

    async def reconnect(self) -> None:
        """Открыть соединение заново по просьбе пользователя и вернуть нужную точку.
        Не бросает исключений: неудача остаётся в last_error."""
        async with self._lock:
            await self.close()
            if self.desired is not None:
                return await self._sync()
            try:
                async with asyncio.timeout(OPEN_TIMEOUT):
                    await self.open()
                self.last_error = ""
            except Exception as e:
                self.last_error = explain(e)

    # --- режим serve: помним желаемую точку и сами чиним связь ---

    async def request(self, lat: float | None, lon: float | None = None) -> None:
        """Поставить (lat, lon) или сбросить (lat=None). Если iPhone не на связи, точка запоминается
        и будет поставлена, как только он вернётся."""
        async with self._lock:
            self.desired = None if lat is None else (lat, lon)
            if self.desired is None and not self.connected:
                self.current = None  # подмены и так нет: соединение закрыто
                return
            await self._sync()

    async def _sync(self) -> None:
        """Привести iPhone к желаемому состоянию, при обрыве переподключиться один раз.
        Не бросает исключений: неудача остаётся в last_error, дальше повторит keep_alive."""
        for _ in range(2):
            try:
                if not self.connected:
                    if not await self._reachable():
                        raise UserError(self.offline_hint)
                    async with asyncio.timeout(OPEN_TIMEOUT):
                        await self.open()
                async with asyncio.timeout(COMMAND_TIMEOUT):
                    if self.desired is not None:
                        await self._sim.set(*self.desired)
                    else:
                        await self._sim.clear()
                self.current = self.desired
                self.last_error = ""
                return
            except Exception as e:
                self.last_error = explain(e)
                await self.close()

    async def _reachable(self) -> bool:
        if not await asyncio.to_thread(tunneld_running):
            return False
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                tunnels = await get_tunneld_tunnels()
        except Exception:
            return False
        return any(t and (not self.wanted_udid or u == self.wanted_udid) for u, t in tunnels.items())

    async def keep_alive(self, interval: float | None = None) -> None:
        """Следить за связью: заметить обрыв, дождаться возвращения устройства и поставить точку заново."""
        if persists_after_exit(self):
            return  # iOS < 17: подмена живёт без соединения
        beat = 0
        while True:
            await asyncio.sleep(self.tick if interval is None else interval)
            try:
                async with self._lock:
                    if self.connected:
                        if not await self._reachable():
                            print(f"\n{self.label}: связь потеряна. Жду возвращения…")
                            self.last_error = self.offline_hint
                            await self.close()
                            continue
                        beat += 1
                        if self.desired is not None and beat % self.heartbeat == 0:
                            was = self.current
                            await self._sync()  # повтор той же точки = проверка, что соединение живо
                            if was is not None and self.current is None:
                                print(f"\n{self.label}: связь потеряна. Жду возвращения…")
                    elif await self._reachable():
                        await self._sync()
                        if self.connected and self.desired is not None and self.current is not None:
                            print(f"\n{self.label}: снова на связи, точка "
                                  f"{self.desired[0]:.6f}, {self.desired[1]:.6f} поставлена.")
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def set(self, lat: float, lon: float) -> None:
        await self._sim.set(lat, lon)
        self.current = (lat, lon)

    async def clear(self) -> None:
        await self._sim.clear()
        self.current = None


class AndroidSpoofer(Spoofer):
    """Android-устройство через adb. Поведение то же: set/clear и восстановление связи."""

    refresh = 1.0  # приложениям нужны свежие отметки времени, поэтому точку повторяем часто
    tick = 2.0
    heartbeat = 1
    offline_hint = "Android не на связи: переподключите кабель или отладку по Wi-Fi."

    def __init__(self, udid: str):
        super().__init__(udid)
        self.serial = udid.removeprefix(android.PREFIX)

    async def _open(self, stack: contextlib.AsyncExitStack) -> None:
        device = await android.find_device(self.serial)
        if problem := android.state_error(device):
            raise UserError(problem)
        props = await android.properties(self.serial)
        self.info = {
            "name": props["name"], "udid": self.wanted_udid, "model": props["model"],
            "os": f"Android {props['release']}", "via": device["via"],
        }
        if props["sdk"] < android.MIN_SDK:
            raise UserError(f"{props['name']}: нужен Android 12 или новее, здесь Android {props['release']}.")
        print(f"  {props['name']}, Android {props['release']}, соединение: {device['via']}")
        self._sim = android.AndroidLocation(self.serial)

    async def _reachable(self) -> bool:
        with contextlib.suppress(android.AdbError):
            device = await android.find_device(self.serial)
            return android.state_error(device) is None
        return False


def make_spoofer(udid: str | None) -> Spoofer:
    return AndroidSpoofer(udid) if udid and udid.startswith(android.PREFIX) else Spoofer(udid)


async def dispose(stack: contextlib.AsyncExitStack) -> None:
    """Закрыть соединение, не застревая на уже мёртвом."""
    with contextlib.suppress(Exception):
        async with asyncio.timeout(CLOSE_TIMEOUT):
            await stack.aclose()


async def hold(message: str) -> None:
    """Ждать Ctrl+C. На iOS 17+ локация живёт, пока открыто соединение."""
    print(message)
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.Event().wait()


async def hold_then_clear(sp: Spoofer, message: str) -> None:
    try:
        await hold(message)
    finally:
        with contextlib.suppress(Exception):
            await sp.clear()
        print("\nРеальная локация возвращена.")


def persists_after_exit(sp) -> bool:
    if isinstance(sp, Group):
        return all(persists_after_exit(m) for m in sp.members)
    return isinstance(sp._sim, DtSimulateLocation)


# ---------- несколько устройств ----------


async def find_devices() -> dict[str, str]:
    """Все доступные устройства: {udid: "USB" | "Wi-Fi"}. Источники: туннель, usbmux и adb."""
    found: dict[str, str] = {}
    with contextlib.suppress(Exception):
        if await asyncio.to_thread(tunneld_running):
            for udid, tunnel in (await get_tunneld_tunnels()).items():
                if tunnel:
                    found[udid] = tunnel_via(tunnel)
    with contextlib.suppress(Exception):
        # USB первым: если устройство видно и по кабелю, и по сети, показываем кабель
        for d in sorted(await list_devices(), key=lambda d: d.connection_type != "USB"):
            found.setdefault(d.serial, "USB" if d.connection_type == "USB" else "Wi-Fi")
    with contextlib.suppress(Exception):
        for d in await android.list_devices():
            found[android.PREFIX + d["serial"]] = d["via"]
    return found


async def describe(udid: str, via: str) -> dict:
    """Имя, модель и версия iOS устройства. Диалог «Доверять» не вызывает."""
    info = {"udid": udid, "via": via, "name": None, "model": None, "ios": None}
    if udid.startswith(android.PREFIX):
        serial = udid.removeprefix(android.PREFIX)
        with contextlib.suppress(Exception):
            device = await android.find_device(serial)
            info.update(model=device and device["model"], name=device and device["model"], os="Android")
            if android.state_error(device) is None:
                props = await android.properties(serial)
                info.update(name=props["name"], model=props["model"], os=f"Android {props['release']}")
        return info
    with contextlib.suppress(Exception):
        rsd = None
        if await asyncio.to_thread(tunneld_running) and (await get_tunneld_tunnels()).get(udid):
            rsd = await get_tunneld_device_by_udid(udid)
        if rsd is not None:
            try:
                info.update(model=rsd.product_type, ios=rsd.product_version)
                if rsd.lockdown is not None:
                    info["name"] = await rsd.lockdown.get_value(key="DeviceName")
            finally:
                await rsd.close()
        else:
            lockdown = await create_using_usbmux(serial=udid, autopair=False)
            try:
                info.update(model=lockdown.product_type, ios=lockdown.product_version)
                info["name"] = await lockdown.get_value(key="DeviceName")
            finally:
                await lockdown.close()
    return info


def device_title(info: dict) -> str:
    system = info.get("os") or (info.get("ios") and f"iOS {info['ios']}")
    details = ", ".join(x for x in (info.get("model"), system, info.get("via")) if x)
    return f"{info.get('name') or 'без имени'} ({details}) {info['udid']}"


def pick_devices(devices: list[dict], wanted: list[str] | None, select_all: bool) -> list[dict]:
    """Выбрать устройства по UDID или имени. Если их несколько и выбор не сделан — это ошибка:
    локацию не меняем «наугад»."""
    listing = "\n".join(f"  {device_title(d)}" for d in devices)
    if select_all:
        return devices
    if not wanted:
        if len(devices) <= 1:
            return devices
        raise UserError(
            f"Подключено несколько устройств:\n{listing}\n"
            'Выберите: -d "имя или UDID" (можно повторять) или --all — все сразу.'
        )
    chosen: list[dict] = []
    for query in wanted:
        q = query.strip().casefold()
        names = [(d, (d.get("name") or "").casefold()) for d in devices]
        matches = (
            [d for d in devices if d["udid"].casefold() in (q, android.PREFIX + q)]
            or [d for d, n in names if n == q]
            or [d for d, n in names if q and q in n]
        )
        if not matches:
            raise UserError(f"Устройство «{query}» не найдено. Доступны:\n{listing or '  (никого)'}")
        if len(matches) > 1:
            raise UserError(f"«{query}» подходит нескольким устройствам, укажите UDID:\n{listing}")
        if matches[0] not in chosen:
            chosen.append(matches[0])
    return chosen


async def select_udids(wanted: list[str] | None, select_all: bool) -> list[str | None]:
    """UDID выбранных устройств. [None] — «единственное, какое найдётся» (с обычными подсказками)."""
    found = await find_devices()
    if not wanted and not select_all and len(found) <= 1:
        return [next(iter(found), None)]
    # прямые UDID не требуют опроса имён и работают, даже если устройство пока не видно
    if wanted and not select_all and all(w in found for w in wanted):
        return list(dict.fromkeys(wanted))
    devices = await asyncio.gather(*(describe(u, via) for u, via in found.items()))
    chosen = pick_devices(list(devices), wanted, select_all)
    if not chosen:
        raise await no_device_error()
    return [d["udid"] for d in chosen]


class Group:
    """Несколько устройств с тем же интерфейсом, что у одного: команда уходит всем сразу.
    Сбой одного не мешает остальным; ошибка поднимается, только если не вышло ни с кем."""

    def __init__(self, members: list[Spoofer]):
        self.members = members

    @property
    def refresh(self) -> float:
        return min((m.refresh for m in self.members), default=Spoofer.refresh)

    async def _each(self, action) -> None:
        results = await asyncio.gather(*(action(m) for m in self.members), return_exceptions=True)
        failed = [(m, r) for m, r in zip(self.members, results) if isinstance(r, BaseException)]
        for member, error in failed:
            print(f"\n{member.label}: {explain(error).splitlines()[0]}")
        if self.members and len(failed) == len(self.members):
            raise failed[0][1]

    async def open(self) -> None:
        await self._each(lambda m: m.open())

    async def set(self, lat: float, lon: float) -> None:
        async def one(m: Spoofer) -> None:
            if not m.connected:
                await asyncio.wait_for(m.open(), timeout=10)
            try:
                await asyncio.wait_for(m.set(lat, lon), timeout=10)
            except Exception:
                await m.close()  # на следующем шаге переподключимся
                raise

        await self._each(one)

    async def clear(self) -> None:
        async def one(m: Spoofer) -> None:
            if m.connected:
                await m.clear()

        await self._each(one)

    async def reopen(self) -> None:
        async def one(m: Spoofer) -> None:
            if not m.connected:
                await m.open()

        await self._each(one)

    async def close(self) -> None:
        await asyncio.gather(*(m.close() for m in self.members))


class Fleet:
    """Устройства для карты: сам находит новые, следит за каждым и ставит точки выбранным."""

    def __init__(self, wanted: list[str] | None = None):
        self.wanted = [w.casefold() for w in wanted or []]
        self.devices: dict[str, Spoofer] = {}
        self.pending: tuple[float, float] | None = None  # точка, заданная до появления устройств
        self._keepers: list[asyncio.Task] = []

    def _allowed(self, info: dict) -> bool:
        if not self.wanted:
            return True
        udid, name = info["udid"].casefold(), (info.get("name") or "").casefold()
        return any(w == udid or (w and w in name) for w in self.wanted)

    async def add(self, info: dict) -> None:
        journal.remember(info["udid"], info.get("name"))  # в журнал и отчёт это не попадёт
        sp = make_spoofer(info["udid"])
        sp.info = dict(info)
        sp.desired, self.pending = self.pending, None
        try:
            await sp.open()
            if sp.desired is not None:
                await sp.request(*sp.desired)
        except Exception as e:
            sp.last_error = explain(e)
            print(f"\n{sp.label}: пока не на связи. {sp.last_error.splitlines()[0]}")
        self.devices[info["udid"]] = sp
        self._keepers.append(asyncio.create_task(sp.keep_alive()))

    async def scan(self) -> None:
        found = await find_devices()
        for udid, via in found.items():
            if udid in self.devices:
                continue
            info = await describe(udid, via)
            if self._allowed(info):
                await self.add(info)

    async def watch(self, interval: float = 5.0) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.scan()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    def targets(self, udids: list[str] | None) -> list[Spoofer]:
        if udids is None:
            if len(self.devices) > 1:
                raise UserError("Выберите устройство: их несколько.")
            return list(self.devices.values())
        unknown = [u for u in udids if u not in self.devices]
        if unknown:
            raise UserError(f"Неизвестное устройство: {', '.join(unknown)}")
        if not udids and self.devices:
            raise UserError("Выберите хотя бы одно устройство.")
        return [self.devices[u] for u in udids]

    async def set(self, udids: list[str] | None, lat: float, lon: float) -> None:
        targets = self.targets(udids)
        if not targets:
            self.pending = (lat, lon)
            return
        await asyncio.gather(*(sp.request(lat, lon) for sp in targets))

    async def clear(self, udids: list[str] | None = None) -> None:
        """Сброс без указания устройств касается всех: это всегда безопасно."""
        if udids is None:
            self.pending = None
            targets = list(self.devices.values())
        else:
            targets = self.targets(udids)
        await asyncio.gather(*(sp.request(None) for sp in targets))

    def state(self) -> dict:
        def one(udid: str, sp: Spoofer) -> dict:
            want = sp.desired
            return {
                **sp.info,
                "udid": udid,
                "connected": sp.connected,
                "location": {"lat": want[0], "lon": want[1]} if want else None,  # что нужно поставить
                "applied": sp.current is not None,  # стоит ли она сейчас на устройстве
                "error": sp.last_error,
            }

        pending = self.pending
        return {
            "devices": [one(u, sp) for u, sp in list(self.devices.items())],
            "pending": {"lat": pending[0], "lon": pending[1]} if pending else None,
        }

    async def close(self) -> None:
        for task in self._keepers:
            task.cancel()
        for sp in list(self.devices.values()):
            with contextlib.suppress(Exception):
                if sp.connected:
                    await sp.clear()
            await sp.close()


# ---------- валидация и presets ----------


def check_coords(lat: float, lon: float) -> None:
    if not (-90 <= lat <= 90):
        raise UserError(f"Широта {lat} вне диапазона -90…90.")
    if not (-180 <= lon <= 180):
        raise UserError(f"Долгота {lon} вне диапазона -180…180.")


def load_presets() -> dict[str, dict]:
    try:
        return json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UserError(f"Нет файла {PRESETS_FILE}.")
    except json.JSONDecodeError as e:
        raise UserError(f"{PRESETS_FILE.name} — некорректный JSON: {e}")


def find_preset(name: str) -> dict:
    presets = load_presets()
    key = name.strip().lower()
    if key in presets:
        return presets[key]
    matches = [k for k in presets if k.startswith(key)]
    if len(matches) == 1:
        return presets[matches[0]]
    raise UserError(f"Нет точки «{name}». Доступны: {', '.join(presets)}.")


# ---------- GPX ----------


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def read_gpx(path: Path) -> list[tuple[float, float]]:
    try:
        root = DefusedET.parse(str(path)).getroot()
    except FileNotFoundError:
        raise UserError(f"Файл {path} не найден.")
    except Exception as e:
        raise UserError(f"Не удалось прочитать GPX {path}: {e}")
    points = []
    for el in root.iter():
        if _local(el.tag) in ("trkpt", "rtept"):
            try:
                points.append((float(el.attrib["lat"]), float(el.attrib["lon"])))
            except (KeyError, ValueError):
                raise UserError(f"В {path.name} есть точка без корректных lat/lon: {el.attrib}")
    if not points:
        raise UserError(f"В {path.name} нет точек маршрута (<trkpt> или <rtept>).")
    for lat, lon in points:
        check_coords(lat, lon)
    return points


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6371008.8
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dphi = p2 - p1
    dl = math.radians(b[1] - a[1])
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def walk(points: list[tuple[float, float]], step_m: float):
    """Идти по ломаной, отдавая точку каждые step_m метров. Первая и последняя точки включены."""
    yield points[0]
    carry = 0.0  # сколько метров уже прошли от последней выданной точки
    for a, b in zip(points, points[1:]):
        seg = haversine_m(a, b)
        if seg == 0:
            continue
        d = step_m - carry
        while d <= seg:
            t = d / seg
            yield (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            d += step_m
        carry = seg - (d - step_m)
    if carry > 0:
        yield points[-1]


# ---------- команды ----------


async def cmd_set(sp: Spoofer, args) -> None:
    check_coords(args.lat, args.lon)
    await sp.set(args.lat, args.lon)
    print(f"Локация: {args.lat}, {args.lon}")
    if persists_after_exit(sp):
        print("Готово. Сброс: spoof.py clear")
        return
    interval = sp.refresh
    print(f"Локация обновляется каждые {interval:g} сек. Ctrl+C — вернуть реальную.")
    try:
        while True:
            await asyncio.sleep(interval)
            try:
                await asyncio.wait_for(sp.set(args.lat, args.lon), timeout=15)
                if interval >= 10:
                    print("Локация обновлена.")
            except Exception as e:
                print(f"Связь с устройством потеряна: {explain(e)}. Переподключаюсь…")
                while True:
                    try:
                        await asyncio.wait_for(sp.reopen(), timeout=20)
                        await asyncio.wait_for(sp.set(args.lat, args.lon), timeout=15)
                        print(f"Локация восстановлена: {args.lat}, {args.lon}")
                        break
                    except Exception as retry_error:
                        print(f"Не удалось переподключиться: {explain(retry_error)}. Повтор через 15 секунд.")
                        await asyncio.sleep(15)
    finally:
        with contextlib.suppress(Exception):
            await sp.clear()
        print("\nРеальная локация возвращена.")


async def cmd_preset(sp: Spoofer, args) -> None:
    p = find_preset(args.name)
    args.lat, args.lon = p["lat"], p["lon"]
    print(p.get("name", args.name))
    await cmd_set(sp, args)


async def cmd_clear(sp: Spoofer, args) -> None:
    await sp.clear()
    print("Реальная локация возвращена.")


async def cmd_route(sp: Spoofer, args) -> None:
    points = read_gpx(Path(args.file))
    if args.speed <= 0:
        raise UserError("--speed должен быть больше 0 (км/ч).")
    mps = args.speed / 3.6
    step = mps * args.interval
    total = sum(haversine_m(a, b) for a, b in zip(points, points[1:]))
    print(f"Маршрут: {len(points)} точек, {total / 1000:.2f} км, скорость {args.speed} км/ч, "
          f"~{total / mps / 60:.1f} мин. Ctrl+C — остановить и вернуть реальную локацию.")
    try:
        while True:
            for lat, lon in walk(points, step):
                await sp.set(lat, lon)
                print(f"\r  {lat:.6f}, {lon:.6f}   ", end="", flush=True)
                await asyncio.sleep(args.interval)
            if not args.loop:
                break
            print("\n  круг пройден, начинаю заново")
        print("\nМаршрут пройден.")
        if not persists_after_exit(sp):
            await hold_then_clear(sp, "Стою в конечной точке. Ctrl+C — вернуть реальную локацию.")
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await sp.clear()
        print("\nОстановлено. Реальная локация возвращена.")


async def cmd_devices(args) -> None:
    found = await find_devices()
    if not found:
        raise await no_device_error()
    for info in await asyncio.gather(*(describe(u, via) for u, via in found.items())):
        print(f"  {device_title(info)}")


async def cmd_wifi_enable(args) -> None:
    """По кабелю включить «подключение по Wi-Fi» (EnableWifiConnections) на iPhone и iPad."""
    cabled = [d.serial for d in await list_devices() if d.connection_type == "USB"]
    if not cabled:
        raise UserError(
            "Для этой команды нужен кабель: подключите iPhone по USB, разблокируйте и нажмите «Доверять», "
            "потом повторите. После включения кабель можно отключить."
        )
    if len(cabled) > 1 or args.device:
        infos = await asyncio.gather(*(describe(u, "USB") for u in cabled))
        cabled = [d["udid"] for d in pick_devices(list(infos), args.device, args.all)]
    for udid in cabled:
        await set_wifi_connections(udid, want=not args.off)
    if args.off:
        return
    print(
        "Дальше:\n"
        f"  1. Запустите туннель с Wi-Fi (если ещё не запущен):\n       {TUNNELD_CMD}\n"
        "  2. Устройство и Mac должны быть в одной Wi-Fi сети, экран разблокирован.\n"
        "  3. Отключите кабель и проверьте: ./spoof.py status\n"
        "Туннель по Wi-Fi поднимается за 10–30 секунд. При первом разе устройство может спросить подтверждение "
        "сопряжения: нажмите «Разрешить»."
    )


async def set_wifi_connections(udid: str, want: bool) -> None:
    print("Подключаюсь по кабелю… (если появится окно «Доверять этому компьютеру?», нажмите «Доверять»)")
    lockdown = await create_using_usbmux(serial=udid, autopair=True, pair_timeout=60)
    try:
        name = await lockdown.get_value(key="DeviceName")
        if await lockdown.get_enable_wifi_connections() != want:
            await lockdown.set_enable_wifi_connections(want)
        now = await lockdown.get_enable_wifi_connections()
    finally:
        await lockdown.close()
    if now != want:
        raise UserError("iPhone не принял настройку. Разблокируйте его и повторите команду.")
    print(f"{name}: подключение по Wi-Fi {'включено' if want else 'выключено'}.")


async def check_device(udid: str, usb: bool) -> tuple[bool, bool]:
    """Проверить одно устройство через usbmux. Возвращает (всё в порядке, iOS 17+)."""
    ok, ios17 = True, True
    print(f"Найдено через usbmux: {udid} ({'USB' if usb else 'Wi-Fi'})")
    lockdown = await create_using_usbmux(serial=udid, autopair=True, pair_timeout=60)
    try:
        ios17 = int(lockdown.product_version.split(".")[0]) >= 17
        print(f"  Имя: {await lockdown.get_value(key='DeviceName')}, {lockdown.product_type}, "
              f"iOS {lockdown.product_version}")
        print("  Доверие (Trust): ок")
        if lockdown.has_developer_mode:
            dm = await lockdown.get_developer_mode_status()
            print(f"  Developer Mode: {'включён' if dm else 'ВЫКЛЮЧЕН'}")
            if not dm:
                ok = False
                print(HINT_DEVMODE)
        if usb:
            wifi = await lockdown.get_enable_wifi_connections()
            print(f"  Подключение по Wi-Fi: {'включено' if wifi else 'выключено (включить: ./spoof.py wifi-enable)'}")
    finally:
        await lockdown.close()
    return ok, ios17


async def check_android() -> bool | None:
    """Проверить Android-устройства. None — их нет; иначе все ли готовы к работе."""
    try:
        droids = await android.list_devices()
    except android.AdbError as e:
        print(f"Android: {e}")
        return None
    if not droids:
        return None
    ok = True
    for d in droids:
        print(f"Android найден: {d['serial']} ({d['via']})")
        problem = android.state_error(d)
        if not problem:
            props = await android.properties(d["serial"])
            print(f"  Имя: {props['name']}, {props['model']}, Android {props['release']}")
            if props["sdk"] < android.MIN_SDK:
                problem = "Нужен Android 12 или новее."
        if problem:
            ok = False
            print(f"  {problem}")
        else:
            print("  Отладка разрешена: ок")
    return ok


async def cmd_status(args) -> None:
    ok = True
    droids = await check_android()
    try:
        devices = await list_devices()
    except Exception as e:
        if droids is None:
            raise UserError(explain(e))
        print(f"iOS: {explain(e).splitlines()[0]}")
        devices = []
    # только Android: проверки туннеля и сети для iPhone не нужны
    if droids is not None and not devices and not (tunneld_running() and any((await get_tunneld_tunnels()).values())):
        print("Всё готово." if droids else "Есть проблемы, см. выше.")
        return
    usb = {d.serial for d in devices if d.connection_type == "USB"}
    serials = list(dict.fromkeys(d.serial for d in sorted(devices, key=lambda d: d.connection_type != "USB")))

    need_tunnel = not serials
    for serial in serials:
        try:
            device_ok, ios17 = await check_device(serial, serial in usb)
        except Exception as e:
            device_ok, ios17 = False, True
            print(f"  {explain(e)}")
        ok = ok and device_ok
        need_tunnel = need_tunnel or ios17
    if not serials:
        print("По usbmux (кабель) iPhone не найден, ищу по сети…")

    if need_tunnel:
        if tunneld_running():
            tunnels = await get_tunneld_tunnels()
            print("  Туннель (tunneld): запущен")
            for udid, t in tunnels.items():
                if t:
                    print(f"    {udid}: туннель по {tunnel_via(t)}")
            if not any(tunnels.values()):
                print("    пока ни одного iPhone в туннеле (по Wi-Fi это занимает 10–30 секунд)")
                ok = ok and bool(serials)
        else:
            ok = False
            print("  Туннель (tunneld): НЕ запущен\n" + HINT_TUNNEL)

    print("Ищу iPhone в сети (Bonjour, ~4 сек)…")
    found, others = await probe_network()
    if found:
        print(f"  Ваши устройства в сети: {', '.join(found)}{others_note(others)}")
    else:
        print(f"  Ваших устройств в сети не видно{others_note(others)} (если работаете по кабелю, это нормально)")
        if not usb:
            ok = False
            print(HINT_NETWORK)
    ok = ok and droids is not False
    print("Всё готово." if ok else "Есть проблемы, см. выше.")


# ---------- карта ----------


def make_handler(fleet: Fleet, loop: asyncio.AbstractEventLoop, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def run(coro, timeout: float = 30):
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise UserError("Телефон не ответил вовремя. Разблокируйте его и повторите.")

    core = sys.modules[__name__]  # этот модуль, даже если он запущен как программа

    def fix(action, udid) -> str:
        if action not in diagnose.FIXES or not (udid is None or isinstance(udid, str)):
            raise UserError("Неизвестное действие.")
        if udid is not None and udid not in fleet.devices and udid not in run(find_devices()):
            raise UserError("Этого телефона сейчас нет.")
        try:
            if action == "tunnel":
                start_tunnel()
                message = "Туннель включён."
            else:
                message = run(diagnose.run_fix(core, fleet, action, udid), 120)
        except Exception as e:
            print(f"Действие «{diagnose.FIXES[action]}» не удалось: {explain(e)}")
            raise UserError(explain(e)) from e
        print(f"Действие «{diagnose.FIXES[action]}»: {message}")
        return message

    def tunnel_state() -> dict:
        return {"running": tunneld_running(), "can_start": tunnel.can_start()}

    def start_tunnel() -> dict:
        if not tunneld_running():
            tunnel.start_elevated()
            for _ in range(20):  # службе нужно несколько секунд, чтобы начать отвечать
                if tunneld_running():
                    break
                time.sleep(0.5)
            else:
                raise tunnel.TunnelError("Туннель запущен, но не отвечает. Попробуйте ещё раз через минуту.")
        return tunnel_state()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode())

        def _host_ok(self) -> bool:
            # защита от DNS rebinding: принимаем только наш адрес
            return self.headers.get("Host", "") in allowed_hosts

        def do_GET(self):
            if not self._host_ok():
                return self._json(403, {"error": "forbidden"})
            if self.path in ("/", "/index.html"):
                try:
                    return self._send(200, MAP_FILE.read_bytes(), "text/html; charset=utf-8")
                except FileNotFoundError:
                    return self._json(500, {"error": "map.html не найден"})
            if self.path == "/api/state":
                return self._json(200, {**fleet.state(), "tunnel": tunnel_state(), "presets": load_presets()})
            self._json(404, {"error": "not found"})

        def do_POST(self):
            # JSON-only + проверка Origin: чужие сайты не смогут дёргать этот API из браузера
            origin = self.headers.get("Origin")
            if (
                not self._host_ok()
                or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json"
                or (origin and origin.removeprefix("http://") not in allowed_hosts)
            ):
                return self._json(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/tunnel":
                    return self._json(200, {"ok": True, "tunnel": start_tunnel()})
                if self.path == "/api/search":
                    return self._json(200, {"results": geo.search(data.get("q", ""), data.get("view"))})
                if self.path == "/api/check":
                    return self._json(200, run(diagnose.check(core, fleet), 60))
                if self.path == "/api/fix":
                    return self._json(200, {"message": fix(data.get("action"), data.get("udid"))})
                if self.path == "/api/report":
                    checks = run(diagnose.check(core, fleet), 60)
                    return self._json(200, {"text": journal.report(checks, diagnose.VERSION)})
                devices = data.get("devices")
                if devices is not None and not (isinstance(devices, list) and all(isinstance(d, str) for d in devices)):
                    return self._json(400, {"error": "devices должен быть списком UDID."})
                if self.path == "/api/set":
                    lat, lon = float(data["lat"]), float(data["lon"])
                    check_coords(lat, lon)
                    run(fleet.set(devices, lat, lon))
                    return self._json(200, {"ok": True, **fleet.state()})
                if self.path == "/api/clear":
                    run(fleet.clear(devices))
                    return self._json(200, {"ok": True, **fleet.state()})
                return self._json(404, {"error": "not found"})
            except (KeyError, ValueError, TypeError, AttributeError) as e:
                if self.path == "/api/set":
                    return self._json(400, {"error": "Нужны числа lat и lon."})
                return self._json(400, {"error": f"Не получилось разобрать запрос: {e}"})
            except (UserError, tunnel.TunnelError, geo.SearchError) as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": explain(e)})

    return Handler


async def serve_map(device: list[str] | None, port: int, wait, on_ready=None) -> None:
    """Сервер интерфейса. Работает, пока не завершится wait(); затем снимает подмену с устройств.
    port=0 — любой свободный порт. on_ready(url) вызывается, как только страница доступна."""
    if not MAP_FILE.exists():
        raise UserError(f"Нет файла {MAP_FILE.name}.")
    loop = asyncio.get_running_loop()
    fleet = Fleet(device)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    except OSError as e:
        raise UserError(f"Порт {port} занят ({e}). Укажите другой: serve --port 8766")
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(fleet, loop, port)  # обработчику нужен настоящий порт
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    watcher = None
    try:
        if on_ready:
            on_ready(f"http://127.0.0.1:{port}/")
        await fleet.scan()
        if not fleet.devices:
            print("Устройств пока нет. Карта запущена и подключит их, как только они появятся.")
        watcher = asyncio.create_task(fleet.watch())
        await wait()
    finally:
        if watcher is not None:
            watcher.cancel()
        httpd.shutdown()
        httpd.server_close()
        await fleet.close()
        print("\nРеальная локация возвращена.")


async def cmd_serve(args) -> None:
    journal.install()
    opened: list[str] = []

    def ready(url: str) -> None:
        opened.append(url)
        if not args.no_open:
            webbrowser.open(url)

    async def wait() -> None:
        await hold(
            f"Карта: {opened[0]}\nКлик по карте ставит локацию выбранным устройствам. При обрыве связи точка "
            "восстановится сама. Ctrl+C — вернуть реальную и выйти."
        )

    await serve_map(args.device, args.port, wait, ready)


# ---------- main ----------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: параметры работают и до, и после команды; значения по умолчанию задаёт parse_args
    common.add_argument("-d", "--device", "--udid", action="append", dest="device", metavar="ИМЯ|UDID",
                        default=argparse.SUPPRESS, help="какое устройство (можно повторять)")
    common.add_argument("--all", action="store_true", default=argparse.SUPPRESS, help="все устройства сразу")
    common.add_argument("--debug", action="store_true", default=argparse.SUPPRESS,
                        help="показывать полный traceback при ошибках")

    p = argparse.ArgumentParser(description="Подмена GPS на iPhone, iPad и Android", parents=[common])
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("set", parents=[common], help="поставить локацию")
    s.add_argument("lat", type=float)
    s.add_argument("lon", type=float)

    s = sub.add_parser("preset", parents=[common], help="быстрая точка из presets.json")
    s.add_argument("name", nargs="?", help="название (Алматы, Астана, Москва, Стамбул, Дубай)")
    s.add_argument("--list", action="store_true", help="показать все точки")

    s = sub.add_parser("route", parents=[common], help="проиграть маршрут из GPX")
    s.add_argument("file")
    s.add_argument("--speed", type=float, default=5.0, help="скорость, км/ч (по умолчанию 5 — пешком)")
    s.add_argument("--interval", type=float, default=1.0, help="период обновления, сек (по умолчанию 1)")
    s.add_argument("--loop", action="store_true", help="повторять маршрут по кругу")

    sub.add_parser("devices", parents=[common], help="список подключённых устройств")
    sub.add_parser("clear", parents=[common], help="вернуть реальную локацию")
    sub.add_parser("status", parents=[common], help="проверить iPhone, Developer Mode, туннель и сеть")

    s = sub.add_parser("wifi-enable", parents=[common], help="по кабелю включить подключение к iPhone по Wi-Fi")
    s.add_argument("--off", action="store_true", help="наоборот, выключить")

    s = sub.add_parser("serve", parents=[common], help="страница с картой: клик = поставить локацию")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true", help="не открывать браузер")
    return p


async def run(args) -> None:
    if args.cmd == "status":
        return await cmd_status(args)
    if args.cmd == "wifi-enable":
        return await cmd_wifi_enable(args)
    if args.cmd == "devices":
        return await cmd_devices(args)
    if args.cmd == "preset":
        if args.list or not args.name:
            for key, p in load_presets().items():
                print(f"  {key:<10} {p['lat']:.4f}, {p['lon']:.4f}")
            return
        # проверим название до подключения к телефону
        find_preset(args.name)
    if args.cmd == "route":
        read_gpx(Path(args.file))
    if args.cmd == "set":
        check_coords(args.lat, args.lon)

    if args.cmd == "serve":
        return await cmd_serve(args)

    handler = {"set": cmd_set, "preset": cmd_preset, "clear": cmd_clear, "route": cmd_route}[args.cmd]
    udids = await select_udids(args.device, args.all)
    if len(udids) == 1:
        async with make_spoofer(udids[0]) as sp:
            await handler(sp, args)
        return
    group = Group([make_spoofer(u) for u in udids])
    try:
        await group.open()
        await handler(group, args)
    finally:
        await group.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    defaults = argparse.Namespace(device=None, all=False, debug=False)
    return build_parser().parse_args(argv, defaults)


def main() -> int:
    args = parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nОстановлено.")
    except Exception as e:
        if args.debug:
            raise
        print(f"Ошибка: {explain(e)}", file=sys.stderr)
        if not isinstance(e, UserError):
            print("(подробности: добавьте --debug)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
