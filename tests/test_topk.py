#!/usr/bin/env python3
"""Compare the TopK scan with the general ORDER BY path across vector tails."""
import argparse
import os
import random
import tempfile

from run_cases import Proc


def verify(proc, name, query):
    for where in ("", "WHERE category = 'keep'", "WHERE category = 'absent'"):
        for mode in ("exact", "ann"):
            for limit in ("LIMIT 10", "LIMIT 1 OFFSET 3", "LIMIT 0"):
                sql = f"SELECT id, L2_DISTANCE(v, '{query}') AS d FROM {name} {where} ORDER BY d"
                actual = proc.query(f"{sql} {limit};", mode)
                # The distance predicate forces the general filter evaluator,
                # giving an independent full-scan reference for hash buckets.
                reference_where = f"{where} AND" if where else "WHERE"
                reference_sql = (f"SELECT id, L2_DISTANCE(v, '{query}') AS d FROM {name} "
                                 f"{reference_where} L2_DISTANCE(v, '{query}') >= 0 ORDER BY d, id, id {limit};")
                reference = proc.query(reference_sql, mode)
                assert actual["ok"] and reference["ok"], (actual, reference)
                assert actual["rows"] == reference["rows"], (name, where, mode, limit, actual, reference)


def verify_rounded_distance_ties(proc):
    for dim in (2, 72, 128, 2048):
        table = f"rounded{dim}"
        zeros = [0] * (dim - 2)
        assert proc.query(f"CREATE TABLE {table} (id BIGINT PRIMARY KEY, v VECTOR({dim}));")["ok"]
        values = [(2, [1, 0] + zeros), (1, [1, 2 ** -26] + zeros),
                  (3, [3.4028235e38, 0] + zeros), (4, [2 ** -149, 2] + zeros)]
        rows = ",".join(f"({pk},'{vector}')" for pk, vector in values)
        assert proc.query(f"INSERT INTO {table} VALUES {rows};")["affected_rows"] == 4
        sql = f"SELECT id, L2_DISTANCE(v, '{[0] * dim}') AS d FROM {table} ORDER BY "
        for delta, expected in ((2 ** -26, 1), (2 ** -24, 2)):
            vector = [1, delta] + zeros
            assert proc.query(f"UPDATE {table} SET v = '{vector}' WHERE id = 1;")["affected_rows"] == 1
            for mode in ("exact", "ann"):
                actual = proc.query(f"{sql}d LIMIT 1;", mode)
                reference = proc.query(f"{sql}d, id, id LIMIT 1;", mode)
                assert actual["ok"] and reference["ok"], (actual, reference)
                assert actual["rows"] == reference["rows"] == [[expected, 1.0]], (
                    dim, delta, actual, reference)


def verify_filter_index(binary):
    with tempfile.TemporaryDirectory(prefix="mvdb-filter-index-") as data_dir:
        with Proc(binary, data_dir, 30) as proc:
            assert proc.query("CREATE TABLE buckets (id BIGINT PRIMARY KEY, tag BIGINT, category VARCHAR(8), v VECTOR(2));")["ok"]
            for start in range(0, 32768, 512):
                values = ",".join(f"({i},{i % 7},'c{i % 5}','[{i % 11},{i % 13}]')" for i in range(start, start + 512))
                assert proc.query("INSERT INTO buckets VALUES " + values + ";")["affected_rows"] == 512

            def compare():
                for indexed, scanned in (("tag = 2", "tag >= 2 AND tag <= 2"),
                                         ("category = 'c2'", "category >= 'c2' AND category <= 'c2'"),
                                         ("2 = tag AND category != 'c1'", "tag >= 2 AND tag <= 2 AND category != 'c1'")):
                    projection = "SELECT id, L2_DISTANCE(v, '[1,2]') AS d FROM buckets WHERE "
                    actual = proc.query(projection + indexed + " ORDER BY d LIMIT 10;")
                    reference = proc.query(projection + scanned + " ORDER BY d, id LIMIT 10;")
                    assert actual["ok"] and reference["ok"] and actual["rows"] == reference["rows"], (actual, reference)

            compare()  # At the cache's row-count boundary.
            assert proc.query("INSERT INTO buckets VALUES (32768,2,'c2','[1,2]');")["ok"]
            compare()  # Larger tables use the bounded low-cardinality index.
            assert proc.query("DELETE FROM buckets WHERE id >= 32000;")["ok"]
            compare()
            assert proc.query("BEGIN;")["ok"]
            assert proc.query("UPDATE buckets SET tag = 2, category = 'c2', v = '[1,2]' WHERE id < 8;")["ok"]
            compare()
            assert proc.query("ROLLBACK;")["ok"]
            compare()
            assert proc.query("UPDATE buckets SET tag = 2, category = 'c2', v = '[1,2]' WHERE id < 8;")["ok"]
            compare()
            proc.close()


def verify_partition_topk(binary):
    dim = 128
    zeros = [0] * dim
    far = [3.4028235e38] + [0] * (dim - 1)
    near = [1, 2 ** -26] + [0] * (dim - 2)
    with tempfile.TemporaryDirectory(prefix="mvdb-partition-topk-") as data_dir:
        def compare(proc, expected, kept=None):
            select = f"SELECT id,L2_DISTANCE(v, '{zeros}') AS d FROM partitioned"
            for where, scanned, wanted in (
                ("", "", expected),
                ("WHERE category = 'keep'", "WHERE category >= 'keep' AND category <= 'keep'",
                 expected if kept is None else kept),
            ):
                reference = proc.query(f"{select} {scanned} ORDER BY d, id, id LIMIT 2;")
                assert reference["ok"] and reference["rows"] == wanted, reference
                for order in ("d", "d, id", "2,1"):
                    for mode in ("exact", "ann"):
                        reply = proc.query(f"{select} {where} ORDER BY {order} LIMIT 2;", mode)
                        assert reply["ok"] and reply["rows"] == wanted, (where, order, reply)
                    reply = proc.query(f"{select} {where} ORDER BY {order} LIMIT 1 OFFSET 1;")
                    assert reply["ok"] and reply["rows"] == wanted[1:], reply
                reference_desc = proc.query(f"{select} {scanned} ORDER BY d, id DESC, id DESC LIMIT 2;")
                reply_desc = proc.query(f"{select} {where} ORDER BY d, id DESC LIMIT 2;")
                assert reference_desc["ok"] and reply_desc["ok"]
                assert reply_desc["rows"] == reference_desc["rows"], (reply_desc, reference_desc)

        with Proc(binary, data_dir, 30) as proc:
            assert proc.query(f"CREATE TABLE partitioned(id BIGINT PRIMARY KEY, category VARCHAR(8),"
                              f" v VECTOR({dim}));")["ok"]
            for start in range(0, 4096, 128):
                data = []
                for num in range(start, start + 128):
                    pk = 4096 - num
                    vector = near if num in (0, 4095) else far
                    data.append(f"({pk}, 'keep', '{vector}')")
                assert proc.query("INSERT INTO partitioned VALUES " + ",".join(data))["affected_rows"] == 128
            compare(proc, [[1, 1.0], [4096, 1.0]])
            assert proc.query("BEGIN;")["ok"]
            assert proc.query(f"UPDATE partitioned SET v='{zeros}' WHERE id=4096;")["affected_rows"] == 1
            compare(proc, [[4096, 0.0], [1, 1.0]])
            assert proc.query("ROLLBACK;")["ok"]
            compare(proc, [[1, 1.0], [4096, 1.0]])
            assert proc.query(f"INSERT INTO partitioned VALUES(-3,'keep','{zeros}');")["affected_rows"] == 1
            compare(proc, [[-3, 0.0], [1, 1.0]])
            assert proc.query("UPDATE partitioned SET category='drop' WHERE id=1;")["affected_rows"] == 1
            compare(proc, [[-3, 0.0], [1, 1.0]], [[-3, 0.0], [4096, 1.0]])
            proc.close()
        with Proc(binary, data_dir, 30) as proc:
            compare(proc, [[-3, 0.0], [1, 1.0]], [[-3, 0.0], [4096, 1.0]])
            proc.close()


def verify_vector_code_invalidation(binary):
    rng = random.Random(20261116)
    dim = 64
    probe = [0] * dim
    far = [3.4028235e38] + [0] * (dim - 1)
    with tempfile.TemporaryDirectory(prefix="mvdb-vector-codes-") as data_dir:
        def compare(proc, expected):
            sql = f"SELECT id,L2_DISTANCE(v, '{probe}') AS d FROM codes ORDER BY d"
            result = proc.query(sql + ", id DESC LIMIT 1;")
            reference = proc.query(sql + ", id DESC, id DESC LIMIT 1;")
            assert result["ok"] and reference["ok"]
            assert result["rows"] == reference["rows"] == [[expected, 0.0]], (result, reference)

        with Proc(binary, data_dir, 30) as proc:
            assert proc.query(f"CREATE TABLE codes(id BIGINT PRIMARY KEY, v VECTOR({dim}));")["ok"]
            for start in range(0, 4096, 128):
                rows = [(pk, [rng.uniform(-3, 3) for _ in range(dim)]) for pk in range(start, start + 128)]
                values = ",".join(f"({pk},'{v}')" for pk, v in rows)
                assert proc.query(f"INSERT INTO codes VALUES {values};")["affected_rows"] == 128
            assert proc.query(f"INSERT INTO codes VALUES (-1,'{probe}'),(4096,'{probe}'),(4097,'{far}');")["ok"]
            compare(proc, 4096)
            assert proc.query("BEGIN;")["ok"]
            assert proc.query("DELETE FROM codes WHERE id=4096;")["affected_rows"] == 1
            compare(proc, -1)
            assert proc.query("ROLLBACK;")["ok"]
            compare(proc, 4096)
            assert proc.query(f"UPDATE codes SET v='{far}' WHERE id=4096;")["affected_rows"] == 1
            compare(proc, -1)
            proc.close()
        with Proc(binary, data_dir, 30) as proc:
            compare(proc, -1)
            proc.close()


def verify_grouped_vector_codes(binary):
    dim = 64
    probe = [0] * dim
    with tempfile.TemporaryDirectory(prefix="mvdb-grouped-codes-") as data_dir:
        def compare(proc, first):
            projection = f"SELECT id,L2_DISTANCE(v, '{probe}') AS d FROM grouped"
            for where in ("", "WHERE category = 'c1'", "WHERE tag = 1", "WHERE category = 'none'"):
                sql = f"{projection} {where} ORDER BY d, id DESC"
                actual = proc.query(sql + " LIMIT 10;")
                reference = proc.query(sql + ", id DESC LIMIT 10;")
                assert actual["ok"] and reference["ok"], (actual, reference)
                assert actual["rows"] == reference["rows"], (where, actual, reference)
                if where == "WHERE category = 'c1'":
                    assert actual["rows"][0] == [first, 0.0], actual

        with Proc(binary, data_dir, 30) as proc:
            schema = f"CREATE TABLE grouped(id BIGINT PRIMARY KEY, tag BIGINT, category VARCHAR(8), v VECTOR({dim}));"
            assert proc.query(schema)["ok"]
            for start in range(0, 33_000, 300):
                values = []
                for pk in range(start, start + 300):
                    vector = [1 + (pk * 59 + j * 29) % 97 for j in range(dim)]
                    values.append(f"({pk},{pk},'c{pk % 7}','{vector}')")
                assert proc.query("INSERT INTO grouped VALUES " + ",".join(values))["affected_rows"] == 300
            assert proc.query(f"INSERT INTO grouped VALUES (-2,-2,'c1','{probe}'),(-1,-1,'c1','{probe}');")["ok"]
            compare(proc, -1)
            assert proc.query("BEGIN;")["ok"]
            assert proc.query("UPDATE grouped SET category = 'c2' WHERE id = -1;")["affected_rows"] == 1
            compare(proc, -2)
            assert proc.query("ROLLBACK;")["ok"]
            compare(proc, -1)
            assert proc.query("UPDATE grouped SET category = 'c2' WHERE id = -1;")["affected_rows"] == 1
            compare(proc, -2)
            proc.close()
        with Proc(binary, data_dir, 30) as proc:
            compare(proc, -2)
            proc.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin", default="build/minivectordb")
    binary = os.path.abspath(parser.parse_args().bin)
    rng = random.Random(20261111)
    with tempfile.TemporaryDirectory(prefix="mvdb-topk-") as data_dir:
        with Proc(binary, data_dir, 20) as proc:
            verify_rounded_distance_ties(proc)
            queries = []
            for dim in (1, 2, 7, 8, 9, 31, 32, 33, 127, 128, 129, 768):
                name = f"v{dim}"
                assert proc.query(f"CREATE TABLE {name} (id BIGINT PRIMARY KEY, category VARCHAR(8), v VECTOR({dim}));")["ok"]
                query = str([rng.uniform(-1, 1) for _ in range(dim)])
                rows = []
                for ident in range(35):
                    category = "keep" if ident % 4 == 0 else "drop"
                    vector = [rng.uniform(-1, 1) for _ in range(dim)]
                    if ident in (3, 8):
                        vector = [0.0] * dim
                    if ident in (16, 20):
                        vector = [3.4028235e38] * dim
                    rows.append(f"({ident},'{category}','{vector}')")
                assert proc.query(f"INSERT INTO {name} VALUES " + ",".join(rows) + ";")["affected_rows"] == 35
                verify(proc, name, query)
                assert proc.query("BEGIN;")["ok"]
                assert proc.query(f"UPDATE {name} SET v = '{query}' WHERE id = 0;")["affected_rows"] == 1
                assert proc.query(f"DELETE FROM {name} WHERE id = 4;")["affected_rows"] == 1
                verify(proc, name, query)
                assert proc.query("ROLLBACK;")["ok"]
                assert proc.query(f"UPDATE {name} SET category = 'keep', v = '{query}' WHERE id = 3;")["affected_rows"] == 1
                verify(proc, name, query)
                assert proc.query("BEGIN;")["ok"]
                assert proc.query(f"DELETE FROM {name} WHERE id = 0;")["affected_rows"] == 1
                assert proc.query("COMMIT;")["ok"]
                verify(proc, name, query)
                queries.append((name, query))
            proc.close()
        with Proc(binary, data_dir, 20) as proc:
            for name, query in queries:
                verify(proc, name, query)
            proc.close()
    verify_filter_index(binary)
    verify_partition_topk(binary)
    verify_vector_code_invalidation(binary)
    verify_grouped_vector_codes(binary)
    print("TopK agrees with general ORDER BY across dimensions, filters, modes, transactions and restart")


if __name__ == "__main__":
    main()
