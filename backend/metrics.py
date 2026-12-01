"""Extra Prometheus metrics read at scrape time from the documents table.

doclens_documents{status}             documents per status (uploading/queued/processing/ready/failed)
doclens_queue_oldest_waiting_seconds  how long the oldest queued upload has waited
doclens_database_up                   1 when the documents table could be read
"""
from prometheus_client.core import GaugeMetricFamily
from prometheus_client import REGISTRY

import database

STATUSES = ('uploading', 'queued', 'processing', 'ready', 'failed')


class QueueCollector:
    def collect(self):
        up = GaugeMetricFamily('doclens_database_up', 'Documents table readable (1) or not (0)')
        try:
            counts, waited = database.queue_snapshot()
        except Exception:
            up.add_metric([], 0)
            yield up
            return
        up.add_metric([], 1)
        yield up
        documents = GaugeMetricFamily('doclens_documents', 'Documents by status', labels=['status'])
        for status in STATUSES:
            documents.add_metric([status], counts.get(status, 0))
        yield documents
        oldest = GaugeMetricFamily('doclens_queue_oldest_waiting_seconds',
                                   'Seconds the oldest queued upload has been waiting')
        oldest.add_metric([], waited)
        yield oldest


_registered = False


def register():
    global _registered
    if not _registered:
        REGISTRY.register(QueueCollector())
        _registered = True
