#!/usr/bin/env python3
"""Crash-consistency test with large statements.

Statements here are several MB, larger than the server's 4 MB write buffer,
so their records are partly on disk before the commit record is written. The
server is SIGKILLed at random moments (while writing, while committing, while
recovering) and the table is checked to be exactly a committed state:
  * an acknowledged statement / COMMIT is never lost,
  * an unacknowledged one is either fully applied or not at all.
Each row carries a generation number and content derived from it, so a row
mixing two versions is detected too.

Usage: tests/crash_test.py [--bin build/minivectordb] [--iterations 40] [--seed N]
"""
import argparse
import os
import random
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_cases import Proc  # noqa: E402

DIM = 64
PAD = 600  # characters of content per row


def content_for(gen):
    return ("gen-%d-" % gen).ljust(PAD, "x")


def row_sql(pk, gen):
    vec = ",".join(str((pk * 7 + i * 3 + gen) % 97 - 48) for i in range(DIM))
    return "(%d, %d, '%s', '[%s]')" % (pk, gen, content_for(gen), vec)


def insert_sql(pks, gen):
    return "INSERT INTO big VALUES " + ",".join(row_sql(pk, gen) for pk in pks) + ";"


def fetch_state(proc):
    res = proc.query("SELECT id, gen, content FROM big;")
    if not res["ok"]:
        raise AssertionError("query failed: %s" % res)
    return {r[0]: (r[1], r[2]) for r in res["rows"]}


def matching(state, candidates, what):
    """Index of the candidate (dict pk -> gen) that state equals."""
    for pk, (g, content) in state.items():
        if content != content_for(g):
            raise AssertionError("%s: row %d mixes versions (gen %d, content %r)" % (what, pk, g, content[:16]))
    for i, cand in enumerate(candidates):
        if len(state) == len(cand) and all(pk in state and state[pk][0] == g for pk, g in cand.items()):
            return i
    raise AssertionError("%s: %d rows match no committed state (candidates have %s rows)" %
                         (what, len(state), [len(c) for c in candidates]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default="build/minivectordb")
    ap.add_argument("--iterations", type=int, default=40)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    binary = os.path.abspath(args.bin)
    seed = args.seed if args.seed is not None else random.randrange(1 << 30)
    rng = random.Random(seed)
    print("seed", seed)
    d = tempfile.mkdtemp(prefix="mvdb-crash-")
    stats = {}

    def bump(k):
        stats[k] = stats.get(k, 0) + 1

    proc = None
    try:
        proc = Proc(binary, d, 120)
        assert proc.query("CREATE TABLE big (id BIGINT PRIMARY KEY, gen BIGINT, content VARCHAR(1024), embedding VECTOR(%d));"
                  % DIM)["ok"]
        committed = {}  # pk -> gen
        next_pk = 0
        for it in range(args.iterations):
            gen = it + 1
            kind = rng.choice(["insert", "update", "delete", "txn"]) if committed else "insert"
            n = rng.randint(2000, 9000)
            before = dict(committed)
            if kind == "insert":
                pks = list(range(next_pk, next_pk + n))
                next_pk += n
                stmts = [insert_sql(pks, gen)]
                after = {**before, **{pk: gen for pk in pks}}
            elif kind == "update":
                lo = rng.choice(sorted(before))
                stmts = ["UPDATE big SET gen = %d, content = '%s' WHERE id >= %d;" % (gen, content_for(gen), lo)]
                after = {pk: (gen if pk >= lo else g) for pk, g in before.items()}
            elif kind == "delete":
                lo = rng.choice(sorted(before))
                hi = lo + rng.randint(1, 4000)
                stmts = ["DELETE FROM big WHERE id >= %d AND id < %d;" % (lo, hi)]
                after = {pk: g for pk, g in before.items() if not lo <= pk < hi}
            else:
                pks = list(range(next_pk, next_pk + n))
                next_pk += n
                lo = rng.choice(sorted(before))
                stmts = (["BEGIN;"] + [insert_sql(pks[i:i + 500], gen) for i in range(0, len(pks), 500)] +
                         ["UPDATE big SET gen = %d, content = '%s' WHERE id >= %d AND id < %d;" %
                          (gen, content_for(gen), lo, lo + 1000), "COMMIT;"])
                after = {**before, **{pk: gen for pk in pks}}
                after.update({pk: gen for pk in before if lo <= pk < lo + 1000})

            for s in stmts[:-1]:
                r = proc.query(s)
                assert r["ok"], (s[:60], r)
            proc.send(stmts[-1])
            if rng.random() < 0.75:
                time.sleep(rng.uniform(0, 0.08))
                proc.kill()
                acked = False
            else:
                r = proc.receive()
                assert r["ok"], r
                acked = True
                if rng.random() < 0.5:
                    proc.kill()
                else:
                    proc.close()

            for _ in range(rng.choice([0, 0, 1, 2])):
                p = Proc(binary, d, 120, wait_ready=False)
                time.sleep(rng.uniform(0, 0.05))
                p.kill()
                bump("killed during recovery")
            proc = Proc(binary, d, 120)
            state = fetch_state(proc)
            what = "iteration %d (%s)" % (it, kind)
            if acked:
                matching(state, [after], what)
                committed = after
                bump("acked %s survived" % kind)
                outcome = "acked"
            else:
                which = matching(state, [before, after], what)
                committed = after if which == 1 else before
                outcome = "applied" if which == 1 else "not applied"
                bump("in-flight %s %s" % (kind, outcome))
            print("iteration %2d %-6s -> %-11s (%d rows)" % (it, kind, outcome, len(committed)), flush=True)
        proc.close()
    finally:
        if proc is not None:
            proc.kill()
        shutil.rmtree(d, ignore_errors=True)
    print("\ncrash test passed: " + ", ".join("%s %d" % kv for kv in sorted(stats.items())))


if __name__ == "__main__":
    main()
