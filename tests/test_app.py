"""Тесты программы: запуск сервера в потоке, кнопка туннеля, команды запуска с правами."""

import asyncio
import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import spoof  # noqa: E402
import tunnel  # noqa: E402


def call(url, body=None):
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            data = response.read()
            return response.status, data
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read()


class Application(unittest.TestCase):
    def setUp(self):
        async def no_devices():
            return {}

        for target, replacement in (("find_devices", no_devices), ("tunneld_running", lambda: False)):
            patcher = mock.patch.object(spoof, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        printer = mock.patch("builtins.print")
        printer.start()
        self.addCleanup(printer.stop)
        self.backend = app.Backend(spoof.serve_map)
        self.url = self.backend.start()
        self.addCleanup(self.backend.stop)

    def test_page_and_state(self):
        status, page = call(self.url)
        self.assertEqual(status, 200)
        self.assertIn("Включить туннель", page.decode())
        status, state = call(self.url + "api/state")
        self.assertEqual(json.loads(state)["tunnel"]["running"], False)

    def test_free_port_is_chosen(self):
        self.assertNotIn(":0/", self.url)

    def test_tunnel_button_reports_cancel(self):
        with mock.patch.object(tunnel, "start_elevated", side_effect=tunnel.TunnelError("Запуск туннеля отменён.")):
            status, body = call(self.url + "api/tunnel", {})
        self.assertEqual(status, 400)
        self.assertIn("отменён", body.decode())

    def test_tunnel_button_starts_once(self):
        answers = iter([False, True, True])
        with mock.patch.object(tunnel, "start_elevated") as start, \
                mock.patch.object(spoof, "tunneld_running", lambda: next(answers)):
            status, body = call(self.url + "api/tunnel", {})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["tunnel"]["running"])
        start.assert_called_once()

    def test_selftest_passes(self):
        self.assertEqual(app.main(["selftest"]), 0)

    def test_stop_closes_server(self):
        self.backend.stop()
        with self.assertRaises(OSError):
            urllib.request.urlopen(self.url, timeout=2)


class Elevation(unittest.TestCase):
    def test_applescript_quoting(self):
        self.assertEqual(tunnel.applescript_string('a "b" \\c'), '"a \\"b\\" \\\\c"')

    def test_paths_with_spaces_and_quotes_stay_one_argument(self):
        script = tunnel.macos_script(["/Мои программы/py thon", "/it's/app.py", "tunneld"])
        self.assertIn("'/Мои программы/py thon'", script)
        self.assertIn("with administrator privileges", script)
        self.assertIn("2>&1 &", script)

    def test_helper_runs_tunnel_mode(self):
        self.assertEqual(tunnel.helper_command()[-1], "tunneld")

    def test_cancel_is_explained(self):
        failed = mock.Mock(returncode=1, stderr="execution error: User canceled. (-128)")
        with mock.patch.object(tunnel.sys, "platform", "darwin"), \
                mock.patch.object(tunnel.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(tunnel.TunnelError, "отменён"):
                tunnel.start_elevated()

    def test_tunnel_mode_does_not_start_interface(self):
        with mock.patch.object(tunnel, "run") as run:
            self.assertEqual(app.main(["tunneld"]), 0)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
