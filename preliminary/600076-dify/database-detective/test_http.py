"""Real local HTTP/PowerContext SQLite checks; no Dify instance is simulated."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from game import Game
from server import handler_for
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_contexts


def post(port, payload, token, *, authorization=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token if authorization is None else authorization}
    raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        connection.request("POST", "/turn", raw, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@contextmanager
def bridge(database):
    ready = threading.Event()
    shared = {}
    token = secrets.token_urlsafe(32)

    async def run():
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{database}"))
        async with open_builtin_contexts(config) as contexts:
            loop = asyncio.get_running_loop()
            stop = asyncio.Event()
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(Game(contexts), loop, token))
            worker = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.02))
            worker.start()
            shared.update(loop=loop, stop=stop, port=httpd.server_port)
            ready.set()
            try:
                await stop.wait()
            finally:
                await asyncio.to_thread(httpd.shutdown)
                await asyncio.to_thread(httpd.server_close)
                worker.join()

    def target():
        try:
            asyncio.run(run())
        except BaseException as error:
            shared["error"] = error
            ready.set()

    owner = threading.Thread(target=target)
    owner.start()
    assert ready.wait(30), "HTTP/PowerContext startup timed out"
    if "error" in shared:
        raise shared["error"]
    try:
        yield shared["port"], token
    finally:
        shared["loop"].call_soon_threadsafe(shared["stop"].set)
        owner.join(20)
        assert not owner.is_alive(), "HTTP bridge did not stop and close its database"
        if "error" in shared:
            raise shared["error"]


def turn(action="开局", request_id="r1", player="http-review"):
    return {"player": player, "action": action, "request_id": request_id}


def test_http_authentication_and_malformed_inputs_do_not_advance_game(tmp_path):
    with bridge(tmp_path / "bad-input.db") as (port, token):
        assert post(port, turn(), token, authorization="Bearer wrong")[0] == 401
        assert post(port, turn(), token, authorization="")[0] == 401
        for raw in (b"[]", b"{}", b"not json", b"\xff", b'{"player":"x","action":"2","request_id":false}',
                    json.dumps({**turn(), "extra": True}).encode()):
            assert post(port, raw, token)[0] == 400
        status, value = post(port, turn("2"), token)
        assert status == 200 and value["case"] == 1 and value["score"] == 1


def test_non_ascii_authorization_is_rejected_instead_of_disconnect(tmp_path):
    with bridge(tmp_path / "auth.db") as (port, token):
        assert post(port, turn(), token, authorization="Bearer é")[0] == 401


def test_idle_incomplete_http_headers_close_and_leave_other_players_available(tmp_path):
    with bridge(tmp_path / "idle-header.db") as (port, token):
        with socket.create_connection(("127.0.0.1", port), timeout=20) as idle:
            idle.sendall(b"POST /turn HTTP/1.0\r\nHost: localhost\r\nX-Paused: ")
            assert post(port, turn("开局", "other", "independent"), token)[0] == 200
            assert idle.recv(4096) == b""
        assert post(port, turn("2"), token)[1]["score"] == 1


def test_truncated_declared_http_body_is_rejected_before_transition(tmp_path):
    with bridge(tmp_path / "truncated.db") as (port, token):
        body = json.dumps(turn("2")).encode()
        request = (f"POST /turn HTTP/1.0\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(body) + 1}\r\n\r\n").encode() + body
        with socket.create_connection(("127.0.0.1", port), timeout=10) as stream:
            stream.sendall(request)
            stream.shutdown(socket.SHUT_WR)
            response = b""
            while True:
                block = stream.recv(4096)
                if not block:
                    break
                response += block
        assert response.split(b"\r\n", 1)[0].split()[1] == b"400"
        assert post(port, turn("开局", "check"), token)[1]["case"] == 0


def test_http_replay_conflict_player_isolation_and_database_restart(tmp_path):
    database = tmp_path / "restart.db"
    with bridge(database) as (port, token):
        status, original = post(port, turn("2"), token)
        assert status == 200
        _, replay = post(port, turn("2"), token)
        assert replay["replayed"] and replay["memory_ref"] == original["memory_ref"]
        assert post(port, turn("3"), token)[0] == 400
        assert post(port, turn("档案", "bob-r1", "other-player"), token)[1]["case"] == 0
    with bridge(database) as (port, token):
        _, resumed = post(port, turn("档案", "archive"), token)
        assert resumed["case"] == 1 and resumed["score"] == 1 and "消失的余额" in resumed["answer"]
        assert post(port, turn("3", "r2"), token)[1]["score"] == 2
        assert post(port, turn("1", "r3"), token)[1]["score"] == 3


def test_dsl_code_nodes_execute_with_declared_inputs_and_outputs():
    file = Path(__file__).parents[1] / "app.dsl.yml"
    dsl = yaml.safe_load(file.read_text(encoding="utf-8"))
    nodes = {node["id"]: node["data"] for node in dsl["workflow"]["graph"]["nodes"]}

    def run(node, **inputs):
        namespace = {}
        exec(nodes[node]["code"], namespace)
        result = namespace["main"](**inputs)
        assert set(result) == set(nodes[node]["outputs"])
        return result

    turn = {"player": "测试玩家", "query": "我带着铜钥匙。", "conversation": "local-test", "turn": 1}
    request = run("request", **turn)["request"]
    assert request == run("request", **turn)["request"]
    assert request != run("request", **{**turn, "turn": 2})["request"]
    assert len(json.loads(request)["request_id"]) == 64

    archive = json.dumps({"facts": [{"text": turn["query"]}], "last_story": "", "grounded_count": 1})
    assert run("context", body=archive, status=200)["count"] == 1
    saved = run("remember_request", request=request, archive=archive, text="你打开了档案室的门。")
    assert json.loads(saved["request"])["answer"] == "你打开了档案室的门。"
    result = run("render", body=json.dumps({"answer": "继续前进", "memory_ref": {"revision": 2}}), status=200)
    assert result["answer"] == "继续前进" and result["revision"] == "2"
    assert "{{#render.answer#}}" in nodes["answer"]["answer"]
    with pytest.raises(ValueError):
        run("render", body="{}", status=503)


@pytest.mark.skipif(sys.platform == "win32", reason="Linux-owned SIGINT lifecycle test")
def test_actual_server_sigint_exit_and_reopen(tmp_path):
    database = tmp_path / "actual-server.db"
    token = secrets.token_urlsafe(32)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    environment = {**os.environ, "DETECTIVE_TOKEN": token, "DETECTIVE_DB": str(database),
                   "DETECTIVE_HOST": "127.0.0.1", "DETECTIVE_PORT": str(port)}

    def start():
        process = subprocess.Popen([sys.executable, "server.py"], cwd=Path(__file__).parent,
                                   env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError("server exited during startup: " + process.communicate()[0])
            try:
                status, result = post(port, turn("档案", "health"), token)
                if status == 200:
                    return process
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        process.kill()
        process.communicate(timeout=5)
        raise AssertionError("server did not become ready")

    def stop(process):
        process.send_signal(signal.SIGINT)
        try:
            output, _ = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate(timeout=5)
            raise AssertionError("server could not shut down on SIGINT: " + output)
        assert process.returncode is not None

    process = start()
    try:
        assert post(port, turn("2", "saved"), token)[1]["score"] == 1
    finally:
        stop(process)
    process = start()
    try:
        status, replay = post(port, turn("2", "saved"), token)
        assert status == 200 and replay["replayed"] and replay["score"] == 1
    finally:
        stop(process)
