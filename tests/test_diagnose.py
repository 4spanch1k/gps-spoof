"""Тесты проверки «почему не работает», действий-починок, журнала и отчёта. Телефоны подставные."""

import asyncio
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import android  # noqa: E402
import app  # noqa: E402
import diagnose  # noqa: E402
import journal  # noqa: E402
import spoof  # noqa: E402

UDID = "00000000-0123456789ABCDEF"
NAME = "Телефон Тестовый"


class FakeLockdown:
    def __init__(self, paired=True, developer_mode=True, wifi=True, version="26.1"):
        self.paired, self.developer_mode, self.wifi = paired, developer_mode, wifi
        self.product_version = version
        self.has_developer_mode = True
        self.closed = False

    async def get_developer_mode_status(self):
        return self.developer_mode

    async def get_enable_wifi_connections(self):
        return self.wifi

    async def close(self):
        self.closed = True


def spoofer(udid=UDID, connected=True, error=""):
    return SimpleNamespace(info={"udid": udid, "name": NAME}, connected=connected, last_error=error,
                           reconnect=mock.AsyncMock())


def statuses(result, group=1):
    return {i["title"]: (i["status"], [f["id"] for f in i["fixes"]]) for i in result["groups"][group]["items"]}


class Checks(unittest.IsolatedAsyncioTestCase):
    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def setUp(self):
        self.found, self.tunnels, self.usb, self.lockdown = {UDID: "USB"}, {UDID: [{}]}, [UDID], FakeLockdown()
        self.pair_calls = []

        async def find_devices():
            return self.found

        async def tunnels():
            return self.tunnels

        async def usb():
            return [SimpleNamespace(serial=u, connection_type="USB") for u in self.usb]

        async def lockdown(serial, autopair, **kwargs):
            self.pair_calls.append(autopair)
            return self.lockdown

        self.patch(spoof, "find_devices", find_devices)
        self.patch(spoof, "tunneld_running", lambda: self.tunnels is not None)
        self.patch(spoof, "get_tunneld_tunnels", tunnels)
        self.patch(spoof, "get_tunneld_device_by_udid", mock.AsyncMock(return_value=None))
        self.patch(spoof.tunnel, "can_start", lambda: True)
        self.patch(diagnose, "list_devices", usb)
        self.patch(diagnose, "create_using_usbmux", lockdown)
        self.patch(android, "find_adb", lambda: "/usr/bin/adb")
        self.fleet = SimpleNamespace(devices={UDID: spoofer()}, scan=mock.AsyncMock())

    async def test_healthy_phone_is_all_green(self):
        result = await diagnose.check(spoof, self.fleet)
        self.assertEqual((result["failed"], result["warnings"]), (0, 0))
        self.assertEqual(result["groups"][1]["title"], NAME)
        self.assertTrue(self.lockdown.closed)
        self.assertEqual(self.pair_calls, [False])  # проверка не вызывает окно «Доверять»

    async def test_no_phones_and_no_tunnel(self):
        self.found, self.usb, self.tunnels, self.fleet.devices = {}, [], None, {}
        result = await diagnose.check(spoof, self.fleet)
        computer = statuses(result, 0)
        self.assertEqual(computer["Туннель для iPhone и iPad"], ("fail", ["tunnel"]))
        self.assertEqual(computer["Телефоны"], ("fail", ["reconnect"]))
        self.assertEqual(len(result["groups"]), 1)

    async def test_untrusted_phone_offers_pairing(self):
        self.lockdown = FakeLockdown(paired=False)
        self.fleet.devices[UDID] = spoofer(connected=False, error="не нажато «Доверять»\nподробности")
        found = statuses(await diagnose.check(spoof, self.fleet))
        self.assertEqual(found["Доверие компьютеру"], ("fail", ["pair"]))
        self.assertEqual(found["Подмена локации"], ("fail", ["reconnect", "mount"]))

    async def test_developer_mode_off_tunnel_missing_and_wifi_off(self):
        self.lockdown = FakeLockdown(developer_mode=False, wifi=False)
        self.tunnels = {}
        found = statuses(await diagnose.check(spoof, self.fleet))
        self.assertEqual(found["Режим разработчика"], ("fail", ["devmode"]))
        self.assertEqual(found["Телефон в туннеле"], ("fail", ["reconnect"]))
        self.assertEqual(found["Работа без кабеля"], ("warn", ["wifi"]))

    def offline_phone(self):
        self.usb = []
        self.fleet.devices[UDID] = spoofer(connected=False, error="Связь с iPhone оборвалась")

    async def test_phone_that_left_wifi_gets_one_clear_reason(self):
        self.offline_phone()
        self.found, self.tunnels = {}, {}
        result = await diagnose.check(spoof, self.fleet)
        self.assertEqual(statuses(result), {"Связь с телефоном": ("fail", ["reconnect"]),
                                            "Подмена локации": ("warn", [])})
        self.assertIn("Wi-Fi", " ".join(result["groups"][1]["items"][0]["steps"]))

    async def test_stale_tunnel_is_not_reported_as_working(self):
        self.offline_phone()
        self.found = {UDID: "Wi-Fi"}
        self.patch(spoof, "get_tunneld_device_by_udid", mock.AsyncMock(side_effect=OSError("нет связи")))
        result = await diagnose.check(spoof, self.fleet)
        self.assertEqual((result["failed"], result["warnings"]), (1, 1))
        self.assertIn("не отвечает", result["groups"][1]["items"][0]["detail"])

    async def test_reachable_phone_is_asked_to_wait_when_nothing_else_is_wrong(self):
        self.fleet.devices[UDID] = spoofer(connected=False, error="ещё подключаюсь")
        result = await diagnose.check(spoof, self.fleet)
        service = result["groups"][1]["items"][-2]
        self.assertEqual(service["title"], "Подмена локации")
        self.assertIn("переподключается сама", service["steps"][0])

    async def test_working_phone_without_cable_is_not_nagged(self):
        self.usb, self.found = [], {UDID: "Wi-Fi"}
        result = await diagnose.check(spoof, self.fleet)
        self.assertEqual((result["failed"], result["warnings"]), (0, 0))
        self.assertEqual(self.pair_calls, [])

    async def test_old_ios_does_not_need_tunnel(self):
        self.lockdown = FakeLockdown(version="16.7")
        self.tunnels = {}
        self.assertNotIn("Телефон в туннеле", statuses(await diagnose.check(spoof, self.fleet)))

    async def test_silent_phone_does_not_hide_other_checks(self):
        async def broken(serial, autopair, **kwargs):
            raise asyncio.TimeoutError

        self.patch(diagnose, "create_using_usbmux", broken)
        found = statuses(await diagnose.check(spoof, self.fleet))
        self.assertEqual(found["Доверие компьютеру"][0], "warn")
        self.assertIn("Подмена локации", found)

    async def test_android_without_permission(self):
        udid = android.PREFIX + "SERIAL1"
        self.found, self.usb, self.fleet.devices = {udid: "USB"}, [], {}
        self.patch(android, "find_device", mock.AsyncMock(
            return_value={"serial": "SERIAL1", "state": "unauthorized", "via": "USB"}))
        result = await diagnose.check(spoof, self.fleet)
        self.assertEqual(statuses(result)["Отладка разрешена"], ("fail", ["reconnect"]))
        self.assertEqual(statuses(result, 0)["Туннель для iPhone и iPad"][0], "ok")


class Fixes(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_one_phone(self):
        fleet = SimpleNamespace(devices={UDID: spoofer()}, scan=mock.AsyncMock())
        self.assertEqual(await diagnose.run_fix(spoof, fleet, "reconnect", UDID), "Переподключил.")
        fleet.devices[UDID].reconnect.assert_awaited_once()

    async def test_reconnect_reports_failure(self):
        fleet = SimpleNamespace(devices={UDID: spoofer(connected=False, error="нет связи")}, scan=mock.AsyncMock())
        with self.assertRaisesRegex(spoof.UserError, "нет связи"):
            await diagnose.run_fix(spoof, fleet, "reconnect", UDID)

    async def test_reconnect_without_phone_searches_again(self):
        fleet = SimpleNamespace(devices={}, scan=mock.AsyncMock())
        await diagnose.run_fix(spoof, fleet, "reconnect", None)
        fleet.scan.assert_awaited_once()

    async def test_wifi(self):
        with mock.patch.object(spoof, "set_wifi_connections", mock.AsyncMock()) as enable:
            await diagnose.run_fix(spoof, SimpleNamespace(devices={}), "wifi", UDID)
        enable.assert_awaited_once_with(UDID, want=True)

    async def test_iphone_actions_are_refused_for_android(self):
        for action in ("pair", "wifi", "devmode", "mount"):
            with self.assertRaises(spoof.UserError):
                await diagnose.run_fix(spoof, SimpleNamespace(devices={}), action, android.PREFIX + "X")

    async def test_dead_connection_does_not_hang_the_program(self):
        sp = spoof.Spoofer(UDID)
        sp.desired = (1.0, 2.0)

        async def hangs():
            await asyncio.sleep(60)

        with mock.patch.object(spoof, "OPEN_TIMEOUT", 0.05), mock.patch.object(sp, "open", hangs), \
                mock.patch.object(sp, "_reachable", mock.AsyncMock(return_value=True)):
            await asyncio.wait_for(sp._sync(), 3)
        self.assertFalse(sp.connected)
        self.assertIn("не отвечает", sp.last_error)
        self.assertFalse(sp._lock.locked())

    async def test_tunnel_that_forgot_how_to_connect_is_explained(self):
        sp = spoof.Spoofer(UDID)

        async def tunnels():
            return {UDID: [{"interface": "Network"}]}

        with mock.patch.object(spoof, "tunneld_running", lambda: True), \
                mock.patch.object(spoof, "get_tunneld_tunnels", tunnels), \
                mock.patch.object(spoof, "get_tunneld_device_by_udid", mock.AsyncMock(side_effect=IndexError)), \
                mock.patch("builtins.print"):
            await sp.reconnect()
        self.assertIn("не на связи", sp.last_error)
        self.assertNotIn("IndexError", sp.last_error)

    async def test_spoofer_reconnect_restores_point(self):
        sp = spoof.Spoofer(UDID)
        sp.desired = (1.0, 2.0)
        with mock.patch.object(sp, "_sync", mock.AsyncMock()) as sync:
            await sp.reconnect()
        sync.assert_awaited_once()


class Journal(unittest.TestCase):
    def setUp(self):
        saved = set(journal._names)
        journal._recent.clear()
        self.addCleanup(lambda: (journal._names.clear(), journal._names.update(saved), journal._recent.clear()))
        journal.remember(NAME, UDID, android.PREFIX + "R58M123ABC")

    def test_personal_details_are_removed(self):
        secrets = [NAME, UDID, "R58M123ABC", "43.238949", "76.889709", "192.168.1.23", "fd12:3456:789a::1",
                   "someone@example.com", "ivan", "Петров"]
        text = journal.clean(
            f"{NAME}: связь потеряна {UDID} android:R58M123ABC\n"
            "Локация: 43.238949, 76.889709 из 192.168.1.23 и fd12:3456:789a::1 someone@example.com\n"
            "/Users/ivan/gps и C:\\Users\\Петров\\gps\n"
            "  Чужой телефон, iOS 26.3.1, соединение: Wi-Fi\n"
            "Ваш iPhone виден в сети (Чужой телефон), но подключиться не удалось\n"
        )
        for secret in [*secrets, "Чужой"]:
            self.assertNotIn(secret, text)
        self.assertIn("iOS 26.3.1", text)

    def test_computer_and_user_names_are_removed(self):
        with mock.patch.object(journal.platform, "node", return_value="Studio-Ivana.local"), \
                mock.patch.object(journal.getpass, "getuser", return_value="ivanpetrov"):
            text = journal.clean("01:00:00 Studio-Ivana.local tunneld: ivanpetrov studio-ivana Drugoi-Mac.local")
        for secret in ("Studio-Ivana", "studio-ivana", "ivanpetrov", "Drugoi-Mac"):
            self.assertNotIn(secret, text)
        self.assertIn("tunneld", text)

    def test_useful_details_stay(self):
        line = "12:34:56 туннель отвечает на 127.0.0.1:49151, iPhone14,5, версия 26.3.1"
        self.assertEqual(journal.clean(line), line)

    def test_time_survives_second_cleaning(self):
        for line in ("12:34:56   <телефон>, iOS 26.1, соединение: USB", "  12:34:56   <телефон>, Android 15"):
            self.assertEqual(journal.clean(line), line)
        self.assertEqual(journal.clean("12:34:56   Чужое имя, iOS 26.1"), "12:34:56   <телефон>, iOS 26.1")

    def test_report_has_checks_without_names(self):
        journal.add(f"{NAME}: пока не на связи")
        checks = {"groups": [
            {"udid": None, "title": "Компьютер", "items": [diagnose.item("Туннель", "ok", "Включён.")]},
            {"udid": UDID, "title": NAME, "items": [diagnose.item("Подмена локации", "fail", f"{NAME} молчит")]},
        ]}
        with mock.patch.object(journal, "_tunnel_tail", return_value=["адрес fd00:1:2:3::4 порт 51000"]):
            text = journal.report(checks, "0.1.0")
        for expected in ("Компьютер", "Телефон 1", "[ОШИБКА] Подмена локации", "пока не на связи", "Журнал туннеля"):
            self.assertIn(expected, text)
        for secret in (NAME, UDID, "fd00:1:2:3::4"):
            self.assertNotIn(secret, text)

    def test_routine_tunnel_requests_are_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "tunnel.log"
            log.write_text('важная ошибка туннеля\n' + 'INFO: 127.0.0.1:5 - "GET / HTTP/1.1" 200 OK\n' * 500,
                           encoding="utf-8")
            with mock.patch.object(journal, "TUNNEL_LOG", log):
                self.assertEqual(journal._tunnel_tail(), ["важная ошибка туннеля"])

    def test_printed_lines_reach_the_file(self):
        original = sys.stdout, sys.stderr, journal._file
        with tempfile.TemporaryDirectory() as folder:
            sys.stdout = sys.stderr = None  # как в собранном приложении без терминала
            try:
                with mock.patch("logging.Logger.addHandler"):
                    journal.install(Path(folder))
                print("точка 43.238949, 76.889709 поставлена")
            finally:
                sys.stdout, sys.stderr, journal._file = original
            written = (Path(folder) / "gps-spoof.log").read_text(encoding="utf-8")
        self.assertIn("точка <координаты> поставлена", written)


class Endpoints(unittest.TestCase):
    def setUp(self):
        async def no_devices():
            return {}

        async def no_usb():
            return []

        for target, name, value in (
            (spoof, "find_devices", no_devices), (spoof, "tunneld_running", lambda: False),
            (diagnose, "list_devices", no_usb), (android, "find_adb", lambda: None),
            (journal, "_tunnel_tail", lambda: []),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        printer = mock.patch("builtins.print")
        printer.start()
        self.addCleanup(printer.stop)
        self.backend = app.Backend(spoof.serve_map)
        self.url = self.backend.start()
        self.addCleanup(self.backend.stop)

    def post(self, path, body, headers=None):
        request = urllib.request.Request(
            self.url + path, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_check_and_report(self):
        status, result = self.post("api/check", {})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(result["failed"], 2)
        status, result = self.post("api/report", {})
        self.assertEqual(status, 200)
        self.assertIn("Проверка:", result["text"])

    def test_unknown_action_or_phone_is_refused(self):
        for body in ({"action": "format"}, {"action": "pair", "udid": "чужой"}, {"action": "reconnect", "udid": 5}):
            self.assertEqual(self.post("api/fix", body)[0], 400, body)

    def test_fix_runs(self):
        status, result = self.post("api/fix", {"action": "reconnect", "udid": None})
        self.assertEqual(status, 200)
        self.assertIn("Поискал", result["message"])

    def test_other_sites_cannot_run_fixes(self):
        with mock.patch.object(diagnose, "run_fix") as run_fix:
            status, _ = self.post("api/fix", {"action": "reconnect"}, {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        run_fix.assert_not_called()


if __name__ == "__main__":
    unittest.main()
