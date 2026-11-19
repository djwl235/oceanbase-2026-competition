#!/usr/bin/env python3
"""Randomised differential test: MiniVectorDB against a small Python model.

Every round starts from an empty data directory and runs a random mix of
CREATE TABLE / INSERT / UPDATE / DELETE / SELECT (filters, ORDER BY, LIMIT) /
vector TopK / BEGIN / COMMIT / ROLLBACK / CREATE VECTOR INDEX / --mode,
plus failing statements (duplicate keys, bad vectors, over-long strings,
unsupported SQL). Every response is compared with the model. It also:
  * restarts cleanly (open transactions must roll back),
  * SIGKILLs the server (acknowledged commits must survive),
  * SIGKILLs it while an autocommit statement runs (all-or-nothing),
  * SIGKILLs it during recovery, repeatedly,
and after each restart compares the full contents of every table.
Compaction is forced to run often via MVDB_COMPACT_MIN_DEAD.

Usage: tests/fuzz.py [--bin build/minivectordb] [--rounds 20] [--steps 400] [--seed N]
"""
import argparse
import copy
import functools
import math
import os
import random
import shutil
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_cases import Proc  # noqa: E402

ALPHABET = list("abcxyzAB09") + list("甲乙丙丁中文") + ["é", "😀", " ", "'", "%", "_"]
OPS = ["=", "<", "<=", ">", ">=", "!=", "<>"]
PY_OPS = {
    "=": lambda a, b: a == b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b, "!=": lambda a, b: a != b, "<>": lambda a, b: a != b,
}
INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def l2sq(a, b):
    """Same summation order as the engine, so results are bit-identical."""
    s = [0.0] * 8
    n = len(a)
    i = 0
    while i + 8 <= n:
        for j in range(8):
            d = a[i + j] - b[i + j]
            s[j] += d * d
        i += 8
    tail = 0.0
    while i < n:
        d = a[i] - b[i]
        tail += d * d
        i += 1
    return (((s[0] + s[4]) + (s[1] + s[5])) + ((s[2] + s[6]) + (s[3] + s[7]))) + tail


class DbErr(Exception):
    def __init__(self, name):
        super().__init__(name)
        self.name = name


class Table:
    def __init__(self, name, cols):
        self.name = name
        self.cols = cols  # list of (name, type, param)
        self.pk = [c[0] for c in cols].index("id")
        self.rows = {}  # pk -> list of python values
        self.indexes = set()

    def col(self, name):
        return [c[0] for c in self.cols].index(name)

    @property
    def vec(self):
        for i, c in enumerate(self.cols):
            if c[1] == "VECTOR":
                return i
        return None


class Model:
    def __init__(self):
        self.tables = {}
        self.snapshot = None

    @property
    def in_txn(self):
        return self.snapshot is not None

    def begin(self):
        if self.in_txn:
            raise DbErr("unsupported_sql")
        self.snapshot = copy.deepcopy(self.tables)

    def commit(self):
        self.snapshot = None

    def rollback(self):
        if self.in_txn:
            self.tables = self.snapshot
        self.snapshot = None

    def crash(self):
        self.rollback()


def convert(value, col):
    """Validates a literal for a column, returns the stored python value."""
    _, typ, param = col
    if typ == "BIGINT":
        if not isinstance(value, int):
            raise DbErr("type_mismatch")
        return value
    if typ == "VARCHAR":
        if not isinstance(value, str):
            raise DbErr("type_mismatch")
        if len(value) > param:
            raise DbErr("value_too_long")
        return value
    # VECTOR: value is a list of python floats, or the string "nan"
    if value == "nan":
        raise DbErr("invalid_vector")
    if len(value) != param:
        raise DbErr("dimension_mismatch")
    return [f32(x) for x in value]


def num_repr(x):
    if x == 0 and math.copysign(1.0, x) < 0:
        return "-0"
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return repr(x)


def sql_value(value, col):
    typ = col[1]
    if typ == "BIGINT":
        return str(value)
    if typ == "VARCHAR":
        return "'" + value.replace("'", "''") + "'"
    if value == "nan":
        return "'[NaN" + ",0" * (col[2] - 1) + "]'"
    return "'[" + ", ".join(num_repr(x) for x in value) + "]'"


def eval_term(term, row):
    col, op, lit, lit_left = term
    v = row[col]
    return PY_OPS[op](lit, v) if lit_left else PY_OPS[op](v, lit)


class Fuzzer:
    def __init__(self, binary, seed, steps, verbose):
        self.binary = binary
        self.rng = random.Random(seed)
        self.seed = seed
        self.steps = steps
        self.verbose = verbose
        self.dir = tempfile.mkdtemp(prefix="mvdb-fuzz-")
        self.proc = Proc(binary, self.dir, 20)
        self.mode = "exact"
        self.model = Model()
        self.log = []
        self.table_seq = 0
        self.stats = {}

    # -- helpers ---------------------------------------------------------
    def fail(self, msg):
        path = os.path.join(tempfile.gettempdir(), "mvdb-fuzz-seed%d.sql" % self.seed)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self.log) + "\n")
        raise AssertionError("seed %d step %d: %s\n  statements so far: %s" % (self.seed, len(self.log), msg, path))

    def count(self, what):
        self.stats[what] = self.stats.get(what, 0) + 1

    def execute(self, sql):
        self.log.append(sql)
        return self.proc.query(sql, self.mode)

    def directive(self, line):
        self.log.append(line)
        self.mode = line.split()[1]

    def expect(self, sql, fn):
        """Runs sql against both. fn() applies it to the model and returns the
        expected response, or raises DbErr. On error the model must be unchanged."""
        saved = copy.deepcopy(self.model.tables)
        try:
            exp = fn()
        except DbErr as e:
            self.model.tables = saved
            exp = {"error": e.name}
        act = self.execute(sql)
        self.compare(sql, exp, act)
        return act

    def compare(self, sql, exp, act):
        if "error" in exp:
            if act["ok"] or act["error"]["code"] != exp["error"]:
                self.fail("%s\n  expected error %s, got %s" % (sql, exp["error"], act))
            return
        if not act["ok"]:
            self.fail("%s\n  unexpected error %s" % (sql, act))
        if "rows" not in exp:
            if {key: value for key, value in act.items() if key not in ("id", "ok")} != exp:
                self.fail("%s\n  expected %s, got %s" % (sql, exp, act))
            return
        if act.get("columns") != exp["columns"]:
            self.fail("%s\n  columns %s != %s" % (sql, act.get("columns"), exp["columns"]))
        a = [self.norm_row(r, exp.get("types")) for r in act["rows"]]
        e = [self.norm_row(r, exp.get("types")) for r in exp["rows"]]
        if exp.get("unordered"):
            # Typed tuples compare signed zeros numerically. repr ordering
            # would put -0.0 and 0.0 in different multiset positions.
            a.sort()
            e.sort()
        if a != e:
            self.fail("%s\n  rows %s\n  expected %s" % (sql, a, e))

    @staticmethod
    def norm_row(row, types):
        out = []
        for i, v in enumerate(row):
            if types and types[i] == "VECTOR":
                assert isinstance(v, list), v
                out.append(tuple(f32(x) for x in v))
            else:
                out.append(v)
        return tuple(out)

    def restart(self, kill):
        self.log.append("--kill" if kill else "--restart")
        if kill:
            self.proc.kill()
        else:
            self.proc.close()
        self.model.crash()
        self.proc = Proc(self.binary, self.dir, 20)
        self.verify_all()

    def verify_all(self):
        for t in self.model.tables.values():
            types = [c[1] for c in t.cols]
            exp = {"columns": [c[0] for c in t.cols], "rows": [list(r) for r in t.rows.values()],
                   "unordered": True, "types": types}
            sql = "SELECT * FROM %s;" % t.name
            act = self.execute(sql)
            self.compare(sql, exp, act)

    # -- random data -----------------------------------------------------
    def rand_str(self, maxlen):
        return "".join(self.rng.choice(ALPHABET) for _ in range(self.rng.randint(0, maxlen)))

    def rand_vec(self, dim):
        r = self.rng.random()
        if r < 0.4:
            return [float(self.rng.randint(-3, 3)) for _ in range(dim)]
        if r < 0.97:
            return [round(self.rng.uniform(-10, 10), self.rng.randint(0, 7)) for _ in range(dim)]
        return [self.rng.choice([1e30, -1e30, 16777217.0, 0.1, 1e-40, 3.4e38]) for _ in range(dim)]

    def rand_pk(self, t):
        r = self.rng.random()
        if r < 0.5 and t.rows:
            return self.rng.choice(list(t.rows))
        if r < 0.97:
            return self.rng.randint(-5, 80)
        return self.rng.choice([INT64_MIN, INT64_MAX, 9007199254740993, -9007199254740993])

    def rand_value(self, t, ci):
        name, typ, param = t.cols[ci]
        if ci == t.pk:
            return self.rand_pk(t)
        if typ == "BIGINT":
            return self.rng.choice([self.rng.randint(-20, 20), self.rng.randint(INT64_MIN, INT64_MAX)])
        if typ == "VARCHAR":
            return self.rand_str(param)
        return self.rand_vec(param)

    def rand_where(self, t):
        terms = []
        cand = [i for i, c in enumerate(t.cols) if c[1] != "VECTOR"]
        for _ in range(self.rng.choice([1, 1, 1, 2, 3])):
            ci = self.rng.choice(cand)
            typ = t.cols[ci][1]
            op = self.rng.choice(OPS[:5] * 3 + OPS[5:])
            if typ == "BIGINT":
                existing = [r[ci] for r in t.rows.values()]
                lit = self.rng.choice(existing) if existing and self.rng.random() < 0.6 else self.rng.randint(-20, 80)
                if self.rng.random() < 0.15:
                    lit = lit + 0.5
            else:
                existing = [r[ci] for r in t.rows.values()]
                lit = self.rng.choice(existing) if existing and self.rng.random() < 0.6 else self.rand_str(3)
            terms.append((ci, op, lit, self.rng.random() < 0.15))
        return terms

    def where_sql(self, t, terms):
        parts = []
        for ci, op, lit, lit_left in terms:
            if isinstance(lit, str):
                ls = "'" + lit.replace("'", "''") + "'"
            elif isinstance(lit, float):
                ls = repr(lit)
            else:
                ls = str(lit)
            col = t.cols[ci][0]
            parts.append("%s %s %s" % (ls, op, col) if lit_left else "%s %s %s" % (col, op, ls))
        return " WHERE " + " AND ".join(parts) if parts else ""

    @staticmethod
    def matches(t, terms):
        return [(pk, r) for pk, r in t.rows.items() if all(eval_term(term, r) for term in terms)]

    # -- statements ------------------------------------------------------
    def create_table(self):
        self.table_seq += 1
        name = "t%d" % self.table_seq
        cols = []
        has_vec = False
        for i in range(self.rng.randint(1, 4)):
            kind = self.rng.choice(["BIGINT", "VARCHAR", "VARCHAR", "VECTOR", "VECTOR"])
            if kind == "VECTOR" and has_vec:
                kind = "BIGINT"
            if kind == "VECTOR":
                has_vec = True
                cols.append(("c%d" % i, "VECTOR", self.rng.choice([1, 2, 3, 4, 8, 9, 16])))
            elif kind == "VARCHAR":
                cols.append(("c%d" % i, "VARCHAR", self.rng.choice([1, 2, 4, 16, 64])))
            else:
                cols.append(("c%d" % i, "BIGINT", 0))
        cols.insert(self.rng.randint(0, len(cols)), ("id", "BIGINT", 0))
        defs = []
        table_pk = self.rng.random() < 0.3
        for c in cols:
            d = c[0] + " " + (c[1] if c[1] == "BIGINT" else "%s(%d)" % (c[1], c[2]))
            if c[0] == "id" and not table_pk:
                d += " PRIMARY KEY"
            defs.append(d)
        if table_pk:
            defs.append("PRIMARY KEY (id)")
        sql = "CREATE TABLE %s (%s);" % (name, ", ".join(defs))

        def fn():
            if self.model.in_txn:
                raise DbErr("transaction_error")
            self.model.tables[name] = Table(name, cols)
            return {}
        self.expect(sql, fn)
        if self.model.in_txn:
            self.table_seq -= 1

    def insert(self, t, rows_n=None):
        n = rows_n or self.rng.choice([1, 1, 2, 3, 5])
        rows = [[self.rand_value(t, ci) for ci in range(len(t.cols))] for _ in range(n)]
        r = self.rng.random()
        if r < 0.03 and t.vec is not None:
            rows[-1][t.vec] = "nan"
        elif r < 0.06 and t.vec is not None:
            rows[-1][t.vec] = self.rand_vec(t.cols[t.vec][2] + self.rng.choice([-1, 1]))
        elif r < 0.09:
            for ci, c in enumerate(t.cols):
                if c[1] == "VARCHAR":
                    rows[-1][ci] = "x" * (c[2] + 1)
                    break
        order = list(range(len(t.cols)))
        explicit = self.rng.random() < 0.25
        if explicit:
            self.rng.shuffle(order)
        values = ", ".join("(" + ", ".join(sql_value(row[ci], t.cols[ci]) for ci in order) + ")" for row in rows)
        cols = " (" + ", ".join(t.cols[ci][0] for ci in order) + ")" if explicit else ""
        sql = "INSERT INTO %s%s VALUES %s;" % (t.name, cols, values)

        def fn():
            seen = set()
            for row in rows:
                stored = [convert(row[ci], t.cols[ci]) for ci in range(len(t.cols))]
                pk = stored[t.pk]
                if pk in seen or pk in t.rows:
                    raise DbErr("duplicate_key")
                seen.add(pk)
                t.rows[pk] = stored
            return {"affected_rows": len(rows)}
        return sql, fn

    def update(self, t):
        nonpk = [i for i in range(len(t.cols)) if i != t.pk]
        if not nonpk:
            return None
        sets = []
        for ci in self.rng.sample(nonpk, self.rng.randint(1, min(2, len(nonpk)))):
            v = self.rand_value(t, ci)
            if t.cols[ci][1] == "VECTOR" and self.rng.random() < 0.05:
                v = "nan"
            sets.append((ci, v))
        set_pk = self.rng.random() < 0.02
        terms = self.rand_where(t) if self.rng.random() < 0.9 else []
        assigns = ["%s = %s" % (t.cols[ci][0], sql_value(v, t.cols[ci])) for ci, v in sets]
        if set_pk:
            assigns.append("id = %d" % self.rng.randint(1000, 2000))
        sql = "UPDATE %s SET %s%s;" % (t.name, ", ".join(assigns), self.where_sql(t, terms))

        def fn():
            # SET items are validated left to right; the id assignment comes last.
            stored = [(ci, convert(v, t.cols[ci])) for ci, v in sets]
            if set_pk:
                raise DbErr("unsupported_sql")
            hits = self.matches(t, terms)
            for pk, row in hits:
                for ci, v in stored:
                    row[ci] = copy.copy(v)
            return {"affected_rows": len(hits)}
        return sql, fn

    def delete(self, t):
        terms = self.rand_where(t) if self.rng.random() < 0.95 else []
        sql = "DELETE FROM %s%s;" % (t.name, self.where_sql(t, terms))

        def fn():
            hits = self.matches(t, terms)
            for pk, _ in hits:
                del t.rows[pk]
            return {"affected_rows": len(hits)}
        return sql, fn

    def select(self, t):
        if self.rng.random() < 0.3:
            proj = list(range(len(t.cols)))
            proj_sql = "*"
        else:
            proj = self.rng.sample(range(len(t.cols)), self.rng.randint(1, len(t.cols)))
            proj_sql = ", ".join(t.cols[ci][0] for ci in proj)
        terms = self.rand_where(t) if self.rng.random() < 0.7 else []
        keys = []
        cand = [i for i, c in enumerate(t.cols) if c[1] != "VECTOR"]
        if self.rng.random() < 0.6:
            for ci in self.rng.sample(cand, self.rng.randint(1, min(2, len(cand)))):
                keys.append((ci, self.rng.random() < 0.4))
        limit = offset = None
        tail = ""
        if keys and self.rng.random() < 0.5:
            limit = self.rng.randint(0, 6)
            r = self.rng.random()
            if r < 0.3:
                offset = self.rng.randint(0, 4)
                tail = " LIMIT %d OFFSET %d" % (limit, offset)
            elif r < 0.45:
                offset = self.rng.randint(0, 4)
                tail = " LIMIT %d, %d" % (offset, limit)
            else:
                tail = " LIMIT %d" % limit
        order_sql = ""
        if keys:
            order_sql = " ORDER BY " + ", ".join(t.cols[ci][0] + (" DESC" if d else self.rng.choice(["", " ASC"]))
                                                 for ci, d in keys)
        sql = "SELECT %s FROM %s%s%s%s;" % (proj_sql, t.name, self.where_sql(t, terms), order_sql, tail)

        def fn():
            hits = self.matches(t, terms)
            if keys:
                def cmp(a, b):
                    for ci, desc in keys:
                        x, y = a[1][ci], b[1][ci]
                        if x != y:
                            return (-1 if x < y else 1) * (-1 if desc else 1)
                    return -1 if a[0] < b[0] else (1 if a[0] > b[0] else 0)
                hits.sort(key=functools.cmp_to_key(cmp))
                o = offset or 0
                hits = hits[o:o + limit] if limit is not None else hits
            return {"columns": [t.cols[ci][0] for ci in proj], "rows": [[r[ci] for ci in proj] for _, r in hits],
                    "unordered": not keys, "types": [t.cols[ci][1] for ci in proj]}
        return sql, fn

    def topk(self, t):
        vi = t.vec
        dim = t.cols[vi][2]
        bad_dim = self.rng.random() < 0.03
        q = self.rand_vec(dim + 1 if bad_dim else dim)
        qs = "'[" + ", ".join(num_repr(x) for x in q) + "]'"
        vname = t.cols[vi][0]
        terms = self.rand_where(t) if self.rng.random() < 0.5 else []
        k = self.rng.choice([1, 2, 3, 5, 10, 100])
        offset = self.rng.choice([0, 0, 0, 1, 2])
        args = "%s, %s" % (qs, vname) if self.rng.random() < 0.2 else "%s, %s" % (vname, qs)
        extra = [ci for ci, c in enumerate(t.cols) if c[1] != "VECTOR" and ci != t.pk]
        extra = [self.rng.choice(extra)] if extra and self.rng.random() < 0.4 else []
        tail = " LIMIT %d" % k if not offset else " LIMIT %d OFFSET %d" % (k, offset)
        if self.rng.random() < 0.25:
            cols = ["id"] + [t.cols[ci][0] for ci in extra]
            sql = "SELECT %s FROM %s%s ORDER BY L2_DISTANCE(%s)%s;" % (
                ", ".join(cols), t.name, self.where_sql(t, terms), args, tail)
            with_dist = False
        else:
            cols = ["id", "dist"] + [t.cols[ci][0] for ci in extra]
            sql = "SELECT id, L2_DISTANCE(%s) AS dist%s FROM %s%s ORDER BY dist%s;" % (
                args, "".join(", " + t.cols[ci][0] for ci in extra), t.name, self.where_sql(t, terms), tail)
            with_dist = True

        def fn():
            if bad_dim:
                raise DbErr("dimension_mismatch")
            qq = [f32(x) for x in q]
            hits = [(l2sq(r[vi], qq), pk, r) for pk, r in self.matches(t, terms)]
            hits.sort(key=lambda h: (h[0], h[1]))
            hits = hits[offset:offset + k]
            rows = []
            for d2, pk, r in hits:
                row = [pk] + ([math.sqrt(d2)] if with_dist else []) + [r[ci] for ci in extra]
                rows.append(row)
            return {"columns": cols, "rows": rows}
        return sql, fn

    def create_index(self, t):
        name = self.rng.choice(["idx_a", "idx_b", "idx_c"])
        opts = self.rng.choice(["", " WITH (distance=L2, type=hnsw)", " USING HNSW"])
        sql = "CREATE VECTOR INDEX %s ON %s(%s)%s;" % (name, t.name, t.cols[t.vec][0], opts)

        def fn():
            if name in t.indexes:
                raise DbErr("index_exists")
            t.indexes.add(name)
            return {}
        return sql, fn

    # -- crash scenarios -------------------------------------------------
    def kill_during(self, t):
        """Kills the server while an autocommit statement is in flight; the
        statement must be applied completely or not at all."""
        if self.model.in_txn:
            return
        gen = self.rng.choice([lambda: self.insert(t, self.rng.randint(20, 60)), lambda: self.update(t),
                               lambda: self.delete(t)])
        res = gen()
        if res is None:
            return
        sql, fn = res
        before = copy.deepcopy(self.model.tables)
        try:
            fn()
        except DbErr:
            self.model.tables = before
            return
        after = self.model.tables
        self.log.append(sql + "  -- killed while running")
        self.proc.send(sql, self.mode)
        time.sleep(self.rng.uniform(0, 0.004))
        self.proc.kill()
        self.proc = Proc(self.binary, self.dir, 20)
        act = self.execute("SELECT * FROM %s;" % t.name)
        got = sorted((self.norm_row(r, [c[1] for c in t.cols]) for r in act["rows"]), key=repr)

        def rows_of(tables):
            return sorted((self.norm_row(r, [c[1] for c in t.cols]) for r in tables[t.name].rows.values()), key=repr)
        if got == rows_of(after):
            self.model.tables = after
            self.count("kill-during: applied")
        elif got == rows_of(before):
            self.model.tables = before
            self.count("kill-during: not applied")
        else:
            self.fail("partial statement after kill: %s\n  got %s" % (sql, got))
        self.verify_all()

    def kill_in_recovery(self):
        self.proc.kill()
        self.model.crash()
        for _ in range(self.rng.randint(1, 3)):
            p = Proc(self.binary, self.dir, 20, wait_ready=False)
            time.sleep(self.rng.uniform(0, 0.003))
            p.kill()
        self.log.append("--kill (during recovery)")
        self.proc = Proc(self.binary, self.dir, 20)
        self.verify_all()

    # -- main loop -------------------------------------------------------
    def step(self):
        m = self.model
        if not m.tables or (self.rng.random() < 0.03 and len(m.tables) < 4):
            self.create_table()
            return
        t = m.tables[self.rng.choice(sorted(m.tables))]
        r = self.rng.random()
        if r < 0.30:
            self.count("insert")
            sql, fn = self.insert(t)
        elif r < 0.40:
            self.count("update")
            res = self.update(t)
            if res is None:
                return
            sql, fn = res
        elif r < 0.47:
            self.count("delete")
            sql, fn = self.delete(t)
        elif r < 0.62:
            self.count("select")
            sql, fn = self.select(t)
        elif r < 0.77:
            if t.vec is None:
                return
            self.count("topk")
            sql, fn = self.topk(t)
        elif r < 0.80:
            if t.vec is None:
                return
            self.count("create index")
            sql, fn = self.create_index(t)
        elif r < 0.88:
            if not m.in_txn:
                self.count("begin")
                self.expect("BEGIN;", lambda: (m.begin(), {})[1])
            elif self.rng.random() < 0.55:
                self.count("commit")
                self.expect("COMMIT;", lambda: (m.commit(), {})[1])
            else:
                self.count("rollback")
                self.expect("ROLLBACK;", lambda: (m.rollback(), {})[1])
            return
        elif r < 0.885:
            self.count("noop txn control")
            if m.in_txn:
                self.expect("BEGIN;", lambda: (m.begin(), {})[1])
            else:
                self.expect(self.rng.choice(["COMMIT;", "ROLLBACK;"]), lambda: {})
            return
        elif r < 0.90:
            self.directive(self.rng.choice(["--mode ann", "--mode exact"]))
            return
        elif r < 0.92:
            self.count("restart")
            self.restart(kill=False)
            return
        elif r < 0.94:
            self.count("kill")
            self.restart(kill=True)
            return
        elif r < 0.96:
            self.kill_during(t)
            return
        elif r < 0.965:
            self.count("kill in recovery")
            self.kill_in_recovery()
            return
        elif r < 0.97:
            self.count("unsupported")
            sql = self.rng.choice(["SELECT COUNT(*) FROM %s;", "SELECT id FROM %s GROUP BY id;",
                                   "ALTER TABLE %s ADD x BIGINT;", "SELECT * FROM %s a JOIN %s b ON a.id = b.id;",
                                   "SELECT id FROM %s WHERE id IN (1, 2);", "INSERT INTO %s VALUES (NULL);",
                                   "SELECT id FROM %s WHERE id = 1 OR id = 2;"])
            sql = sql.replace("%s", t.name)
            self.expect(sql, lambda: (_ for _ in ()).throw(DbErr("unsupported_sql")))
            return
        else:
            self.count("missing table")
            self.expect("SELECT id FROM nope;", lambda: (_ for _ in ()).throw(DbErr("table_not_found")))
            return
        self.expect(sql, fn)

    def run(self):
        try:
            for _ in range(self.steps):
                self.step()
            self.restart(kill=self.rng.random() < 0.5)
            self.proc.close()
        finally:
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
            shutil.rmtree(self.dir, ignore_errors=True)
        return self.stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default="build/minivectordb")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--steps", type=int, default=400)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    os.environ.setdefault("MVDB_COMPACT_MIN_DEAD", "4096")
    binary = os.path.abspath(args.bin)
    seeds = [args.seed] if args.seed is not None else [random.randrange(1 << 30) for _ in range(args.rounds)]
    total = {}
    t0 = time.time()
    for s in seeds:
        stats = Fuzzer(binary, s, args.steps, args.verbose).run()
        for k, v in stats.items():
            total[k] = total.get(k, 0) + v
        print("seed %d ok" % s, flush=True)
    print("\n%d rounds x %d steps passed in %.1fs" % (len(seeds), args.steps, time.time() - t0))
    print("  " + ", ".join("%s %d" % kv for kv in sorted(total.items())))


if __name__ == "__main__":
    main()
