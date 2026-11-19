#!/usr/bin/env python3
"""Exercise JSON Lines framing, result types, errors and restart semantics."""
import argparse
import json
import os
import subprocess
import tempfile

from run_cases import Proc


def interactive(binary, data_dir):
    with Proc(binary, data_dir, 10) as proc:
        assert proc.query("CREATE TABLE docs (\n id BIGINT PRIMARY KEY,\n"
                          " content VARCHAR(64), embedding VECTOR(2)\n);")["ok"]
        content = '你好😀; "quoted"\nsecond line'
        result = proc.query("INSERT INTO docs VALUES "
                            f"(9007199254740993, '{content}', '[16777217, -0.125]');")
        assert result["ok"] and type(result["affected_rows"]) is int and result["affected_rows"] == 1, result

        result = proc.query("INSERT INTO docs VALUES (9007199254740993, 'duplicate', '[1, 2]');")
        assert not result["ok"] and result["error"]["code"] == "duplicate_key", result

        sql = "SELECT id, content, embedding FROM docs"
        for ident in ("请求\n😀", 2**80 + 1, 2.5, True, None, {"nested": [False, "1"]}):
            proc.send_request({"id": ident, "op": "execute", "sql": sql, "search_mode": "ann"})
            result = proc.receive()
            assert result["ok"] and result["columns"] == ["id", "content", "embedding"], result
            assert result["rows"] == [[9007199254740993, content, [16777216, -0.125]]], result
            assert type(result["rows"][0][0]) is int, result

        proc.send_request({"id": "bad-mode", "op": "execute", "sql": sql, "search_mode": "unknown"})
        assert proc.receive()["ok"] is False
        for malformed in ('{"id":1,"id":2,"op":"shutdown"}', '{"id": [1,], "op": "shutdown"}',
                          r'{"id":"\ud800","op":"shutdown"}', '{"id":1,"op":"shutdown"} null'):
            proc.send_line(malformed)
            result = proc.read_message()
            assert result["ok"] is False and result["error"]["code"] == "invalid_request", result

        for prefix in range(8):
            padded = "a" * (32 + prefix)
            ident = padded + '你好😀"\\\t'
            request = {"id": ident, "op": "execute", "sql": f"/*{padded}你好*/ SELECT id FROM docs"}
            proc.send_line(json.dumps(request, ensure_ascii=False))
            result = proc.read_message()
            assert result["id"] == ident and result["rows"] == [[9007199254740993]], result
            proc.send_line('{"id":"' + padded + '\x1f' + 'b' * 16 + '","op":"shutdown"}')
            result = proc.read_message()
            assert result["ok"] is False and result["error"]["code"] == "invalid_request", result

        assert proc.query("SELECT id FROM docs WHERE id = 1;")["rows"] == []
        for delimiter in ("'", '"'):
            text = "a" * 32 + delimiter + "你😀" + "\\" + "tail"
            literal = delimiter + text.replace("\\", "\\\\").replace(delimiter, delimiter * 2) + delimiter
            assert proc.query(f"BEGIN;")["ok"]
            assert proc.query(f"UPDATE docs SET content={literal};")["affected_rows"] == 1
            assert proc.query(f"SELECT content FROM docs WHERE content={literal};")["rows"] == [[text]]
            for suffix in ("", "\\", "\\" + delimiter):
                invalid = proc.query(f"UPDATE docs SET content={delimiter}bad{suffix}")
                assert invalid["ok"] is False and invalid["error"]["code"] == "syntax_error", invalid
            assert proc.query("SELECT content FROM docs;")["rows"] == [[text]]
            assert proc.query("ROLLBACK;")["ok"]
        assert proc.query("BEGIN;")["ok"]
        assert proc.query("DELETE FROM docs;")["affected_rows"] == 1
        proc.close("关闭")

    with Proc(binary, data_dir, 10) as proc:
        result = proc.query(sql)
        assert result["rows"] == [[9007199254740993, content, [16777216, -0.125]]], result
        proc.close()


def pipelined(binary, data_dir):
    requests = [
        {"id": 1, "op": "execute", "sql": "/*" + "x" * 150_000 + "*/ SELECT id FROM docs;"},
        {"id": "done", "op": "shutdown"},
        {"id": 3, "op": "execute", "sql": "DROP TABLE docs;"},
    ]
    data = "".join(json.dumps(request) + "\n" for request in requests).encode("utf-8")
    result = subprocess.run([binary, "--data-dir", data_dir], input=data, capture_output=True,
                            check=True, timeout=10)
    lines = result.stdout.split(b"\n")
    assert len(lines) == 4 and lines[-1] == b"", result.stdout
    assert [json.loads(line) for line in lines[:-1]] == [
        {"type": "ready"},
        {"id": 1, "ok": True, "columns": ["id"], "rows": [[9007199254740993]]},
        {"id": "done", "ok": True},
    ], result.stdout

    partial = json.dumps({"id": 4, "op": "execute", "sql": "DROP TABLE docs;"}).encode("utf-8")
    result = subprocess.run([binary, "--data-dir", data_dir], input=partial, capture_output=True,
                            check=True, timeout=10)
    assert result.stdout == b'{"type":"ready"}\n', result.stdout
    with Proc(binary, data_dir, 10) as proc:
        assert proc.query("SELECT id FROM docs;")["rows"] == [[9007199254740993]]
        proc.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default="build/minivectordb")
    binary = os.path.abspath(ap.parse_args().bin)
    with tempfile.TemporaryDirectory(prefix="mvdb-proto-") as data_dir:
        interactive(binary, data_dir)
        pipelined(binary, data_dir)
    print("all protocol checks passed")


if __name__ == "__main__":
    main()
