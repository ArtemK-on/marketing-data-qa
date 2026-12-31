"""Loopback-only browser interface for the same audit engine as the CLI."""
import argparse
from datetime import date
from decimal import InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import csv
import io
import json
from pathlib import Path
import secrets
import webbrowser

from .__main__ import audit, html_report
from . import __version__

MAX_REQUEST = 20 * 1024 * 1024
PAGE = Path(__file__).with_name("web.html")
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run_audit(payload):
    if not isinstance(payload, dict):
        raise ValueError("Expected an object.")
    fields = ("ads", "leads", "payments", "start", "end", "as_of")
    if any(not isinstance(payload.get(k), str) for k in fields):
        raise ValueError("Select all three files and dates.")
    window = payload.get("window_days")
    if type(window) is not int:
        raise ValueError("Window must be a whole number of days.")
    streams = [io.StringIO(payload[k].removeprefix("\ufeff"), newline="") for k in fields[:3]]
    dates = [date.fromisoformat(payload[k]) for k in fields[3:]]
    return audit(*streams, *dates, window)


def make_server(port=0):
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Do not log request paths or uploaded input.

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def send(self, status, body, content_type="application/json; charset=utf-8", csp=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if csp:
                self.send_header("Content-Security-Policy", csp)
            self.end_headers()
            self.wfile.write(body)

        def reply(self, status, obj):
            self.send(status, json.dumps(obj, ensure_ascii=False))

        def valid_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.valid_host():
                return self.reply(403, {"error": "Invalid host."})
            if self.path == "/":
                page = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", token).replace("__VERSION__", __version__)
                return self.send(200, page, "text/html; charset=utf-8",
                                 "default-src 'none'; script-src 'nonce-" + token +
                                 "'; style-src 'unsafe-inline'; connect-src 'self'; frame-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if self.path == "/demo":
                try:
                    return self.reply(200, {k: (EXAMPLES / (k + ".csv")).read_text(encoding="utf-8") for k in ("ads", "leads", "payments")})
                except OSError:
                    return self.reply(404, {"error": "Demo files not found; download the complete repository."})
            return self.reply(404, {"error": "Not found."})

        def do_POST(self):
            if self.path != "/audit":
                return self.reply(404, {"error": "Not found."})
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (not self.valid_host() or self.headers.get("Origin") != origin
                    or not secrets.compare_digest(self.headers.get("X-Local-Token", "").encode("latin-1"), token.encode("ascii"))):
                return self.reply(403, {"error": "Invalid local request. Reload the page."})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error": "Expected JSON."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_REQUEST or self.headers.get("Transfer-Encoding"):
                return self.reply(413, {"error": "Combined request exceeds the 20 MiB limit or is invalid."})
            try:
                payload = json.loads(self.rfile.read(length))
                report = run_audit(payload)
                return self.reply(200, {"report": report, "html": html_report(report)})
            except (ValueError, UnicodeError, csv.Error, InvalidOperation, OverflowError, RecursionError):
                return self.reply(400, {"error": "Could not read input. Check UTF-8 CSV headers, dates, amounts, and date range."})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description="Open a local Marketing Data QA browser interface.")
    parser.add_argument("--port", type=int, default=0, help="Optional loopback port (default: random free port)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with make_server(args.port) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        print(f"Open {address} in your browser. Press Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
