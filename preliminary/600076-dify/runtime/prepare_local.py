"""Prepare a version-bound localhost Dify environment without printing secrets."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys

from instance_config import DEFAULTS, load, urls, validate
from local_files import atomic_write_text

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".runtime" / "dify-1.18.0"
PIN = "50abea97062110044f15d0e03ccecadd9ccc87ca"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in DEFAULTS:
        parser.add_argument("--" + name.replace("_", "-"), type=int if name.endswith("port") else str)
    arguments = vars(parser.parse_args())
    settings_file = ROOT / "runtime/instance.local.json"
    settings = load(ROOT)
    requested = validate({key: arguments[key] if arguments[key] is not None else settings[key] for key in DEFAULTS})
    if settings_file.exists() and requested != settings:
        raise ValueError("this checkout already has an instance; use a fresh checkout for a different instance")
    settings = requested
    addresses = urls(settings)
    if not SOURCE.exists():
        checkout_options = ["--config", "core.longpaths=true"] if sys.platform == "win32" else []
        subprocess.run(["git", "clone", *checkout_options, "--depth", "1", "--branch", "1.18.0",
                        "https://github.com/langgenius/dify.git", str(SOURCE)], check=True)
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE, text=True).strip()
    if actual != PIN:
        raise RuntimeError("Dify checkout differs from the reviewed 1.18.0 commit")
    credentials_file = ROOT / "runtime" / "local.secrets.json"
    target_env = SOURCE / "docker" / ".env"
    if target_env.exists() and not credentials_file.exists():
        raise ValueError("existing .env has no matching local credentials; restore the matching files "
                         "or use a fresh checkout/project")
    if credentials_file.exists():
        credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
    else:
        names = ["SECRET_KEY", "DB_PASSWORD", "REDIS_PASSWORD", "PLUGIN_DAEMON_KEY",
                 "PLUGIN_DIFY_INNER_API_KEY", "SANDBOX_API_KEY", "DIFY_AGENT_API_TOKEN",
                 "DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN", "DIFY_AGENT_SERVER_SECRET_KEY", "DETECTIVE_TOKEN"]
        credentials = {name: secrets.token_urlsafe(32) for name in names}
        credentials["ADMIN_EMAIL"] = "dev@example.invalid"
        credentials["ADMIN_PASSWORD"] = secrets.token_urlsafe(28) + "A9"
        atomic_write_text(credentials_file, json.dumps(credentials, indent=2) + "\n", overwrite=False)
    values = {**{key: value for key, value in credentials.items() if not key.startswith("ADMIN_")},
              "CODE_EXECUTION_API_KEY": credentials["SANDBOX_API_KEY"],
              "CELERY_BROKER_URL": "redis://:" + credentials["REDIS_PASSWORD"] + "@redis:6379/1",
              "COMPOSE_PROFILES": "postgresql,collaboration", "DB_TYPE": "postgresql",
              "EXPOSE_NGINX_PORT": str(settings["web_port"]), "EXPOSE_PLUGIN_DEBUGGING_HOST": "127.0.0.1",
              "CONSOLE_API_URL": addresses["console_url"], "CONSOLE_WEB_URL": addresses["console_url"],
              "SERVICE_API_URL": addresses["console_url"], "APP_API_URL": addresses["console_url"],
              "APP_WEB_URL": addresses["console_url"], "NEXT_PUBLIC_SOCKET_URL": f"ws://localhost:{settings['web_port']}",
              "DETECTIVE_WEB_PORT": str(settings["web_port"]), "DETECTIVE_MEMORY_PORT": str(settings["memory_port"]),
              "DETECTIVE_MEMORY_IP": settings["memory_ip"], "DETECTIVE_SUBNET": settings["subnet"],
              "DETECTIVE_PROJECT_NAME": settings["project_name"],
              "SERVER_WORKER_AMOUNT": "1", "SERVER_WORKER_CONNECTIONS": "10", "CELERY_WORKER_AMOUNT": "1",
              "POSTGRES_SHARED_BUFFERS": "64MB", "POSTGRES_MAX_CONNECTIONS": "60",
              "NEXT_TELEMETRY_DISABLED": "1", "SANDBOX_ENABLE_NETWORK": "true",
              "SSRF_PROXY_ALLOW_PRIVATE_IPS": settings["memory_ip"] + "/32"}
    source_env = SOURCE / "docker" / ".env.example"
    lines, seen = [], set()
    for line in source_env.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0]
            if key in values:
                line = key + "=" + values[key]
                seen.add(key)
        lines.append(line)
    lines.extend(key + "=" + value for key, value in values.items() if key not in seen)
    if not target_env.exists():
        atomic_write_text(target_env, "\n".join(lines) + "\n", overwrite=False)
    else:
        existing = dict(line.split("=", 1) for line in target_env.read_text(encoding="utf-8").splitlines()
                        if "=" in line and not line.lstrip().startswith("#"))
        critical = [name for name in credentials if not name.startswith("ADMIN_")]
        critical += ["CODE_EXECUTION_API_KEY", "CONSOLE_API_URL", "CONSOLE_WEB_URL", "SERVICE_API_URL",
                     "APP_API_URL", "APP_WEB_URL", "NEXT_PUBLIC_SOCKET_URL", "EXPOSE_NGINX_PORT",
                     "SSRF_PROXY_ALLOW_PRIVATE_IPS", "SANDBOX_ENABLE_NETWORK", "DB_TYPE", "COMPOSE_PROFILES",
                     "CELERY_BROKER_URL"]
        mismatch = [name for name in critical if existing.get(name) != values[name]]
        legacy_defaults = {"DETECTIVE_PROJECT_NAME": DEFAULTS["project_name"],
                           "DETECTIVE_WEB_PORT": str(DEFAULTS["web_port"]),
                           "DETECTIVE_MEMORY_PORT": str(DEFAULTS["memory_port"]),
                           "DETECTIVE_MEMORY_IP": DEFAULTS["memory_ip"], "DETECTIVE_SUBNET": DEFAULTS["subnet"]}
        mismatch += [name for name, default in legacy_defaults.items()
                     if existing.get(name, default) != values[name]]
        # Earlier generated environments retained Dify's sample broker password.
        # Upgrade only that exact known default after all other paired settings match.
        template_values = dict(line.split("=", 1) for line in source_env.read_text(encoding="utf-8").splitlines()
                               if "=" in line and not line.lstrip().startswith("#"))
        if mismatch == ["CELERY_BROKER_URL"] and existing.get("CELERY_BROKER_URL") == template_values.get("CELERY_BROKER_URL"):
            repaired = ["CELERY_BROKER_URL=" + values["CELERY_BROKER_URL"]
                        if line.startswith("CELERY_BROKER_URL=") else line
                        for line in target_env.read_text(encoding="utf-8").splitlines()]
            atomic_write_text(target_env, "\n".join(repaired) + "\n")
        elif mismatch:
            raise ValueError("existing .env does not match this instance's local configuration: "
                             + ", ".join(mismatch) + "; restore the matching files or use a fresh checkout/project")
    if not settings_file.exists():
        atomic_write_text(settings_file, json.dumps(settings, indent=2) + "\n", overwrite=False)
    info = {"dify_version": "1.18.0", "dify_commit": actual, "project": settings["project_name"],
            **addresses,
            "persistent_storage": "dedicated Compose named volumes", "secrets_committed": False}
    atomic_write_text(ROOT / "runtime" / "runtime-info.json", json.dumps(info, indent=2) + "\n")
    print(json.dumps(info))


if __name__ == "__main__":
    main()
