"""Test doubles for the Study Workbench HTTP/store behavior tests.

These are deliberately small in-memory doubles. They exercise the real
StudyStore and RequestHandler code paths, but they are not seekdb and must
not be presented as a real-database acceptance run.
"""

import copy
import datetime
import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class FakeDB:
    """Shared state plus a tiny SQL interpreter for review_cards."""

    def __init__(self):
        self.cards = {}
        self.documents = {}
        self.ddl = []
        self.fail_next_commit = False
        self.now = datetime.datetime(2026, 1, 2, 3, 4, 5, 678901)

    def connection(self):
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, db):
        self.db = db
        self._card_snapshot = copy.deepcopy(db.cards)
        self._committed = False
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        if self.db.fail_next_commit:
            self.db.fail_next_commit = False
            self._restore()
            raise RuntimeError(
                "simulated commit failure: SELECT * FROM secret password=hunter2"
            )
        self._committed = True
        self._card_snapshot = copy.deepcopy(self.db.cards)

    def rollback(self):
        self._restore()

    def close(self):
        if not self._committed:
            self.rollback()
        self._closed = True

    def _restore(self):
        self.db.cards.clear()
        self.db.cards.update(copy.deepcopy(self._card_snapshot))


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.db = connection.db
        self._rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        pass

    def fetchone(self):
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def fetchall(self):
        return copy.deepcopy(self._rows)

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        params = tuple(params or ())
        self._rows = []
        self.rowcount = 0

        if sql.startswith('CREATE TABLE IF NOT EXISTS review_cards'):
            self.db.ddl.append(sql)
            return

        if sql.startswith('SELECT COUNT(*) as cnt FROM review_cards'):
            self._rows = [{'cnt': len(self.db.cards)}]
            return

        if sql.startswith(
                'SELECT card_id, evidence_id, prompt, answer FROM review_cards '
                'WHERE card_id=%s'):
            row = self.db.cards.get(params[0])
            if row:
                self._rows = [{
                    key: row[key] for key in
                    ('card_id', 'evidence_id', 'prompt', 'answer')
                }]
            return

        if sql.startswith(
                'SELECT doc_id, title, course, revision FROM course_documents'):
            rows = [
                {
                    'doc_id': doc['doc_id'],
                    'title': doc['title'],
                    'course': doc['course'],
                    'revision': doc['revision'],
                }
                for doc in self.db.documents.values()
            ]
            if 'WHERE course=%s' in sql:
                rows = [row for row in rows if row['course'] == params[0]]
            rows.sort(key=lambda row: row['doc_id'])
            self._rows = rows
            return

        if sql.startswith('INSERT INTO review_cards'):
            match = re.search(
                r'INSERT INTO review_cards\s*\((.*?)\)\s*VALUES',
                sql,
                re.IGNORECASE,
            )
            columns = [part.strip() for part in match.group(1).split(',')]
            row = dict(zip(columns, params))
            row.update({
                'status': 'new',
                'review_count': 0,
                'expired_reason': None,
                'created_at': self.db.now,
                'updated_at': self.db.now,
            })
            self.db.cards[row['card_id']] = row
            self.rowcount = 1
            return

        if sql.startswith('SELECT * FROM review_cards WHERE card_id=%s'):
            row = self.db.cards.get(params[0])
            if row:
                self._rows = [copy.deepcopy(row)]
            return

        if sql.startswith('SELECT * FROM review_cards'):
            rows = [copy.deepcopy(row) for row in self.db.cards.values()]
            if 'WHERE' in sql:
                where = sql.split('WHERE', 1)[1]
                index = 0
                if 'course=%s' in where:
                    rows = [row for row in rows if row['course'] == params[index]]
                    index += 1
                if 'status=%s' in where:
                    rows = [row for row in rows if row['status'] == params[index]]
            rows.sort(key=lambda row: row['updated_at'], reverse=True)
            self._rows = rows
            return

        if sql.startswith('UPDATE review_cards SET status=%s'):
            card_id = params[1]
            row = self.db.cards.get(card_id)
            if row:
                row['status'] = params[0]
                row['review_count'] = int(row['review_count']) + 1
                row['updated_at'] = self.db.now
                self.rowcount = 1
            return

        if sql.startswith(
                "UPDATE review_cards SET expired_reason='source_deleted'"):
            doc_id = params[0]
            for row in self.db.cards.values():
                if row['doc_id'] == doc_id and row['expired_reason'] is None:
                    row['expired_reason'] = 'source_deleted'
                    row['updated_at'] = self.db.now
            return

        if sql.startswith(
                "UPDATE review_cards SET expired_reason='source_updated'"):
            doc_id, revision = params
            for row in self.db.cards.values():
                if (row['doc_id'] == doc_id and row['revision'] == revision
                        and row['expired_reason'] is None):
                    row['expired_reason'] = 'source_updated'
                    row['updated_at'] = self.db.now
            return

        raise AssertionError(f'Fake DB does not implement SQL: {sql}')


class FakeBaseStore:
    """In-memory stand-in for the reused course-search Store primitives."""

    def __init__(self):
        self.db = FakeDB()
        self.documents = self.db.documents
        self.evidences = {}
        self.options = {'database': 'fake_study_workbench'}
        self.initialize_calls = 0
        self.ingest_calls = 0
        self.search_calls = 0
        self.raise_value_error_on_ingest = False
        self.fail_stats = False
        self.ci_document_lookup = False
        self.retain_evidence_on_reingest = False

    def initialize(self):
        self.initialize_calls += 1

    def connection(self):
        return self.db.connection()

    def add_document(self, doc_id, title, course, text, revision='rev-1'):
        doc = {
            'doc_id': doc_id,
            'title': title,
            'course': course,
            'text': text,
            'original_text': text,
            'revision': revision,
        }
        self.documents[doc_id] = doc
        return copy.deepcopy(doc)

    def add_evidence(self, doc_id, key, content=None, chunk_no=0):
        doc = self.documents[doc_id]
        evidence_id = hashlib.sha256(key.encode('utf-8')).hexdigest()
        evidence = {
            'evidence_id': evidence_id,
            'doc_id': doc_id,
            'title': doc['title'],
            'course': doc['course'],
            'revision': doc['revision'],
            'chunk_no': chunk_no,
            'score': 0.875,
            'excerpt': (content or doc['original_text'])[:240],
            'content': content or doc['original_text'],
            'citation': 'course:' + evidence_id,
            'indexed_at': datetime.datetime(2026, 1, 2, 3, 4, 5, 678901),
        }
        self.evidences[evidence_id] = evidence
        return copy.deepcopy(evidence)

    def ingest(self, value):
        self.ingest_calls += 1
        if self.raise_value_error_on_ingest:
            raise ValueError("simulated invalid document from Document.parse")

        doc_id = value['doc_id']
        payload = {
            'doc_id': doc_id,
            'title': value['title'],
            'course': value['course'],
            'text': value['text'],
        }
        revision = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
        ).hexdigest()
        existing = self.documents.get(doc_id)
        if existing and existing['revision'] == revision:
            return {'doc_id': doc_id, 'revision': revision,
                    'chunks': self._chunk_count(doc_id)}

        self.documents[doc_id] = {
            'doc_id': doc_id,
            'title': value['title'],
            'course': value['course'],
            'text': value['text'],
            'original_text': value['text'],
            'revision': revision,
        }
        if not self.retain_evidence_on_reingest:
            for evidence_id in list(self.evidences):
                if self.evidences[evidence_id]['doc_id'] == doc_id:
                    del self.evidences[evidence_id]
        return {'doc_id': doc_id, 'revision': revision,
                'chunks': self._chunk_count(doc_id)}

    def _chunk_count(self, doc_id):
        return sum(
            1 for evidence in self.evidences.values()
            if evidence['doc_id'] == doc_id
        )

    def search(self, query, course=None, topk=8):
        self.search_calls += 1
        results = []
        for doc in self.documents.values():
            if course is not None and doc['course'] != course:
                continue
            if query in doc['original_text']:
                for evidence in self.evidences.values():
                    if evidence['doc_id'] != doc['doc_id']:
                        continue
                    result = {
                        key: value for key, value in evidence.items()
                        if key not in ('content',)
                    }
                    results.append(result)
        return results[:topk]

    def evidence(self, evidence_id):
        # Deliberately returns stale rows and the base store's raw evidence
        # shape: citation is only attached to search results. StudyStore must
        # enforce the revision and derive the canonical citation itself.
        evidence = self.evidences.get(evidence_id)
        if not evidence:
            return None
        evidence = copy.deepcopy(evidence)
        evidence.pop('citation', None)
        return evidence

    def document(self, doc_id):
        if self.ci_document_lookup:
            for key, doc in self.documents.items():
                if key.lower() == doc_id.lower():
                    return copy.deepcopy(doc)
            return None
        doc = self.documents.get(doc_id)
        return copy.deepcopy(doc) if doc else None

    def delete(self, doc_id):
        self.documents.pop(doc_id, None)
        for evidence_id in list(self.evidences):
            if self.evidences[evidence_id]['doc_id'] == doc_id:
                del self.evidences[evidence_id]

    def stats(self):
        if self.fail_stats:
            raise RuntimeError(
                "simulated DB failure: SELECT * FROM users WHERE password=hunter2"
            )
        return {
            'documents': len(self.documents),
            'chunks': len(self.evidences),
        }
