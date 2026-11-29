#!/bin/bash
# Убирает фоновую службу туннеля. Запуск: sudo ./uninstall-autostart.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Нужны права администратора. Запустите так: sudo \"$0\"" >&2
  exit 1
fi

LABEL="com.gps-spoof.tunneld"
PLIST="/Library/LaunchDaemons/$LABEL.plist"

launchctl bootout "system/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Служба $LABEL удалена. Туннель больше не стартует сам."
