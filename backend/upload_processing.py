"""Upload admission (API) and bounded PDF processing (background worker).

The API only checks, stores and queues an upload, then answers straight away.
The worker (worker.py) does the slow part: reading pages, embedding and indexing,
while reporting progress the dashboard can show.
"""
import asyncio
from dataclasses import dataclass, field
import logging
import os
import secrets
import tempfile
import threading
import time

import fitz
from fastapi import HTTPException
from prometheus_client import Histogram, Counter
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from chunking import chunk_text
from ownership import valid_user_id


def _limit(name, default):
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(name + ' must be positive')
    return value


MAX_UPLOAD_MB = _limit('DOCLENS_MAX_UPLOAD_MB', 100)
MAX_FILE_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_BODY_BYTES = MAX_FILE_BYTES + 65536
MAX_PAGES = _limit('DOCLENS_MAX_PAGES', 2000)
MAX_TEXT = _limit('DOCLENS_MAX_TEXT_CHARACTERS', 10_000_000)
MAX_PAGE_TEXT = 100_000
MAX_CHUNKS = _limit('DOCLENS_MAX_CHUNKS', 15_000)
BODY_SECONDS = _limit('DOCLENS_UPLOAD_TRANSFER_SECONDS', 240)
PROCESSING_SECONDS = _limit('DOCLENS_PROCESSING_SECONDS', 1800)
UPLOAD_SLOTS = _limit('DOCLENS_UPLOAD_SLOTS', 2)
STAGE_SECONDS = Histogram('doclens_upload_stage_seconds', 'Upload stage duration', ['stage'])
FAILURES = Counter('doclens_upload_failures_total', 'Upload failures', ['stage', 'kind'])
logger = logging.getLogger('doclens')
_admission = threading.BoundedSemaphore(UPLOAD_SLOTS)


class Lease:
    def __init__(self):
        self.lock = threading.Lock()
        self.released = False
    def release(self):
        with self.lock:
            if not self.released:
                self.released = True
                _admission.release()


class ProcessingError(Exception):
    """A failure the user should see, e.g. a limit or an unreadable PDF."""
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class UploadGate:
    """Authenticate/admit before multipart parsing; spool at most one bounded body."""
    def __init__(self, app):
        self.app = app
    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST' or scope['path'] != '/documents/process':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        secret = os.getenv('DOCLENS_SESSION_SECRET', '').encode()
        supplied = headers.get(b'x-doclens-internal-key', b'')
        async def error(status, detail):
            await JSONResponse({'detail': detail}, status_code=status)(scope, receive, send)
        if not secret:
            return await error(503, 'Backend authentication is not configured.')
        if not supplied or not secrets.compare_digest(secret, supplied):
            return await error(401, 'Unauthorized.')
        owner = valid_user_id(headers.get(b'x-doclens-user', b''))
        if owner is None:
            return await error(400, 'A signed-in user is required.')
        if not _admission.acquire(blocking=False):
            return await error(429, 'Too many uploads at once. Try again in a moment.')
        lease = Lease()
        scope.setdefault('state', {})['upload_lease'] = lease
        scope['state']['owner'] = owner
        try:
            length = headers.get(b'content-length')
            if length is not None:
                try:
                    size = int(length)
                    if size < 0: raise ValueError()
                except ValueError:
                    return await error(400, 'Invalid content length.')
                if size > MAX_BODY_BYTES:
                    return await error(413, f'PDF upload exceeds the {MAX_UPLOAD_MB} MiB limit.')
            with tempfile.SpooledTemporaryFile(max_size=1024*1024) as body:
                started = time.monotonic()
                total = 0
                while True:
                    remaining = BODY_SECONDS - (time.monotonic() - started)
                    if remaining <= 0:
                        return await error(408, 'Upload transfer timed out.')
                    try:
                        message = await asyncio.wait_for(receive(), remaining)
                    except asyncio.TimeoutError:
                        return await error(408, 'Upload transfer timed out.')
                    if message['type'] == 'http.disconnect':
                        return
                    data = message.get('body', b'')
                    total += len(data)
                    if total > MAX_BODY_BYTES:
                        return await error(413, f'PDF upload exceeds the {MAX_UPLOAD_MB} MiB limit.')
                    await run_in_threadpool(body.write, data)
                    if not message.get('more_body', False):
                        break
                STAGE_SECONDS.labels('transfer').observe(time.monotonic() - started)
                await run_in_threadpool(body.seek, 0)
                delivered = False
                async def replay():
                    nonlocal delivered
                    if delivered:
                        return await receive()
                    data = await run_in_threadpool(body.read, 65536)
                    if not data:
                        delivered = True
                    return {'type': 'http.request', 'body': data, 'more_body': not delivered}
                await self.app(scope, replay, send)
        finally:
            lease.release()



@dataclass
class Budget:
    deadline: float = field(default_factory=lambda: time.monotonic()+PROCESSING_SECONDS)
    stage: str = 'extraction'
    stage_started: float = field(default_factory=time.monotonic)
    def check(self):
        if time.monotonic() >= self.deadline:
            raise ProcessingError('limit', f'Processing took longer than {PROCESSING_SECONDS // 60} minutes. Try a smaller document.')
    def enter(self, name):
        STAGE_SECONDS.labels(self.stage).observe(time.monotonic()-self.stage_started)
        self.stage = name
        self.stage_started = time.monotonic()
        self.check()


def extract(data, budget, progress=lambda stage, percent: None):
    budget.check()
    try:
        document = fitz.open(stream=data, filetype='pdf')
    except Exception:
        raise ProcessingError('invalid', 'Could not read this PDF.') from None
    with document:
        if document.is_encrypted:
            raise ProcessingError('invalid', 'Encrypted PDFs are not supported.')
        if len(document) > MAX_PAGES:
            raise ProcessingError('limit', f'PDF has more than {MAX_PAGES} pages.')
        pages = []
        total = 0
        count = len(document)
        for index, page in enumerate(document, 1):
            budget.check()
            text = page.get_text('text')
            total += len(text)
            if len(text) > MAX_PAGE_TEXT or total > MAX_TEXT:
                raise ProcessingError('limit', 'PDF has more text than DocLens can process.')
            pages.append({'page_number': index, 'text': text})
            if index % 25 == 0:
                progress('reading pages', 20 * index // count)
        return pages


def process(data, name, owner, budget=None, progress=lambda stage, percent: None):
    """Read, chunk, embed and publish one PDF for one user. Runs in the worker.

    Progress: reading pages 0-20%, embedding 20-90%, indexing 90-99%.
    Raises ProcessingError with a user-facing message; anything else is a
    component failure and existing indexed data is kept.
    """
    budget = budget or Budget()
    try:
        progress('reading pages', 0)
        pages = extract(data, budget, progress)
        budget.enter('chunking')
        chunks = []
        for page in pages:
            budget.check()
            for number, text in enumerate(chunk_text(page['text'], 1000, 200), 1):
                chunks.append({'text': text, 'metadata': {'document_name': name,
                    'page_number': page['page_number'], 'chunk_id': f"p{page['page_number']}-c{number}"}})
                if len(chunks) > MAX_CHUNKS:
                    raise ProcessingError('limit', 'PDF has more text than DocLens can process.')
        if not chunks:
            raise ProcessingError('invalid', 'No text was found. Scanned PDFs need OCR, which is not supported yet.')
        from embeddings import create_embeddings
        from vector_store import replace_document
        budget.enter('embedding')
        progress('embedding', 20)
        def embedded(done, total):
            progress('embedding', 20 + 70 * done // max(total, 1))
        vectors = create_embeddings([c['text'] for c in chunks], check=budget.check, progress=embedded)
        progress('indexing', 90)
        replace_document(name, chunks, vectors, check=budget.check, stage=budget.enter, owner=owner)
        logger.info('PDF processed | bytes=%d | pages=%d | chunks=%d', len(data), len(pages), len(chunks))
        return {'page_count': len(pages), 'chunk_count': len(chunks)}
    except ProcessingError as error:
        FAILURES.labels(budget.stage, error.kind).inc()
        raise
    except Exception as error:
        FAILURES.labels(budget.stage, 'component').inc()
        logger.warning('PDF processing failed | stage=%s | exception=%s', budget.stage, type(error).__name__)
        raise
    finally:
        STAGE_SECONDS.labels(budget.stage).observe(time.monotonic()-budget.stage_started)


async def handle(request):
    """Check, store and queue one upload. Returns the queued document (202)."""
    import database
    from object_store import store
    owner = request.state.owner
    async with request.form(max_files=1, max_fields=0) as form:
        if len(form.multi_items()) != 1 or 'file' not in form:
            raise HTTPException(400, 'Exactly one PDF file is required.')
        file = form['file']
        if getattr(file, 'content_type', None) != 'application/pdf':
            raise HTTPException(400, 'Only PDF files are supported.')
        name = file.filename or 'document.pdf'
        if len(name) > 255 or any(c in name for c in ('\r','\n','\x00','/','\\')):
            raise HTTPException(400, 'Invalid document filename.')
        size = file.size
        if size is None:
            await file.seek(0, os.SEEK_END)
            size = await run_in_threadpool(file.file.tell)
        if not size or size > MAX_FILE_BYTES:
            raise HTTPException(413, f'PDF must contain 1 byte to {MAX_UPLOAD_MB} MiB.')
        await file.seek(0)
        if await file.read(5) != b'%PDF-':
            raise HTTPException(400, 'This file is not a PDF.')
        await file.seek(0)
        try:
            reserved = await run_in_threadpool(database.begin_upload, owner, name, size)
        except database.DocumentBusy:
            raise HTTPException(409, 'This document is already being processed. Wait for it to finish.') from None
        try:
            started = time.monotonic()
            await run_in_threadpool(store().put, reserved['object_key'], file.file)
            STAGE_SECONDS.labels('storage').observe(time.monotonic() - started)
        except Exception as error:
            FAILURES.labels('storage', 'component').inc()
            logger.warning('PDF storage failed | exception=%s', type(error).__name__)
            await run_in_threadpool(database.mark_failed, reserved['id'], 'The file could not be stored. Try again later.')
            raise HTTPException(503, 'The file could not be stored. Try again later.') from None
    await run_in_threadpool(database.finish_upload, reserved['id'])
    return await run_in_threadpool(database.get_document, owner, reserved['id'])
