"""Initialize and verify this localhost Dify instance using its real APIs.

Passwords and application keys stay in ignored local files. The exported DSL
omits secrets; the evidence transcript is built only from actual HTTP responses.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx
import yaml

from instance_config import load, urls
from local_files import atomic_write_text

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ROOT / "runtime" / "local.secrets.json"
LOCAL = ROOT / "runtime" / "application.local.json"


def compose(*arguments: str) -> None:
    subprocess.run(["docker", "compose", "--project-name", load(ROOT)["project_name"], "--env-file",
                    str(ROOT / ".runtime/dify-1.18.0/docker/.env"), "-f",
                    str(ROOT / ".runtime/dify-1.18.0/docker/docker-compose.yaml"), "-f",
                    str(ROOT / "runtime/local.override.yaml"), *arguments], check=True)


class Console:
    def __init__(self, base: str, credentials: dict) -> None:
        self.base = base.rstrip("/")
        self.credentials = credentials
        self.client = httpx.Client(base_url=self.base, timeout=180, trust_env=False)
        self.calls = []

    def call(self, method: str, path: str, *, allow_missing_app: bool = False, **kwargs):
        # Authenticated console APIs require the cookie-matching CSRF token.
        for cookie in self.client.cookies.jar:
            if "csrf" in cookie.name.lower():
                self.client.headers["X-CSRF-Token"] = cookie.value
        start = time.monotonic()
        response = self.client.request(method, path, **kwargs)
        self.calls.append({"method": method, "path": path, "status": response.status_code,
                           "elapsed_ms": round((time.monotonic() - start) * 1000, 2)})
        if response.is_error:
            if (allow_missing_app and method == "POST" and path == "/console/api/apps/imports"
                    and response.status_code == 400):
                try:
                    result = response.json()
                except ValueError:
                    result = None
                if (isinstance(result, dict) and result.get("status") == "failed"
                        and result.get("error") == "App not found"):
                    return result
            safe = response.text[:3000]
            for value in self.credentials.values():
                if isinstance(value, str) and value:
                    safe = safe.replace(value, "[redacted]")
            raise RuntimeError(f"Dify {method} {path} failed HTTP {response.status_code}: {safe}")
        return response.json()

    def initialize(self):
        status = self.call("GET", "/console/api/setup")
        initial_step = status["step"]
        if status["step"] == "not_started":
            self.call("POST", "/console/api/setup", json={"email": self.credentials["ADMIN_EMAIL"],
                      "name": "Local Detective Developer", "password": self.credentials["ADMIN_PASSWORD"],
                      "language": "zh-Hans"})
        self.call("POST", "/console/api/login", json={"email": self.credentials["ADMIN_EMAIL"],
                  "password": base64.b64encode(self.credentials["ADMIN_PASSWORD"].encode()).decode(),
                  "remember_me": False})
        return initial_step


def main() -> None:
    from story_runtime import main as story_main
    story_main()


if __name__ == "__main__":
    main()
