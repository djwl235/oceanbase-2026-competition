"""Local Dify HTTP bridge. All state transitions run on one asyncio loop."""
import asyncio
import hmac
import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_contexts
from game import Game, RevisionConflict
from story import Story


def handler_for(game, loop, token, story=None):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            # Bound idle clients before the base handler parses request headers.
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass

        def send_json(self, status, value):
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/model-health":
                try:
                    base = os.environ.get("STORY_MODEL_URL", "http://detective_story_model:8080")
                    with urllib.request.urlopen(base + "/health", timeout=2) as response:
                        ready = json.load(response).get("status") == "ok"
                except Exception:
                    ready = False
                return self.send_json(200 if ready else 503, {"service": "story-model", "ready": ready})
            self.send_json(200 if self.path == "/health" else 404,
                {"service": "database-detective", "state_store": "PowerContext"})

        def do_POST(self):
            if self.path not in {"/turn", "/state", "/commit", "/search", "/remember"}:
                return self.send_json(404, {"error": "route not found"})
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode("utf-8"),
                                       ("Bearer " + token).encode("utf-8")):
                return self.send_json(401, {"error": "authentication required"})
            try:
                self.connection.settimeout(15)
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    return self.send_json(413, {"error": "request too large or empty"})
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError("incomplete request body")
                payload = json.loads(body.decode("utf-8"))
                fields = ({"player", "query", "request_id"}
                          if self.path in {"/search", "/remember"}
                          else {"player", "action", "request_id"})
                if self.path == "/commit":
                    fields |= {"base_revision", "state", "response"}
                elif self.path == "/remember":
                    fields.add("answer")
                if not isinstance(payload, dict) or set(payload) != fields:
                    raise ValueError("invalid request fields")
                # Wait for a committed result: a Dify HTTP timeout may retry the
                # same id, but cannot leave a second independent transition.
                method = {"/turn": game.turn, "/state": game.snapshot, "/commit": game.commit,
                          "/search": story.search if story else None,
                          "/remember": story.remember if story else None}[self.path]
                if method is None:
                    raise RuntimeError("story memory is not initialized")
                result = asyncio.run_coroutine_threadsafe(method(**payload), loop).result()
                self.send_json(200, result)
            except RevisionConflict:
                self.send_json(409, {"error": "state advanced; retry from a new snapshot"})
            except (ValueError, UnicodeError):
                self.send_json(400, {"error": "invalid or conflicting turn"})
            except Exception:
                self.send_json(503, {"error": "state store unavailable"})
    return Handler


async def run():
    token = os.environ.get("DETECTIVE_TOKEN", "")
    if len(token) < 24:
        raise ValueError("set DETECTIVE_TOKEN to at least 24 characters")
    path = Path(os.environ.get("DETECTIVE_DB", "./data/detective.db")).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{path}"))
    async with open_builtin_contexts(config) as contexts:
        loop = asyncio.get_running_loop()
        server = ThreadingHTTPServer((os.environ.get("DETECTIVE_HOST", "127.0.0.1"),
            int(os.environ.get("DETECTIVE_PORT", "8768"))), handler_for(Game(contexts), loop, token, Story(contexts)))
        server.daemon_threads = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(f"Database detective listening on {server.server_address}", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.to_thread(server.shutdown)
            await asyncio.to_thread(server.server_close)
            thread.join()


if __name__ == "__main__":
    asyncio.run(run())
