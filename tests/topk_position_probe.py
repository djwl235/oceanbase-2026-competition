#!/usr/bin/env python3
"""Position-vs-distance probe for filtered Top-K (a student-designed experiment).

Five rows are inserted so that primary-key order, insertion order and distance
order all disagree. The second returned row tells which rule hands out the
Top-K slots:

    65 -> slots follow primary-key position
    70 -> slots follow insertion / heap position
    75 -> order by (distance, primary key) among eligible rows
    80 -> distance order, ties broken by insertion order

Three variants are run, each several times from an empty data directory:

    verbatim       the student's statements with INT / TEXT types and comments omitted
    types-adapted  same statements with the task's types (BIGINT / VARCHAR);
                   ORDER BY the stored BIGINT column d
    vector-topk    same rows, but d is L2_DISTANCE(v, '[0]'), i.e. the vector
                   Top-K path instead of the plain ORDER BY path

Usage: tests/topk_position_probe.py <minivectordb binary> [--runs 3]
Prints one JSON document holding the raw response line of every statement.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile

ROWS = [(60, 0), (70, 5), (65, 5), (80, 1), (75, 1)]  # (id, distance) in insertion order

VARIANTS = {
    "verbatim": (
        ["CREATE TABLE t2 (id INT PRIMARY KEY, kind TEXT, v VECTOR(1), d INT);"]
        + ["INSERT INTO t2 (id, kind, v, d) VALUES (%d,'keep','[%d]',%d);" % (i, d, d) for i, d in ROWS]
        + ["SELECT id, d FROM t2 WHERE kind='keep' ORDER BY d LIMIT 2;"]
    ),
    "types-adapted": (
        ["CREATE TABLE t2 (id BIGINT PRIMARY KEY, kind VARCHAR(8), v VECTOR(1), d BIGINT);"]
        + ["INSERT INTO t2 (id, kind, v, d) VALUES (%d,'keep','[%d]',%d);" % (i, d, d) for i, d in ROWS]
        + ["SELECT id, d FROM t2 WHERE kind='keep' ORDER BY d LIMIT 2;"]
    ),
    "vector-topk": (
        ["CREATE TABLE t3 (id BIGINT PRIMARY KEY, kind VARCHAR(8), v VECTOR(1));"]
        + ["INSERT INTO t3 (id, kind, v) VALUES (%d,'keep','[%d]');" % (i, d) for i, d in ROWS]
        + ["SELECT id, L2_DISTANCE(v,'[0]') AS d FROM t3 WHERE kind='keep' ORDER BY d LIMIT 2;"]
    ),
}


def run_once(binary, statements):
    """Runs the statements in a fresh data directory; returns the raw response lines."""
    lines = []
    with tempfile.TemporaryDirectory() as data_dir:
        proc = subprocess.Popen([binary, "--data-dir", data_dir], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            ready = proc.stdout.readline()
            assert json.loads(ready) == {"type": "ready"}, ready
            for ident, sql in enumerate(statements, 1):
                request = {"id": ident, "op": "execute", "sql": sql, "search_mode": "exact"}
                proc.stdin.write(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
                proc.stdin.flush()
                lines.append(proc.stdout.readline().decode("utf-8").rstrip("\n"))
            shutdown = {"id": len(statements) + 1, "op": "shutdown"}
            proc.stdin.write(json.dumps(shutdown).encode("utf-8") + b"\n")
            proc.stdin.flush()
            proc.stdout.readline()
            proc.stdin.close()
            proc.wait(10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return lines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()

    report = {"rows_in_insertion_order": [{"id": i, "distance": d} for i, d in ROWS], "variants": {}}
    for name, statements in VARIANTS.items():
        runs = [run_once(args.binary, statements) for _ in range(args.runs)]
        digests = [hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest() for lines in runs]
        report["variants"][name] = {
            "statements": statements,
            "responses_run_1": runs[0],
            "runs": args.runs,
            "sha256_per_run": digests,
            "byte_identical_across_runs": len(set(digests)) == 1,
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
