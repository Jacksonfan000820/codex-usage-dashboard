"""Local-only Codex activity dashboard. No third-party packages."""
import argparse
import http.client
import json
import os
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import sys
from urllib.parse import parse_qs, urlsplit
import webbrowser

import projects
from naming import ArchiveDisabled, RenameDisabled, Unavailable
from service import Board

HOST, PORT = "127.0.0.1", 17644
BASE = Path(__file__).resolve().parent
FILES = {"/": ("index.html", "text/html"), "/ui.css": ("ui.css", "text/css"),
         "/ui.js": ("ui.js", "text/javascript")}
HEALTH = b"codex-local-usage-v1"
for module in ("tree", "insights", "analysis", "health", "recommend", "names"):
    for ext, mime in (("css", "text/css"), ("js", "text/javascript")):
        name = f"{module}.{ext}"
        FILES["/" + name] = (name, mime)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body=b"", content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host = f"{HOST}:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Origin") not in (None, "http://" + host):
            return self.send(403)
        route = urlsplit(self.path)
        if route.path == "/health":
            return self.send(200, HEALTH)
        if route.path in FILES:
            name, mime = FILES[route.path]
            return self.send(200, (BASE / name).read_bytes(), mime)
        if route.path not in ("/api/usage", "/api/session-index", "/api/names"):
            return self.send(404)
        if (self.headers.get("X-Codex-Dashboard") != "1" or
                self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
            return self.send(403)
        if route.path == "/api/names":
            if route.query:
                return self.send(400)
            try:
                catalog = self.server.board.names.catalog()
            except Unavailable:
                return self.send(503)
            return self.send(200, json.dumps(catalog, ensure_ascii=False).encode(), "application/json")
        if route.path == "/api/session-index":
            if route.query:
                return self.send(400)
            rows = projects.main_index(self.server.board.monitor.home)
            if rows is None:
                return self.send(503)
            self.server.board.names.decorate(rows)
            return self.send(200, json.dumps(rows, ensure_ascii=False).encode(), "application/json")
        try:
            query = parse_qs(route.query)
            day = date.fromisoformat(query["day"][0]) if "day" in query else date.today()
            span = int(query.get("span", ["7"])[0])
            if span not in (0, 7, 30, 90):
                return self.send(400)
            if not date(2021, 1, 1) <= day <= date.today():
                return self.send(400)
        except (ValueError, IndexError):
            return self.send(400)
        snapshot = self.server.board.snapshot(day, span=span, progressive=True)
        self.send(200, json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode(), "application/json")

    def do_POST(self):
        host = f"{HOST}:{self.server.server_port}"
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                return self.send(400)
            # Windows can reset a socket that is closed with an unread POST body.
            # Drain a bounded body before replying, then check origin before parsing.
            self.connection.settimeout(5)
            raw = self.rfile.read(size)
            if (self.headers.get("Host") != host or self.headers.get("Origin") != "http://" + host
                    or self.headers.get("X-Codex-Dashboard") != "1"
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")
                    or self.headers.get("Content-Type") != "application/json"):
                return self.send(403)
            body = json.loads(raw)
            if not isinstance(body, dict):
                return self.send(400)
            if self.path == "/api/alerts":
                result = self.server.board.alerts.update(body)
            elif self.path == "/api/model":
                if not self.server.board.allow_switch:
                    return self.send(403)
                result = self.server.board.change(body)
            elif self.path in ("/api/open-thread", "/api/prepare-name", "/api/suggest-name",
                              "/api/preview-names", "/api/rename", "/api/prepare-archive", "/api/archive"):
                result = self.server.board.names.perform(self.path[5:], body)
            else:
                return self.send(404)
        except (RenameDisabled, ArchiveDisabled):
            return self.send(403)
        except (ValueError, TypeError):
            return self.send(400)
        except OSError:
            return self.send(503)
        self.send(200, json.dumps(result).encode(), "application/json")


class LocalServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR can allow two simultaneous listeners.
    allow_reuse_address = os.name != "nt"


def create_server(home, port=PORT, state=None, *, allow_switch=False, allow_rename=False, allow_archive=False):
    server = LocalServer((HOST, port), Handler)
    server.board = Board(home, state or BASE / "local" / "alerts.json",
                         allow_switch=allow_switch, allow_rename=allow_rename, allow_archive=allow_archive)
    return server


def running(port=PORT):
    conn = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        conn.request("GET", "/health")
        return conn.getresponse().read(128) == HEALTH
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--official", action="store_true", help="Use signed-in Codex to read limits every 10 minutes")
    parser.add_argument("--allow-switch", action="store_true", help="Allow confirmed changes to Codex thread settings")
    parser.add_argument("--allow-rename", action="store_true", help="Allow confirmed Codex project and thread renames")
    parser.add_argument("--allow-archive", action="store_true", help="Allow confirmed Codex thread archive and restore")
    parser.add_argument("--open", action="store_true", help="Open the page in your default browser")
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    url = f"http://{HOST}:{PORT}/"
    try:
        server = create_server(home, allow_switch=args.allow_switch, allow_rename=args.allow_rename,
                               allow_archive=args.allow_archive)
    except OSError:
        if not running():
            raise
        server = None
    if sys.stdout:
        print("Codex dashboard  " + url, flush=True)
        if server:
            print(f"Account polling: {args.official}  Model changes: {args.allow_switch}  "
                  f"Renames: {args.allow_rename}  Archive: {args.allow_archive}  Ctrl+C to stop", flush=True)
        else:
            print("Already running. Existing permissions are unchanged. Stop the first process to change them.", flush=True)
    if args.open:
        webbrowser.open(url)
    if server:
        threading.Thread(target=server.board.run, args=(args.official,), daemon=True).start()
        with server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
