"""Standalone stub helpdesk for F004 - a REAL local HTTP connector endpoint.

Serves the contract the HttpJsonConnector speaks:
    GET  /tickets                 -> ticket list (from helpdesk_seed.json)
    POST /tickets/{id}/notes      -> {"ok": true}, records received notes

Usage: python helpdesk_stub.py [port]
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SEED = json.loads((Path(__file__).parent / "helpdesk_seed.json").read_text())
NOTES_RECEIVED: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/tickets":
            self._json(SEED["tickets"])
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        if self.path.endswith("/notes"):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            NOTES_RECEIVED.append({"path": self.path, **body})
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args):  # silence
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    print(f"F004 stub helpdesk on :{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
