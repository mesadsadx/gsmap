#!/usr/bin/env python3
"""serve.py — статичный сервер для web/.

Почему не `python3 -m http.server`: карта опрашивает player.json и
markers.json 5 раз в секунду, а на старте тянет points.json на 5 МБ.
Одиночный HTTPServer обрабатывает запросы по очереди — опрос встаёт за
загрузкой данных, и карта дёргается. Здесь потоки и отключённый лог доступа.
"""
import argparse
import functools
import http.server
import os
import socketserver
import sys


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass                       # 5 запросов в секунду в консоль — шум

    def end_headers(self):
        # без кэша: player.json и markers.json меняются каждые 200 мс
        if self.path.endswith(".json"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser(description="статичный сервер карты")
    ap.add_argument("port", nargs="?", type=int, default=8000)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--dir", default=None, help="корень (по умолчанию рядом со скриптом)")
    args = ap.parse_args()

    root = args.dir or os.path.dirname(os.path.abspath(__file__))
    handler = functools.partial(Handler, directory=root)

    with Server((args.bind, args.port), handler) as httpd:
        print(f"карта: http://localhost:{args.port}/", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
