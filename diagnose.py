"""«Почему не работает»: проверка по пунктам и действия, которые это чинят.

Проверка только читает состояние: окон на телефоне не вызывает и локацию не меняет.
Всё, что что-то делает с телефоном, запускается отдельно (run_fix) по кнопке пользователя.
Функции получают модуль spoof параметром core, чтобы не импортировать его второй раз.
"""

import asyncio
import contextlib

from pymobiledevice3 import exceptions as pmd_exc
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.usbmux import list_devices

import android

VERSION = "0.1.0"
TIMEOUT = 8  # секунд на один вопрос телефону

OK, WARN, FAIL = "ok", "warn", "fail"

# действия, которые умеет run_fix, и подписи на кнопках
FIXES = {
    "tunnel": "Включить туннель",
    "reconnect": "Переподключить",
    "pair": "Запросить «Доверять»",
    "devmode": "Показать «Режим разработчика»",
    "mount": "Подготовить iPhone",
    "wifi": "Включить связь по Wi-Fi",
}

STEPS_FIND = [
    "Возьмите кабель, который передаёт данные, а не только заряжает.",
    "Разблокируйте телефон.",
    "Без кабеля: компьютер и телефон должны быть в одной сети, не гостевой и без VPN.",
    "iPhone на Windows: установите приложение «Apple Devices» или iTunes.",
    "Android: включите «Отладку по USB» в разделе «Для разработчиков».",
]
STEPS_TRUST = ["Подключите iPhone кабелем и разблокируйте.", "Нажмите «Доверять» и введите код-пароль."]
STEPS_DEVMODE = [
    "Откройте Настройки → Конфиденциальность и безопасность → Режим разработчика.",
    "Включите, перезагрузите iPhone и подтвердите включение.",
    "Пункта нет: нажмите кнопку ниже и откройте настройки заново.",
]
STEPS_OFFLINE = [
    "Подключите телефон к той же Wi-Fi сети, что и компьютер (не гостевой, без VPN).",
    "Разблокируйте телефон.",
    "Или подключите его кабелем.",
    "Когда связь вернётся, точка восстановится сама.",
]
STEPS_TUNNEL_DEVICE = [
    "Разблокируйте iPhone и подождите 10–30 секунд.",
    "Если подключён кабелем, отключите и подключите снова.",
]


def item(title: str, status: str, detail: str = "", steps: list[str] | None = None, fixes: tuple = ()) -> dict:
    return {
        "title": title, "status": status, "detail": detail,
        "steps": list(steps or []) if status != OK else [],
        "fixes": [{"id": f, "label": FIXES[f]} for f in fixes] if status != OK else [],
    }


async def _ask(awaitable):
    return await asyncio.wait_for(awaitable, TIMEOUT)


def _reason(core, error: BaseException) -> str:
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
        return "Телефон не отвечает. Разблокируйте его."
    return core.explain(error).splitlines()[0]


async def _computer(core, found: dict, has_devices: bool, tunnel_on: bool) -> list[dict]:
    items = []
    apple = [u for u in found if not u.startswith(android.PREFIX)]
    only_android = has_devices and not apple
    if tunnel_on:
        items.append(item("Туннель для iPhone и iPad", OK, "Включён."))
    elif only_android:
        items.append(item("Туннель для iPhone и iPad", OK, "Для Android не нужен."))
    else:
        fixes = ("tunnel",) if core.tunnel.can_start() else ()
        items.append(item(
            "Туннель для iPhone и iPad", FAIL, "Выключен. Без него iOS 17 и новее не управляется.",
            ["Включите туннель: компьютер спросит пароль администратора."], fixes,
        ))
    if android.find_adb():
        items.append(item("adb для Android", OK, "Установлен."))
    else:
        items.append(item(
            "adb для Android", WARN, "Не найден. Нужен только для Android-телефонов.",
            ["macOS: brew install android-platform-tools", "Windows: winget install Google.PlatformTools"],
        ))
    if not has_devices:
        items.append(item("Телефоны", FAIL, "Ни одного телефона не видно.", STEPS_FIND, ("reconnect",)))
    return items


def _service(spoofer, failed_above: bool = False) -> dict:
    """Работает ли сама подмена: по состоянию соединения программы."""
    if spoofer is not None and spoofer.connected:
        return item("Подмена локации", OK, "Служба на телефоне отвечает.")
    detail = (spoofer.last_error.splitlines()[0] if spoofer and spoofer.last_error else "Соединение не открыто.")
    android_device = spoofer is not None and str(spoofer.info.get("udid", "")).startswith(android.PREFIX)
    steps = ["Исправьте красные пункты выше и переподключитесь." if failed_above
             else "Подождите 10–30 секунд: программа переподключается сама."]
    if android_device:
        return item("Подмена локации", FAIL, detail, steps, ("reconnect",))
    steps.append("Не помогло: «Подготовить iPhone» скачает из интернета образ разработчика Apple "
                 "и подтвердит его на серверах Apple.")
    return item("Подмена локации", FAIL, detail, steps, ("reconnect", "mount"))


def _offline(detail: str) -> list[dict]:
    """Телефон пропал из сети: одна понятная причина вместо пунктов, которые сейчас не проверить."""
    return [
        item("Связь с телефоном", FAIL, detail, STEPS_OFFLINE, ("reconnect",)),
        item("Подмена локации", WARN, "Вернётся сама, когда восстановится связь."),
    ]


async def _apple(core, udid: str, via: str | None, usb: set, tunnels: dict, tunnel_on: bool, spoofer) -> list[dict]:
    connected = spoofer is not None and spoofer.connected
    in_tunnel = bool(tunnels.get(udid))
    version, developer_mode, wifi = None, None, None
    # туннель какое-то время помнит ушедший телефон, поэтому без кабеля проверяем, отвечает ли он
    if tunnel_on and udid not in usb and not connected:
        if via is None:
            return _offline("Сейчас его не видно ни по кабелю, ни по сети.")
        if in_tunnel:
            try:
                rsd = await _ask(core.get_tunneld_device_by_udid(udid))
                if rsd is None:
                    raise ConnectionError
                version = rsd.product_version
                with contextlib.suppress(Exception):
                    if rsd.lockdown is not None:
                        developer_mode = bool(await _ask(rsd.lockdown.get_developer_mode_status()))
                with contextlib.suppress(Exception):
                    await rsd.close()
            except Exception:
                return _offline("Туннель его помнит, но телефон не отвечает по сети.")

    items = []
    if via is None:
        items.append(item("Телефон найден", FAIL, "Сейчас его не видно.", STEPS_FIND, ("reconnect",)))
    else:
        items.append(item("Телефон найден", OK, f"Связь по {via}."))

    if udid in usb:
        try:
            lockdown = await _ask(create_using_usbmux(serial=udid, autopair=False))
        except Exception as e:
            items.append(item("Доверие компьютеру", WARN, _reason(core, e), STEPS_TRUST, ("pair",)))
        else:
            try:
                version = lockdown.product_version
                if not lockdown.paired:
                    items.append(item("Доверие компьютеру", FAIL, "Телефон не доверяет этому компьютеру.",
                                      STEPS_TRUST, ("pair",)))
                else:
                    items.append(item("Доверие компьютеру", OK, "Нажато «Доверять»."))
                    with contextlib.suppress(Exception):
                        if lockdown.has_developer_mode:
                            developer_mode = bool(await _ask(lockdown.get_developer_mode_status()))
                        else:
                            developer_mode = True  # старая iOS: режима разработчика нет
                    with contextlib.suppress(Exception):
                        wifi = bool(await _ask(lockdown.get_enable_wifi_connections()))
            finally:
                with contextlib.suppress(Exception):
                    await lockdown.close()
    elif in_tunnel:
        items.append(item("Доверие компьютеру", OK, "Есть: туннель открывается только доверенному компьютеру."))

    if in_tunnel and (developer_mode is None or version is None):
        with contextlib.suppress(Exception):
            rsd = await _ask(core.get_tunneld_device_by_udid(udid))
            if rsd is not None:
                try:
                    version = version or rsd.product_version
                    if developer_mode is None and rsd.lockdown is not None:
                        developer_mode = bool(await _ask(rsd.lockdown.get_developer_mode_status()))
                finally:
                    await rsd.close()

    if developer_mode is None and spoofer is not None and spoofer.connected:
        developer_mode = True  # служба подмены работает только при включённом режиме
    if developer_mode is False:
        items.append(item("Режим разработчика", FAIL, "Выключен.", STEPS_DEVMODE, ("devmode",)))
    elif developer_mode:
        items.append(item("Режим разработчика", OK, "Включён."))
    elif via is not None:
        items.append(item("Режим разработчика", WARN, "Не удалось проверить: разблокируйте телефон.",
                          STEPS_DEVMODE, ("devmode",)))

    old_ios = bool(version) and version.split(".")[0].isdigit() and int(version.split(".")[0]) < 17
    if not old_ios and tunnel_on:
        if in_tunnel:
            items.append(item("Телефон в туннеле", OK, "Туннель его видит."))
        else:
            items.append(item("Телефон в туннеле", FAIL, "Туннель включён, но этот телефон в нём не появился.",
                              STEPS_TUNNEL_DEVICE, ("reconnect",)))

    items.append(_service(spoofer, any(i["status"] == FAIL for i in items)))
    if wifi is False:
        items.append(item("Работа без кабеля", WARN, "Связь по Wi-Fi выключена. Нужна, только чтобы убрать кабель.",
                          ["Включается один раз, пока телефон подключён кабелем."], ("wifi",)))
    elif wifi:
        items.append(item("Работа без кабеля", OK, "Связь по Wi-Fi включена."))
    return items


async def _android(core, udid: str, spoofer) -> list[dict]:
    serial = udid.removeprefix(android.PREFIX)
    try:
        device = await _ask(android.find_device(serial))
    except Exception as e:
        return [item("Телефон найден", FAIL, _reason(core, e), STEPS_FIND, ("reconnect",))]
    if problem := android.state_error(device):
        return [item("Отладка разрешена", FAIL, problem.splitlines()[0],
                     ["Разблокируйте телефон и нажмите «Разрешить» в окне отладки.", android.HINT_SETUP],
                     ("reconnect",))]
    items = [item("Отладка разрешена", OK, f"Связь по {device['via']}.")]
    try:
        props = await _ask(android.properties(serial))
    except Exception as e:
        items.append(item("Версия Android", WARN, _reason(core, e)))
    else:
        new_enough = props["sdk"] >= android.MIN_SDK
        items.append(item("Версия Android", OK if new_enough else FAIL, f"Android {props['release']}."
                          + ("" if new_enough else " Нужен 12 или новее.")))
    items.append(_service(spoofer, any(i["status"] == FAIL for i in items)))
    return items


async def check(core, fleet) -> dict:
    """Все пункты проверки: компьютер и каждый известный или найденный телефон."""
    found = {}
    with contextlib.suppress(Exception):
        found = await asyncio.wait_for(core.find_devices(), 15)
    tunnel_on = await asyncio.to_thread(core.tunneld_running)
    tunnels = {}
    if tunnel_on:
        with contextlib.suppress(Exception):
            tunnels = await _ask(core.get_tunneld_tunnels())
    usb = set()
    with contextlib.suppress(Exception):
        usb = {d.serial for d in await _ask(list_devices()) if d.connection_type == "USB"}

    udids = list(dict.fromkeys([*fleet.devices, *found]))
    groups = [{"udid": None, "title": "Компьютер",
               "items": await _computer(core, found, bool(udids), tunnel_on)}]
    for number, udid in enumerate(udids, 1):
        spoofer = fleet.devices.get(udid)
        title = (spoofer.info.get("name") if spoofer else None) or f"Телефон {number}"
        try:
            if udid.startswith(android.PREFIX):
                items = await _android(core, udid, spoofer)
            else:
                items = await _apple(core, udid, found.get(udid), usb, tunnels, tunnel_on, spoofer)
        except Exception as e:  # сбой одной проверки не должен прятать остальные
            items = [item("Проверка", FAIL, _reason(core, e), fixes=("reconnect",))]
        groups.append({"udid": udid, "title": title, "items": items})
    statuses = [i["status"] for g in groups for i in g["items"]]
    return {"groups": groups, "failed": statuses.count(FAIL), "warnings": statuses.count(WARN)}


# ---------- действия ----------


@contextlib.asynccontextmanager
async def _provider(core, udid: str):
    """Соединение с iPhone: через туннель, а если его там нет — по кабелю."""
    connection = None
    with contextlib.suppress(Exception):
        if await asyncio.to_thread(core.tunneld_running):
            connection = await _ask(core.get_tunneld_device_by_udid(udid))
    if connection is None:
        connection = await _ask(create_using_usbmux(serial=udid, autopair=False))
    try:
        yield connection
    finally:
        with contextlib.suppress(Exception):
            await connection.close()


async def run_fix(core, fleet, action: str, udid: str | None) -> str:
    """Выполнить действие из FIXES (кроме «tunnel»: его запускает сам сервер). Возвращает, что сделано."""
    if action == "reconnect":
        spoofer = fleet.devices.get(udid) if udid else None
        if spoofer is None:
            await fleet.scan()
            return "Поискал телефоны заново."
        await spoofer.reconnect()
        if not spoofer.connected:
            raise core.UserError(spoofer.last_error or "Не получилось подключиться.")
        return "Переподключил."

    if udid is None or udid.startswith(android.PREFIX):
        raise core.UserError("Это действие только для iPhone и iPad.")

    if action == "pair":
        try:
            lockdown = await create_using_usbmux(serial=udid, autopair=True, pair_timeout=45)
        except pmd_exc.NoDeviceConnectedError as e:
            raise core.UserError("Для этого нужен кабель: подключите iPhone и повторите.") from e
        await lockdown.close()
        return "Готово: iPhone доверяет этому компьютеру."
    if action == "wifi":
        await core.set_wifi_connections(udid, want=True)
        return "Связь по Wi-Fi включена. Кабель можно отключить."
    if action == "devmode":
        from pymobiledevice3.services.amfi import AmfiService

        async with _provider(core, udid) as connection:
            await AmfiService(connection).reveal_developer_mode_option_in_ui()
        return ("Пункт появился: Настройки → Конфиденциальность и безопасность → Режим разработчика. "
                "Включите его там сами.")
    if action == "mount":
        from pymobiledevice3.services.mobile_image_mounter import auto_mount

        done = "Образ разработчика установлен на iPhone."
        async with _provider(core, udid) as connection:
            try:
                await auto_mount(connection)
            except pmd_exc.AlreadyMountedError:
                done = "Образ разработчика уже установлен."
        if spoofer := fleet.devices.get(udid):
            await spoofer.reconnect()
        return done
    raise core.UserError("Неизвестное действие.")
