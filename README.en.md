<div align="center">

<img src="assets/logo.png" alt="Логотип GPS Spoof" width="120">

# gps-spoof

**Set any location on iPhone, iPad and Android from macOS or Windows: from the terminal or by clicking a map.**

[Русский](README.md) · **English**

<img src="docs/map.jpg" alt="App: place search, device list and a point on the map" width="820">

</div>

## ✨ Features

- 🗺️ Browser map: click or drag the marker
- 🔎 Place search by address or name, map links (2GIS, Google, Yandex, Apple, OSM) and coordinates
- 🏙️ Presets in `presets.json`
- 🚶 GPX route playback at a chosen speed
- 📱 Several devices at once, selectable on the map and on the command line
- 🤖 Android 12+ over `adb`, no app on the phone
- 📶 USB and Wi-Fi, automatic device discovery
- 🔁 The last point is restored after the connection drops and comes back
- ⚙️ Optional macOS background service for the iOS 17+ tunnel
- 🔒 The map server listens on `127.0.0.1` only and rejects cross-site requests

> The command-line messages and the map page are in Russian.

## 🚀 Quick start

```bash
git clone https://github.com/4spanch1k/gps-spoof.git
```

```bash
cd gps-spoof && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

1. Connect the iPhone by cable and tap **Trust**.
2. Enable **Settings → Privacy & Security → Developer Mode** and reboot.
3. Start the tunnel (iOS 17+) in a separate terminal:

```bash
sudo .venv/bin/pymobiledevice3 remote tunneld --wifi
```

4. Open the map:

```bash
./spoof.py serve
```

## 🤖 Android

Android 12 or newer. Install platform-tools (`brew install android-platform-tools`, or
`winget install Google.PlatformTools`), enable **USB debugging** on the phone, connect it and allow the computer.
Wireless debugging works too (`adb pair`, then `adb connect`).

The position is flagged as mock, so apps can detect it. If the connection is lost or the program is killed,
the test point stays on the phone: run `./spoof.py clear` or reboot.

## 🪟 Windows

Use `python spoof.py` instead of `./spoof.py`, and install dependencies with `.venv\Scripts\pip`.
For iPhone, install the Apple Devices app (drivers) and run the tunnel in an administrator PowerShell:
`.venv\Scripts\pymobiledevice3 remote tunneld --wifi`.

## 🖥️ App

The same map with place search, device list, connection help and a button that starts the iOS tunnel through the
system password prompt. Links and coordinates are parsed locally. An address search is sent to
[Nominatim](https://nominatim.openstreetmap.org) (OpenStreetMap) with the approximate visible map area, only
when you press the search button.

If something does not work, press **«Проверить»** (Check): it goes through the tunnel, `adb`, trust, Developer Mode,
the location service and Wi-Fi, and offers fix buttons. **«Скопировать отчёт»** copies a report with device names,
identifiers, coordinates, addresses and the user name removed. The log is kept in `~/Library/Logs/GPS Spoof/`
(Windows: `%LOCALAPPDATA%\GPS Spoof\Logs\`).

```bash
.venv/bin/python app.py
```

It opens its own window if `pywebview` is installed, otherwise a browser tab.

Build the app (macOS gives `dist/GPS Spoof.app`; the Windows build must be made on Windows):

```bash
.venv/bin/pip install -r requirements-app.txt
```

```bash
.venv/bin/pyinstaller --noconfirm gps-spoof.spec
```

The build is unsigned, `adb` is not bundled, and there are no downloadable installers yet.

## 🧰 Commands

| Command | Description |
|---|---|
| `./spoof.py set <lat> <lon>` | set a location |
| `./spoof.py preset <name>` | use a preset (`preset --list`) |
| `./spoof.py route <file.gpx> --speed 20` | play a route in km/h, `--loop` to repeat |
| `./spoof.py clear` | restore the real location |
| `./spoof.py serve` | browser map |
| `./spoof.py status` | diagnostics |
| `./spoof.py devices` | list connected devices |
| `./spoof.py wifi-enable` | enable Wi-Fi connections (once, over USB) |

On iOS 17+ the location is held while the process runs. **Ctrl+C** restores the real one.

## 📱 Several devices

```bash
./spoof.py preset дубай -d "iPad"
```

```bash
./spoof.py set 43.2389 76.8897 --all
```

`-d` takes a name, part of a name or a UDID and can be repeated. With several devices and no selection,
nothing is changed and the list is shown. On the map, tick the devices that should receive the point.

## ⚙️ Tunnel autostart

```bash
sudo ./install-autostart.sh
```

```bash
sudo ./uninstall-autostart.sh
```

The service runs as root and executes the binary from the project folder, so install it only on your own Mac.

## 🔬 Compatibility

Tested on iPhone 13, iOS 26.3.1, macOS 26 (USB and Wi-Fi). Other iOS 17+ devices are expected to work but are untested.
Multi-device support is covered by tests with fakes, not yet by two real devices.
The pre-iOS 17 code path is untested.
Android support is tested with a fake `adb` only, not on a real phone. Windows and Linux are untested.

## ⚖️ Responsible use

For development and testing **on your own devices**. Spoofing your location may break app terms or local law.

## 📄 License

[GPL-3.0](LICENSE), matching [pymobiledevice3](https://github.com/doronz88/pymobiledevice3).
Map: [Leaflet](https://leafletjs.com), data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
