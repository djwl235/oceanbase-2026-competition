"""Course evidence search backed by seekdb. No model or cloud calls are made."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

MAX_BODY = 1024 * 1024
MAX_TEXT = 200_000
CHUNK_CHARS = 1200
WEB_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/web.css": ("web.css", "text/css; charset=utf-8"),
    "/web.mjs": ("web.mjs", "text/javascript; charset=utf-8"),
}


def required_text(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{name} must be a nonempty string of at most {maximum} characters")
    if "\x00" in value:
        raise ValueError(f"{name} must not contain NUL")
    return value


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def like_literal(term: str) -> str:
    # '=' is the explicit SQL LIKE escape; '%' and '_' in a query remain literal.
    return "%" + term.replace("=", "==").replace("%", "=%").replace("_", "=_") + "%"


@dataclass(frozen=True)
class Document:
    doc_id: str
    title: str
    course: str
    text: str

    @classmethod
    def parse(cls, value: object) -> "Document":
        if not isinstance(value, dict) or set(value) != {"doc_id", "title", "course", "text"}:
            raise ValueError("document requires exactly doc_id, title, course and text")
        return cls(required_text(value["doc_id"], "doc_id", 128),
                   required_text(value["title"], "title", 256),
                   required_text(value["course"], "course", 128),
                   required_text(value["text"], "text", MAX_TEXT))

    @property
    def revision(self) -> str:
        return digest(json.dumps([self.doc_id, self.title, self.course, self.text], ensure_ascii=False))

    def chunks(self) -> list[dict[str, Any]]:
        # Exact character slices preserve the complete original text on concatenation.
        revision = self.revision
        return [dict(evidence_id=digest(f"{self.doc_id}\0{revision}\0{i}"),
                     doc_id=self.doc_id, title=self.title, course=self.course,
                     revision=revision, chunk_no=i, content=self.text[start:start + CHUNK_CHARS])
                for i, start in enumerate(range(0, len(self.text), CHUNK_CHARS))]


def search_statement(query: str, course: str | None, topk: int) -> tuple[str, list[Any]]:
    required_text(query, "query", 512)
    if isinstance(topk, bool) or not isinstance(topk, int) or not 1 <= topk <= 50:
        raise ValueError("topk must be an integer in 1..50")
    if course is not None:
        required_text(course, "course", 128)
    terms = list(dict.fromkeys(query.split()))
    if len(terms) > 8:
        raise ValueError("query may contain at most 8 whitespace-separated terms")
    scores, score_params = [], []
    for term in terms:
        scores.append("(CASE WHEN title LIKE %s ESCAPE '=' THEN 2 ELSE 0 END + "
                      "CASE WHEN content LIKE %s ESCAPE '=' THEN 1 ELSE 0 END)")
        score_params.extend([like_literal(term)] * 2)
    sql = ("SELECT evidence_id,doc_id,title,course,revision,chunk_no,content,(" +
           "+".join(scores) + ") AS score FROM course_chunks")
    if course is not None:
        sql += " WHERE course = %s"
        score_params.append(course)
    sql += " HAVING score > 0 ORDER BY score DESC,doc_id ASC,chunk_no ASC,evidence_id ASC LIMIT %s"
    score_params.append(topk)
    return sql, score_params


class Store:
    def __init__(self, options: dict[str, Any]) -> None:
        self.options = dict(options)

    @contextmanager
    def connection(self):
        import pymysql
        options = dict(self.options)
        options.update(charset="utf8mb4", autocommit=False, cursorclass=pymysql.cursors.DictCursor,
                       connect_timeout=10, read_timeout=30, write_timeout=30,
                       init_command="SET autocommit = 0")
        conn = pymysql.connect(**options)
        try:
            yield conn
        finally:
            # The embedded binding can reset the transport while COM_QUIT drains.
            with suppress(ConnectionResetError, BrokenPipeError):
                conn.close()

    def initialize(self) -> None:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS course_documents (
                doc_id VARCHAR(128) PRIMARY KEY,title VARCHAR(256) NOT NULL,
                course VARCHAR(128) NOT NULL,revision CHAR(64) NOT NULL,
                original_text LONGTEXT NOT NULL) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""")
            cur.execute("""CREATE TABLE IF NOT EXISTS course_chunks (
                evidence_id CHAR(64) PRIMARY KEY,doc_id VARCHAR(128) NOT NULL,
                title VARCHAR(256) NOT NULL,course VARCHAR(128) NOT NULL,
                revision CHAR(64) NOT NULL,chunk_no INT NOT NULL,content LONGTEXT NOT NULL,
                INDEX course_doc_idx (doc_id)) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""")
            conn.commit()

    def ingest(self, value: object) -> dict[str, Any]:
        doc = Document.parse(value)  # Validate and split before the first mutation.
        chunks = doc.chunks()
        with self.connection() as conn, conn.cursor() as cur:
            try:
                # Upsert locks the document row, serializing updates of the same source.
                cur.execute("""INSERT INTO course_documents(doc_id,title,course,revision,original_text)
                    VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE title=VALUES(title),
                    course=VALUES(course),revision=VALUES(revision),original_text=VALUES(original_text)""",
                            (doc.doc_id, doc.title, doc.course, doc.revision, doc.text))
                cur.execute("DELETE FROM course_chunks WHERE doc_id=%s", (doc.doc_id,))
                cur.executemany("""INSERT INTO course_chunks
                    (evidence_id,doc_id,title,course,revision,chunk_no,content)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    [tuple(c[k] for k in ("evidence_id", "doc_id", "title", "course", "revision", "chunk_no", "content"))
                     for c in chunks])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return {"doc_id": doc.doc_id, "revision": doc.revision, "chunks": len(chunks)}

    def search(self, query: str, course: str | None = None, topk: int = 8) -> list[dict[str, Any]]:
        sql, params = search_statement(query, course, topk)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            rows = list(cur.fetchall())
        for row in rows:
            row["excerpt"] = row.pop("content")[:240]
            row["citation"] = "course:" + row["evidence_id"]
        return rows

    def evidence(self, evidence_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{64}", evidence_id):
            raise ValueError("invalid evidence id")
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM course_chunks WHERE evidence_id=%s", (evidence_id,))
            return cur.fetchone()

    def document(self, doc_id: str) -> dict[str, Any] | None:
        required_text(doc_id, "doc_id", 128)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM course_documents WHERE doc_id=%s", (doc_id,))
            return cur.fetchone()

    def delete(self, doc_id: str) -> None:
        required_text(doc_id, "doc_id", 128)
        with self.connection() as conn, conn.cursor() as cur:
            try:
                # Lock in the same order as ingest to avoid update/delete inversion.
                cur.execute("SELECT doc_id FROM course_documents WHERE doc_id=%s FOR UPDATE", (doc_id,))
                cur.execute("DELETE FROM course_chunks WHERE doc_id=%s", (doc_id,))
                cur.execute("DELETE FROM course_documents WHERE doc_id=%s", (doc_id,))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def stats(self) -> dict[str, int]:
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM course_documents")
            documents = int(cur.fetchone()["count"])
            cur.execute("SELECT COUNT(*) AS count FROM course_chunks")
            chunks = int(cur.fetchone()["count"])
        return {"documents": documents, "chunks": chunks}


@contextmanager
def open_store():
    path = os.getenv("COURSE_SEEKDB_PATH")
    if path:
        import pylibseekdb
        directory = Path(path).resolve()
        directory.parent.mkdir(parents=True, exist_ok=True)
        instance = pylibseekdb.open(str(directory))
        try:
            options = dict(instance.connection_options())
            options["database"] = "test"
            yield Store(options)
        finally:
            instance.close()
    else:
        yield Store({"host": os.getenv("SEEKDB_HOST", "127.0.0.1"),
                     "port": int(os.getenv("SEEKDB_PORT", "2881")),
                     "user": os.getenv("SEEKDB_USER", "root"),
                     "password": os.getenv("SEEKDB_PASSWORD", ""),
                     "database": os.getenv("SEEKDB_DATABASE", "test")})


def handler_for(store: Store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CourseEvidence/1.0"

        def send_json(self, status: int, payload: object):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass  # Query text and document contents do not enter access logs.

        def dispatch(self):
            target = urlsplit(self.path)
            query = parse_qs(target.query)
            if self.command == "GET" and target.path == "/health":
                return 200, {"ok": True, "storage": "seekdb", **store.stats()}
            if self.command == "GET" and target.path == "/search":
                q = query.get("q", [""])[0]
                course = query.get("course", [None])[0]
                return 200, {"items": store.search(q, course, int(query.get("topk", ["8"])[0]))}
            if self.command == "GET" and target.path.startswith("/evidence/"):
                result = store.evidence(target.path.removeprefix("/evidence/"))
                return (200, result) if result else (404, {"error": "evidence not found or superseded"})
            if target.path.startswith("/documents/"):
                doc_id = unquote(target.path.removeprefix("/documents/"))
                if self.command == "GET":
                    result = store.document(doc_id)
                    return (200, result) if result else (404, {"error": "document not found"})
                if self.command == "DELETE":
                    store.delete(doc_id)
                    return 200, {"deleted": doc_id}
            if self.command == "POST" and target.path == "/documents":
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    return 413, {"error": "body must be 1..1048576 bytes"}
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError("incomplete request body")
                value = json.loads(data.decode("utf-8"))
                return 200, store.ingest(value)
            return 404, {"error": "route not found"}

        def handle_request(self):
            self.connection.settimeout(15)
            asset = WEB_ASSETS.get(urlsplit(self.path).path) if self.command == "GET" else None
            if asset is not None:
                try:
                    data = (Path(__file__).resolve().parent / asset[0]).read_bytes()
                except OSError:
                    self.send_json(503, {"error": "web asset unavailable"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", asset[1])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(data)
                return
            try:
                status, payload = self.dispatch()
            except (ValueError, UnicodeError, TimeoutError):
                status, payload = 400, {"error": "invalid request"}
            except Exception:
                status, payload = 503, {"error": "seekdb operation failed"}
            self.send_json(status, payload)

        do_GET = handle_request
        do_POST = handle_request
        do_DELETE = handle_request

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("stats")
    ingest = sub.add_parser("ingest")
    ingest.add_argument("file", type=Path, help="one UTF-8 JSON document")
    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--course")
    search.add_argument("--topk", type=int, default=8)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    with open_store() as store:
        if args.command == "init":
            store.initialize()
            result = store.stats()
        elif args.command == "stats":
            result = store.stats()
        elif args.command == "ingest":
            if args.file.stat().st_size > MAX_BODY:
                raise ValueError("file too large")
            result = store.ingest(json.loads(args.file.read_text(encoding="utf-8")))
        elif args.command == "search":
            result = store.search(args.query, args.course, args.topk)
        else:
            store.initialize()
            server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store))
            server.daemon_threads = False
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
