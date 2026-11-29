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


class MapServerSecurity(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sp = spoof.Spoofer()
        self.requests = []

        async def fake_request(lat, lon=None):
            self.requests.append((lat, lon))

        self.sp.request = fake_request
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), spoof.make_handler(self.sp, asyncio.get_running_loop(), 0))
        self.port = self.httpd.server_address[1]
        # обработчику нужен настоящий порт для проверки заголовка Host
        self.httpd.RequestHandlerClass = spoof.make_handler(self.sp, asyncio.get_running_loop(), self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    async def asyncTearDown(self):
        await asyncio.to_thread(self.httpd.shutdown)
        self.httpd.server_close()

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
        self.assertEqual(self.requests, [(1.0, 2.0)])

    async def test_foreign_origin_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Origin": "http://evil.example"}), 403)

    async def test_foreign_host_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Host": "evil.example"}), 403)

    async def test_non_json_rejected(self):
        self.assertEqual(await self.post({"lat": 1, "lon": 2}, {"Content-Type": "text/plain"}), 403)

    async def test_bad_values(self):
        self.assertEqual(await self.post({"lat": 999, "lon": 2}), 400)
        self.assertEqual(await self.post({"lat": "x"}), 400)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
