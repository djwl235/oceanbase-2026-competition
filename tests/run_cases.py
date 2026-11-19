#!/usr/bin/env python3
"""Run the public mysqltest cases over the competition JSON Lines protocol."""
import argparse
import json
import math
import os
import selectors
import subprocess
import sys
import tempfile
import time

TOL = 1e-5


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return result


def reject_constant(value):
    raise ValueError("invalid JSON constant: " + value)


class Proc:
    def __init__(self, binary, data_dir, timeout, *, wait_ready=True):
        self.timeout = timeout
        self.stderr = tempfile.TemporaryFile()
        self.p = subprocess.Popen(
            [binary, "--data-dir", data_dir],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr,
        )
        self.buf = bytearray()
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.p.stdout, selectors.EVENT_READ)
        self.next_id = 1
        self.pending = None
        if wait_ready:
            try:
                ready = self.read_message()
                assert ready == {"type": "ready"}, ready
            except Exception as exc:
                stderr = self.stderr_text()
                self.kill()
                raise RuntimeError("startup failed: %s\n%s" % (exc, stderr[-500:])) from exc

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.kill()

    def send_line(self, line):
        self.p.stdin.write(line.encode("utf-8") + b"\n")
        self.p.stdin.flush()

    def send_request(self, request):
        assert self.pending is None, "request already pending"
        self.send_line(json.dumps(request, allow_nan=False))
        self.pending = request

    def send(self, sql, mode="exact"):
        self.send_request({"id": self.next_id, "op": "execute", "sql": sql, "search_mode": mode})
        self.next_id += 1

    def read_message(self):
        deadline = time.monotonic() + self.timeout
        end = self.buf.find(b"\n")
        while end < 0:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("no complete response line")
            if not self.sel.select(left):
                continue
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk:
                raise EOFError("process exited (code %s)" % self.p.poll())
            end = chunk.find(b"\n")
            if end >= 0:
                end += len(self.buf)
            self.buf.extend(chunk)
        line = self.buf[:end]
        del self.buf[:end + 1]
        return json.loads(line.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)

    def receive(self):
        assert self.pending is not None, "no pending request"
        response = self.read_message()
        ident = self.pending["id"]
        self.pending = None
        assert isinstance(response, dict) and "id" in response, response
        assert type(response["id"]) is type(ident) and response["id"] == ident, response
        assert type(response.get("ok")) is bool, response
        if not response["ok"]:
            error = response.get("error")
            assert isinstance(error, dict) and isinstance(error.get("code"), str) and error["code"], response
        return response

    def query(self, sql, mode="exact"):
        self.send(sql, mode)
        return self.receive()

    def close(self, ident=None):
        if ident is None:
            ident = self.next_id
        self.send_request({"id": ident, "op": "shutdown"})
        response = self.receive()
        assert response == {"id": ident, "ok": True}, response
        self.p.stdin.close()
        code = self.p.wait(self.timeout)
        rest = self.buf or self.p.stdout.read(200)
        assert not rest, "unexpected output at shutdown: %r" % rest[:200]
        assert code == 0, "unexpected exit code at shutdown: %d" % code
        self.kill()

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()
        self.sel.close()
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        self.p.stdout.close()
        self.stderr.close()

    def stderr_text(self):
        self.stderr.seek(0)
        return self.stderr.read().decode(errors="replace")


def values_equal(actual, expected):
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(values_equal(a, b) for a, b in zip(actual, expected)))
    if type(expected) is float:
        return type(actual) in (int, float) and math.isclose(actual, expected, rel_tol=TOL, abs_tol=TOL)
    return type(actual) is type(expected) and actual == expected


def rows_equal(actual, expected, unordered):
    if not isinstance(actual, list) or len(actual) != len(expected):
        return False
    if not unordered:
        return values_equal(actual, expected)
    remaining = list(actual)
    for row in expected:
        for i, cand in enumerate(remaining):
            if values_equal(cand, row):
                del remaining[i]
                break
        else:
            return False
    return True


def check(actual, expected):
    """Returns None when the response satisfies the public assertion."""
    if "error" in expected:
        if actual["ok"]:
            return "expected error %s" % expected["error"]
        code = actual["error"]["code"]
        if code != expected["error"]:
            return "error code %s != %s" % (code, expected["error"])
        return None
    if not actual["ok"]:
        return "unexpected error %s" % actual["error"]
    if "affected_rows" in expected and not values_equal(actual.get("affected_rows"), expected["affected_rows"]):
        return "affected_rows %s != %s" % (actual.get("affected_rows"), expected["affected_rows"])
    if "columns" in expected and actual.get("columns") != expected["columns"]:
        return "columns %s != %s" % (actual.get("columns"), expected["columns"])
    if "rows" in expected and not rows_equal(actual.get("rows"), expected["rows"], expected.get("unordered", False)):
        return "rows %s != %s" % (actual.get("rows"), expected["rows"])
    return None


def run_case(binary, test_path, result_path, timeout, verbose):
    with open(test_path, encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    with open(result_path, encoding="utf-8") as f:
        expected = json.load(f)
    proc = None
    failures = []
    idx = 0
    mode = "exact"
    with tempfile.TemporaryDirectory(prefix="mvdb-case-") as data_dir:
        try:
            proc = Proc(binary, data_dir, timeout)
            for sql in lines:
                if not sql or sql.startswith("#"):
                    continue
                if sql == "--restart":
                    proc.close()
                    proc = Proc(binary, data_dir, timeout)
                    continue
                if sql == "--kill":
                    proc.kill()
                    proc = Proc(binary, data_dir, timeout)
                    continue
                if sql in ("--mode ann", "--mode exact"):
                    mode = sql.split()[1]
                    continue
                if sql.startswith("--"):
                    raise ValueError("unsupported case directive: " + sql)
                actual = proc.query(sql, mode)
                if idx >= len(expected):
                    raise ValueError("no expectation for statement: " + sql)
                reason = check(actual, expected[idx])
                idx += 1
                if reason:
                    failures.append("#%d %s\n      -> %s" % (idx, sql, reason))
                elif verbose:
                    print("    ok #%d %s -> %s" % (idx, sql, actual))
            if idx != len(expected):
                failures.append("ran %d statements, expected %d" % (idx, len(expected)))
            proc.close()
        except Exception as exc:
            stderr = proc.stderr_text() if proc is not None and not proc.stderr.closed else ""
            failures.append("driver error: %r\n      stderr: %s" % (exc, stderr[-500:]))
        finally:
            if proc is not None:
                proc.kill()
    return failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default="build/minivectordb")
    ap.add_argument("--cases", default="mysqltest")
    ap.add_argument("--timeout", type=float, default=10)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("ids", nargs="*")
    args = ap.parse_args()
    binary = os.path.abspath(args.bin)

    with open(os.path.join(args.cases, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    unknown = set(args.ids) - {case["id"] for case in manifest["cases"]}
    if unknown:
        ap.error("unknown public cases: " + ", ".join(sorted(unknown)))
    passed = 0
    total = 0
    for case in manifest["cases"]:
        if args.ids and case["id"] not in args.ids:
            continue
        total += 1
        failures = run_case(binary, os.path.join(args.cases, case["test"]),
                            os.path.join(args.cases, case["result"]), args.timeout, args.verbose)
        if failures:
            print("FAIL %s" % case["id"])
            for failure in failures:
                print("    " + failure)
        else:
            passed += 1
            print("ok   %s" % case["id"])
    print("\n%d/%d passed" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
