"""Study Workbench HTTP Server - 拾证."""

import json
import os
import re
import sys
import threading
import traceback
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from store import (
    StudyStore,
    StudyStoreError,
    CardConflictError,
    EvidenceUnavailableError,
    CardNotFoundError,
    CardExpiredError,
    SourceIdentityError,
    json_default,
)


def get_db_options():
    """Get database connection options from environment or defaults."""
    return {
        'host': os.environ.get('SEEKDB_HOST', '127.0.0.1'),
        'port': int(os.environ.get('SEEKDB_PORT', '12881')),
        'user': os.environ.get('SEEKDB_USER', 'root'),
        'password': os.environ.get('SEEKDB_PASSWORD', ''),
        'database': os.environ.get('SEEKDB_DATABASE', 'qoder_study_workbench'),
    }


# Global store instance and lock
store = None
lock = threading.RLock()

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
MAX_BODY_SIZE = 1 * 1024 * 1024  # 1 MiB
MAX_CARD_ID_LEN = 64

CARD_ID_RE = re.compile(
    r'^(?:'
    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
    r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
    r'|[A-Za-z0-9][A-Za-z0-9._-]{0,63}'
    r')$'
)
EVIDENCE_ID_RE = re.compile(r'^[0-9a-f]{64}$')
TOPK_RE = re.compile(r'^[0-9]{1,2}$')
MALFORMED_PERCENT_RE = re.compile(r'%(?![0-9A-Fa-f]{2})')

CARD_STATUSES = ('new', 'learning', 'mastered')
REVIEW_STATUSES = ('learning', 'mastered')

# Only shipped assets are exposed; there is no directory serving.
STATIC_FILES = {
    'index.html': 'text/html; charset=utf-8',
    'style.css': 'text/css; charset=utf-8',
    'app.js': 'application/javascript; charset=utf-8',
}
STATIC_ROUTES = {
    '/': 'index.html',
    '/index.html': 'index.html',
    '/static/index.html': 'index.html',
    '/static/style.css': 'style.css',
    '/static/app.js': 'app.js',
}


class ClientError(Exception):
    """A safe, explicit client-facing error."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class DuplicateKeyError(ValueError):
    pass


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f'Duplicate JSON field: {key}')
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError(f'Invalid JSON constant: {value}')


def log_exception(context):
    print(f"Error handling {context}:", file=sys.stderr)
    traceback.print_exc()


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Threading HTTP server for concurrent requests."""
    daemon_threads = True


class RequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler with JSON API support."""

    def log_message(self, format, *args):
        """Suppress default logging to stderr."""
        pass

    def _send_json(self, data, status=200):
        """Send JSON response; datetime values use ISO-8601 strings."""
        try:
            body = json.dumps(
                data,
                ensure_ascii=False,
                default=json_default,
                allow_nan=False,
            ).encode('utf-8')
        except (TypeError, ValueError):
            log_exception('JSON response serialization')
            status = 503
            body = b'{"error":"Service temporarily unavailable"}'

        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status, message):
        """Send error JSON response."""
        self._send_json({'error': message}, status)

    def _read_body(self):
        """Read and parse a JSON object body with strict framing."""
        if self.headers.get('Transfer-Encoding'):
            self._send_error(400, 'Unsupported Transfer-Encoding')
            return None

        raw_lengths = self.headers.get_all('Content-Length')
        if not raw_lengths:
            self._send_error(400, 'Content-Length header required')
            return None
        if len(raw_lengths) != 1:
            self._send_error(400, 'Duplicate Content-Length header')
            return None

        raw_length = raw_lengths[0].strip()
        if not raw_length.isdigit():
            self._send_error(400, 'Invalid Content-Length')
            return None

        content_length = int(raw_length)
        if content_length > MAX_BODY_SIZE:
            self.close_connection = True
            self._send_error(413, 'Request body too large')
            return None
        if content_length == 0:
            self._send_error(400, 'Empty request body')
            return None

        body = self.rfile.read(content_length)
        if len(body) != content_length:
            self._send_error(400, 'Incomplete request body')
            return None

        try:
            text = body.decode('utf-8')
        except UnicodeDecodeError:
            self._send_error(400, 'Body must be valid UTF-8')
            return None

        try:
            data = json.loads(
                text,
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError):
            self._send_error(400, 'Invalid JSON')
            return None

        if not isinstance(data, dict):
            self._send_error(400, 'JSON body must be an object')
            return None
        return data

    @staticmethod
    def _decode_path_segment(raw):
        if MALFORMED_PERCENT_RE.search(raw):
            raise ClientError(400, 'Invalid URL encoding')
        try:
            return urllib.parse.unquote_to_bytes(raw).decode('utf-8')
        except (UnicodeDecodeError, ValueError):
            raise ClientError(400, 'Invalid URL encoding')

    @staticmethod
    def _query_getter(parsed):
        try:
            params = urllib.parse.parse_qs(
                parsed.query,
                keep_blank_values=True,
                errors='strict',
                max_num_fields=32,
            )
        except (UnicodeDecodeError, ValueError):
            raise ClientError(400, 'Invalid query string')

        def get(name):
            values = params.get(name)
            if not values:
                return None
            if len(values) > 1:
                raise ClientError(400, f'Duplicate query parameter: {name}')
            return values[0]

        return get

    @staticmethod
    def _validate_query(value, name, max_len):
        if value is None:
            return None
        if '\x00' in value:
            raise ClientError(400, f'Invalid {name}')
        if len(value) > max_len:
            raise ClientError(400, f'{name} is too long')
        return value

    @staticmethod
    def _validate_doc_id(doc_id):
        if (not isinstance(doc_id, str) or not doc_id or len(doc_id) > 128
                or '\x00' in doc_id):
            raise ClientError(400, 'Invalid document ID')
        return doc_id

    @staticmethod
    def _validate_card_id(card_id):
        if (not isinstance(card_id, str) or not card_id
                or len(card_id) > MAX_CARD_ID_LEN
                or not CARD_ID_RE.fullmatch(card_id)):
            raise ClientError(400, 'Invalid card ID')
        return card_id

    def do_GET(self):
        """Handle GET requests."""
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == '/api/health':
                self._handle_health()
            elif path == '/api/documents':
                get = self._query_getter(parsed)
                course = self._validate_query(get('course'), 'course', 128)
                self._handle_list_documents(course or None)
            elif path.startswith('/api/documents/'):
                doc_id = self._decode_path_segment(path[len('/api/documents/'):])
                self._handle_get_document(doc_id)
            elif path == '/api/search':
                get = self._query_getter(parsed)
                self._handle_search(get('q'), get('course'), get('topk'))
            elif path.startswith('/api/evidence/'):
                evidence_id = self._decode_path_segment(
                    path[len('/api/evidence/'):]
                )
                self._handle_get_evidence(evidence_id)
            elif path == '/api/cards':
                get = self._query_getter(parsed)
                course = self._validate_query(get('course'), 'course', 128)
                status = self._validate_query(get('status'), 'status', 32)
                self._handle_list_cards(course or None, status or None)
            elif path.startswith('/api/cards/'):
                card_id = self._decode_path_segment(path[len('/api/cards/'):])
                self._handle_get_card(card_id)
            elif path in STATIC_ROUTES:
                self._serve_static(STATIC_ROUTES[path])
            else:
                self._send_error(404, 'Not found')
        except ClientError as e:
            self._send_error(e.status, e.message)
        except Exception:
            log_exception(f'{self.command} {self.path}')
            self._send_error(503, 'Service temporarily unavailable')

    def do_POST(self):
        """Handle POST requests."""
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == '/api/documents':
                self._handle_create_document()
            elif path == '/api/cards':
                self._handle_create_card()
            elif path.startswith('/api/cards/') and path.endswith('/review'):
                raw_id = path[len('/api/cards/'):-len('/review')]
                card_id = self._decode_path_segment(raw_id)
                self._handle_review_card(card_id)
            else:
                self._send_error(404, 'Not found')
        except ClientError as e:
            self._send_error(e.status, e.message)
        except Exception:
            log_exception(f'{self.command} {self.path}')
            self._send_error(503, 'Service temporarily unavailable')

    def do_DELETE(self):
        """Handle DELETE requests."""
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path.startswith('/api/documents/'):
                doc_id = self._decode_path_segment(
                    path[len('/api/documents/'):]
                )
                self._handle_delete_document(doc_id)
            else:
                self._send_error(404, 'Not found')
        except ClientError as e:
            self._send_error(e.status, e.message)
        except Exception:
            log_exception(f'{self.command} {self.path}')
            self._send_error(503, 'Service temporarily unavailable')

    def _serve_static(self, filename):
        """Serve one of the explicitly shipped static files."""
        if filename not in STATIC_FILES:
            self._send_error(404, 'Not found')
            return

        filepath = os.path.realpath(os.path.join(STATIC_DIR, filename))
        base = os.path.realpath(STATIC_DIR)
        if os.path.dirname(filepath) != base or not os.path.isfile(filepath):
            self._send_error(404, 'Not found')
            return

        try:
            with open(filepath, 'rb') as f:
                content = f.read()
            self.send_response(200)
            self.send_header('Content-Type', STATIC_FILES[filename])
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except IOError:
            self._send_error(500, 'Failed to read file')

    def _handle_health(self):
        """GET /api/health"""
        with lock:
            stats = store.stats()
        self._send_json({
            'status': 'ok',
            'database': store.store.options['database'],
            'documents': stats['documents'],
            'chunks': stats['chunks'],
            'cards': stats['cards'],
        })

    def _handle_list_documents(self, course):
        """GET /api/documents?course="""
        with lock:
            docs = store.list_documents(course)
        self._send_json(docs)

    def _handle_get_document(self, doc_id):
        """GET /api/documents/{id}"""
        self._validate_doc_id(doc_id)

        with lock:
            doc = store.document(doc_id)
        if not doc or doc.get('doc_id') != doc_id:
            self._send_error(404, 'Document not found')
            return
        self._send_json(doc)

    def _handle_create_document(self):
        """POST /api/documents"""
        data = self._read_body()
        if data is None:
            return

        allowed_fields = {'doc_id', 'title', 'course', 'text'}
        extra_fields = set(data.keys()) - allowed_fields
        if extra_fields:
            self._send_error(
                400, f'Unexpected fields: {", ".join(sorted(extra_fields))}'
            )
            return

        for field in ('doc_id', 'title', 'course', 'text'):
            if field not in data:
                self._send_error(400, f'Missing field: {field}')
                return

        doc_id = data['doc_id']
        title = data['title']
        course = data['course']
        text = data['text']

        if (not isinstance(doc_id, str) or not doc_id
                or len(doc_id) > 128):
            self._send_error(400, 'Invalid doc_id')
            return
        if (not isinstance(title, str) or not title
                or len(title) > 256):
            self._send_error(400, 'Invalid title')
            return
        if (not isinstance(course, str) or not course
                or len(course) > 128):
            self._send_error(400, 'Invalid course')
            return
        if (not isinstance(text, str) or not text
                or len(text) > 200000):
            self._send_error(400, 'Invalid text')
            return

        for val in (doc_id, title, course, text):
            if '\x00' in val:
                self._send_error(400, 'Invalid characters in input')
                return

        document = {
            'doc_id': doc_id,
            'title': title,
            'course': course,
            'text': text,
        }

        with lock:
            try:
                result = store.ingest(document)
            except SourceIdentityError as e:
                self._send_error(409, str(e))
                return
            except ValueError:
                self._send_error(400, 'Invalid document data')
                return
        self._send_json(result, status=201)

    def _handle_delete_document(self, doc_id):
        """DELETE /api/documents/{id}"""
        self._validate_doc_id(doc_id)

        with lock:
            deleted = store.delete(doc_id)
        if not deleted:
            self._send_error(404, 'Document not found')
            return
        self._send_json({'status': 'deleted'})

    def _handle_search(self, q, course, topk_str):
        """GET /api/search?q=&course=&topk="""
        if q is None or q == '':
            self._send_error(400, 'Query parameter q is required')
            return

        q = self._validate_query(q, 'q', 512)
        if q == '':
            self._send_error(400, 'Query parameter q is required')
            return

        course = self._validate_query(course, 'course', 128)
        if course == '':
            course = None

        if topk_str is None:
            topk = 8
        else:
            if not TOPK_RE.fullmatch(topk_str):
                self._send_error(400, 'Invalid topk')
                return
            topk = int(topk_str)
            if topk < 1 or topk > 50:
                self._send_error(400, 'topk must be between 1 and 50')
                return

        with lock:
            try:
                results = store.search(q, course=course, topk=topk)
            except ValueError:
                self._send_error(400, 'Invalid search query')
                return
        self._send_json(results)

    def _handle_get_evidence(self, evidence_id):
        """GET /api/evidence/{id}"""
        if not EVIDENCE_ID_RE.fullmatch(evidence_id):
            self._send_error(400, 'Invalid evidence ID format')
            return

        with lock:
            evidence = store.evidence(evidence_id)
        if not evidence or evidence.get('evidence_id') != evidence_id:
            self._send_error(404, 'Evidence not found or expired')
            return
        self._send_json(evidence)

    def _handle_create_card(self):
        """POST /api/cards"""
        data = self._read_body()
        if data is None:
            return

        allowed_fields = {'card_id', 'evidence_id', 'prompt', 'answer'}
        extra_fields = set(data.keys()) - allowed_fields
        if extra_fields:
            self._send_error(
                400, f'Unexpected fields: {", ".join(sorted(extra_fields))}'
            )
            return

        for field in ('card_id', 'evidence_id', 'prompt', 'answer'):
            if field not in data:
                self._send_error(400, f'Missing field: {field}')
                return

        card_id = data['card_id']
        evidence_id = data['evidence_id']
        prompt = data['prompt']
        answer = data['answer']

        try:
            self._validate_card_id(card_id)
        except ClientError as e:
            self._send_error(e.status, e.message)
            return

        if not isinstance(evidence_id, str) or not EVIDENCE_ID_RE.fullmatch(
                evidence_id):
            self._send_error(400, 'Invalid evidence_id')
            return
        if (not isinstance(prompt, str) or not prompt.strip()
                or len(prompt) > 500):
            self._send_error(400, 'Invalid prompt')
            return
        if (not isinstance(answer, str) or not answer.strip()
                or len(answer) > 5000):
            self._send_error(400, 'Invalid answer')
            return

        for val in (prompt, answer):
            if '\x00' in val:
                self._send_error(400, 'Invalid characters in input')
                return

        with lock:
            try:
                store.create_card({
                    'card_id': card_id,
                    'evidence_id': evidence_id,
                    'prompt': prompt,
                    'answer': answer,
                })
            except CardConflictError as e:
                self._send_error(409, str(e))
                return
            except EvidenceUnavailableError as e:
                self._send_error(400, str(e))
                return
            except StudyStoreError as e:
                self._send_error(400, str(e))
                return
        self._send_json({'status': 'created'}, status=201)

    def _handle_list_cards(self, course, status):
        """GET /api/cards?course=&status="""
        if course == '':
            course = None
        if status == '':
            status = None
        if status is not None and status not in CARD_STATUSES:
            self._send_error(400, 'Invalid status filter')
            return

        with lock:
            cards = store.list_cards(course=course, status=status)
        self._send_json(cards)

    def _handle_get_card(self, card_id):
        """GET /api/cards/{id}"""
        try:
            self._validate_card_id(card_id)
        except ClientError as e:
            self._send_error(e.status, e.message)
            return

        with lock:
            card = store.get_card(card_id)
        if not card or card.get('card_id') != card_id:
            self._send_error(404, 'Card not found')
            return
        self._send_json(card)

    def _handle_review_card(self, card_id):
        """POST /api/cards/{id}/review"""
        try:
            self._validate_card_id(card_id)
        except ClientError as e:
            self._send_error(e.status, e.message)
            return

        data = self._read_body()
        if data is None:
            return

        if set(data.keys()) != {'status'}:
            self._send_error(400, 'Review body must contain only status')
            return

        new_status = data['status']
        if not isinstance(new_status, str) or new_status not in REVIEW_STATUSES:
            self._send_error(400, 'Status must be learning or mastered')
            return

        with lock:
            try:
                store.review_card(card_id, new_status)
            except CardNotFoundError as e:
                self._send_error(404, str(e))
                return
            except CardExpiredError as e:
                self._send_error(409, str(e))
                return
            except StudyStoreError as e:
                self._send_error(400, str(e))
                return
        self._send_json({'status': 'updated'})


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Study Workbench Server')
    parser.add_argument('--host', default='127.0.0.1', help='Host to bind (loopback only)')
    parser.add_argument('--port', type=int, default=8770, help='Port to listen on')
    args = parser.parse_args()

    # Only allow loopback hosts
    if args.host not in ('127.0.0.1', 'localhost', '::1'):
        print(f"Error: Only loopback hosts allowed, got {args.host}", file=sys.stderr)
        sys.exit(1)

    # Initialize store
    global store
    options = get_db_options()
    try:
        store = StudyStore(options)
        store.initialize()
        print(f"Connected to database: {options['database']}")
    except Exception as e:
        print(f"Error connecting to database: {e}", file=sys.stderr)
        sys.exit(1)

    # Start server
    server = ThreadingHTTPServer((args.host, args.port), RequestHandler)
    print(f"Study Workbench server running at http://{args.host}:{args.port}")
    print("Press Ctrl+C to stop")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.shutdown()


if __name__ == '__main__':
    main()
