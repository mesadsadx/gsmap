#!/usr/bin/env bash
# Запуск веб-карты. Открой напечатанный URL на ноуте (или http://localhost:8000 локально).
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8000}"

IP=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
echo "карта: http://localhost:$PORT/"
if [ -n "${IP:-}" ]; then
  echo "по сети: http://$IP:$PORT/"
fi

# Потоковый сервер (web/serve.py), а не `python3 -m http.server`: карта
# опрашивает player.json и markers.json 5 раз в секунду, а на старте тянет
# points.json на 5 МБ. Одиночный сервер ставит их в очередь — карта дёргается.
exec python3 "$(dirname "$0")/serve.py" "$PORT"
