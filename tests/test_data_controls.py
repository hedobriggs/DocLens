"""Delete a document, delete an account, and the 30-day auto-delete with warning.

Each delete must remove the data from the search index (Qdrant), file storage
(MinIO; a temporary folder here) and the documents table together, and must
never touch another user's data.
"""
from datetime import timedelta
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fitz
from sqlalchemy import update

from test_mac_upload_limits import UploadLimits

USER_A = 'synthetic-user-a'
USER_B = 'synthetic-user-b'


def pdf(text):
    with fitz.open() as document:
        document.new_page().insert_text((30, 40), text)
        return document.tobytes()


class DataControls(UploadLimits):
    def as_user(self, user, email=None):
        headers = {'X-DocLens-Internal-Key': 'synthetic-limits-key', 'X-DocLens-User': user}
        if email:
            headers['X-DocLens-User-Email'] = email
        return headers

    def upload_as(self, user, name, text='Synthetic clause.'):
        response = self.api.post('/documents/process', headers=self.as_user(user),
                                 files={'file': (name, pdf(text), 'application/pdf')})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertTrue(self.worker.run_once())
        return self.database.document_record(user, response.json()['id'])

    def points(self, user, name=None):
        from qdrant_client.models import Filter, FieldCondition, MatchValue
        must = [FieldCondition(key='owner_id', match=MatchValue(value=user))]
        if name:
            must.append(FieldCondition(key='document_name', match=MatchValue(value=name)))
        found = []
        for collection in (self.storage.COLLECTION_NAME, self.publication.CATALOG):
            if self.storage.client.collection_exists(collection):
                found += self.storage.client.scroll(collection, scroll_filter=Filter(must=must), limit=10000)[0]
        return found

    def file_exists(self, record):
        try:
            self.files.store().get(record['object_key'])
            return True
        except FileNotFoundError:
            return False

    def age(self, record, days):
        with self.database.engine().begin() as db:
            db.execute(update(self.database.documents)
                       .where(self.database.documents.c.id == record['id'])
                       .values(last_used_at=self.database.now() - timedelta(days=days)))

    # ---- delete one document ----

    def test_delete_document_removes_it_everywhere_and_keeps_other_users_copy(self):
        a = self.upload_as(USER_A, 'contract.pdf')
        b = self.upload_as(USER_B, 'contract.pdf')
        # Re-upload so an older revision also exists for A.
        self.upload_as(USER_A, 'contract.pdf', 'Newer synthetic clause.')
        response = self.api.delete('/documents/' + a['id'], headers=self.as_user(USER_A))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.points(USER_A), [])                      # Qdrant: all revisions and pointer
        self.assertFalse(self.file_exists(a))                           # MinIO
        self.assertIsNone(self.database.document_record(USER_A, a['id']))  # Postgres
        self.assertEqual(self.storage.list_documents(USER_A), [])
        self.assertTrue(self.points(USER_B, 'contract.pdf'))
        self.assertTrue(self.file_exists(b))
        self.assertEqual(len(self.storage.list_documents(USER_B)), 1)

    def test_cannot_delete_another_users_document(self):
        a = self.upload_as(USER_A, 'contract.pdf')
        response = self.api.delete('/documents/' + a['id'], headers=self.as_user(USER_B))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(self.points(USER_A))
        self.assertTrue(self.file_exists(a))

    def test_cannot_delete_while_processing(self):
        queued = self.api.post('/documents/process', headers=self.as_user(USER_A),
                               files={'file': ('busy.pdf', pdf('x'), 'application/pdf')}).json()
        self.assertEqual(self.api.delete('/documents/' + queued['id'], headers=self.as_user(USER_A)).status_code, 409)
        self.assertEqual(self.api.delete('/account', headers=self.as_user(USER_A)).status_code, 409)

    def test_failed_storage_delete_keeps_row_so_it_can_be_retried(self):
        a = self.upload_as(USER_A, 'contract.pdf')
        with patch.object(self.files.store(), 'delete', side_effect=ConnectionError('synthetic outage')):
            response = self.api.delete('/documents/' + a['id'], headers=self.as_user(USER_A))
        self.assertEqual(response.status_code, 503)
        self.assertIsNotNone(self.database.document_record(USER_A, a['id']))
        self.assertEqual(self.api.delete('/documents/' + a['id'], headers=self.as_user(USER_A)).status_code, 204)

    # ---- delete account ----

    def test_delete_account_wipes_everything_for_that_user_only(self):
        a1 = self.upload_as(USER_A, 'one.pdf')
        a2 = self.upload_as(USER_A, 'two.pdf')
        b = self.upload_as(USER_B, 'one.pdf')
        self.api.get('/documents', headers=self.as_user(USER_A, 'a@synthetic.invalid'))
        self.assertEqual(self.database.user_email(USER_A), 'a@synthetic.invalid')
        self.assertEqual(self.api.delete('/account', headers=self.as_user(USER_A)).status_code, 204)
        self.assertEqual(self.points(USER_A), [])
        self.assertFalse(self.file_exists(a1) or self.file_exists(a2))
        self.assertEqual(self.database.owner_records(USER_A), [])
        self.assertIsNone(self.database.user_email(USER_A))
        self.assertTrue(self.points(USER_B))
        self.assertTrue(self.file_exists(b))
        self.assertEqual(len(self.database.owner_records(USER_B)), 1)

    # ---- 30-day auto-delete ----

    def test_listing_shows_when_each_document_will_be_deleted(self):
        self.upload_as(USER_A, 'one.pdf')
        body = self.api.get('/documents', headers=self.as_user(USER_A)).json()
        self.assertEqual((body['retention_days'], body['warning_days']), (30, 7))
        document = body['documents'][0]
        from datetime import datetime
        gap = datetime.fromisoformat(document['expires_at']) - datetime.fromisoformat(document['last_used_at'])
        self.assertEqual(gap, timedelta(days=30))

    def test_warning_after_23_days_then_delete_after_30(self):
        old = self.upload_as(USER_A, 'old.pdf')
        fresh = self.upload_as(USER_A, 'fresh.pdf')
        other = self.upload_as(USER_B, 'old.pdf')
        self.api.get('/documents', headers=self.as_user(USER_A, 'a@synthetic.invalid'))
        self.age(old, 24)
        with patch('mailer.send', return_value=True) as send:
            self.assertEqual(self.controls.run_retention(), {'warned': 1, 'deleted': 0})
            self.assertEqual(send.call_count, 1)
            to, subject, body = send.call_args.args
            self.assertEqual(to, 'a@synthetic.invalid')
            self.assertIn('old.pdf', body); self.assertNotIn('fresh.pdf', body)
            self.assertIn('7 days', subject)
            # Running again does not send a second warning.
            self.assertEqual(self.controls.run_retention(), {'warned': 0, 'deleted': 0})
            self.assertEqual(send.call_count, 1)
        self.age(old, 31)
        self.assertEqual(self.controls.run_retention()['deleted'], 1)
        self.assertEqual(self.points(USER_A, 'old.pdf'), [])
        self.assertFalse(self.file_exists(old))
        self.assertIsNone(self.database.document_record(USER_A, old['id']))
        self.assertIsNotNone(self.database.document_record(USER_A, fresh['id']))
        self.assertTrue(self.points(USER_B, 'old.pdf'))
        self.assertTrue(self.file_exists(other))

    def test_asking_about_a_document_resets_its_timer(self):
        old = self.upload_as(USER_A, 'old.pdf')
        self.age(old, 29)
        reranker = SimpleNamespace(predict=lambda pairs: [1.0] * len(pairs))
        with patch.object(self.main, 'generate_answer', return_value={'answer': 'synthetic', 'source_ids': []}), \
             patch.object(self.storage, 'get_reranker', return_value=reranker), \
             patch.object(sys.modules['embeddings'], 'inference_lock', threading.RLock(), create=True):
            response = self.api.post('/ask', headers=self.as_user(USER_A),
                                     json={'question': 'What is the clause?', 'document_name': 'old.pdf'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.controls.run_retention(), {'warned': 0, 'deleted': 0})
        self.assertIsNotNone(self.database.document_record(USER_A, old['id']))

    def test_no_email_configured_still_deletes_on_schedule(self):
        old = self.upload_as(USER_A, 'old.pdf')
        self.age(old, 24)
        with patch.dict('os.environ', {'SMTP_HOST': ''}):
            self.assertEqual(self.controls.run_retention()['warned'], 1)
        self.age(old, 31)
        self.assertEqual(self.controls.run_retention()['deleted'], 1)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import importlib
        cls.controls = importlib.import_module('data_controls')


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        [f'{DataControls.__name__}.{n}' for n in DataControls.__dict__ if n.startswith('test_')],
        sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
