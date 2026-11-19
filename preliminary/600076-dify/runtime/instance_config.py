"""Non-secret deployment settings shared by preparation, startup and verification."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import re

DEFAULTS = {"project_name": "ob-detective-local", "web_port": 18080,
            "memory_port": 18768, "subnet": "172.29.246.0/24", "memory_ip": "172.29.246.20"}


def validate(settings: dict) -> dict:
    if set(settings) != set(DEFAULTS):
        raise ValueError("instance settings must contain exactly the documented five fields")
    if not isinstance(settings["project_name"], str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,62}", settings["project_name"]):
        raise ValueError("project name must use 1-63 lowercase letters, numbers, underscores or hyphens")
    for name in ("web_port", "memory_port"):
        if type(settings[name]) is not int or not 1024 <= settings[name] <= 65535:
            raise ValueError(f"{name} must be an unprivileged TCP port")
    if settings["web_port"] == settings["memory_port"]:
        raise ValueError("web and memory ports must differ")
    network = ipaddress.ip_network(settings["subnet"], strict=True)
    address = ipaddress.ip_address(settings["memory_ip"])
    private_ranges = tuple(ipaddress.ip_network(x) for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    if network.version != 4 or network.prefixlen != 24 or not any(network.subnet_of(x) for x in private_ranges):
        raise ValueError("use a dedicated RFC1918 IPv4 /24 subnet")
    if address not in network or address in (network.network_address, network.broadcast_address):
        raise ValueError("memory IP must be a usable address inside the chosen subnet")
    return dict(settings)


def load(root: Path) -> dict:
    path = root / "runtime/instance.local.json"
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(DEFAULTS)
    return validate(settings)


def urls(settings: dict) -> dict:
    return {"console_url": f"http://localhost:{settings['web_port']}",
            "memory_url": f"http://localhost:{settings['memory_port']}",
            "backend_url": f"http://{settings['memory_ip']}:8768"}
