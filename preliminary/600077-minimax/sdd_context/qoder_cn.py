"""Tool-free MiniMax code proposals through the authorized official Qoder CN CLI."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from .minimax_client import MiniMaxError
from .store import canonical

MODEL = "MiniMax-M3.1-Flash"


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise MiniMaxError("duplicate field in Qoder final JSON")
        value[key] = item
    return value


def public_final(raw: bytes) -> dict:
    """Keep final public output/usage only; never retain thinking/message history."""
    if len(raw) > 4_000_000:
        raise MiniMaxError("Qoder output exceeds size limit")
    try:
        payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (ValueError, UnicodeError) as error:
        raise MiniMaxError("Qoder did not return a single valid JSON document") from error
    records = payload if isinstance(payload, list) else [payload]
    finals = [x for x in records if isinstance(x, dict) and
              (x.get("type") == "result" or (not isinstance(payload, list) and isinstance(x.get("result"), str)))]
    if len(finals) != 1:
        raise MiniMaxError("Qoder must expose exactly one public result record")
    final = finals[0]
    # Whitelist public final metadata; do not serialize reasoning/content blocks.
    result = {k: final[k] for k in (
        "type", "subtype", "is_error", "result", "session_id", "sessionId", "model",
        "usage", "model_usage", "modelUsage", "duration_ms", "duration_api_ms",
        "num_turns", "stop_reason", "finish_reason", "total_cost_usd", "tools", "errors",
    ) if k in final}
    initial = [x for x in records if isinstance(x, dict) and x.get("type") == "system" and x.get("subtype") == "init"]
    if initial:
        result["public_init"] = {k: initial[-1][k] for k in ("model", "tools", "session_id", "sessionId") if k in initial[-1]}
    return result


def validate_final(final: dict, session_id: str, selection_receipt: dict | None = None) -> dict:
    if final.get("is_error") is True or final.get("subtype") not in {"success", None}:
        raise MiniMaxError("Qoder reported an unsuccessful result")
    if final.get("finish_reason") in {"length", "max_tokens"} or final.get("stop_reason") in {"length", "max_tokens"}:
        raise MiniMaxError("Qoder returned a truncated result")
    reported_session = final.get("session_id", final.get("sessionId"))
    if reported_session != session_id:
        raise MiniMaxError("Qoder final session does not match the requested session")
    reported_model = final.get("model", final.get("public_init", {}).get("model"))
    model_usage = final.get("modelUsage", final.get("model_usage", {}))
    if reported_model is None and isinstance(model_usage, dict) and len(model_usage) == 1:
        reported_model = next(iter(model_usage))
    selection_only = False
    if reported_model == "mmodel" and selection_receipt is not None:
        args = selection_receipt.get("arguments", [])
        required = {"--model": MODEL, "--tools": "", "--session-id": session_id,
                    "--permission-mode": "dont_ask", "--max-model-request-retries": "0",
                    "--mcp-config": '{"mcpServers":{}}', "--output-format": "json"}
        valid = isinstance(args, list) and selection_receipt.get("requested_model") == MODEL
        valid = valid and selection_receipt.get("tools") == [] and selection_receipt.get("mcp_servers") == []
        valid = valid and MODEL in selection_receipt.get("available_models", [])
        for flag, value in required.items():
            valid = valid and args.count(flag) == 1
            if valid:
                index = args.index(flag)
                valid = index + 1 < len(args) and args[index + 1] == value
        valid = valid and "--strict-mcp-config" in args
        valid = valid and not any(x in args for x in ("--yolo", "--dangerously-skip-permissions", "bypass_permissions"))
        if not valid:
            raise MiniMaxError("generic CLI model alias requires exact controlled MiniMax selection evidence")
        reported_model, selection_only = MODEL, True
    if reported_model != MODEL:
        raise MiniMaxError("Qoder must publicly confirm the fixed MiniMax model")
    if isinstance(model_usage, dict) and any(name not in {MODEL, "mmodel"} for name in model_usage):
        raise MiniMaxError("Qoder reported usage for another model")
    if "tools" in final.get("public_init", {}) and final["public_init"]["tools"] != []:
        raise MiniMaxError("Qoder unexpectedly enabled tools")
    if "tools" in final and final["tools"] != []:
        raise MiniMaxError("Qoder unexpectedly enabled tools")
    text = final.get("result")
    if not isinstance(text, str) or not text.strip():
        raise MiniMaxError("Qoder returned no final code proposal")
    try:
        proposal = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, UnicodeError) as error:
        raise MiniMaxError("Qoder proposal must be one complete JSON object without markdown") from error
    if not isinstance(proposal, dict) or set(proposal) != {"changes"} or not isinstance(proposal["changes"], list):
        raise MiniMaxError("Qoder proposal must contain only changes")
    usage = final.get("usage", {})
    if not isinstance(usage, dict) or not usage:
        raise MiniMaxError("Qoder final result must include public usage")
    return {"text": text, "usage": usage, "model": reported_model,
            "qoder_model_usage": model_usage,
            "provider_model_name_independently_echoed": not selection_only,
            "session_id": reported_session, "provenance": "real-minimax-via-qoder-cn",
            "usage_source": "official Qoder CN final JSON usage (not MiniMax direct billing)",
            "model_source": ("exact controlled CLI --model route plus live model catalog; final usage alias is mmodel"
                             if selection_only else "official Qoder CN public final/init/modelUsage metadata")}


def _windows_path(path: Path) -> str:
    if os.name == "nt":
        return str(path.resolve())
    return subprocess.check_output(["wslpath", "-w", str(path.resolve())], text=True).strip()


class QoderCNMiniMaxClient:
    def __init__(self, *, wrapper: Path, artifacts: Path, authorized: bool = False, timeout: float = 240):
        if not authorized:
            raise MiniMaxError("Qoder model use requires the existing user authorization")
        if not wrapper.is_file() or not 0 < timeout <= 600:
            raise ValueError("Qoder wrapper and bounded timeout are required")
        self.wrapper, self.artifacts, self.timeout = wrapper.resolve(), artifacts.resolve(), timeout

    async def chat(self, messages: list[dict]) -> dict:
        if (not isinstance(messages, list) or len(messages) != 2 or messages[0].get("role") != "system"
                or messages[1].get("role") != "user" or any(not isinstance(x.get("content"), str) for x in messages)):
            raise ValueError("expected the exact system/user SDD proposal messages")
        return await asyncio.to_thread(self._run, messages)

    def _run(self, messages: list[dict]) -> dict:
        self.artifacts.mkdir(parents=True, exist_ok=False)
        isolated = self.artifacts / "empty-workspace"
        isolated.mkdir()
        session_id = str(uuid4())
        request = {"model": MODEL, "session_id": session_id, "wrapper": _windows_path(self.wrapper),
                   "cwd": _windows_path(isolated), "system_prompt": messages[0]["content"],
                   "user_prompt": messages[1]["content"]}
        request_path = self.artifacts / "request.json"
        request_path.write_text(canonical(request), encoding="utf-8")
        script = Path(__file__).resolve().parents[1] / "scripts/invoke_qoder_cn.ps1"
        powershell = "pwsh.exe" if os.name == "nt" else "/mnt/c/Program Files/PowerShell/7/pwsh.exe"
        command = [powershell, "-NoProfile", "-NonInteractive", "-File", _windows_path(script),
                   "-RequestPath", _windows_path(request_path),
                   "-ReceiptPath", _windows_path(self.artifacts / "invocation.json")]
        receipt = {"session_id": session_id, "model": MODEL, "requested_tools": [],
                   "command": command, "provenance": "qoder-cn-invocation-attempt", "automatic_retries": 0,
                   "wrapper_sha256": hashlib.sha256(self.wrapper.read_bytes()).hexdigest(),
                   "bridge_sha256": hashlib.sha256(script.read_bytes()).hexdigest()}
        try:
            completed = subprocess.run(command, capture_output=True, timeout=self.timeout, shell=False)
            receipt.update(returncode=completed.returncode, stdout_bytes=len(completed.stdout),
                           stdout_sha256=hashlib.sha256(completed.stdout).hexdigest(),
                           stderr_bytes=len(completed.stderr), stderr_sha256=hashlib.sha256(completed.stderr).hexdigest())
            stderr = completed.stderr.decode("utf-8", errors="replace").lower()
            receipt["stderr_categories"] = [name for name in (
                "unknown option", "missing argument", "argument missing", "invalid model",
                "not logged in", "rate limit", "insufficient credits", "permission denied",
            ) if name in stderr]
            # Retain only documented final public output. Never save raw streams,
            # which could include unrequested internal messages from the CLI.
            # Error exits can still carry a public JSON result. Capture that
            # whitelist before rejecting the exit; never apply an error proposal.
            try:
                final = public_final(completed.stdout)
            except MiniMaxError:
                if completed.returncode:
                    try:
                        error_object = json.loads(completed.stdout.decode("utf-8-sig"))
                        if isinstance(error_object, dict):
                            receipt["public_json_keys"] = sorted(error_object)
                            receipt["public_error"] = {k: error_object[k] for k in ("type", "subtype", "code", "is_error")
                                                       if k in error_object and isinstance(error_object[k], (str, int, bool))}
                    except (ValueError, UnicodeError):
                        pass
                    raise MiniMaxError(f"Qoder CLI exited with status {completed.returncode}") from None
                raise
            (self.artifacts / "public-final.json").write_text(canonical(final), encoding="utf-8")
            if completed.returncode:
                raise MiniMaxError(f"Qoder CLI exited with status {completed.returncode}")
            selection = json.loads((self.artifacts / "invocation.json").read_text(encoding="utf-8-sig"))
            result = validate_final(final, session_id, selection)
            receipt["validated"] = True
            receipt["provenance"] = "real-minimax-via-qoder-cn"
            return result
        except subprocess.TimeoutExpired as error:
            receipt["error"] = "Qoder CLI timed out; no automatic model retry"
            raise MiniMaxError(receipt["error"]) from error
        except Exception as error:
            receipt["error"] = str(error)
            raise
        finally:
            (self.artifacts / "receipt.json").write_text(canonical(receipt), encoding="utf-8")
