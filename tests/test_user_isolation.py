"""User A can never see, search, replace or delete user B's documents.

Uses the same real PDF parsing and local Qdrant fixture as the upload suite,
with controlled embeddings and answers (no model download, no provider call).
"""
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fitz

from test_mac_upload_limits import UploadLimits

USER_A = 'synthetic-user-a'
USER_B = 'synthetic-user-b'
SAME_NAME = 'contract.pdf'


def pdf(text):
    with fitz.open() as document:
        document.new_page().insert_text((30, 40), text)
        return document.tobytes()


class UserIsolation(UploadLimits):
    def as_user(self, user):
        return {'X-DocLens-Internal-Key': 'synthetic-limits-key', 'X-DocLens-User': user}

    def upload_as(self, user, text, name=SAME_NAME):
        response = self.api.post('/documents/process', headers=self.as_user(user),
                                 files={'file': (name, pdf(text), 'application/pdf')})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.database.get_document(user, response.json()['id'])['status'], 'ready')
        return response.json()['id']

    def seed(self):
        self.upload_as(USER_A, 'Alpha private clause for user A only.')
        self.upload_as(USER_B, 'Bravo private clause for user B only.')

    def ask_as(self, user, question, document_name=SAME_NAME):
        seen = []
        def capture(**kwargs):
            seen.extend(doc.page_content for doc in kwargs['retrieved_chunks'])
            return {'answer': 'synthetic', 'source_ids': [1]}
        reranker = SimpleNamespace(predict=lambda pairs: [1.0] * len(pairs))
        with patch.object(self.main, 'generate_answer', side_effect=capture), \
             patch.object(self.storage, 'get_reranker', return_value=reranker), \
             patch.object(sys.modules['embeddings'], 'inference_lock', threading.RLock(), create=True):
            response = self.api.post('/ask', headers=self.as_user(user), json={
                'question': question, 'document_name': document_name})
        self.assertEqual(response.status_code, 200, response.text)
        return ' '.join(seen)

    def test_same_filename_upload_does_not_replace_other_users_document(self):
        self.seed()
        self.assertEqual(self.storage.list_documents(USER_A), [{'name': SAME_NAME, 'status': 'Ready', 'chunks': 1}])
        self.assertEqual(self.storage.list_documents(USER_B), [{'name': SAME_NAME, 'status': 'Ready', 'chunks': 1}])

    def test_search_questions_only_use_own_documents(self):
        self.seed()
        for document_name in (SAME_NAME, None):
            with self.subTest(document_name=document_name):
                b_context = self.ask_as(USER_B, 'What does the private clause say?', document_name)
                self.assertIn('Bravo', b_context)
                self.assertNotIn('Alpha', b_context)
                a_context = self.ask_as(USER_A, 'What does the private clause say?', document_name)
                self.assertIn('Alpha', a_context)
                self.assertNotIn('Bravo', a_context)

    def test_complete_document_questions_only_use_own_documents(self):
        self.seed()
        b_context = self.ask_as(USER_B, 'List all clauses')
        self.assertIn('Bravo', b_context)
        self.assertNotIn('Alpha', b_context)

    def test_new_user_sees_nothing(self):
        self.seed()
        self.assertEqual(self.storage.list_documents('synthetic-user-c'), [])
        self.assertEqual(self.ask_as('synthetic-user-c', 'What does the clause say?'), '')

    def test_document_list_and_status_only_show_own_documents(self):
        self.seed()
        a_id = self.upload_as(USER_A, 'Alpha second file.', 'a-only.pdf')
        listed = self.api.get('/documents', headers=self.as_user(USER_B)).json()['documents']
        self.assertEqual([d['name'] for d in listed], [SAME_NAME])
        self.assertEqual(self.api.get('/documents/' + a_id, headers=self.as_user(USER_B)).status_code, 404)
        self.assertEqual(self.api.get('/documents/' + a_id, headers=self.as_user(USER_A)).status_code, 200)

    def test_uploaded_files_are_stored_under_the_owners_prefix(self):
        a_id = self.upload_as(USER_A, 'Alpha stored file.')
        key = f'{USER_A}/{a_id}.pdf'
        self.assertTrue(self.files.store().get(key).startswith(b'%PDF-'))

    def test_delete_only_removes_own_document(self):
        self.seed()
        self.storage.delete_document(SAME_NAME, owner=USER_B)
        self.assertEqual(self.storage.list_documents(USER_B), [])
        self.assertEqual(len(self.storage.list_documents(USER_A)), 1)

    def test_requests_without_valid_user_are_rejected(self):
        key = {'X-DocLens-Internal-Key': 'synthetic-limits-key'}
        for headers in (key, {**key, 'X-DocLens-User': ''}, {**key, 'X-DocLens-User': 'a/b'},
                        {**key, 'X-DocLens-User': 'x' * 129}):
            with self.subTest(headers=headers):
                r = self.api.post('/ask', headers=headers, json={'question': 'Anything?'})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(self.api.get('/documents', headers=headers).status_code, 400)
                r = self.api.post('/documents/process', headers=headers,
                                  files={'file': ('x.pdf', pdf('x'), 'application/pdf')})
                self.assertEqual(r.status_code, 400)
        # The internal key is still checked first: a user ID alone is never enough.
        r = self.api.post('/ask', headers={'X-DocLens-User': USER_A}, json={'question': 'Anything?'})
        self.assertEqual(r.status_code, 401)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        [f'{UserIsolation.__name__}.{n}' for n in unittest.defaultTestLoader.getTestCaseNames(UserIsolation)
         if n.startswith('test_') and n in UserIsolation.__dict__], sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
