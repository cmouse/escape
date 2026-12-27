# SPDX-License-Identifier: AGPL-3.0-only
"""Runs the game on this computer: python3 -m escape"""
import argparse
import sys
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from .app import App
from .world import WorldError


class Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class Handler(WSGIRequestHandler):
    def address_string(self):
        return self.client_address[0]


def main():
    p = argparse.ArgumentParser(prog="python3 -m escape", description=__doc__)
    p.add_argument("--world", default="worlds/demo", help="world pack folder")
    p.add_argument("--database", default="playthroughs.sqlite3", help="SQLite file for player progress")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--source-url", default="", help="where players can get the framework's source code")
    p.add_argument("--https", action="store_true", help="players use HTTPS, so mark the cookie as secure")
    p.add_argument("--proxies", type=int, default=0, help="how many proxies in front add to X-Forwarded-For")
    a = p.parse_args()
    try:
        app = App(a.world, a.database, a.source_url, a.https, a.proxies)
    except WorldError as err:
        sys.exit(str(err))
    app.store.start_cleaning()
    with make_server(a.host, a.port, app, Server, Handler) as server:
        print(f"Open http://{a.host}:{server.server_port}/ in your browser. Press Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()


if __name__ == "__main__":
    main()
