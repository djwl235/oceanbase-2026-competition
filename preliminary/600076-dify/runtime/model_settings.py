"""Explicit deployment-owned model selection; secret values stay out of configuration."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

PROVIDER = "langgenius/openai_api_compatible/openai_api_compatible"
LOCAL_MODEL = "detective-qwen-1.5b"


@dataclass(frozen=True)
class ModelSettings:
    mode: str
    base_url: str
    model: str
    api_key_env: str
    context_size: int
    max_tokens: int

    @property
    def binding_name(self):
        encoded = json.dumps(self.public(), sort_keys=True, separators=(",", ":")).encode()
        return "ob-detective-" + hashlib.sha256(encoded).hexdigest()[:16]

    def key(self, environ=None):
        if self.mode == "local":
            return ""
        value = (os.environ if environ is None else environ).get(self.api_key_env, "").strip()
        if not value:
            raise ValueError("Set " + self.api_key_env + " in this process before configuring the model; never put its value in Git or chat")
        return value

    def public(self):
        return {"mode": self.mode, "base_url": self.base_url, "model": self.model,
                "api_key_env": self.api_key_env, "context_size": self.context_size,
                "max_tokens": self.max_tokens}

    def provider_credentials(self, environ=None):
        value = {"endpoint_url": self.base_url, "endpoint_model_name": self.model,
                 "mode": "chat", "context_size": str(self.context_size),
                 "max_tokens_to_sample": str(self.max_tokens),
                 "agent_thought_support": "not_supported", "compatibility_mode": "strict",
                 "api_type": "chat_completions", "token_param_name": "max_tokens",
                 "user_identity_support": "no_support", "stream_include_usage": "enabled"}
        key = self.key(environ)
        if key:
            value["api_key"] = key
        return value

    def bind_dsl(self, dsl):
        for node in dsl["workflow"]["graph"]["nodes"]:
            if node["data"]["type"] == "llm":
                node["data"]["model"].update(provider=PROVIDER, name=self.binding_name)
                node["data"]["model"]["completion_params"]["max_tokens"] = self.max_tokens
        return dsl


def validate(value):
    fields = {"mode", "base_url", "model", "api_key_env", "context_size", "max_tokens"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("Model configuration must contain only mode, base_url, model, api_key_env, context_size, max_tokens")
    if value["mode"] not in {"api", "local"}:
        raise ValueError("Model mode must be api or local")
    if not all(isinstance(value[x], str) for x in ("base_url", "model", "api_key_env")):
        raise ValueError("Model URL/name/key variable must be strings")
    parsed = urlsplit(value["base_url"])
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use a plain HTTPS API base URL without credentials, query or fragment; HTTP is supported for an explicitly self-hosted endpoint")
    if not value["model"].strip() or len(value["model"]) > 200 or any(c.isspace() for c in value["model"]):
        raise ValueError("Use the exact provider model identifier, without whitespace")
    if value["mode"] == "api" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value["api_key_env"]):
        raise ValueError("api_key_env is an environment variable NAME, not the key value")
    if type(value["context_size"]) is not int or type(value["max_tokens"]) is not int or not 128 <= value["max_tokens"] < value["context_size"]:
        raise ValueError("Require 128 <= max_tokens < context_size")
    if value["mode"] == "local" and (value["base_url"].rstrip("/") != "http://detective_story_model:8080/v1" or value["model"] != LOCAL_MODEL or value["api_key_env"]):
        raise ValueError("local mode uses the bundled fixed model; use api mode for another endpoint")
    return ModelSettings(**{**value, "base_url": value["base_url"].rstrip("/")})


def load(root: Path):
    path = root / "runtime/model.local.json"
    if not path.exists():
        raise ValueError("Select a model first: run runtime/configure_model.py --help; API and local modes are explicit")
    return validate(json.loads(path.read_text(encoding="utf-8-sig")))
