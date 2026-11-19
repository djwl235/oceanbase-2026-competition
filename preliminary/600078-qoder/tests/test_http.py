"""HTTP behavior tests for the real RequestHandler (in-memory DB double)."""

import http.client
import json
import os
import re
import socket
import sys
import threading
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
for path in (ROOT, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

import support

import app as app_module
from store import StudyStore, json_default

ISO_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$'
)


class HTTPBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.base = support.FakeBaseStore()
        self.study = StudyStore({}, base_store=self.base)
        self.study.initialize()
        self.doc = self.base.add_document(
            'doc-1', 'Doc One', 'Course A', 'Alpha content'
        )
        self.evidence = self.base.add_evidence(
            'doc-1', 'evidence-1', content='Alpha content'
        )
        self.evidence_2 = self.base.add_evidence(
            'doc-1', 'evidence-2', content='Beta content', chunk_no=1
        )

        self.log_contexts = []
        self.log_patcher = mock.patch.object(
            app_module,
            'log_exception',
            lambda context: self.log_contexts.append(context),
        )
        self.log_patcher.start()

        app_module.store = self.study
        self.server = app_module.ThreadingHTTPServer(
            ('127.0.0.1', 0), app_module.RequestHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        app_module.store = None
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.log_patcher.stop()

    def request(self, method, path, json_body=None, raw_body=None,
                headers=None):
        hdrs = dict(headers or {})
        body = raw_body
        if json_body is not None:
            body = json.dumps(json_body).encode('utf-8')
            hdrs.setdefault('Content-Type', 'application/json')

        conn = http.client.HTTPConnection(
            '127.0.0.1', self.port, timeout=5
        )
        conn.request(method, path, body=body, headers=hdrs)
        response = conn.getresponse()
        payload = response.read()
        content_type = response.getheader('Content-Type') or ''
        status = response.status
        conn.close()

        if 'application/json' in content_type:
            return status, json.loads(payload.decode('utf-8'))
        return status, payload

    def raw_request(self, payload):
        with socket.create_connection(
                ('127.0.0.1', self.port), timeout=5) as sock:
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        raw = b''.join(chunks)
        head, _, body = raw.partition(b'\r\n\r\n')
        return int(head.split(b' ')[1]), body

    def card_body(self, card_id='card-1', evidence_id=None,
                  prompt='What?', answer='Answer'):
        return {
            'card_id': card_id,
            'evidence_id': evidence_id or self.evidence['evidence_id'],
            'prompt': prompt,
            'answer': answer,
        }

    def create_card(self, card_id='card-1', evidence_id=None,
                    prompt='What?', answer='Answer'):
        return self.request(
            'POST',
            '/api/cards',
            json_body=self.card_body(card_id, evidence_id, prompt, answer),
        )

    def test_card_reads_serialize_iso_times_and_preserve_snapshot(self):
        status, _ = self.create_card()
        self.assertEqual(status, 201)

        status, cards = self.request('GET', '/api/cards')
        self.assertEqual(status, 200)
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertRegex(card['created_at'], ISO_RE)
        self.assertRegex(card['updated_at'], ISO_RE)

        expected_snapshot = json.loads(
            json.dumps(self.evidence, default=json_default)
        )
        self.assertEqual(card['evidence_snapshot'], expected_snapshot)

        status, detail = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(detail['evidence_snapshot'], expected_snapshot)
        self.assertRegex(detail['created_at'], ISO_RE)

        status, evidence = self.request(
            'GET', '/api/evidence/' + self.evidence['evidence_id']
        )
        self.assertEqual(status, 200)
        self.assertEqual(evidence['content'], 'Alpha content')
        self.assertRegex(evidence['indexed_at'], ISO_RE)

        status, health = self.request('GET', '/api/health')
        self.assertEqual(status, 200)
        self.assertEqual(health['cards'], 1)
        self.assertEqual(health['documents'], 1)

    def test_evidence_and_new_card_use_canonical_citation(self):
        evidence_id = self.evidence['evidence_id']

        status, evidence = self.request(
            'GET', '/api/evidence/' + evidence_id
        )
        self.assertEqual(status, 200)
        self.assertEqual(evidence['citation'], 'course:' + evidence_id)
        self.assertEqual(evidence['content'], 'Alpha content')

        self.assertEqual(self.create_card()[0], 201)

        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(card['citation'], 'course:' + evidence_id)
        self.assertEqual(
            card['evidence_snapshot']['citation'], 'course:' + evidence_id
        )
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )
        self.assertEqual(
            self.base.db.cards['card-1']['citation'],
            'course:' + evidence_id,
        )

    def test_legacy_card_with_null_citation_is_displayed_canonically(self):
        evidence_id = self.evidence['evidence_id']
        legacy_snapshot = {
            key: value for key, value in self.evidence.items()
            if key != 'citation'
        }
        self.base.db.cards['legacy-card'] = {
            'card_id': 'legacy-card',
            'evidence_id': evidence_id,
            'doc_id': 'doc-1',
            'revision': self.evidence['revision'],
            'title': 'Doc One',
            'course': 'Course A',
            'citation': None,
            'evidence_snapshot': json.dumps(
                legacy_snapshot, default=json_default
            ),
            'prompt': 'Legacy?',
            'answer': 'Legacy answer',
            'status': 'new',
            'review_count': 0,
            'expired_reason': None,
            'created_at': self.base.db.now,
            'updated_at': self.base.db.now,
        }

        status, card = self.request('GET', '/api/cards/legacy-card')
        self.assertEqual(status, 200)
        self.assertEqual(card['citation'], 'course:' + evidence_id)
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )
        self.assertNotIn('citation', card['evidence_snapshot'])
        self.assertIsNone(self.base.db.cards['legacy-card']['citation'])

        status, cards = self.request('GET', '/api/cards')
        self.assertEqual(status, 200)
        legacy = [item for item in cards if item['card_id'] == 'legacy-card']
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]['citation'], 'course:' + evidence_id)

    def test_card_text_must_not_be_whitespace_only(self):
        for prompt, answer in (
            ('   ', 'Answer'),
            ('\t\r\n', 'Answer'),
            ('What?', '   '),
            ('What?', '\t\r\n'),
        ):
            with self.subTest(prompt=prompt, answer=answer):
                status, _ = self.create_card(prompt=prompt, answer=answer)
                self.assertEqual(status, 400)
                self.assertEqual(self.base.db.cards, {})

        status, _ = self.create_card(
            card_id='card-2',
            prompt='  padded question  ',
            answer='\tanswer text\n',
        )
        self.assertEqual(status, 201)
        status, card = self.request('GET', '/api/cards/card-2')
        self.assertEqual(status, 200)
        self.assertEqual(card['prompt'], '  padded question  ')
        self.assertEqual(card['answer'], '\tanswer text\n')

        self.assertEqual(
            self.create_card(card_id='card-3', prompt='a' * 501)[0], 400
        )
        self.assertEqual(
            self.create_card(card_id='card-3', answer='a' * 5001)[0], 400
        )
        self.assertEqual(
            self.create_card(card_id='card-3', prompt='bad\x00prompt')[0],
            400,
        )

    def test_card_identity_conflict_and_request_validation(self):
        self.assertEqual(self.create_card()[0], 201)
        self.assertEqual(self.create_card()[0], 201)
        status, cards = self.request('GET', '/api/cards')
        self.assertEqual(status, 200)
        self.assertEqual(len(cards), 1)

        status, error = self.create_card(
            evidence_id=self.evidence_2['evidence_id']
        )
        self.assertEqual(status, 409)
        self.assertIn('conflict', error['error'].lower())
        status, unchanged = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(
            unchanged['evidence_id'], self.evidence['evidence_id']
        )
        self.assertEqual(
            unchanged['evidence_snapshot']['content'], 'Alpha content'
        )

        self.assertEqual(self.create_card(prompt='Different?')[0], 409)

        status, _ = self.create_card(
            card_id='card-unknown-evidence', evidence_id='f' * 64
        )
        self.assertEqual(status, 400)

        body = self.card_body()
        body['extra'] = 'not allowed'
        status, _ = self.request('POST', '/api/cards', json_body=body)
        self.assertEqual(status, 400)

        status, _ = self.request(
            'POST', '/api/cards',
            json_body=self.card_body(card_id='bad/id'),
        )
        self.assertEqual(status, 400)

    def test_review_body_and_progress_persistence(self):
        self.assertEqual(self.create_card()[0], 201)

        status, _ = self.request(
            'POST', '/api/cards/card-1/review',
            json_body={'status': 'learning', 'extra': True},
        )
        self.assertEqual(status, 400)
        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(card['review_count'], 0)

        self.assertEqual(
            self.request(
                'POST', '/api/cards/card-1/review',
                json_body={'status': 'new'},
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                'POST', '/api/cards/card-1/review', json_body=[]
            )[0],
            400,
        )

        status, _ = self.request(
            'POST', '/api/cards/card-1/review',
            json_body={'status': 'learning'},
        )
        self.assertEqual(status, 200)
        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(card['status'], 'learning')
        self.assertEqual(card['review_count'], 1)

        app_module.store = StudyStore({}, base_store=self.base)
        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(card['status'], 'learning')
        self.assertEqual(card['review_count'], 1)

    def test_source_update_http_flow(self):
        self.assertEqual(self.create_card()[0], 201)
        self.assertEqual(
            self.request(
                'POST', '/api/cards/card-1/review',
                json_body={'status': 'learning'},
            )[0],
            200,
        )

        # Keep the stale row in the double so the 404 must come from the
        # StudyStore revision guard, not from base-store cleanup.
        self.base.retain_evidence_on_reingest = True
        status, updated = self.request(
            'POST',
            '/api/documents',
            json_body={
                'doc_id': 'doc-1',
                'title': 'Doc One',
                'course': 'Course A',
                'text': 'Updated content',
            },
        )
        self.assertEqual(status, 201)
        self.assertNotEqual(updated['revision'], self.doc['revision'])

        status, _ = self.request(
            'GET', '/api/evidence/' + self.evidence['evidence_id']
        )
        self.assertEqual(status, 404)

        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(card['expired_reason'], 'source_updated')
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )

        status, error = self.request(
            'POST', '/api/cards/card-1/review',
            json_body={'status': 'mastered'},
        )
        self.assertEqual(status, 409)
        self.assertIn('expired', error['error'].lower())
        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(card['review_count'], 1)
        self.assertEqual(card['status'], 'learning')

        new_evidence = self.base.add_evidence(
            'doc-1', 'updated-evidence', content='Updated content'
        )
        status, _ = self.create_card(
            card_id='card-2',
            evidence_id=new_evidence['evidence_id'],
            prompt='Updated?',
        )
        self.assertEqual(status, 201)

    def test_source_delete_http_flow(self):
        self.assertEqual(self.create_card()[0], 201)

        status, _ = self.request('DELETE', '/api/documents/doc-1')
        self.assertEqual(status, 200)

        status, card = self.request('GET', '/api/cards/card-1')
        self.assertEqual(status, 200)
        self.assertEqual(card['expired_reason'], 'source_deleted')
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )
        self.assertEqual(
            self.request(
                'GET', '/api/evidence/' + self.evidence['evidence_id']
            )[0],
            404,
        )
        self.assertEqual(
            self.request(
                'POST', '/api/cards/card-1/review',
                json_body={'status': 'learning'},
            )[0],
            409,
        )
        self.assertEqual(self.request('GET', '/api/cards')[1][0]['card_id'],
                         'card-1')
        self.assertEqual(
            self.request('GET', '/api/documents/doc-1')[0], 404
        )
        self.assertEqual(
            self.request('DELETE', '/api/documents/doc-1')[0], 404
        )

    def test_body_framing_and_json_shape_errors(self):
        for body in (
            b'[]',
            b'null',
            b'"text"',
            b'{"doc_id":"a","doc_id":"b"}',
            b'{bad',
            b'\xff',
        ):
            with self.subTest(body=body):
                status, data = self.request(
                    'POST', '/api/documents', raw_body=body
                )
                self.assertEqual(status, 400)
                self.assertIn('error', data)

        negative = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: -1\r\n'
            b'Connection: close\r\n\r\n'
        )
        self.assertEqual(self.raw_request(negative)[0], 400)

        non_numeric = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: abc\r\n'
            b'Connection: close\r\n\r\n'
        )
        self.assertEqual(self.raw_request(non_numeric)[0], 400)

        duplicate = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: 2\r\n'
            b'Content-Length: 2\r\n'
            b'Connection: close\r\n\r\n{}'
        )
        self.assertEqual(self.raw_request(duplicate)[0], 400)

        empty = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: 0\r\n'
            b'Connection: close\r\n\r\n'
        )
        self.assertEqual(self.raw_request(empty)[0], 400)

        oversized = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: 1048577\r\n'
            b'Connection: close\r\n\r\n'
        )
        self.assertEqual(self.raw_request(oversized)[0], 413)

        truncated = (
            b'POST /api/documents HTTP/1.1\r\n'
            b'Host: localhost\r\n'
            b'Content-Length: 20\r\n'
            b'Connection: close\r\n\r\n{}'
        )
        self.assertEqual(self.raw_request(truncated)[0], 400)

    def test_document_validation_and_generic_db_errors(self):
        valid_document = {
            'doc_id': 'doc-2',
            'title': 'Doc Two',
            'course': 'Course A',
            'text': 'Gamma content',
        }

        with_extra = dict(valid_document, answer='not a document field')
        status, _ = self.request(
            'POST', '/api/documents', json_body=with_extra
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.base.ingest_calls, 0)

        with_nul = dict(valid_document, doc_id='doc\x00two')
        self.assertEqual(
            self.request(
                'POST', '/api/documents', json_body=with_nul
            )[0],
            400,
        )

        self.base.ci_document_lookup = True
        status, error = self.request(
            'POST',
            '/api/documents',
            json_body=dict(valid_document, doc_id='DOC-1'),
        )
        self.assertEqual(status, 409)
        self.assertIn('identity', error['error'].lower())
        self.assertEqual(self.base.documents['doc-1']['title'], 'Doc One')

        self.base.ci_document_lookup = False
        self.base.raise_value_error_on_ingest = True
        status, error = self.request(
            'POST', '/api/documents', json_body=valid_document
        )
        self.assertEqual(status, 400)
        self.assertNotIn('503', json.dumps(error))
        self.assertNotIn('simulated', json.dumps(error))
        self.base.raise_value_error_on_ingest = False

        self.base.fail_stats = True
        status, error = self.request('GET', '/api/health')
        self.assertEqual(status, 503)
        serialized = json.dumps(error)
        self.assertNotIn('SELECT', serialized)
        self.assertNotIn('hunter2', serialized)
        self.assertNotIn('password', serialized.lower())
        self.assertEqual(error['error'], 'Service temporarily unavailable')
        self.base.fail_stats = False

        self.base.db.fail_next_commit = True
        status, error = self.request(
            'POST', '/api/cards', json_body=self.card_body()
        )
        self.assertEqual(status, 503)
        self.assertEqual(error['error'], 'Service temporarily unavailable')
        self.assertNotIn('hunter2', json.dumps(error))
        status, cards = self.request('GET', '/api/cards')
        self.assertEqual(status, 200)
        self.assertEqual(cards, [])

    def test_invalid_filters_are_rejected_not_silently_ignored(self):
        too_long = 'a' * 129
        self.assertEqual(
            self.request('GET', '/api/documents?course=' + too_long)[0],
            400,
        )
        self.assertEqual(
            self.request('GET', '/api/documents?course=%00')[0], 400
        )
        self.assertEqual(
            self.request('GET', '/api/cards?course=' + too_long)[0], 400
        )
        self.assertEqual(
            self.request('GET', '/api/cards?status=bogus')[0], 400
        )
        self.assertEqual(
            self.request('GET', '/api/cards?course=A&course=B')[0], 400
        )
        self.assertEqual(
            self.request(
                'GET', '/api/search?q=x&course=' + too_long
            )[0],
            400,
        )
        self.assertEqual(self.base.search_calls, 0)
        self.assertEqual(
            self.request('GET', '/api/search?q=%00')[0], 400
        )
        for topk in ('0', '51', 'abc', ''):
            with self.subTest(topk=topk):
                self.assertEqual(
                    self.request(
                        'GET', '/api/search?q=Alpha&topk=' + topk
                    )[0],
                    400,
                )
        self.assertEqual(self.base.search_calls, 0)

        status, results = self.request(
            'GET', '/api/search?q=Alpha&course=Course%20A&topk=8'
        )
        self.assertEqual(status, 200)
        self.assertTrue(results)
        self.assertEqual(self.base.search_calls, 1)

    def test_route_decoding_identity_and_static_whitelist(self):
        self.assertEqual(self.create_card()[0], 201)
        self.assertEqual(
            self.request('GET', '/api/cards/card%2D1')[0], 200
        )
        self.assertEqual(
            self.request('GET', '/api/cards/bad%2Fid')[0], 400
        )
        self.assertEqual(self.request('GET', '/api/cards/')[0], 400)
        self.assertEqual(
            self.request('GET', '/api/cards/' + 'a' * 65)[0], 400
        )
        self.assertEqual(
            self.request(
                'GET', '/api/evidence/' + self.evidence['evidence_id'].upper()
            )[0],
            400,
        )

        uuid = '123e4567-e89b-12d3-a456-426614174000'
        self.assertEqual(
            self.create_card(card_id=uuid, prompt='UUID?')[0], 201
        )
        self.assertEqual(self.request('GET', '/api/cards/' + uuid)[0], 200)

        self.base.ci_document_lookup = True
        self.assertEqual(
            self.request('GET', '/api/documents/DOC-1')[0], 404
        )
        self.base.ci_document_lookup = False

        status, home = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('拾证'.encode('utf-8'), home)
        status, script = self.request('GET', '/static/app.js')
        self.assertEqual(status, 200)
        self.assertIn(b'Study Workbench', script)
        self.assertEqual(
            self.request('GET', '/static/style.css')[0], 200
        )

        for path in (
            '/static/../app.py',
            '/static/%2e%2e/app.py',
            '/static/unknown.txt',
        ):
            with self.subTest(path=path):
                status, body = self.request('GET', path)
                self.assertEqual(status, 404)
                self.assertNotIn(b'StudyStore', body)


if __name__ == '__main__':
    unittest.main()
