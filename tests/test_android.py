"""Тесты Android-части без телефона: adb заменён заглушкой."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import android  # noqa: E402
import spoof  # noqa: E402

DEVICES = """* daemon started successfully
List of devices attached
R58M123ABC             device usb:1-1 product:o1sxx model:SM_G991B device:o1s transport_id:1
192.168.0.50:5555      device product:panther model:Pixel_7 transport_id:2
emulator-5554          offline transport_id:3
ZX1G22                 unauthorized usb:1-2 transport_id:4
"""


class Parsing(unittest.TestCase):
    def test_devices(self):
        devices = android.parse_devices(DEVICES)
        self.assertEqual([d["serial"] for d in devices],
                         ["R58M123ABC", "192.168.0.50:5555", "emulator-5554", "ZX1G22"])
        self.assertEqual(devices[0]["model"], "SM G991B")
        self.assertEqual([d["via"] for d in devices[:2]], ["USB", "Wi-Fi"])

    def test_empty(self):
        self.assertEqual(android.parse_devices("List of devices attached\n\n"), [])

    def test_state_errors(self):
        devices = android.parse_devices(DEVICES)
        self.assertIsNone(android.state_error(devices[0]))
        self.assertIn("Разрешить", android.state_error(devices[3]))
        self.assertIn("offline", android.state_error(devices[2]))
        self.assertIn("не найден", android.state_error(None))


class FakePhone:
    """Записывает команды `adb shell`; можно «выключить» часть источников или весь телефон."""

    def __init__(self, missing=(), online=True):
        self.commands, self.missing, self.online = [], set(missing), online

    async def shell(self, serial, *args):
        if not self.online:
            raise android.AdbError("adb: device offline")
        if args[:3] == ("cmd", "location", "providers") and args[4] in self.missing:
            raise android.AdbError("adb: unknown provider")
        self.commands.append(" ".join(args))
        return ""


class Location(unittest.IsolatedAsyncioTestCase):
    def use(self, phone):
        patcher = mock.patch.object(android, "shell", phone.shell)
        patcher.start()
        self.addCleanup(patcher.stop)
        return android.AndroidLocation("R58M123ABC")

    async def test_set_grants_permission_creates_providers_and_sends_point(self):
        phone = FakePhone()
        location = self.use(phone)
        await location.set(43.2389, 76.8897)
        self.assertEqual(phone.commands[0], "appops set com.android.shell android:mock_location allow")
        self.assertIn("cmd location providers add-test-provider gps", phone.commands)
        self.assertIn("cmd location providers set-test-provider-enabled gps true", phone.commands)
        self.assertIn(
            "cmd location providers set-test-provider-location gps --location 43.2389000,76.8897000 --accuracy 5",
            phone.commands,
        )

    async def test_providers_are_created_once(self):
        phone = FakePhone()
        location = self.use(phone)
        await location.set(1, 2)
        await location.set(3, 4)
        self.assertEqual(sum("add-test-provider gps" in c for c in phone.commands), 1)

    async def test_missing_optional_provider_is_skipped(self):
        location = self.use(FakePhone(missing={"fused"}))
        await location.set(1, 2)
        self.assertEqual(location.providers, ["gps", "network"])

    async def test_missing_gps_is_an_error(self):
        location = self.use(FakePhone(missing={"gps"}))
        with self.assertRaises(android.AdbError):
            await location.set(1, 2)

    async def test_clear_removes_providers_and_restores_permission(self):
        phone = FakePhone()
        location = self.use(phone)
        await location.set(1, 2)
        phone.commands.clear()
        await location.clear()
        self.assertIn("cmd location providers remove-test-provider gps", phone.commands)
        self.assertEqual(phone.commands[-1], "appops set com.android.shell android:mock_location default")

    async def test_clear_reports_unreachable_phone(self):
        location = self.use(FakePhone(online=False))
        with self.assertRaises(android.AdbError):
            await location.clear()


class Integration(unittest.IsolatedAsyncioTestCase):
    def patch(self, **replacements):
        for name, value in replacements.items():
            patcher = mock.patch.object(android, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_spoofer_type_depends_on_udid(self):
        self.assertIsInstance(spoof.make_spoofer("android:R58M123ABC"), spoof.AndroidSpoofer)
        self.assertNotIsInstance(spoof.make_spoofer("00000000-0000"), spoof.AndroidSpoofer)
        self.assertNotIsInstance(spoof.make_spoofer(None), spoof.AndroidSpoofer)

    def test_android_can_be_chosen_by_serial(self):
        phone = {"udid": "android:R58M123ABC", "name": "Galaxy", "via": "USB"}
        other = {"udid": "BBBB", "name": "iPad", "via": "USB"}
        self.assertEqual(spoof.pick_devices([phone, other], ["R58M123ABC"], False), [phone])

    async def open_with(self, sdk, release):
        async def find_device(serial):
            return {"serial": serial, "state": "device", "model": "Pixel", "via": "USB"}

        async def properties(serial):
            return {"name": "Pixel", "model": "Pixel", "release": release, "sdk": sdk}

        self.patch(find_device=find_device, properties=properties)
        sp = spoof.make_spoofer("android:X1")
        with mock.patch("builtins.print"):
            await sp.open()
        return sp

    async def test_open_new_android(self):
        sp = await self.open_with(34, "14")
        self.assertTrue(sp.connected)
        self.assertEqual(sp.info["os"], "Android 14")
        self.assertFalse(spoof.persists_after_exit(sp))

    async def test_old_android_is_rejected_with_explanation(self):
        with self.assertRaisesRegex(spoof.UserError, "Android 12"):
            await self.open_with(30, "11")

    async def test_no_adb_means_no_android_devices(self):
        self.patch(find_adb=lambda: None)
        self.assertEqual(await android.list_devices(), [])


if __name__ == "__main__":
    unittest.main()
