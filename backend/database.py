"""The documents table: one row per user document, its processing status and progress.

Postgres in production (DATABASE_URL=postgresql+psycopg://...). Tests and quick
local runs can use SQLite (sqlite:///path). The API writes "queued" rows; the
worker claims them one at a time and reports progress until "ready" or "failed".
"""
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

from sqlalchemy import (Column, DateTime, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, create_engine, select, update, and_, or_)

metadata = MetaData()

documents = Table(
    'documents', metadata,
    Column('id', String(36), primary_key=True),
    Column('owner_id', String(128), nullable=False, index=True),
    Column('name', String(255), nullable=False),
    # uploading -> queued -> processing -> ready | failed
    Column('status', String(16), nullable=False),
    Column('stage', String(32), nullable=False, default='queued'),
    Column('progress', Integer, nullable=False, default=0),
    Column('error', Text),
    Column('object_key', String(512), nullable=False),
    Column('size_bytes', Integer, nullable=False),
    Column('page_count', Integer),
    Column('chunk_count', Integer),
    Column('attempts', Integer, nullable=False, default=0),
    Column('created_at', DateTime(timezone=True), nullable=False),
    Column('updated_at', DateTime(timezone=True), nullable=False),
    Column('last_used_at', DateTime(timezone=True), nullable=False),
    UniqueConstraint('owner_id', 'name', name='uq_documents_owner_name'),
)

PUBLIC_FIELDS = ('id', 'name', 'status', 'stage', 'progress', 'error', 'size_bytes',
                 'page_count', 'chunk_count', 'created_at', 'last_used_at')

_engine = None


def now():
    return datetime.now(timezone.utc)


def engine():
    global _engine
    if _engine is None:
        url = os.getenv('DATABASE_URL', 'sqlite:////data/doclens.db')
        _engine = create_engine(url, pool_pre_ping=True, future=True)
        metadata.create_all(_engine)
    return _engine


def use_engine(new_engine):
    """Point the module at another database (tests)."""
    global _engine
    _engine = new_engine
    metadata.create_all(_engine)


def _public(row):
    if row is None:
        return None
    data = {key: row._mapping[key] for key in PUBLIC_FIELDS}
    for key in ('created_at', 'last_used_at'):
        if data[key] is not None:
            # SQLite drops the zone; values are always UTC.
            data[key] = _aware(data[key]).isoformat()
    return data


def begin_upload(owner, name, size_bytes, busy_upload_after=timedelta(minutes=10)):
    """Reserve a row (new, or the user's existing document with that name) in "uploading".

    Returns {'id', 'object_key'}. The file is stored under a key derived from the
    row ID, so a re-upload replaces the previous file. Raises DocumentBusy while
    that document is still uploading or being processed.
    """
    stamp = now()
    with engine().begin() as db:
        existing = db.execute(select(documents).where(
            documents.c.owner_id == owner, documents.c.name == name).with_for_update()).first()
        if existing is not None:
            fresh_upload = (existing.status == 'uploading' and
                            _aware(existing.updated_at) > stamp - busy_upload_after)
            if existing.status in ('queued', 'processing') or fresh_upload:
                raise DocumentBusy(name)
            document_id = existing.id
            db.execute(update(documents).where(documents.c.id == document_id).values(
                status='uploading', stage='uploading', progress=0, error=None,
                size_bytes=size_bytes, page_count=None, chunk_count=None, attempts=0,
                updated_at=stamp, last_used_at=stamp))
            object_key = existing.object_key
        else:
            document_id = str(uuid4())
            object_key = f'{owner}/{document_id}.pdf'
            db.execute(documents.insert().values(
                id=document_id, owner_id=owner, name=name, status='uploading', stage='uploading',
                progress=0, object_key=object_key, size_bytes=size_bytes, attempts=0,
                created_at=stamp, updated_at=stamp, last_used_at=stamp))
    return {'id': document_id, 'object_key': object_key}


def finish_upload(document_id):
    """The file is stored: hand the document to the worker."""
    with engine().begin() as db:
        db.execute(update(documents).where(documents.c.id == document_id).values(
            status='queued', stage='queued', progress=0, updated_at=now()))


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class DocumentBusy(Exception):
    pass


def get_document(owner, document_id):
    with engine().connect() as db:
        return _public(db.execute(select(documents).where(
            documents.c.owner_id == owner, documents.c.id == document_id)).first())


def list_documents(owner):
    with engine().connect() as db:
        rows = db.execute(select(documents).where(documents.c.owner_id == owner)
                          .order_by(documents.c.name)).all()
    return [_public(row) for row in rows]


def claim_next(stale_after=timedelta(minutes=45), max_attempts=3):
    """Take the oldest queued job (or one whose worker died) and mark it processing.

    Returns the full row as a dict, or None when there is nothing to do.
    """
    stamp = now()
    with engine().begin() as db:
        query = (select(documents).where(or_(
                    documents.c.status == 'queued',
                    and_(documents.c.status == 'processing',
                         documents.c.updated_at < stamp - stale_after)))
                 .order_by(documents.c.updated_at).limit(1)
                 .with_for_update(skip_locked=True))
        row = db.execute(query).first()
        if row is None:
            return None
        if row.attempts >= max_attempts:
            db.execute(update(documents).where(documents.c.id == row.id).values(
                status='failed', stage='failed', error='Processing stopped repeatedly. Try uploading again.',
                updated_at=stamp))
            return None
        db.execute(update(documents).where(documents.c.id == row.id).values(
            status='processing', stage='starting', progress=0, attempts=row.attempts + 1,
            updated_at=stamp))
        return dict(row._mapping)


def report_progress(document_id, stage, progress):
    with engine().begin() as db:
        db.execute(update(documents).where(documents.c.id == document_id).values(
            stage=stage, progress=max(0, min(100, int(progress))), updated_at=now()))


def mark_ready(document_id, page_count, chunk_count):
    with engine().begin() as db:
        db.execute(update(documents).where(documents.c.id == document_id).values(
            status='ready', stage='ready', progress=100, error=None, page_count=page_count,
            chunk_count=chunk_count, updated_at=now()))


def mark_failed(document_id, message):
    with engine().begin() as db:
        db.execute(update(documents).where(documents.c.id == document_id).values(
            status='failed', stage='failed', error=message[:500], updated_at=now()))
