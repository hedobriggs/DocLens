"""Delete a document, delete an account, and the 30-day auto-delete.

Each delete removes the data from all three places together: the search index
(Qdrant), the stored file (MinIO) and the documents table (Postgres). The
database row goes last, so if anything fails part-way the document still shows
in the list and the user (or the next clean-up run) can simply try again.
"""
from datetime import timedelta
import logging

from prometheus_client import Counter

import database
import mailer
from object_store import store

logger = logging.getLogger('doclens')
DELETED = Counter('doclens_documents_deleted_total', 'Documents deleted', ['reason'])
WARNINGS = Counter('doclens_retention_warnings_total', 'Auto-delete warning emails', ['outcome'])


class StillProcessing(Exception):
    pass


def _remove(record, reason):
    import vector_store
    vector_store.delete_document(record['name'], owner=record['owner_id'])
    store().delete(record['object_key'])
    database.delete_document_row(record['owner_id'], record['id'])
    DELETED.labels(reason).inc()


def delete_document(owner, document_id):
    """Returns False when the user has no such document."""
    record = database.document_record(owner, document_id)
    if record is None:
        return False
    if database.get_document(owner, document_id)['status'] in ('uploading', 'queued', 'processing'):
        raise StillProcessing()
    _remove(record, 'user')
    logger.info('Document deleted by its owner')
    return True


def delete_account(owner):
    """Wipe everything belonging to one user. Signing out alone keeps the data."""
    import vector_store
    records = database.owner_records(owner)
    if any(r['status'] in ('queued', 'processing') for r in records):
        raise StillProcessing()
    vector_store.delete_owner(owner)
    for record in records:
        store().delete(record['object_key'])
    database.delete_owner(owner)
    DELETED.labels('account').inc(len(records))
    logger.info('Account data deleted | documents=%d', len(records))
    return len(records)


def run_retention():
    """Warn 7 days ahead, then delete documents unused for 30 days. Safe to repeat."""
    stamp = database.now()
    retention = timedelta(days=database.RETENTION_DAYS)
    warning = timedelta(days=database.WARNING_DAYS)

    due = database.unused_since(stamp - (retention - warning), unwarned_only=True)
    by_owner = {}
    for record in due:
        by_owner.setdefault(record['owner_id'], []).append(record)
    for owner, records in by_owner.items():
        email = database.user_email(owner)
        sent = bool(email) and mailer.send_retention_warning(
            email, [r['name'] for r in records], database.WARNING_DAYS)
        WARNINGS.labels('sent' if sent else 'no_email').inc()
        # Recorded either way: the app also shows each document's delete date.
        database.mark_warned([r['id'] for r in records])

    deleted = 0
    for record in database.unused_since(stamp - retention):
        try:
            _remove(record, 'expired')
            deleted += 1
        except Exception as error:
            logger.warning('Auto-delete failed; will retry | exception=%s', type(error).__name__)
    if deleted:
        logger.info('Auto-delete removed unused documents | documents=%d', deleted)
    return {'warned': len(due), 'deleted': deleted}
