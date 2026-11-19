"""TEST_ONLY parser boundaries; these fixtures are not real MiniMax records."""
import json

import pytest

from sdd_context.minimax_client import MiniMaxError
from sdd_context.qoder_cn import MODEL, public_final, validate_final


def final(**changes):
    result = {
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": "fixture-session", "model": MODEL,
        "usage": {"input_tokens": 10, "output_tokens": 20},
        "result": json.dumps({"changes": [{"path": "catalog.py", "old_sha256": "fixture", "content": "fixture"}]}),
    }
    return {**result, **changes}


def test_keeps_only_public_final_and_never_thinking_or_history():
    payload = [{"type": "assistant", "thinking": "TEST_ONLY should not be kept"},
               {**final(), "reasoning": "TEST_ONLY should not be kept", "messages": []}]
    parsed = public_final(json.dumps(payload).encode())
    assert "thinking" not in json.dumps(parsed) and "reasoning" not in parsed and "messages" not in parsed
    assert validate_final(parsed, "fixture-session")["provenance"] == "real-minimax-via-qoder-cn"


@pytest.mark.parametrize("changes", [
    {"model": "Qwen3"}, {"session_id": "different"}, {"is_error": True},
    {"subtype": "error_max_turns"}, {"finish_reason": "length"},
    {"stop_reason": "max_tokens"}, {"tools": ["Bash"]}, {"usage": {}},
    {"result": "```json\n{}\n```"}, {"result": '{"changes":[]'},
])
def test_rejects_unconfirmed_model_error_truncation_tools_and_non_json(changes):
    with pytest.raises(MiniMaxError):
        validate_final(final(**changes), "fixture-session")


def test_rejects_duplicate_json_fields_or_ambiguous_final_records():
    with pytest.raises(MiniMaxError):
        public_final(b'{"type":"result","type":"result"}')
    with pytest.raises(MiniMaxError):
        public_final(json.dumps([final(), final()]).encode())


def test_model_usage_can_confirm_exact_model_when_cli_omits_model_field():
    value = final()
    del value["model"]
    value["modelUsage"] = {MODEL: {"inputTokens": 10, "outputTokens": 20}}
    assert validate_final(value, "fixture-session")["model"] == MODEL


def test_generic_alias_requires_fixed_route_catalog_and_safe_invocation():
    value = final()
    del value["model"]
    value["modelUsage"] = {"mmodel": {"credits": 0.1}}
    receipt = {"requested_model": MODEL, "tools": [], "mcp_servers": [], "available_models": [MODEL],
               "arguments": ["--model", MODEL, "--tools", "", "--session-id", "fixture-session",
                             "--permission-mode", "dont_ask", "--max-model-request-retries", "0", "--strict-mcp-config",
                             "--mcp-config", '{"mcpServers":{}}', "--output-format", "json"]}
    with pytest.raises(MiniMaxError):
        validate_final(value, "fixture-session")
    parsed = validate_final(value, "fixture-session", receipt)
    assert parsed["model"] == MODEL and not parsed["provider_model_name_independently_echoed"]
    assert parsed["qoder_model_usage"] == value["modelUsage"]
    value["model"] = "Qwen3.8-Max"
    with pytest.raises(MiniMaxError):
        validate_final(value, "fixture-session", receipt)
