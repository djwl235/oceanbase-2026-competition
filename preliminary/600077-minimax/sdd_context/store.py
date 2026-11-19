"""Parameterized engineering-document SQL, with an explicit diagnostic adapter."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def project_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or "\\" in value or Path(value).is_absolute():
        raise ValueError("asset path must be a nonempty relative POSIX path")
    target = (root / value).resolve()
    if not target.is_relative_to(root.resolve()) or target == root.resolve():
        raise ValueError("asset path escapes project root")
    return target


@dataclass(frozen=True)
class Unit:
    unit_id: str
    version: int
    kind: str
    status: str
    path: str
    title: str
    symbol: str
    content: str
    content_sha256: str


def read_manifest(root: Path) -> tuple[str, tuple[Unit, ...], list[str]]:
    manifest_bytes = (root / "sdd-manifest.json").read_bytes()
    raw = json.loads(manifest_bytes.decode("utf-8"))
    project_id = raw["project_id"]
    if not isinstance(project_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", project_id):
        raise ValueError("project_id must be a bounded identifier")
    command = raw["test_command"]
    if not isinstance(command, list) or not command or not all(isinstance(item, str) and item for item in command):
        raise ValueError("test_command must be a nonempty argument array")
    units, keys, total_bytes = [], set(), 0
    for item in raw["units"]:
        if (not isinstance(item["unit_id"], str) or not item["unit_id"] or item["unit_id"] == "__manifest__" or len(item["unit_id"]) > 128
                or type(item["version"]) is not int or item["version"] < 1
                or item["kind"] not in {"spec", "decision", "code", "test"}
                or item["status"] not in {"active", "deprecated"}):
            raise ValueError("invalid document identity, version, kind or status")
        key = item["unit_id"], item["version"]
        if key in keys:
            raise ValueError("duplicate unit/version")
        keys.add(key)
        path = project_path(root, item["path"])
        content = path.read_bytes()
        total_bytes += len(content)
        if total_bytes > 16_000_000:
            raise ValueError("engineering project exceeds the 16 MB ingestion budget")
        if len(content) > 1_000_000:
            raise ValueError("asset is larger than one megabyte")
        title, symbol = item["title"], item.get("symbol", "")
        if not isinstance(title, str) or not title or len(title) > 512 or not isinstance(symbol, str) or len(symbol) > 256:
            raise ValueError("invalid title or symbol")
        units.append(Unit(item["unit_id"], item["version"], item["kind"], item["status"], item["path"],
                          title, symbol, content.decode("utf-8"), sha256(content)))
    if not units or len(units) > 1000:
        raise ValueError("manifest must contain 1..1000 assets")
    units.append(Unit("__manifest__", 1, "decision", "active", "sdd-manifest.json", "工程输入版本清单",
                      "", manifest_bytes.decode("utf-8"), sha256(manifest_bytes)))
    return project_id, tuple(units), command


def tokens(query: str) -> list[str]:
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise ValueError("task query must be a nonempty bounded string")
    words = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*|[\u4e00-\u9fff]{1,}", query.lower())
    return list(dict.fromkeys(words))[:8] or [query.lower()]


def like_literal(value: str) -> str:
    return "%" + value.replace("=", "==").replace("%", "=%").replace("_", "=_") + "%"


class DocumentStore:
    def __init__(self, connection_factory, *, backend: str, placeholder: str):
        self._connect = connection_factory
        self.backend, self.placeholder = backend, placeholder
        self.query_log: list[dict] = []

    @contextmanager
    def connection(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            with suppress(ConnectionResetError, BrokenPipeError):
                conn.close()

    def initialize(self):
        suffix = " DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if self.backend == "seekdb" else ""
        with self.connection() as conn:
            cur = conn.cursor()
            try:
                cur.execute("""CREATE TABLE IF NOT EXISTS sdd_units (
                    project_id VARCHAR(64) NOT NULL,unit_id VARCHAR(128) NOT NULL,version INT NOT NULL,
                    kind VARCHAR(16) NOT NULL,status VARCHAR(16) NOT NULL,path VARCHAR(512) NOT NULL,
                    title TEXT NOT NULL,symbol VARCHAR(256) NOT NULL,content LONGTEXT NOT NULL,
                    content_sha256 CHAR(64) NOT NULL,search_text LONGTEXT NOT NULL,
                    PRIMARY KEY(project_id,unit_id,version))""" + suffix)
                conn.commit()
            finally:
                cur.close()

    def replace_project(self, root: Path) -> dict:
        project, units, _ = read_manifest(root)  # All I/O and validation precede SQL mutations.
        p = self.placeholder
        with self.connection() as conn:
            cur = conn.cursor()
            try:
                cur.execute(f"DELETE FROM sdd_units WHERE project_id={p}", (project,))
                sql = "INSERT INTO sdd_units VALUES (" + ",".join([p] * 11) + ")"
                cur.executemany(sql, [
                    (project, u.unit_id, u.version, u.kind, u.status, u.path, u.title, u.symbol,
                     u.content, u.content_sha256, (u.title + "\n" + u.symbol + "\n" + u.content).lower())
                    for u in units
                ])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                cur.close()
        return {"backend": self.backend, "project_id": project, "units": len(units),
                "snapshot_sha256": sha256(canonical([asdict(u) for u in units]).encode())}

    def _query(self, sql: str, params: list) -> list[dict]:
        with self.connection() as conn:
            cur = conn.cursor()
            try:
                cur.execute(sql, params)
                rows = [dict(row) for row in cur.fetchall()]
            finally:
                cur.close()
        self.query_log.append({"sql": sql, "parameters": params, "rows": len(rows), "backend": self.backend})
        return rows

    def search(self, project: str, task: str, kind: str, *, deprecated=False, limit=6) -> list[dict]:
        if kind not in {"spec", "decision", "code", "test"} or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid search category or limit")
        p = self.placeholder
        score = "+".join(f"CASE WHEN search_text LIKE {p} ESCAPE '=' THEN 1 ELSE 0 END" for _ in tokens(task))
        params = [like_literal(token) for token in tokens(task)]
        sql = f"SELECT u.*,({score}) AS score FROM sdd_units u WHERE project_id={p} AND kind={p} AND status={p}"
        params += [project, kind, "deprecated" if deprecated else "active"]
        if not deprecated:
            sql += " AND version=(SELECT MAX(v.version) FROM sdd_units v WHERE v.project_id=u.project_id AND v.unit_id=u.unit_id)"
        # Use an outer query for a portable alias filter on SQLite and seekdb.
        sql = f"SELECT * FROM ({sql}) candidates WHERE score>0 ORDER BY score DESC,unit_id,version DESC LIMIT {p}"
        return self._query(sql, params + [limit])

    def current_units(self, project: str) -> list[dict]:
        p = self.placeholder
        return self._query(f"""SELECT u.* FROM sdd_units u WHERE project_id={p} AND status='active'
            AND version=(SELECT MAX(v.version) FROM sdd_units v WHERE v.project_id=u.project_id AND v.unit_id=u.unit_id)
            ORDER BY unit_id""", [project])


def sqlite_diagnostic_store(path: Path) -> DocumentStore:
    path.parent.mkdir(parents=True, exist_ok=True)
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    return DocumentStore(connect, backend="sqlite-diagnostic", placeholder="?")


def seekdb_store(options: dict) -> DocumentStore:
    import pymysql
    settings = dict(options)
    settings.update(charset="utf8mb4", autocommit=False, cursorclass=pymysql.cursors.DictCursor,
                    connect_timeout=10, read_timeout=30, write_timeout=30, init_command="SET autocommit = 0")
    return DocumentStore(lambda: pymysql.connect(**settings), backend="seekdb", placeholder="%s")
