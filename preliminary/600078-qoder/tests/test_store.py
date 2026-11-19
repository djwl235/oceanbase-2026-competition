"""Behavior tests for StudyStore (in-memory SQL double, not seekdb)."""

import json
import os
import sys
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
for path in (ROOT, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

import support

from store import (
    StudyStore,
    CardConflictError,
    EvidenceUnavailableError,
    CardExpiredError,
    SourceIdentityError,
    json_default,
)


class StudyStoreBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.base = support.FakeBaseStore()
        self.store = StudyStore({}, base_store=self.base)
        self.store.initialize()
        self.doc = self.base.add_document(
            'doc-1', 'Doc One', 'Course A', 'Alpha content'
        )
        self.evidence = self.base.add_evidence(
            'doc-1', 'evidence-1', content='Alpha content'
        )
        self.evidence_2 = self.base.add_evidence(
            'doc-1', 'evidence-2', content='Beta content', chunk_no=1
        )

    def card_data(self, card_id='card-1', evidence_id=None,
                  prompt='What?', answer='Answer'):
        return {
            'card_id': card_id,
            'evidence_id': evidence_id or self.evidence['evidence_id'],
            'prompt': prompt,
            'answer': answer,
        }

    def test_initialize_uses_engine_supported_binary_collation(self):
        ddl = self.base.db.ddl[-1]
        self.assertIn('CREATE TABLE IF NOT EXISTS review_cards', ddl)
        self.assertIn('utf8mb4_bin', ddl)
        self.assertNotIn('unicode_ci', ddl)
        self.assertIn(
            'card_id VARCHAR(64) CHARACTER SET utf8mb4 '
            'COLLATE utf8mb4_bin NOT NULL',
            ddl,
        )
        self.assertIn(
            'evidence_id CHAR(64) CHARACTER SET utf8mb4 '
            'COLLATE utf8mb4_bin NOT NULL',
            ddl,
        )
        self.assertIn(
            'doc_id VARCHAR(128) CHARACTER SET utf8mb4 '
            'COLLATE utf8mb4_bin NOT NULL',
            ddl,
        )

    def test_create_card_preserves_full_snapshot_and_defaults(self):
        self.store.create_card(self.card_data())
        card = self.store.get_card('card-1')

        expected_snapshot = json.loads(
            json.dumps(self.evidence, default=json_default)
        )
        self.assertEqual(card['evidence_snapshot'], expected_snapshot)
        self.assertEqual(card['status'], 'new')
        self.assertEqual(card['review_count'], 0)
        self.assertIsNone(card['expired_reason'])
        self.assertEqual(card['doc_id'], 'doc-1')
        self.assertEqual(card['revision'], self.evidence['revision'])

    def test_evidence_citation_is_derived_and_legacy_cards_keep_body(self):
        evidence_id = self.evidence['evidence_id']
        evidence = self.store.evidence(evidence_id)
        self.assertEqual(evidence['citation'], 'course:' + evidence_id)

        self.store.create_card(self.card_data())
        card = self.store.get_card('card-1')
        self.assertEqual(card['citation'], 'course:' + evidence_id)
        self.assertEqual(
            card['evidence_snapshot']['citation'], 'course:' + evidence_id
        )

        legacy_snapshot = {
            key: value for key, value in self.evidence.items()
            if key != 'citation'
        }
        self.base.db.cards['legacy'] = {
            'card_id': 'legacy',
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
        legacy = self.store.get_card('legacy')
        self.assertEqual(legacy['citation'], 'course:' + evidence_id)
        self.assertEqual(
            legacy['evidence_snapshot']['content'], 'Alpha content'
        )
        self.assertNotIn('citation', legacy['evidence_snapshot'])

    def test_idempotency_requires_full_request_identity(self):
        self.assertTrue(self.store.create_card(self.card_data()))
        self.assertTrue(self.store.create_card(self.card_data()))
        self.assertEqual(len(self.base.db.cards), 1)

        with self.assertRaises(CardConflictError):
            self.store.create_card(self.card_data(
                evidence_id=self.evidence_2['evidence_id']
            ))
        self.assertEqual(len(self.base.db.cards), 1)
        stored = self.store.get_card('card-1')
        self.assertEqual(stored['evidence_id'], self.evidence['evidence_id'])
        self.assertEqual(
            stored['evidence_snapshot']['content'], 'Alpha content'
        )

        with self.assertRaises(CardConflictError):
            self.store.create_card(self.card_data(prompt='Different?'))
        self.assertEqual(self.store.get_card('card-1')['prompt'], 'What?')

    def test_new_card_rejects_missing_and_expired_evidence(self):
        with self.assertRaises(EvidenceUnavailableError):
            self.store.create_card(self.card_data(evidence_id='f' * 64))

        self.store.ingest({
            'doc_id': 'doc-1',
            'title': 'Doc One',
            'course': 'Course A',
            'text': 'New content',
        })
        with self.assertRaises(EvidenceUnavailableError):
            self.store.create_card(self.card_data())

    def test_stale_evidence_rejected_even_if_base_store_returns_it(self):
        self.base.retain_evidence_on_reingest = True
        self.store.ingest({
            'doc_id': 'doc-1',
            'title': 'Doc One',
            'course': 'Course A',
            'text': 'New content',
        })

        self.assertIsNotNone(
            self.base.evidence(self.evidence['evidence_id'])
        )
        self.assertIsNone(
            self.store.evidence(self.evidence['evidence_id'])
        )
        with self.assertRaises(EvidenceUnavailableError):
            self.store.create_card(self.card_data())

    def test_source_update_expires_card_and_blocks_review(self):
        self.store.create_card(self.card_data())
        self.store.review_card('card-1', 'learning')
        self.assertEqual(self.store.get_card('card-1')['review_count'], 1)

        self.store.ingest({
            'doc_id': 'doc-1',
            'title': 'Doc One',
            'course': 'Course A',
            'text': 'New content',
        })

        card = self.store.get_card('card-1')
        self.assertEqual(card['expired_reason'], 'source_updated')
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )

        with self.assertRaises(CardExpiredError):
            self.store.review_card('card-1', 'mastered')
        after = self.store.get_card('card-1')
        self.assertEqual(after['review_count'], 1)
        self.assertEqual(after['status'], 'learning')

    def test_source_delete_expires_card_and_preserves_snapshot(self):
        self.store.create_card(self.card_data())

        self.assertTrue(self.store.delete('doc-1'))
        card = self.store.get_card('card-1')
        self.assertEqual(card['expired_reason'], 'source_deleted')
        self.assertEqual(
            card['evidence_snapshot']['content'], 'Alpha content'
        )
        self.assertEqual(
            card['evidence_snapshot']['indexed_at'],
            '2026-01-02T03:04:05.678901',
        )

        with self.assertRaises(CardExpiredError):
            self.store.review_card('card-1', 'learning')
        self.assertEqual(self.store.get_card('card-1')['review_count'], 0)
        self.assertFalse(self.store.delete('doc-1'))

    def test_review_progress_survives_store_recreation(self):
        self.store.create_card(self.card_data())
        self.store.review_card('card-1', 'mastered')

        restarted = StudyStore({}, base_store=self.base)
        card = restarted.get_card('card-1')
        self.assertEqual(card['status'], 'mastered')
        self.assertEqual(card['review_count'], 1)

    def test_commit_failure_rolls_back_and_raises(self):
        self.base.db.fail_next_commit = True
        with self.assertRaises(RuntimeError):
            self.store.create_card(self.card_data())
        self.assertIsNone(self.store.get_card('card-1'))
        self.assertEqual(len(self.base.db.cards), 0)

    def test_review_commit_failure_does_not_report_progress(self):
        self.store.create_card(self.card_data())
        self.base.db.fail_next_commit = True

        with self.assertRaises(RuntimeError):
            self.store.review_card('card-1', 'learning')

        card = self.store.get_card('card-1')
        self.assertEqual(card['status'], 'new')
        self.assertEqual(card['review_count'], 0)

    def test_card_ids_are_exact_and_case_sensitive(self):
        self.store.create_card(self.card_data(card_id='Card-1'))
        self.store.create_card(self.card_data(card_id='card-1'))

        self.assertEqual(self.store.get_card('Card-1')['card_id'], 'Card-1')
        self.assertEqual(self.store.get_card('card-1')['card_id'], 'card-1')
        self.store.review_card('Card-1', 'mastered')
        self.assertEqual(self.store.get_card('Card-1')['review_count'], 1)
        self.assertEqual(self.store.get_card('card-1')['review_count'], 0)
        self.assertIsNone(self.store.get_card('CARD-1'))

    def test_source_identity_mismatch_is_not_silently_merged(self):
        self.base.ci_document_lookup = True
        with self.assertRaises(SourceIdentityError):
            self.store.ingest({
                'doc_id': 'DOC-1',
                'title': 'Doc One',
                'course': 'Course A',
                'text': 'Changed',
            })


if __name__ == '__main__':
    unittest.main()
