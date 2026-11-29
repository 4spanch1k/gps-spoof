# Сборка программы: pyinstaller --noconfirm gps-spoof.spec
# macOS даёт "dist/GPS Spoof.app", Windows — "dist/GPS Spoof/GPS Spoof.exe" (собирать на Windows).
import sys

from PyInstaller.utils.hooks import collect_all, copy_metadata

NAME = "GPS Spoof"
VERSION = "0.1.0"

datas = [("map.html", "."), ("presets.json", ".")]
binaries, hiddenimports = [], []
# эти пакеты подгружают модули и файлы динамически: берём их целиком
for package in ("pymobiledevice3", "pytun_pmd3", "developer_disk_image"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports
# часть зависимостей спрашивает свою версию при импорте (apple_compress): берём метаданные всех
datas += copy_metadata("pymobiledevice3", recursive=True)

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
ICON = "assets/icon.icns" if sys.platform == "darwin" else "assets/icon.ico"
exe = EXE(pyz, a.scripts, exclude_binaries=True, name=NAME, console=False, icon=ICON)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=ICON,
        bundle_identifier="com.gps-spoof.app",
        version=VERSION,
        info_plist={
            "NSHighResolutionCapable": True,
            # интерфейсу нужен WebKit из macOS 12.3 и новее
            "LSMinimumSystemVersion": "12.3",
            "NSLocalNetworkUsageDescription": "Нужно, чтобы находить ваши iPhone и iPad в локальной сети.",
            "NSBonjourServices": ["_apple-mobdev2._tcp", "_remotepairing._tcp", "_remoted._tcp"],
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
