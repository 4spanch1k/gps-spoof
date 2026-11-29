"""Поиск места по адресу или названию: сервис Nominatim от OpenStreetMap.

Правила сервиса (https://operations.osmfoundation.org/policies/nominatim/): не чаще одного запроса
в секунду, программа должна называть себя, подсказки «на каждую букву» запрещены. Поэтому запрос
уходит только когда пользователь сам нажал «Найти», а ответы запоминаются.
"""

import json
import ssl
import threading
import time
import urllib.parse
import urllib.request

URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "gps-spoof-desktop/0.1"
MIN_INTERVAL = 1.1  # секунды между запросами
LIMIT = 6
MAX_QUERY = 200
CACHE_SIZE = 100

_lock = threading.Lock()
_cache: dict[tuple, list[dict]] = {}
_last_request = 0.0


class SearchError(Exception):
    """Поиск не получился; текст можно показывать пользователю."""


def _context() -> ssl.SSLContext:
    # в собранной программе системных сертификатов может не быть: берём набор из certifi
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _fetch(params: dict) -> list:
    request = urllib.request.Request(f"{URL}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=10, context=_context()) as response:
        return json.load(response)


def parse(items: list) -> list[dict]:
    """Ответ сервиса → [{name, address, lat, lon}] без повторов."""
    results: list[dict] = []
    seen = set()
    for item in items:
        try:
            lat, lon = float(item["lat"]), float(item["lon"])
            parts = [p.strip() for p in str(item["display_name"]).split(",") if p.strip()]
        except (KeyError, TypeError, ValueError):
            continue
        if not parts or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            # у домов названия нет: показываем «улица, номер»
            if len(parts) > 1 and parts[0][:1].isdigit():
                name = f"{parts[1]}, {parts[0]}"
            else:
                name = parts[0]
        # в адресе не повторяем название и не показываем почтовый индекс
        used = {p.strip() for p in name.split(",")}
        address = ", ".join(p for p in parts if p not in used and not (p.isdigit() and len(p) >= 5))
        key = (name.casefold(), round(lat, 3), round(lon, 3))
        if key in seen:
            continue
        seen.add(key)
        results.append({"name": name, "address": address, "lat": lat, "lon": lon})
    return results


def _viewbox(view) -> str | None:
    """Видимая часть карты [юг, запад, север, восток]: сервис покажет такие места первыми."""
    try:
        south, west, north, east = (float(v) for v in view)
    except (TypeError, ValueError):
        return None
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        return None
    # округляем: точные границы экрана сервису не нужны
    return f"{west:.1f},{north:.1f},{east:.1f},{south:.1f}"


def search(query: str, view=None) -> list[dict]:
    global _last_request
    query = " ".join(str(query).split())
    if len(query) < 2:
        raise SearchError("Введите адрес или название места.")
    if len(query) > MAX_QUERY:
        raise SearchError("Слишком длинный запрос: оставьте адрес или название.")
    params = {"q": query, "format": "jsonv2", "limit": LIMIT, "accept-language": "ru"}
    if box := _viewbox(view):
        params["viewbox"] = box
    key = (query.casefold(), params.get("viewbox"))
    with _lock:  # запросы идут по одному
        if key in _cache:
            return _cache[key]
        wait = _last_request + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            items = _fetch(params)
        except (OSError, ValueError) as e:
            raise SearchError("Поиск сейчас недоступен. Проверьте интернет и повторите.") from e
        finally:
            _last_request = time.monotonic()
        if not isinstance(items, list):
            raise SearchError("Сервис поиска ответил непонятно. Повторите позже.")
        if len(_cache) >= CACHE_SIZE:
            _cache.pop(next(iter(_cache)))
        _cache[key] = parse(items)
        return _cache[key]
