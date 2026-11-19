"""MiniMax HTTP client; paid use requires an explicit opt-in from the caller."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx


class MiniMaxError(RuntimeError):
    pass


class MiniMaxClient:
    def __init__(self, *, api_key: str, model: str, base_url="https://api.minimaxi.com/v1",
                 allow_paid=False, offline=False, timeout=60.0):
        url = urlsplit(base_url)
        loopback = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if (url.username or url.password or url.query or url.fragment or not url.hostname
                or url.scheme not in {"https", "http"} or (url.scheme != "https" and not (offline and loopback))):
            raise ValueError("MiniMax endpoint requires HTTPS, or explicit offline loopback HTTP")
        if offline and not loopback:
            raise ValueError("offline provider must be a loopback test server")
        if not model or not isinstance(model, str) or not isinstance(api_key, str) or not api_key:
            raise ValueError("model and API key must be configured")
        if isinstance(timeout, bool) or not 0 < timeout <= 300:
            raise ValueError("timeout must be in (0,300]")
        self.url = base_url.rstrip("/") + "/text/chatcompletion_v2"
        self.key, self.model = api_key, model
        self.allow_paid, self.offline, self.timeout = allow_paid, offline, timeout

    async def chat(self, messages: list[dict]) -> dict:
        if not self.offline and not self.allow_paid:
            raise MiniMaxError("paid model calls require explicit authorization")
        if (not isinstance(messages, list) or not messages or
                any(not isinstance(item, dict) or item.get("role") not in {"system", "user", "assistant"}
                    or not isinstance(item.get("content"), str) or not item["content"] for item in messages)):
            raise ValueError("invalid chat messages")
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False, trust_env=False) as client:
                async with client.stream("POST", self.url, headers={"Authorization": "Bearer " + self.key},
                                         json={"model": self.model, "messages": messages,
                                               "temperature": 0.1, "max_tokens": 4096, "stream": False}) as response:
                    if not response.is_success:
                        raise MiniMaxError(f"model HTTP status {response.status_code}")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 4_000_000:
                            raise MiniMaxError("model response exceeds size limit")
            payload = json.loads(data)
            if not isinstance(payload, dict):
                raise MiniMaxError("model response must be an object")
            base = payload.get("base_resp", {})
            if not isinstance(base, dict) or base.get("status_code", 0) != 0:
                raise MiniMaxError("model service rejected the request")
            choices = payload.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise MiniMaxError("model response is missing choices")
            choice = choices[0]
            if choice.get("finish_reason") == "length":
                raise MiniMaxError("model returned a truncated response")
            message = choice.get("message", {})
            text = message.get("content") if isinstance(message, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise MiniMaxError("model returned no code proposal")
            usage = payload.get("usage", {})
            return {"text": text, "usage": usage if isinstance(usage, dict) else {}, "model": self.model,
                    "provenance": "offline-http-diagnostic" if self.offline else "real-minimax-api"}
        except httpx.TimeoutException:
            raise MiniMaxError("model request timed out") from None
        except httpx.HTTPError:
            raise MiniMaxError("model transport failed") from None
        except (json.JSONDecodeError, UnicodeError):
            raise MiniMaxError("model response is not valid JSON") from None
