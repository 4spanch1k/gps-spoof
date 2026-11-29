"""Тесты поиска мест: разбор ответа, ограничение частоты и адрес /api/search. В интернет не ходят."""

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
import geo  # noqa: E402
import spoof  # noqa: E402

HOUSE = {"lat": "43.2421", "lon": "76.9469", "name": "",
         "display_name": "10, проспект Абая, Коктем, Алматы, 050021, Казахстан"}
SQUARE = {"lat": "43.2389", "lon": "76.9455", "name": "Площадь Республики",
          "display_name": "Площадь Республики, Коктем, Алматы, 050021, Казахстан"}


class Parsing(unittest.TestCase):
    def test_house_without_name_gets_street_and_number(self):
        [place] = geo.parse([HOUSE])
        self.assertEqual(place["name"], "проспект Абая, 10")
        self.assertEqual(place["address"], "Коктем, Алматы, Казахстан")
        self.assertEqual((place["lat"], place["lon"]), (43.2421, 76.9469))

    def test_name_is_not_repeated_in_address(self):
        [place] = geo.parse([SQUARE])
        self.assertEqual(place["name"], "Площадь Республики")
        self.assertEqual(place["address"], "Коктем, Алматы, Казахстан")

    def test_duplicates_and_broken_items_are_skipped(self):
        broken = [{}, {"lat": "x", "lon": "1", "display_name": "a"}, {"lat": "95", "lon": "1", "display_name": "a"}]
        self.assertEqual(len(geo.parse([SQUARE, dict(SQUARE), *broken])), 1)


class Searching(unittest.TestCase):
    def setUp(self):
        geo._cache.clear()
        geo._last_request = 0.0

    def test_query_and_view_are_sent_rounded(self):
        with mock.patch.object(geo, "_fetch", return_value=[SQUARE]) as fetch:
            results = geo.search("  площадь   Республики ", [43.123456, 76.712345, 43.398765, 77.087654])
        self.assertEqual(results[0]["name"], "Площадь Республики")
        params = fetch.call_args.args[0]
        self.assertEqual(params["q"], "площадь Республики")
        self.assertEqual(params["viewbox"], "76.7,43.4,77.1,43.1")

    def test_bad_view_is_ignored(self):
        for view in (None, "abc", [1, 2], [10, 0, -10, 5]):
            geo._cache.clear()
            with mock.patch.object(geo, "_fetch", return_value=[]) as fetch, mock.patch.object(geo.time, "sleep"):
                geo.search("Абая", view)
            self.assertNotIn("viewbox", fetch.call_args.args[0], view)

    def test_repeat_is_answered_from_cache(self):
        with mock.patch.object(geo, "_fetch", return_value=[SQUARE]) as fetch:
            geo.search("площадь")
            geo.search("Площадь")
        fetch.assert_called_once()

    def test_requests_are_at_least_a_second_apart(self):
        with mock.patch.object(geo, "_fetch", return_value=[]), mock.patch.object(geo.time, "sleep") as sleep:
            geo.search("первый")
            geo.search("второй")
        sleep.assert_called_once()
        self.assertGreater(sleep.call_args.args[0], 1.0)

    def test_too_short_and_too_long_are_not_sent(self):
        with mock.patch.object(geo, "_fetch") as fetch:
            for query in ("", " a ", "x" * 500):
                with self.assertRaises(geo.SearchError):
                    geo.search(query)
        fetch.assert_not_called()

    def test_network_problem_is_explained_and_not_cached(self):
        with mock.patch.object(geo, "_fetch", side_effect=urllib.error.URLError("нет сети")):
            with self.assertRaisesRegex(geo.SearchError, "интернет"):
                geo.search("площадь")
        self.assertEqual(geo._cache, {})


class Endpoint(unittest.TestCase):
    def setUp(self):
        async def no_devices():
            return {}

        geo._cache.clear()
        geo._last_request = 0.0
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

    def post(self, body, content_type="application/json", headers=None):
        request = urllib.request.Request(
            self.url + "api/search", data=json.dumps(body).encode(),
            headers={"Content-Type": content_type, **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_search_returns_places(self):
        with mock.patch.object(geo, "_fetch", return_value=[HOUSE]):
            status, body = self.post({"q": "Абая 10"})
        self.assertEqual(status, 200)
        self.assertEqual(body["results"][0]["name"], "проспект Абая, 10")

    def test_error_text_reaches_the_page(self):
        status, body = self.post({"q": ""})
        self.assertEqual(status, 400)
        self.assertIn("адрес", body["error"])

    def test_other_sites_cannot_search(self):
        with mock.patch.object(geo, "_fetch") as fetch:
            self.assertEqual(self.post({"q": "Абая"}, headers={"Origin": "http://evil.example"})[0], 403)
            self.assertEqual(self.post({"q": "Абая"}, content_type="text/plain")[0], 403)
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
