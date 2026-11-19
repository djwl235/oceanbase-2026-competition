"""Hash-checked proposals, unchanged tests and append-only development artifacts."""
from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from .context import build_context, prompt_for, snapshot
from .store import canonical, project_path, read_manifest, sha256


def parse_proposal(text: str, root: Path, allowed: dict[str, str]) -> list[dict]:
    if not isinstance(text, str) or len(text.encode()) > 1_000_000:
        raise ValueError("invalid or oversized code proposal")
    if text.startswith("```json\n") and text.rstrip().endswith("```"):
        text = text.strip()[8:-3]
    value = json.loads(text)
    changes = value.get("changes") if isinstance(value, dict) else None
    if not isinstance(changes, list) or not 1 <= len(changes) <= 8:
        raise ValueError("proposal must contain 1..8 changes")
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"path", "old_sha256", "content"}:
            raise ValueError("proposal changes require exact path, old_sha256 and content fields")
        path = change["path"]
        if path not in allowed or path in seen:
            raise ValueError("proposal may only change each allowed source file once")
        seen.add(path)
        target = project_path(root, path)
        if change["old_sha256"] != allowed[path] or sha256(target.read_bytes()) != allowed[path]:
            raise ValueError("source changed since context retrieval")
        if not isinstance(change["content"], str) or not change["content"] or len(change["content"].encode()) > 1_000_000:
            raise ValueError("invalid proposed source contents")
    return changes


def run_tests(root: Path, command: list[str], evidence: Path, name: str) -> dict:
    actual_command = [sys.executable if arg == "{python}" else arg for arg in command]
    try:
        result = subprocess.run(actual_command, cwd=root, capture_output=True, timeout=60, shell=False,
                                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        code, stdout, stderr = result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired as error:
        code, stdout, stderr = 124, error.stdout or b"", error.stderr or b""
    (evidence / (name + ".stdout.log")).write_bytes(stdout)
    (evidence / (name + ".stderr.log")).write_bytes(stderr)
    return {"command": actual_command, "returncode": code,
            "stdout_sha256": sha256(stdout), "stderr_sha256": sha256(stderr),
            "behavior_failures": len(re.findall(rb"^FAIL: ", stderr, re.MULTILINE)),
            "environment_or_test_errors": len(re.findall(rb"^ERROR: ", stderr, re.MULTILINE))}


def apply_changes(root: Path, changes: list[dict], evidence: Path):
    previous = {}
    try:
        for index, change in enumerate(changes):
            path = project_path(root, change["path"])
            old, new = path.read_bytes(), change["content"].encode("utf-8")
            if sha256(old) != change["old_sha256"]:
                raise ValueError("source changed before proposal application")
            previous[path] = old
            (evidence / f"{index}-before.py").write_bytes(old)
            (evidence / f"{index}-after.py").write_bytes(new)
            temporary = path.with_name(path.name + ".sdd-" + uuid4().hex)
            temporary.write_bytes(new)
            temporary.replace(path)
            diff = "".join(difflib.unified_diff(old.decode().splitlines(True), new.decode().splitlines(True),
                                              fromfile=change["path"], tofile=change["path"], n=0))
            (evidence / f"{index}-change.diff").write_text(diff, encoding="utf-8")
    except BaseException:
        for path, old in previous.items():
            path.write_bytes(old)
        raise


async def develop(store, root: Path, task: str, task_id: str, journal, client, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    store.replace_project(root)
    context = await build_context(store, root, task, task_id, journal)
    messages = prompt_for(context)
    (output / "context.json").write_text(canonical(context), encoding="utf-8")
    (output / "messages.json").write_text(canonical(messages), encoding="utf-8")
    await journal.save(task_id, {"status": "in-progress", "completed": ["engineering context selected"],
                                "remaining": ["code proposal", "feature and regression tests"], "verification": []})
    before = run_tests(root, context["test_command"], output, "before")
    before["snapshot"] = context["snapshot"]
    (output / "before-receipt.json").write_text(canonical(before), encoding="utf-8")
    response = await client.chat(messages)
    return await finish_development(store, root, task_id, journal, response, output, context, before)


async def finish_development(store, root, task_id, journal, response, output, context, before):
    """Apply a validated response bound to the already recorded context/tests.

    Also supports completing an existing successful public response after a
    parser-only repair, without making a second billed model request.
    """
    (output / "model-response.json").write_text(canonical(response), encoding="utf-8")
    allowed = {unit["path"]: unit["content_sha256"] for unit in context["sources"]["code"]}
    if snapshot(root, store.current_units(context["project_id"])) != context["snapshot"]:
        raise ValueError("project changed during model request; rebuild context")
    changes = parse_proposal(response["text"], root, allowed)
    apply_changes(root, changes, output)
    store.replace_project(root)
    after = run_tests(root, context["test_command"], output, "after")
    after["snapshot"] = snapshot(root, store.current_units(context["project_id"]))
    after["provenance"] = response["provenance"]
    (output / "after-receipt.json").write_text(canonical(after), encoding="utf-8")
    if (before["returncode"] != 1 or before["behavior_failures"] == 0
            or before["environment_or_test_errors"] != 0):
        conclusion = "target-failure-not-demonstrated"
    elif after["returncode"] != 0:
        conclusion = "candidate-tests-failed"
    else:
        conclusion = "local-code-change-validated"
    receipt = await journal.save(task_id, {
        "status": conclusion, "completed": ["context retrieved", "source proposal applied", "unchanged tests executed"],
        "remaining": [] if response["provenance"] in {"real-minimax-api", "real-minimax-via-qoder-cn"} and after["returncode"] == 0 else ["authorized real MiniMax run and review"],
        "provider": response["provenance"], "verification": [after], "handoff": str(output),
    })
    result = {"status": conclusion, "provider": response["provenance"], "storage_backend": store.backend,
              "powercontext": receipt, "before": before, "after": after,
              "formal_acceptance": "not-submitted"}
    (output / "result.json").write_text(canonical(result), encoding="utf-8")
    (output / "queries.json").write_text(canonical(store.query_log), encoding="utf-8")
    return result
