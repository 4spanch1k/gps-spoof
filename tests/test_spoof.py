"""Тесты без iPhone: расчёты, GPX, presets, защита API карты и восстановление связи.

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import spoof  # noqa: E402


class CoordsAndPresets(unittest.TestCase):
    def test_valid_coords(self):
        spoof.check_coords(43.2389, 76.8897)
        spoof.check_coords(-90, 180)

    def test_invalid_coords(self):
        for lat, lon in ((91, 0), (0, 181), (-90.1, 0)):
            with self.assertRaises(spoof.UserError):
                spoof.check_coords(lat, lon)

    def test_presets_are_valid(self):
        presets = spoof.load_presets()
        self.assertGreaterEqual(len(presets), 5)
        for p in presets.values():
            spoof.check_coords(p["lat"], p["lon"])

    def test_find_preset_by_prefix(self):
        self.assertEqual(spoof.find_preset("дуб")["name"], "Дубай")

    def test_unknown_preset(self):
        with self.assertRaises(spoof.UserError):
            spoof.find_preset("атлантида")


class Routes(unittest.TestCase):
    def test_sample_gpx(self):
        self.assertGreater(len(spoof.read_gpx(ROOT / "sample.gpx")), 1)

    def test_haversine_one_degree_of_latitude(self):
        self.assertAlmostEqual(spoof.haversine_m((0, 0), (1, 0)), 111_195, delta=100)

    def test_walk_keeps_endpoints_and_step(self):
        points = [(43.0, 76.0), (43.01, 76.0)]
        steps = list(spoof.walk(points, 100))
        self.assertEqual(steps[0], points[0])
        self.assertEqual(steps[-1], points[-1])
        for a, b in zip(steps, steps[1:-1]):
            self.assertAlmostEqual(spoof.haversine_m(a, b), 100, delta=1)

    def test_gpx_without_points(self):
        with tempfile.NamedTemporaryFile("w", suffix=".gpx", delete=False) as f:
            f.write('<gpx xmlns="http://www.topografix.com/GPX/1/1"></gpx>')
        self.addCleanup(Path(f.name).unlink)
        with self.assertRaises(spoof.UserError):
            spoof.read_gpx(Path(f.name))


class FakeSim:
    def __init__(self, bus):
        self.bus = bus

    async def set(self, lat, lon):
        if not self.bus["alive"]:
            raise ConnectionResetError("dead")
        self.bus["phone"] = (lat, lon)

    async def clear(self):
        if not self.bus["alive"]:
            raise ConnectionResetError("dead")
        self.bus["phone"] = None


class Reconnect(unittest.IsolatedAsyncioTestCase):
    async def test_point_is_restored_after_drop(self):
        bus = {"alive": True, "phone": None}
        sp = spoof.Spoofer()

        async def fake_open():
            sp._sim, sp.connected = FakeSim(bus), True

        async def fake_in_tunnel():
            return bus["alive"]

        sp.open, sp._device_in_tunnel = fake_open, fake_in_tunnel
        with mock.patch.object(spoof, "persists_after_exit", lambda _: False), mock.patch("builtins.print"):
            await sp.open()
            keeper = asyncio.create_task(sp.keep_alive(interval=0.02))
            self.addCleanup(keeper.cancel)

            await sp.request(43.2, 76.9)
            self.assertEqual(bus["phone"], (43.2, 76.9))

            bus.update(alive=False, phone=None)  # обрыв: iOS сняла подмену
            await asyncio.sleep(0.15)
            self.assertFalse(sp.connected)
            self.assertIsNone(sp.current)

            await sp.request(25.2, 55.27)  # новая точка, пока iPhone недоступен
            self.assertEqual(sp.desired, (25.2, 55.27))
            self.assertIsNone(bus["phone"])

            bus["alive"] = True
            await asyncio.sleep(0.2)
            self.assertEqual(bus["phone"], (25.2, 55.27))

            await sp.request(None)
            self.assertIsNone(bus["phone"])
            self.assertIsNone(sp.desired)


def device(udid, name, model="iPhone14,5"):
    return {"udid": udid, "name": name, "model": model, "ios": "26.0", "via": "USB"}


IPHONE = device("AAAA-1", "iPhone Анны")
IPAD = device("BBBB-2", "iPad Бориса", "iPad13,1")


class DeviceSelection(unittest.TestCase):
    def test_single_device_needs_no_choice(self):
        self.assertEqual(spoof.pick_devices([IPHONE], None, False), [IPHONE])

    def test_several_devices_require_choice(self):
        with self.assertRaises(spoof.UserError):
            spoof.pick_devices([IPHONE, IPAD], None, False)

    def test_all(self):
        self.assertEqual(spoof.pick_devices([IPHONE, IPAD], None, True), [IPHONE, IPAD])

    def test_by_udid_name_and_part_of_name(self):
        for query in ("bbbb-2", "ipad бориса", "Бориса"):
            self.assertEqual(spoof.pick_devices([IPHONE, IPAD], [query], False), [IPAD])

    def test_repeated_choice_is_not_duplicated(self):
        self.assertEqual(spoof.pick_devices([IPHONE, IPAD], ["Анны", "AAAA-1"], False), [IPHONE])

    def test_unknown_and_ambiguous(self):
        for query in ("Виктора", "iP"):
            with self.assertRaises(spoof.UserError):
                spoof.pick_devices([IPHONE, IPAD], [query], False)

    def test_common_options_work_on_both_sides_of_command(self):
        self.assertEqual(spoof.parse_args(["-d", "A", "set", "1", "2"]).device, ["A"])
        self.assertEqual(spoof.parse_args(["set", "1", "2", "-d", "A", "-d", "B"]).device, ["A", "B"])
        self.assertTrue(spoof.parse_args(["clear", "--all"]).all)
        self.assertEqual(spoof.parse_args(["--udid", "X", "serve"]).device, ["X"])
        self.assertIsNone(spoof.parse_args(["clear"]).device)


class Member:
    """Устройство-заглушка для Group."""

    def __init__(self, name, broken=False):
        self.label, self.broken, self.connected, self.point = name, broken, False, None

    async def open(self):
        if self.broken:
            raise ConnectionResetError("нет связи")
        self.connected = True

    async def set(self, lat, lon):
        self.point = (lat, lon)

    async def clear(self):
        self.point = None

    async def close(self):
        self.connected = False


class Groups(unittest.IsolatedAsyncioTestCase):
    async def test_one_failure_does_not_stop_others(self):
        good, bad = Member("a"), Member("b", broken=True)
        with mock.patch("builtins.print"):
            await spoof.Group([good, bad]).set(1, 2)
        self.assertEqual(good.point, (1, 2))
        self.assertIsNone(bad.point)

    async def test_error_when_nobody_succeeded(self):
        with mock.patch("builtins.print"), self.assertRaises(ConnectionResetError):
            await spoof.Group([Member("b", broken=True)]).set(1, 2)


def make_fleet(*infos):
    """Набор устройств без настоящих соединений: request просто запоминает точку."""
    fleet = spoof.Fleet()
    for info in infos:
        sp = spoof.Spoofer(info["udid"])
        sp.info = dict(info)

        async def request(lat, lon=None, sp=sp):
            sp.desired = None if lat is None else (lat, lon)

        sp.request = request
        fleet.devices[info["udid"]] = sp
    return fleet


class Fleets(unittest.IsolatedAsyncioTestCase):
    async def test_point_goes_only_to_selected(self):
        fleet = make_fleet(IPHONE, IPAD)
        await fleet.set(["BBBB-2"], 1, 2)
        self.assertIsNone(fleet.devices["AAAA-1"].desired)
        self.assertEqual(fleet.devices["BBBB-2"].desired, (1, 2))

    async def test_several_devices_require_explicit_target(self):
        with self.assertRaises(spoof.UserError):
            await make_fleet(IPHONE, IPAD).set(None, 1, 2)

    async def test_empty_selection_changes_nothing(self):
        fleet = make_fleet(IPHONE, IPAD)
        with self.assertRaises(spoof.UserError):
            await fleet.set([], 1, 2)
        self.assertTrue(all(sp.desired is None for sp in fleet.devices.values()))

    async def test_clear_without_target_clears_everyone(self):
        fleet = make_fleet(IPHONE, IPAD)
        await fleet.set(["AAAA-1", "BBBB-2"], 1, 2)
        await fleet.clear()
        self.assertTrue(all(sp.desired is None for sp in fleet.devices.values()))

    async def test_point_waits_for_first_device(self):
        fleet = spoof.Fleet()
        await fleet.set(None, 1, 2)
        self.assertEqual(fleet.state()["pending"], {"lat": 1, "lon": 2})

    def test_name_filter(self):
        fleet = spoof.Fleet(["бориса"])
        self.assertTrue(fleet._allowed(IPAD))
        self.assertFalse(fleet._allowed(IPHONE))


class MapServerSecurity(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fleet = make_fleet(IPHONE)
        loop = asyncio.get_running_loop()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), spoof.make_handler(self.fleet, loop, 0))
        self.port = self.httpd.server_address[1]
        # обработчику нужен настоящий порт для проверки заголовка Host
        self.httpd.RequestHandlerClass = spoof.make_handler(self.fleet, loop, self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    async def asyncTearDown(self):
        await asyncio.to_thread(self.httpd.shutdown)
        self.httpd.server_close()

    @property
    def point(self):
        return self.fleet.devices["AAAA-1"].desired

    async def post(self, body, headers=None):
        def send():
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/set",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", **(headers or {})},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                with e:
                    return e.code

        return await asyncio.to_thread(send)

    async def test_valid_request(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}), 200)
        self.assertEqual(self.point, (1.0, 2.0))

    async def test_foreign_origin_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Origin": "http://evil.example"}), 403)

    async def test_foreign_host_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Host": "evil.example"}), 403)

    async def test_non_json_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Content-Type": "text/plain"}), 403)

    async def test_bad_values(self):
        for body in ({"lat": 999, "lon": 2}, {"lat": "x"}, [1, 2],
                     {"lat": 1, "lon": 2, "devices": "AAAA-1"}, {"lat": 1, "lon": 2, "devices": ["нет"]}):
            self.assertEqual(await self.post(body), 400, body)
        self.assertIsNone(self.point)


if __name__ == "__main__":
    unittest.main()
