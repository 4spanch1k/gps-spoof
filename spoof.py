#!/usr/bin/env python3
"""Подмена GPS на iPhone через pymobiledevice3.

    spoof.py set <lat> <lon>        поставить локацию
    spoof.py preset <название>      быстрая точка из presets.json (--list: показать все)
    spoof.py route <файл.gpx>       проиграть маршрут из GPX (--speed км/ч)
    spoof.py clear                  вернуть реальную локацию
    spoof.py status                 проверить iPhone, Developer Mode, туннель и сеть
    spoof.py wifi-enable            по кабелю включить подключение по Wi-Fi (один раз)
    spoof.py serve                  локальная страница с картой (клик = поставить локацию)

На iOS 17+ локация держится, пока работает процесс (set/preset/route/serve).
Ctrl+C — вернуть реальную локацию и выйти.
"""

import os
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"

# Запуск без активации окружения: перезапускаемся в .venv, если он рядом.
if __name__ == "__main__" and (VENV / "bin" / "python").exists() and Path(sys.prefix).resolve() != VENV.resolve():
    os.execv(str(VENV / "bin" / "python"), [str(VENV / "bin" / "python"), *sys.argv])

import argparse
import asyncio
import contextlib
import json
import math
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
        f"Установите: python3 -m venv .venv && .venv/bin/pip install pymobiledevice3"
    )

PRESETS_FILE = HERE / "presets.json"
MAP_FILE = HERE / "map.html"
PMD3 = shlex.quote(str(Path(sys.executable).parent / "pymobiledevice3"))
TUNNELD_URL = "http://{}:{}".format(*TUNNELD_DEFAULT_ADDRESS)
TUNNELD_CMD = f"sudo {PMD3} remote tunneld --wifi"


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
    "Для iOS 17+ нужен туннель. Откройте ОТДЕЛЬНОЕ окно терминала и запустите (нужен пароль Mac):\n"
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
    if isinstance(e, UserError):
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
        return "Соединение с iPhone оборвалось (отключили кабель или телефон заблокировался?). Повторите команду."
    return f"{type(e).__name__}: {e}"


# ---------- туннель ----------


def tunneld_running() -> bool:
    try:
        with urllib.request.urlopen(TUNNELD_URL, timeout=2) as r:
            json.load(r)
        return True
    except Exception:
        return False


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
            f"Запустите в отдельном окне терминала (нужен пароль Mac):\n    {TUNNELD_CMD}\n"
            "Подождите 10–20 секунд и повторите команду."
        )
    return UserError(f"Ваш iPhone не найден ни по кабелю, ни по сети{others_note(others)}.\n" + HINT_NETWORK)


# ---------- подключение к iPhone ----------


class Spoofer:
    """Держит соединение с iPhone и умеет ставить/сбрасывать локацию."""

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

    async def open(self) -> None:
        stack = contextlib.AsyncExitStack()
        try:
            await self._open(stack)
        except BaseException:
            await stack.aclose()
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
        rsd = await get_tunneld_device_by_udid(udid)
        if rsd is None:
            return False
        stack.push_async_callback(rsd.close)
        name = "iPhone"
        if rsd.lockdown is not None:
            with contextlib.suppress(Exception):
                name = await rsd.lockdown.get_value(key="DeviceName")
            try:
                dev_mode_off = rsd.lockdown.has_developer_mode and not await rsd.lockdown.get_developer_mode_status()
            except Exception:
                dev_mode_off = False  # не смогли спросить: пусть решает сам DVT-сервис
            if dev_mode_off:
                raise pmd_exc.DeveloperModeIsNotEnabledError()
        via = "USB" if "USB" in tunnels[udid][0].get("interface", "") else "Wi-Fi"
        self.info = {"name": name, "udid": udid, "ios": rsd.product_version, "via": via}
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
        self.info = {"name": name, "udid": lockdown.udid, "ios": version, "via": via}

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
            with contextlib.suppress(Exception):
                await stack.aclose()

    async def reopen(self) -> None:
        await self.close()
        await self.open()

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
                    if not await self._device_in_tunnel():
                        raise UserError("iPhone не на связи: его нет в туннеле. Разблокируйте телефон и подождите.")
                    await self.open()
                if self.desired is not None:
                    await self._sim.set(*self.desired)
                    self.current = self.desired
                else:
                    await self._sim.clear()
                    self.current = None
                self.last_error = ""
                return
            except Exception as e:
                self.last_error = explain(e)
                await self.close()

    async def _device_in_tunnel(self) -> bool:
        if not await asyncio.to_thread(tunneld_running):
            return False
        try:
            tunnels = await get_tunneld_tunnels()
        except Exception:
            return False
        return any(t and (not self.wanted_udid or u == self.wanted_udid) for u, t in tunnels.items())

    async def keep_alive(self, interval: float = 3.0) -> None:
        """Следить за связью: заметить обрыв, дождаться возвращения iPhone и поставить точку заново."""
        if persists_after_exit(self):
            return  # iOS < 17: подмена живёт без соединения
        beat = 0
        while True:
            await asyncio.sleep(interval)
            try:
                async with self._lock:
                    if self.connected:
                        if not await self._device_in_tunnel():
                            print("\nСвязь с iPhone потеряна (туннель оборвался). Жду, пока он вернётся…")
                            await self.close()
                            continue
                        beat += 1
                        if self.desired is not None and beat % 3 == 0:
                            was = self.current
                            await self._sync()  # повтор той же точки = проверка, что соединение живо
                            if was is not None and self.current is None:
                                print("\nСвязь с iPhone потеряна. Жду, пока он вернётся…")
                    elif await self._device_in_tunnel():
                        await self._sync()
                        if self.connected and self.desired is not None and self.current is not None:
                            print(f"\niPhone снова на связи, точка {self.desired[0]:.6f}, {self.desired[1]:.6f} поставлена.")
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


def persists_after_exit(sp: Spoofer) -> bool:
    return isinstance(sp._sim, DtSimulateLocation)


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
    print("Локация обновляется каждые 15 секунд. Ctrl+C — вернуть реальную.")
    try:
        while True:
            await asyncio.sleep(15)
            try:
                await asyncio.wait_for(sp.set(args.lat, args.lon), timeout=15)
                print("Локация обновлена.")
            except Exception as e:
                print(f"Связь с iPhone потеряна: {explain(e)}. Переподключаюсь…")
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


async def cmd_wifi_enable(args) -> None:
    """По кабелю включить «подключение по Wi-Fi» (EnableWifiConnections) на iPhone."""
    devices = [
        d for d in await list_devices()
        if d.connection_type == "USB" and (not args.udid or d.serial == args.udid)
    ]
    if not devices:
        raise UserError(
            "Для этой команды нужен кабель: подключите iPhone по USB, разблокируйте и нажмите «Доверять», "
            "потом повторите. После включения кабель можно отключить."
        )
    print("Подключаюсь к iPhone по кабелю… (если появится окно «Доверять этому компьютеру?», нажмите «Доверять»)")
    lockdown = await create_using_usbmux(serial=devices[0].serial, autopair=True, pair_timeout=60)
    want = not args.off
    try:
        name = await lockdown.get_value(key="DeviceName")
        if await lockdown.get_enable_wifi_connections() != want:
            await lockdown.set_enable_wifi_connections(want)
        now = await lockdown.get_enable_wifi_connections()
    finally:
        await lockdown.close()
    if now != want:
        raise UserError("iPhone не принял настройку. Разблокируйте его и повторите команду.")
    if not want:
        print(f"{name}: подключение по Wi-Fi выключено.")
        return
    print(f"{name}: подключение по Wi-Fi включено.")
    print(
        "Дальше:\n"
        f"  1. Запустите туннель с Wi-Fi (если ещё не запущен):\n       {TUNNELD_CMD}\n"
        "  2. iPhone и Mac должны быть в одной Wi-Fi сети, iPhone разблокирован.\n"
        "  3. Отключите кабель и проверьте: ./spoof.py status\n"
        "Туннель по Wi-Fi поднимается за 10–30 секунд. При первом разе iPhone может спросить подтверждение "
        "сопряжения: нажмите «Разрешить»."
    )


async def cmd_status(args) -> None:
    ok = True
    try:
        devices = await list_devices()
    except Exception as e:
        raise UserError(explain(e))
    usb = [d for d in devices if d.connection_type == "USB"]
    net = [d for d in devices if d.connection_type != "USB"]

    ios17 = True
    if usb or net:
        d = (usb or net)[0]
        print(f"iPhone найден через usbmux: {d.serial} ({'USB' if usb else 'Wi-Fi'})")
        lockdown = await create_using_usbmux(serial=d.serial, autopair=True, pair_timeout=60)
        try:
            ios17 = int(lockdown.product_version.split(".")[0]) >= 17
            print(f"  Имя: {await lockdown.get_value(key='DeviceName')}, iOS {lockdown.product_version}")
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
    else:
        print("По usbmux (кабель) iPhone не найден, ищу по сети…")

    if ios17:
        if tunneld_running():
            tunnels = await get_tunneld_tunnels()
            print("  Туннель (tunneld): запущен")
            for udid, t in tunnels.items():
                if t:
                    via = "USB" if "USB" in t[0].get("interface", "") else "Wi-Fi"
                    print(f"    iPhone {udid}: туннель по {via}")
            if not any(tunnels.values()):
                print("    пока ни одного iPhone в туннеле (по Wi-Fi это занимает 10–30 секунд)")
                ok = ok and bool(usb or net)
        else:
            ok = False
            print("  Туннель (tunneld): НЕ запущен\n" + HINT_TUNNEL)

    print("Ищу iPhone в сети (Bonjour, ~4 сек)…")
    found, others = await probe_network(args.udid)
    if found:
        print(f"  Ваш iPhone виден в сети: {', '.join(found)}{others_note(others)}")
    else:
        print(f"  Ваш iPhone в сети не виден{others_note(others)} (если работаете по кабелю, это нормально)")
        if not usb:
            ok = False
            print(HINT_NETWORK)
    print("Всё готово." if ok else "Есть проблемы, см. выше.")


# ---------- карта ----------


def make_handler(sp: Spoofer, loop: asyncio.AbstractEventLoop, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=30)

    def state() -> dict:
        want, cur = sp.desired, sp.current
        return {
            "device": sp.info,
            "connected": sp.connected,
            "location": {"lat": want[0], "lon": want[1]} if want else None,  # что нужно поставить
            "applied": cur is not None,  # стоит ли она сейчас на iPhone
            "error": sp.last_error,
        }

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
                return self._json(200, {**state(), "presets": load_presets()})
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
                if self.path == "/api/set":
                    lat, lon = float(data["lat"]), float(data["lon"])
                    check_coords(lat, lon)
                    run(sp.request(lat, lon))
                    return self._json(200, {"ok": True, **state()})
                if self.path == "/api/clear":
                    run(sp.request(None))
                    return self._json(200, {"ok": True, **state()})
                return self._json(404, {"error": "not found"})
            except (KeyError, ValueError, TypeError):
                return self._json(400, {"error": "Нужны числа lat и lon."})
            except UserError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(500, {"error": explain(e)})

    return Handler


async def cmd_serve(sp: Spoofer, args) -> None:
    if not MAP_FILE.exists():
        raise UserError(f"Нет файла {MAP_FILE.name}.")
    loop = asyncio.get_running_loop()
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(sp, loop, args.port))
    except OSError as e:
        raise UserError(f"Порт {args.port} занят ({e}). Укажите другой: serve --port 8766")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{args.port}/"
    if not args.no_open:
        webbrowser.open(url)
    keeper = asyncio.create_task(sp.keep_alive())
    try:
        await hold_then_clear(
            sp,
            f"Карта: {url}\nКлик по карте ставит локацию. При обрыве связи точка восстановится сама. "
            "Ctrl+C — вернуть реальную и выйти.",
        )
    finally:
        keeper.cancel()
        httpd.shutdown()


# ---------- main ----------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--udid", help="UDID iPhone, если подключено несколько устройств")
    common.add_argument("--debug", action="store_true", help="показывать полный traceback при ошибках")

    p = argparse.ArgumentParser(description="Подмена GPS на iPhone", parents=[common])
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
        # Карта запускается, даже если iPhone сейчас не на связи: точка поставится, когда он вернётся.
        sp = Spoofer(args.udid)
        try:
            await sp.open()
        except Exception as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            sp.last_error = explain(e)
            print(f"iPhone пока не на связи: {sp.last_error.splitlines()[0]}\n"
                  "Карта всё равно запущена и подключится к нему, как только он появится в туннеле.")
        try:
            await cmd_serve(sp, args)
        finally:
            await sp.close()
        return

    async with Spoofer(args.udid) as sp:
        handler = {
            "set": cmd_set, "preset": cmd_preset, "clear": cmd_clear,
            "route": cmd_route, "serve": cmd_serve,
        }[args.cmd]
        await handler(sp, args)


def main() -> int:
    args = build_parser().parse_args()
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
