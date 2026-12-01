"""The /metrics page shows queue and document gauges for Prometheus."""
import re
import sys
import unittest
from unittest.mock import patch

from test_mac_upload_limits import UploadLimits


def value(text, name, labels=''):
    match = re.search(r'^' + re.escape(name + labels) + r' ([0-9.e+-]+)$', text, re.MULTILINE)
    return float(match.group(1)) if match else None


class Metrics(UploadLimits):
    def scrape(self):
        response = self.api.get('/metrics')
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_document_and_queue_gauges(self):
        text = self.scrape()
        self.assertEqual(value(text, 'doclens_database_up'), 1.0)
        self.assertEqual(value(text, 'doclens_documents', '{status="queued"}'), 0.0)
        self.assertEqual(value(text, 'doclens_queue_oldest_waiting_seconds'), 0.0)
        self.assertEqual(self.post().status_code, 202)
        text = self.scrape()
        self.assertEqual(value(text, 'doclens_documents', '{status="queued"}'), 1.0)
        self.assertGreaterEqual(value(text, 'doclens_queue_oldest_waiting_seconds'), 0.0)
        self.assertTrue(self.worker.run_once())
        text = self.scrape()
        self.assertEqual(value(text, 'doclens_documents', '{status="queued"}'), 0.0)
        self.assertEqual(value(text, 'doclens_documents', '{status="ready"}'), 1.0)

    def test_database_outage_is_reported_not_crashed(self):
        with patch.object(self.database, 'queue_snapshot', side_effect=ConnectionError('down')):
            text = self.scrape()
        self.assertEqual(value(text, 'doclens_database_up'), 0.0)
        self.assertIn('http_requests_total', text)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        [f'Metrics.{n}' for n in Metrics.__dict__ if n.startswith('test_')], sys.modules[__name__])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
