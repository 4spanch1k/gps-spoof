#!/usr/bin/env python3
"""Программа с интерфейсом: то же, что `spoof.py serve`, но без команд в терминале.

    python app.py            открыть программу
    python app.py tunneld    служебный режим: туннель iOS (нужны права администратора)
    python app.py selftest   проверить, что сборка цела; телефоны не трогает

С пакетом pywebview открывается своё окно, без него — вкладка браузера.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap

if __name__ == "__main__":
    bootstrap.use_venv()

import asyncio
import threading
import webbrowser

TITLE = "GPS Spoof"


class Backend:
    """Сервер интерфейса в отдельном потоке: главный поток нужен окну."""

    def __init__(self, serve):
        self._serve = serve
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._work, daemon=True)
        self.url: str | None = None
        self.error: BaseException | None = None

    def _work(self) -> None:
        async def main() -> None:
            self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
            await self._serve(device=None, port=0, wait=self._stop.wait, on_ready=self._on_ready)

        try:
            asyncio.run(main())
        except BaseException as e:
            self.error = e
        finally:
            self._ready.set()

    def _on_ready(self, url: str) -> None:
        self.url = url
        self._ready.set()

    def start(self, timeout: float = 30) -> str:
        self._thread.start()
        self._ready.wait(timeout)
        if self.url is None:
            raise RuntimeError(f"Программа не запустилась: {self.error or 'нет ответа'}")
        return self.url

    def stop(self, timeout: float = 30) -> None:
        """Остановить сервер и дождаться, пока подмена будет снята с устройств."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout)


def show_window(url: str, on_close=lambda: None) -> None:
    """Показать интерфейс и вернуться, когда пользователь закончил работу.
    on_close вызывается при закрытии окна: выход через меню может не вернуть управление."""
    try:
        import webview
    except ImportError:
        webbrowser.open(url)
        print(f"Интерфейс открыт в браузере: {url}\nНажмите Enter, чтобы закрыть программу и вернуть "
              "реальную локацию.")
        input()
        return
    window = webview.create_window(TITLE, url, width=1100, height=740, min_size=(760, 540))
    window.events.closing += lambda: on_close()
    webview.start()


def selftest() -> int:
    """Все ли части на месте: нужна после сборки приложения. К телефонам не обращается."""
    import urllib.request

    import certifi
    from pymobiledevice3.services.amfi import AmfiService  # noqa: F401
    from pymobiledevice3.services.mobile_image_mounter import auto_mount  # noqa: F401
    from pymobiledevice3.tunneld.server import TunneldRunner  # noqa: F401

    import diagnose
    import spoof

    async def no_devices():
        return {}

    spoof.find_devices = no_devices
    backend = Backend(spoof.serve_map)
    url = backend.start()
    try:
        page = urllib.request.urlopen(url, timeout=10).read().decode()
        state = urllib.request.urlopen(url + "api/state", timeout=10).read().decode()
    finally:
        backend.stop()
    problems = [name for name, ok in (
        ("страница интерфейса", 'id="open-check"' in page),
        ("быстрые точки", "presets" in state and "lat" in state),
        ("сертификаты", Path(certifi.where()).is_file()),
    ) if not ok]
    print(f"GPS Spoof {diagnose.VERSION}: " + ("сборка в порядке" if not problems else f"не хватает: {', '.join(problems)}"))
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if argv == ["tunneld"]:
        import tunnel

        tunnel.run()
        return 0
    if argv == ["selftest"]:
        return selftest()

    import journal
    import spoof

    journal.install()  # в приложении нет терминала: сообщения остаются в журнале
    backend = Backend(spoof.serve_map)
    try:
        url = backend.start()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        show_window(url, backend.stop)
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        print("Закрываюсь и возвращаю реальную локацию…")
        backend.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
