#!/usr/bin/env python3
"""Check vector number boundaries through the JSONL SQL interface."""

import json
import struct
import sys
import tempfile

from run_cases import Proc


def main(binary):
    invalid = ("[1e]", "[1.0foo]", "[1e -3]", "[1 2]", "[+-1]", "[3.5e38]", "[1e999]", "[nan]")
    valid = {
        "[1e-300]": 0.0,
        "[1e-999]": 0.0,
        "[1e-45]": 2 ** -149,
        "[+1.25e+1 ]": 12.5,
        "[16777217]": 16777216.0,
    }
    with tempfile.TemporaryDirectory(prefix="mvdb-vector-parser-") as data:
        with Proc(binary, data, 10) as proc:
            assert proc.query("CREATE TABLE t(id BIGINT PRIMARY KEY, v VECTOR(1));")["ok"]
            assert proc.query("INSERT INTO t VALUES (1, '[1]');")["affected_rows"] == 1

            for literal in invalid:
                write = proc.query(f"INSERT INTO t VALUES (2, '[2]'), (3, '{literal}');")
                probe = proc.query(f"SELECT id FROM t ORDER BY L2_DISTANCE(v, '{literal}') LIMIT 1;")
                assert write["error"]["code"] == probe["error"]["code"] == "invalid_vector", (write, probe)
                assert proc.query("SELECT id FROM t;")["rows"] == [[1]]
                print(f"{literal}: INSERT invalid_vector, query invalid_vector; failed batch left id=1 only")

            expected = [[1, [1.0]]]
            for pk, (literal, number) in enumerate(valid.items(), start=2):
                assert proc.query(f"INSERT INTO t VALUES ({pk}, '{literal}');")["affected_rows"] == 1
                stored = proc.query(f"SELECT v FROM t WHERE id={pk};")["rows"]
                # Wire vectors use the shortest decimal that round-trips to float32.
                assert struct.pack("f", stored[0][0][0]) == struct.pack("f", number), (literal, stored)
                distance = proc.query(f"SELECT L2_DISTANCE(v, '{literal}') FROM t WHERE id={pk};")
                assert distance["rows"] == [[0.0]], distance
                print(f"{literal}: stored {json.dumps(stored[0][0])}; query distance 0.0")
                expected.append([pk, stored[0][0]])
            proc.close()

        with Proc(binary, data, 10) as proc:
            assert proc.query("SELECT id, v FROM t ORDER BY id;")["rows"] == expected
            assert proc.query("BEGIN;")["ok"]
            assert proc.query("INSERT INTO t VALUES (9, '[9]');")["affected_rows"] == 1
            update = proc.query("UPDATE t SET v='[1e]' WHERE id>=1 AND id<=2;")
            assert update["error"]["code"] == "invalid_vector", update
            assert proc.query("SELECT id, v FROM t WHERE id<=2 ORDER BY id;")["rows"] == expected[:2]
            assert proc.query("COMMIT;")["ok"]
            proc.close()

        with Proc(binary, data, 10) as proc:
            assert proc.query("SELECT id, v FROM t ORDER BY id;")["rows"] == expected + [[9, [9]]]
            proc.close()
    print("restart: all 6 rows identical")
    print("invalid UPDATE preserved both original rows; earlier INSERT committed and survived restart")


if __name__ == "__main__":
    main(sys.argv[1])
