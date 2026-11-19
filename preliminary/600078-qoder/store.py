"""Extended Store with review card support for Study Workbench."""

import datetime
import decimal
import importlib
import json
import os
import sys
from contextlib import contextmanager


def _load_course_search_store():
    """Load the course_search module dynamically without modifying it."""
    project_root = os.path.dirname(os.path.abspath(__file__))
    course_search_path = os.path.join(project_root, '..', 'course-search')
    if course_search_path not in sys.path:
        sys.path.insert(0, course_search_path)

    try:
        mod = importlib.import_module('course_search')
        return mod
    except ImportError:
        raise RuntimeError(
            "Cannot import course_search module. "
            "Ensure it exists at ../course-search/course_search.py"
        )


try:
    _mod = _load_course_search_store()
    Document = _mod.Document
    Store = _mod.Store
    required_text = _mod.required_text
except RuntimeError:
    # Keep the module importable for tests that inject a base store. The
    # dependency is required as soon as StudyStore is built without one.
    Document = None
    Store = None
    required_text = None


def json_default(value):
    """Serialize database values with a single, explicit ISO time format."""
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, datetime.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


class StudyStoreError(ValueError):
    """Base class for validation/state errors that are safe to expose."""


class CardConflictError(StudyStoreError):
    """The same card ID was submitted with a different request identity."""


class EvidenceUnavailableError(StudyStoreError):
    """The evidence does not belong to the current source revision."""


class CardNotFoundError(StudyStoreError):
    """No card exists for the requested card ID."""


class CardExpiredError(StudyStoreError):
    """The card's source revision is no longer current."""


class SourceIdentityError(StudyStoreError):
    """An identifier differs from the stored one beyond exact bytes."""


# seekdb 1.4 does not support utf8mb4_unicode_ci (error 1273). Every text
# column uses utf8mb4_bin so IDs and filters are exact, not case/accent folded.
_CREATE_REVIEW_CARDS = """
CREATE TABLE IF NOT EXISTS review_cards (
    card_id VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    evidence_id CHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    doc_id VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    revision CHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    title VARCHAR(256),
    course VARCHAR(128),
    citation VARCHAR(128),
    evidence_snapshot TEXT NOT NULL,
    prompt TEXT NOT NULL,
    answer TEXT NOT NULL,
    status ENUM('new', 'learning', 'mastered') NOT NULL DEFAULT 'new',
    review_count INT NOT NULL DEFAULT 0,
    expired_reason VARCHAR(32) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (card_id),
    INDEX idx_course (course),
    INDEX idx_status (status),
    INDEX idx_evidence (evidence_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
"""


class StudyStore:
    """Wraps the base Store and adds review card tables/operations."""

    def __init__(self, options, base_store=None):
        if base_store is not None:
            self.store = base_store
        else:
            if Store is None:
                raise RuntimeError(
                    "Cannot import course_search module. "
                    "Ensure it exists at ../course-search/course_search.py"
                )
            self.store = Store(options)

    def initialize(self):
        """Create all required tables including review cards."""
        self.store.initialize()
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(_CREATE_REVIEW_CARDS)
            self._commit(conn)

    @contextmanager
    def connection(self):
        """Proxy to underlying store connection."""
        with self.store.connection() as conn:
            yield conn

    @staticmethod
    def _commit(conn):
        """Commit, rolling back explicitly before propagating a failure."""
        try:
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise

    def ingest(self, value):
        """Delegate ingest and mark cards whose source revision changed."""
        doc_id = value.get('doc_id') if isinstance(value, dict) else None
        previous = None
        if isinstance(doc_id, str) and doc_id:
            previous = self.document(doc_id)
            if previous and previous.get('doc_id') != doc_id:
                raise SourceIdentityError(
                    "Document ID conflict: stored document has a different identity"
                )

        result = self.store.ingest(value)

        if previous and isinstance(result, dict):
            old_revision = previous.get('revision')
            new_revision = result.get('revision')
            if old_revision and new_revision and old_revision != new_revision:
                self.mark_cards_expired_on_update(doc_id, old_revision, new_revision)
        return result

    def search(self, query, course=None, topk=8):
        """Delegate to base store search."""
        return self.store.search(query, course=course, topk=topk)

    def evidence(self, evidence_id):
        """Return evidence only while it still matches its source revision."""
        evidence = self.store.evidence(evidence_id)
        if not evidence or evidence.get('evidence_id') != evidence_id:
            return None

        doc_id = evidence.get('doc_id')
        doc = self.document(doc_id)
        if (not doc or doc.get('doc_id') != doc_id
                or doc.get('revision') != evidence.get('revision')):
            return None

        # The base store only adds citation to search results. Derive it from
        # the validated ID so evidence reads and saved cards always carry the
        # canonical form instead of trusting a stored/client-provided value.
        evidence['citation'] = 'course:' + evidence_id
        return evidence

    def document(self, doc_id):
        """Delegate to base store document lookup."""
        return self.store.document(doc_id)

    def delete(self, doc_id):
        """Delete a document and mark its cards as source_deleted.

        Returns False when no exactly matching document exists. Any database
        error is propagated so the HTTP layer can return a generic 503 rather
        than reporting a false success.
        """
        doc = self.document(doc_id)
        if not doc or doc.get('doc_id') != doc_id:
            return False

        self.store.delete(doc_id)

        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE review_cards SET expired_reason='source_deleted', "
                "updated_at=NOW() WHERE doc_id=%s AND expired_reason IS NULL",
                (doc_id,)
            )
            self._commit(conn)
        return True

    def stats(self):
        """Get base stats plus card count."""
        base_stats = self.store.stats()
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) as cnt FROM review_cards")
            row = cur.fetchone()
            base_stats['cards'] = row['cnt'] if row else 0
        return base_stats

    def list_documents(self, course=None):
        """List documents with optional course filter."""
        with self.store.connection() as conn, conn.cursor() as cur:
            if course:
                cur.execute(
                    "SELECT doc_id, title, course, revision FROM course_documents "
                    "WHERE course=%s ORDER BY doc_id",
                    (course,)
                )
            else:
                cur.execute(
                    "SELECT doc_id, title, course, revision FROM course_documents "
                    "ORDER BY doc_id"
                )
            return cur.fetchall()

    def get_courses(self):
        """Get distinct courses from documents."""
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT DISTINCT course FROM course_documents ORDER BY course")
            return [row['course'] for row in cur.fetchall()]

    def create_card(self, card_data):
        """Create a review card with a full evidence snapshot.

        Idempotency is keyed on the complete request identity:
        card_id, evidence_id, prompt and answer. A retry with any different
        identity is a conflict and never mutates the existing card.
        """
        card_id = card_data['card_id']
        evidence_id = card_data['evidence_id']
        prompt = card_data['prompt']
        answer = card_data['answer']

        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT card_id, evidence_id, prompt, answer FROM review_cards "
                "WHERE card_id=%s",
                (card_id,)
            )
            existing = cur.fetchone()

            if existing:
                if existing.get('card_id') != card_id:
                    raise CardConflictError(
                        "Card ID conflict: stored card has a different identity"
                    )
                if (existing.get('evidence_id') == evidence_id
                        and existing.get('prompt') == prompt
                        and existing.get('answer') == answer):
                    return True
                raise CardConflictError(
                    "Card ID conflict: request does not match existing card"
                )

            evidence = self.evidence(evidence_id)
            if not evidence or evidence.get('evidence_id') != evidence_id:
                raise EvidenceUnavailableError("Evidence not found or expired")

            doc_id = evidence.get('doc_id')
            revision = evidence.get('revision')
            doc = self.document(doc_id)
            if (not doc or doc.get('doc_id') != doc_id
                    or doc.get('revision') != revision):
                raise EvidenceUnavailableError("Evidence not found or expired")

            evidence_snapshot = json.dumps(
                evidence, ensure_ascii=False, default=json_default
            )
            citation = 'course:' + evidence_id

            cur.execute(
                "INSERT INTO review_cards "
                "(card_id, evidence_id, doc_id, revision, title, course, citation, "
                "evidence_snapshot, prompt, answer, status, review_count) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'new', 0)",
                (card_id, evidence_id, doc_id, revision,
                 evidence.get('title'), evidence.get('course'),
                 citation, evidence_snapshot, prompt, answer)
            )
            self._commit(conn)
        return True

    def _decorate_card(self, card):
        """Add computed expiration state without replacing the saved snapshot."""
        if not card.get('citation'):
            card['citation'] = 'course:' + card['evidence_id']

        doc = self.document(card['doc_id'])
        if not doc or doc.get('doc_id') != card['doc_id']:
            card['expired_reason'] = 'source_deleted'
        elif doc.get('revision') != card['revision']:
            card['expired_reason'] = 'source_updated'
        else:
            card['expired_reason'] = None

        card['evidence_snapshot'] = json.loads(card['evidence_snapshot'])
        return card

    def get_card(self, card_id):
        """Get a single card by ID with current expiration status."""
        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM review_cards WHERE card_id=%s", (card_id,))
            card = cur.fetchone()

        if not card or card.get('card_id') != card_id:
            return None
        return self._decorate_card(card)

    def list_cards(self, course=None, status=None):
        """List cards with optional exact course/status filters."""
        with self.store.connection() as conn, conn.cursor() as cur:
            conditions = []
            params = []

            if course:
                conditions.append("course=%s")
                params.append(course)
            if status:
                conditions.append("status=%s")
                params.append(status)

            where = ""
            if conditions:
                where = "WHERE " + " AND ".join(conditions)

            query = f"SELECT * FROM review_cards {where} ORDER BY updated_at DESC"
            cur.execute(query, params)
            cards = cur.fetchall()

        return [self._decorate_card(card) for card in cards]

    def review_card(self, card_id, new_status):
        """Update card status and increment review count.

        Expired or missing cards are rejected before any write. The update
        and its commit are in one transaction so a failure cannot report a
        count that was never stored.
        """
        if new_status not in ('learning', 'mastered'):
            raise ValueError("Invalid status: must be 'learning' or 'mastered'")

        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM review_cards WHERE card_id=%s FOR UPDATE",
                (card_id,)
            )
            card = cur.fetchone()
            if not card or card.get('card_id') != card_id:
                raise CardNotFoundError("Card not found")

            doc = self.document(card['doc_id'])
            if not doc or doc.get('doc_id') != card['doc_id']:
                raise CardExpiredError("Card expired: source deleted")
            if doc.get('revision') != card['revision']:
                raise CardExpiredError("Card expired: source updated")

            cur.execute(
                "UPDATE review_cards SET status=%s, review_count=review_count+1, "
                "updated_at=NOW() WHERE card_id=%s",
                (new_status, card_id)
            )
            self._commit(conn)
        return True

    def mark_cards_expired_on_update(self, doc_id, old_revision, new_revision):
        """Mark cards as expired when their source document is updated."""
        if not old_revision or not new_revision or old_revision == new_revision:
            return

        with self.store.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE review_cards SET expired_reason='source_updated', "
                "updated_at=NOW() WHERE doc_id=%s AND revision=%s "
                "AND expired_reason IS NULL",
                (doc_id, old_revision)
            )
            self._commit(conn)
