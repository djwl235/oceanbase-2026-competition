from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
import time

import pytest

from sdd_context.context import assess_verification, build_context
from sdd_context.diagnostics import offline_provider
from sdd_context.minimax_client import MiniMaxClient, MiniMaxError
from sdd_context.state import PowerContextJournal
from sdd_context.store import read_manifest, sha256, sqlite_diagnostic_store
from sdd_context.workflow import develop, parse_proposal

PACKAGE = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    shutil.copytree(PACKAGE / "business", root)
    store = sqlite_diagnostic_store(tmp_path / "engineering.sqlite")
    store.initialize()
    store.replace_project(root)
    return root, store


@contextmanager
def response_server(payload, status=200, delay=0):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append({"path": self.path, "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            time.sleep(delay)
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("payload,status", [
    ({"choices": []}, 200),
    ({"choices": [{"message": {"content": ""}}]}, 200),
    ({"base_resp": {"status_code": 1008}}, 200),
    ({"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}, 200),
    (b"not-json", 200),
    ({"error": "denied"}, 401),
    ({"error": "retry"}, 429),
])
async def test_client_failure_is_explicit_and_not_retried(payload, status):
    with response_server(payload, status) as (url, requests):
        client = MiniMaxClient(api_key="local-fixture", model="offline-fixture", base_url=url, offline=True)
        with pytest.raises(MiniMaxError):
            await client.chat([{"role": "user", "content": "task"}])
        assert len(requests) == 1 and requests[0]["path"] == "/v1/text/chatcompletion_v2"


async def test_client_paid_calls_blocked_before_network():
    client = MiniMaxClient(api_key="unsubmitted-placeholder", model="not-called")
    with pytest.raises(MiniMaxError, match="authorization"):
        await client.chat([{"role": "user", "content": "task"}])


async def test_client_timeout_does_not_repeat_request():
    with response_server({}, delay=0.4) as (url, requests):
        client = MiniMaxClient(api_key="fixture", model="fixture", base_url=url, offline=True, timeout=0.1)
        with pytest.raises(MiniMaxError, match="timed out"):
            await client.chat([{"role": "user", "content": "task"}])
        assert len(requests) == 1


@pytest.mark.parametrize("url,offline", [
    ("http://example.com/v1", True), ("http://127.0.0.1/v1", False),
    ("https://key@example.com/v1", False), ("https://example.com/v1?secret=1", False),
])
def test_client_endpoint_boundaries(url, offline):
    with pytest.raises(ValueError):
        MiniMaxClient(api_key="fixture", model="fixture", base_url=url, offline=offline)


def test_manifest_failure_is_atomic_and_paths_cannot_escape(project, tmp_path):
    root, store = project
    before = store.current_units("course-search-maintenance")
    manifest = json.loads((root / "sdd-manifest.json").read_text())
    manifest["units"][0]["path"] = "../outside.md"
    (root / "sdd-manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="escapes"):
        store.replace_project(root)
    assert store.current_units("course-search-maintenance") == before


def test_sql_queries_use_bound_literals_and_latest_active_version(project):
    root, store = project
    rows = store.search("course-search-maintenance", "course filter", "spec")
    assert len(rows) == 1 and rows[0]["version"] == 2
    assert store.search("course-search-maintenance", "course filter", "spec", deprecated=True)[0]["version"] == 1
    assert not store.search("x' OR 1=1 --", "course filter", "code")
    assert "%s" not in store.query_log[-1]["sql"] and "x' OR 1=1" not in store.query_log[-1]["sql"]
    assert "x' OR 1=1 --" in store.query_log[-1]["parameters"]
    manifest = json.loads((root / "sdd-manifest.json").read_text())
    manifest["units"].append({**manifest["units"][1], "version": 3, "status": "deprecated"})
    (root / "sdd-manifest.json").write_text(json.dumps(manifest))
    store.replace_project(root)
    assert not store.search("course-search-maintenance", "course filter", "spec")


@pytest.mark.parametrize("path", ["test_catalog.py", "../outside.py", "/tmp/outside.py"])
def test_patch_cannot_modify_tests_or_escape_root(project, path):
    root, _ = project
    old = (root / "catalog.py").read_bytes()
    text = json.dumps({"changes": [{"path": path, "old_sha256": sha256(old), "content": "pass\n"}]})
    with pytest.raises(ValueError):
        parse_proposal(text, root, {"catalog.py": sha256(old)})
    assert (root / "catalog.py").read_bytes() == old


def test_proposal_rejects_concurrent_source_change(project):
    root, _ = project
    old_hash = sha256((root / "catalog.py").read_bytes())
    (root / "catalog.py").write_text("# changed concurrently\n")
    text = json.dumps({"changes": [{"path": "catalog.py", "old_sha256": old_hash, "content": "pass\n"}]})
    with pytest.raises(ValueError, match="changed"):
        parse_proposal(text, root, {"catalog.py": old_hash})


def test_new_sources_invalidate_prior_verification():
    result = assess_verification({"snapshot": {"a": {"sha": "old"}}, "returncode": 0},
                                 {"a": {"sha": "old"}, "new-spec": {"sha": "new"}})
    assert not result["valid"] and result["changed_units"] == ["new-spec"]


async def test_real_powercontext_restart_and_full_offline_workflow(project, tmp_path):
    root, store = project
    journal_path = tmp_path / "native-powercontext.sqlite"
    project_id, _, _ = read_manifest(root)
    journal = PowerContextJournal(journal_path, project_id)
    assert await journal.latest("task") is None
    with offline_provider() as (client, requests):
        result = await develop(store, root, "course filter 按课程精确筛选", "task", journal, client, tmp_path / "evidence")
    assert result["provider"] == "offline-http-diagnostic" and result["storage_backend"] == "sqlite-diagnostic"
    assert result["before"]["returncode"] == 1 and result["before"]["behavior_failures"] == 2
    assert result["before"]["environment_or_test_errors"] == 0 and result["after"]["returncode"] == 0
    assert len(requests) == 1 and requests[0]["model"] == "offline-fixture"
    assert result["status"] == "local-code-change-validated" and result["formal_acceptance"] == "not-submitted"
    # A fresh journal reopens the actual product's SQLite state, not an in-memory substitute.
    restarted = PowerContextJournal(journal_path, project_id)
    latest = await restarted.latest("task")
    assert latest["backend"] == "native-powercontext-sqlite" and latest["citation"]
    context = await build_context(store, root, "course filter", "task", restarted)
    assert context["task_state"]["state"]["provider"] == "offline-http-diagnostic"
    assert context["verification"][0]["valid"]
    assert context["sources"]["spec"][0]["version"] == 2 and context["do_not_apply"][0]["version"] == 1
    (root / "spec-v2.md").write_text((root / "spec-v2.md").read_text() + "\n更新：课程代码保持大小写敏感。\n")
    with pytest.raises(ValueError, match="stale"):
        await build_context(store, root, "course filter", "task", restarted)
    store.replace_project(root)
    updated = await build_context(store, root, "course filter", "task", restarted)
    assert "大小写敏感" in updated["sources"]["spec"][0]["content"]
    assert not updated["verification"][0]["valid"]
    assert updated["effective_task_status"] == "needs-revalidation"
    assert "course-query-contract" in updated["verification"][0]["changed_units"]
