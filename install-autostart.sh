#!/bin/bash
# Ставит туннель pymobiledevice3 (iOS 17+, USB и Wi-Fi) как фоновую службу macOS:
# запускается при загрузке Mac, перезапускается при падении, пароль больше не нужен.
# Запуск: sudo ./install-autostart.sh      Удаление: sudo ./uninstall-autostart.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Нужны права администратора. Запустите так: sudo \"$0\"" >&2
  exit 1
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
PMD3="$DIR/.venv/bin/pymobiledevice3"
LABEL="com.gps-spoof.tunneld"
PLIST="/Library/LaunchDaemons/$LABEL.plist"
LOG="/var/log/gps-spoof-tunneld.log"

if [ ! -x "$PMD3" ]; then
  echo "Не найден $PMD3. Сначала создайте окружение (см. README)." >&2
  exit 1
fi

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PMD3</string>
    <string>remote</string>
    <string>tunneld</string>
    <string>--wifi</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG</string>
  <key>StandardErrorPath</key>
  <string>$LOG</string>
</dict>
</plist>
EOF
chown root:wheel "$PLIST"
chmod 644 "$PLIST"

# перезапуск, если уже была установлена
launchctl bootout "system/$LABEL" 2>/dev/null || true
launchctl bootstrap system "$PLIST"
launchctl enable "system/$LABEL"

echo "Служба установлена: $LABEL"
echo "Лог: $LOG"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -s -m 2 http://127.0.0.1:49151/ >/dev/null; then
    echo "Туннель запущен (http://127.0.0.1:49151)."
    exit 0
  fi
  sleep 2
done
echo "Служба установлена, но туннель пока не отвечает. Смотрите лог: $LOG" >&2
