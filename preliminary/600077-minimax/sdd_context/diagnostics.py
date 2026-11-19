"""Explicit offline HTTP provider for repeatable integration diagnostics."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

from .minimax_client import MiniMaxClient
from .store import canonical


@contextmanager
def offline_provider():
    requests = []
    candidate = (Path(__file__).resolve().parents[1] / "fixtures" / "completed_catalog.py").read_text(encoding="utf-8")
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            context = json.loads(body["messages"][1]["content"])
            allowed = {row["path"]: row["sha256"] for row in context["allowed_code_paths"]}
            changes = {"changes": [{"path": "catalog.py", "old_sha256": allowed["catalog.py"], "content": candidate}]}
            response = canonical({"choices": [{"finish_reason": "stop", "message": {"content": canonical(changes)}}],
                                  "usage": {"diagnostic_only": True, "billable_tokens": 0}, "base_resp": {"status_code": 0}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield MiniMaxClient(api_key="offline-diagnostic-key", model="offline-fixture",
                            base_url=f"http://127.0.0.1:{server.server_port}/v1", offline=True), requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
