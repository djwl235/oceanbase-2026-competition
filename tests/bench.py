#!/usr/bin/env python3
"""Small benchmark modelled on the task description (section 3.3):
  * write: 10,000 rows of 128-d vectors, 100 rows per INSERT, each committed
  * query: restart, then 1,000 TopK queries (K=10), half with an equality
    filter on a VARCHAR column

Reports wall time per phase, peak RSS of the server (macOS/Linux rusage) and
bytes written to the data directory. The official scoring uses cgroup
memory.peak (includes page cache) and block-device I/O, so treat these as
relative numbers only. Exactness of a sample of queries is checked in Python;
with --ann the recall@10 of every query is computed against exact results
obtained from the same server in exact mode.

Usage: tests/bench.py [--bin build/minivectordb] [--rows 10000] [--dim 128]
                      [--queries 1000] [--ann] [--index] [--seed 1]
"""
import argparse
import json
import math
import os
import random
import resource
import shutil
import struct
import sys
import tempfile
import time

from run_cases import Proc


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def dir_size(path):
    return sum(os.path.getsize(os.path.join(path, f)) for f in os.listdir(path))


def fmt_vec(v):
    return "[" + ",".join("%.6g" % x for x in v) + "]"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default="build/minivectordb")
    ap.add_argument("--rows", type=int, default=10000)
    ap.add_argument("--dim", type=int, default=128)
    ap.add_argument("--queries", type=int, default=1000)
    ap.add_argument("--batch", type=int, default=100)
    ap.add_argument("--categories", type=int, default=10)
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--ann", action="store_true", help="run queries in ann mode and measure recall")
    ap.add_argument("--index", action="store_true", help="CREATE VECTOR INDEX before querying")
    ap.add_argument("--verify", type=int, default=20, help="queries to check against a Python brute force")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    binary = os.path.abspath(args.bin)
    rng = random.Random(args.seed)

    cats = ["cat%d" % i for i in range(args.categories)]
    rows = []
    for i in range(args.rows):
        v = [rng.gauss(0, 1) for _ in range(args.dim)]
        rows.append((i + 1, rng.choice(cats), "doc-%d" % (i + 1), v))
    batches = []
    for b in range(0, len(rows), args.batch):
        vals = ",".join("(%d,'%s','%s','%s')" % (pk, c, t, fmt_vec(v)) for pk, c, t, v in rows[b:b + args.batch])
        batches.append("INSERT INTO docs VALUES %s;" % vals)
    queries = []
    for q in range(args.queries):
        v = [rng.gauss(0, 1) for _ in range(args.dim)]
        filt = "WHERE category = '%s' " % rng.choice(cats) if q % 2 == 1 else ""
        queries.append((v, filt))

    data_dir = tempfile.mkdtemp(prefix="mvdb-bench-")
    s = None
    try:
        # ---- write phase
        s = Proc(binary, data_dir, 120)
        assert s.query("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(16), content VARCHAR(64), "
                       "embedding VECTOR(%d));" % args.dim)["ok"]
        t0 = time.perf_counter()
        for offset, sql in enumerate(batches):
            r = s.query(sql)
            expected_rows = min(args.batch, args.rows - offset * args.batch)
            assert r["ok"] and r.get("affected_rows") == expected_rows, r
        t_write = time.perf_counter() - t0
        s.close()
        size_after_write = dir_size(data_dir)

        # ---- query phase (fresh process, as after a restart)
        mode = "ann" if args.ann else "exact"
        t0 = time.perf_counter()
        s = Proc(binary, data_dir, 120)
        t_ready = time.perf_counter() - t0
        if args.index:
            assert s.query("CREATE VECTOR INDEX docs_vec ON docs(embedding);")["ok"]
        assert s.query("SELECT id FROM docs WHERE id = 1;")["ok"]  # warm-up
        results = []
        t0 = time.perf_counter()
        for v, filt in queries:
            sql = "SELECT id, L2_DISTANCE(embedding, '%s') AS distance FROM docs %sORDER BY distance LIMIT %d;" % (
                fmt_vec(v), filt, args.k)
            result = s.query(sql, mode)
            assert result["ok"], result
            results.append(result)
        t_query = time.perf_counter() - t0
        s.close()
        peak_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        if sys.platform == "darwin":
            peak_rss //= 1024  # bytes -> KiB

        # ---- correctness
        bad = 0
        stored = {pk: (c, [f32(x) for x in json.loads(fmt_vec(v))]) for pk, c, t, v in rows}
        for qi in range(min(args.verify, len(queries))):
            v, filt = queries[qi]
            qv = [f32(x) for x in json.loads(fmt_vec(v))]
            cat = filt.split("'")[1] if filt else None
            cand = []
            for pk, (c, sv) in stored.items():
                if cat is not None and c != cat:
                    continue
                cand.append((sum((a - b) ** 2 for a, b in zip(sv, qv)), pk))
            cand.sort()
            exp = [pk for _, pk in cand[:args.k]]
            got = [r[0] for r in results[qi]["rows"]]
            if args.ann:
                continue
            if got != exp:
                bad += 1
            for (d2, _), r in zip(cand, results[qi]["rows"]):
                if not math.isclose(math.sqrt(d2), r[1], rel_tol=1e-5, abs_tol=1e-5):
                    bad += 1
        recall = None
        if args.ann:
            s = Proc(binary, data_dir, 120)
            hits = {False: [], True: []}
            for (v, filt), r in zip(queries, results):
                sql = "SELECT id FROM docs %sORDER BY L2_DISTANCE(embedding, '%s') LIMIT %d;" % (filt, fmt_vec(v), args.k)
                exact = [x[0] for x in s.query(sql)["rows"]]
                got = [x[0] for x in r["rows"]]
                if len(set(got)) != len(got):
                    bad += 1
                if exact:
                    hits[bool(filt)].append(len(set(exact) & set(got)) / min(args.k, len(exact)))
            s.close()
            recall = {("filtered" if k else "unfiltered"): sum(h) / len(h) for k, h in hits.items() if h}

        print("rows %d, dim %d, batch %d, queries %d (k=%d, mode %s%s)" % (
            args.rows, args.dim, args.batch, args.queries, args.k, mode, ", indexed" if args.index else ""))
        print("  write : %7.3f s  (%.2f ms per batch)" % (t_write, 1000 * t_write / len(batches)))
        print("  ready : %7.3f s  (restart + recovery)" % t_ready)
        print("  query : %7.3f s  (%.3f ms per query)" % (t_query, 1000 * t_query / len(queries)))
        print("  data  : %7.2f MiB on disk after write" % (size_after_write / 2 ** 20))
        print("  rss   : %7.2f MiB peak (max over server processes)" % (peak_rss / 1024))
        if recall is not None:
            print("  recall@%d: %s" % (args.k, ", ".join("%s %.4f" % kv for kv in sorted(recall.items()))))
        print("  check : %s" % ("ok" if bad == 0 else "%d MISMATCHES" % bad))
        return 0 if bad == 0 else 1
    finally:
        if s is not None:
            s.kill()
        if not args.keep:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
