"""Background worker: processes queued uploads one at a time and reports progress.

Run with `python worker.py`. It polls the documents table, so no message queue
is needed. Several workers can run side by side: each claims a different job.
If a worker dies mid-job, the job is picked up again after a while (up to 3 tries).
Once an hour it also runs the 30-day auto-delete (see data_controls.py).
"""
import logging
import os
import signal
import time

from prometheus_client import Counter, Gauge, start_http_server

import data_controls
import database
from object_store import store
from upload_processing import Budget, ProcessingError, process

logger = logging.getLogger('doclens.worker')
JOBS = Counter('doclens_worker_jobs_total', 'Documents processed by the worker', ['outcome'])
BUSY = Gauge('doclens_worker_busy', '1 while the worker is processing a document')
POLL_SECONDS = float(os.getenv('DOCLENS_WORKER_POLL_SECONDS', '2'))
RETENTION_EVERY_SECONDS = 3600
_stopping = False


def run_once():
    """Process one queued document. Returns False when there was nothing to do."""
    job = database.claim_next()
    if job is None:
        return False
    document_id = job['id']
    BUSY.set(1)
    last_report = 0.0

    def progress(stage, percent):
        nonlocal last_report
        # At most one database write per second; stage changes always go through.
        if percent in (0, 20, 90) or time.monotonic() - last_report >= 1:
            database.report_progress(document_id, stage, percent)
            last_report = time.monotonic()

    try:
        data = store().get(job['object_key'])
        result = process(data, job['name'], job['owner_id'], Budget(), progress)
        database.mark_ready(document_id, result['page_count'], result['chunk_count'])
        JOBS.labels('ready').inc()
    except ProcessingError as error:
        database.mark_failed(document_id, str(error))
        JOBS.labels('rejected').inc()
    except Exception as error:
        logger.warning('Document processing failed | exception=%s', type(error).__name__)
        database.mark_failed(document_id, 'Processing failed. Any earlier version is kept; try again later.')
        JOBS.labels('error').inc()
    finally:
        BUSY.set(0)
    return True


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(name)s | %(message)s')

    def stop(*_):
        global _stopping
        _stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    start_http_server(int(os.getenv('DOCLENS_WORKER_METRICS_PORT', '9100')))
    logger.info('Worker started')
    next_retention = 0.0
    while not _stopping:
        try:
            if time.monotonic() >= next_retention:
                next_retention = time.monotonic() + RETENTION_EVERY_SECONDS
                data_controls.run_retention()
            if not run_once():
                time.sleep(POLL_SECONDS)
        except Exception as error:  # database briefly unavailable, etc.
            logger.warning('Worker loop error | exception=%s', type(error).__name__)
            time.sleep(POLL_SECONDS * 5)
    logger.info('Worker stopped')


if __name__ == '__main__':
    main()
