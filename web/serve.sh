#!/usr/bin/env bash
# Запуск веб-карты. Открой напечатанный URL на ноуте (или http://localhost:8000 локально).
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8000}"
echo "карта: http://localhost:$PORT/"
IP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "${IP:-}" ] && echo "по сети: http://$IP:$PORT/"
exec python3 -m http.server "$PORT" --bind 0.0.0.0
