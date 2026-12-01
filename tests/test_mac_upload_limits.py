"""Failure/recovery regressions, real PDF parser and real local Qdrant semantics.

Uploads are stored and queued by the API, then processed by the worker; tests
run the worker in-process with worker.run_once(). The queue uses a temporary
SQLite database and files go to a temporary folder (Postgres/MinIO in production).

Inference and generation are deliberately controlled for deterministic failures;
real-model/server performance is measured separately, not inferred from these tests.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import patch
from uuid import uuid4

import fitz
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
OWNER = 'synthetic-user-a'
sys.path.insert(0, str(ROOT / 'backend'))


def pdf(pages=1, text='Synthetic existing contract evidence.'):
    with fitz.open() as document:
        for _ in range(pages):
            page = document.new_page()
            if text: page.insert_text((30, 40), text)
        return document.tobytes()


class UploadLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        modules = {}
        for name in ('embeddings', 'generation', 'sentence_transformers'):
            modules[name] = ModuleType(name)
        modules['embeddings'].create_embedding = lambda text: [1.0]+[0.0]*383
        modules['embeddings'].create_embeddings = lambda texts, check=lambda: None, progress=lambda d, t: None: [[1.0]+[0.0]*383 for _ in texts]
        modules['generation'].generate_answer = lambda **kwargs: {'answer':'synthetic', 'source_ids':[]}
        modules['generation'].AnswerUnavailable = type('AnswerUnavailable', (RuntimeError,), {})
        modules['sentence_transformers'].CrossEncoder = lambda *args, **kwargs: None
        cls.modules = patch.dict(sys.modules, modules); cls.modules.start()
        cls.env = patch.dict(os.environ, {'DOCLENS_SESSION_SECRET':'synthetic-limits-key'});cls.env.start()
        # Avoid a network constructor during import; every test installs its own
        # real temporary Qdrant collection below.
        with patch('qdrant_client.QdrantClient'):
            cls.main = importlib.import_module('main')
            cls.storage = importlib.import_module('vector_store')
        cls.uploads = importlib.import_module('upload_processing')
        cls.publication = importlib.import_module('document_publication')
        cls.database = importlib.import_module('database')
        cls.files = importlib.import_module('object_store')
        cls.worker = importlib.import_module('worker')

    @classmethod
    def tearDownClass(cls):
        cls.env.stop();cls.modules.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.storage.client = QdrantClient(path=self.temp.name, force_disable_check_same_thread=True)
        self.database.use_engine(create_engine(f'sqlite:///{self.temp.name}/queue.db'))
        self.files.use_store(self.files.LocalStore(Path(self.temp.name) / 'files'))
        self.addCleanup(lambda: self.database.engine().dispose())
        self.api = TestClient(self.main.app);self.api.__enter__()
        self.headers = {'X-DocLens-Internal-Key':'synthetic-limits-key', 'X-DocLens-User':OWNER}
        self.data = pdf()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.storage.client.close)
        self.addCleanup(lambda:self.api.__exit__(None,None,None))

    def test_hybrid_search_uses_one_revision_when_publication_races_dense_and_bm25(self):
        from types import SimpleNamespace
        vector = [1.0] + [0.0] * 383
        for scoped in (True, False):
            with self.subTest(scoped=scoped):
                # Isolate global searches from earlier subtests too.
                if self.storage.client.collection_exists(self.storage.COLLECTION_NAME):
                    self.storage.client.delete_collection(self.storage.COLLECTION_NAME)
                if self.storage.client.collection_exists(self.publication.CATALOG):
                    self.storage.client.delete_collection(self.publication.CATALOG)
                old = self.old()
                original_query = self.storage.client.query_points
                parts = [
                    {'text': text, 'metadata': {'document_name': 'existing.pdf',
                        'page_number': 1, 'chunk_id': f'p1-c{i}'}}
                    for i, text in enumerate(('needle replacement evidence', 'unrelated wording', 'different terms'))
                ]
                def publish_after_dense(*args, **kwargs):
                    result = original_query(*args, **kwargs)
                    self.storage.replace_document('existing.pdf', parts, [vector] * 3, owner=OWNER)
                    return result
                # Exercise real dense search, BM25, fusion and publication;
                # only reranker scores are controlled (no model download).
                reranker = SimpleNamespace(predict=lambda pairs: [1.0] * len(pairs))
                with patch.object(self.storage.client, 'query_points', side_effect=publish_after_dense), \
                     patch.object(self.storage, 'get_reranker', return_value=reranker), \
                     patch.object(sys.modules['embeddings'], 'inference_lock', threading.RLock(), create=True):
                    results = self.storage.hybrid_search('needle', vector, limit=10,
                        document_name='existing.pdf' if scoped else None, owner=OWNER)
                self.assertEqual({str(p.id) for p in results}, old)
                current = {str(p.id) for p in self.visible()}
                self.assertEqual(len(current), 3)
                self.assertFalse(current & old)
                with patch.object(self.storage, 'get_reranker', return_value=reranker), \
                     patch.object(sys.modules['embeddings'], 'inference_lock', threading.RLock(), create=True):
                    subsequent = self.storage.hybrid_search('needle', vector, limit=10,
                        document_name='existing.pdf' if scoped else None, owner=OWNER)
                self.assertEqual({str(p.id) for p in subsequent}, current)

    def post(self, data=None, name='existing.pdf'):
        return self.api.post('/documents/process',headers=self.headers,
            files={'file':(name, self.data if data is None else data,'application/pdf')})

    def upload(self, data=None, name='existing.pdf'):
        """Upload, let the worker process it, and return the final document row."""
        response = self.post(data, name)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()['status'], 'queued')
        self.assertTrue(self.worker.run_once())
        return self.database.get_document(OWNER, response.json()['id'])

    def visible(self, name='existing.pdf'):
        return self.storage.client.scroll(self.storage.COLLECTION_NAME,
            scroll_filter=self.publication.visible_filter(self.storage.client,OWNER,name),limit=1000,with_vectors=False)[0]

    def old(self, legacy=False):
        chunk={'text':'Original synthetic evidence', 'metadata':{'document_name':'existing.pdf','page_number':1,'chunk_id':'p1-c1'}}
        vector=[1.0]+[0.0]*383
        chunks=[chunk]+[{'text':'Secondary unrelated wording', 'metadata':{**chunk['metadata'],'chunk_id':f'p1-c{i}'}} for i in (2,3)]
        if legacy:
            self.storage.create_collection()
            self.storage.client.upsert(self.storage.COLLECTION_NAME,points=[PointStruct(id=str(uuid4()),vector=vector,payload={'text':part['text'],**part['metadata']}) for part in chunks],wait=True)
        else:self.storage.replace_document('existing.pdf',chunks,[vector]*len(chunks),owner=OWNER)
        return {str(p.id) for p in self.visible()}

    def test_unowned_legacy_points_are_never_visible(self):
        # Points written before per-user ownership have no owner: hidden from everyone.
        self.old(legacy=True)
        self.assertEqual(self.visible(), [])
        self.assertEqual(self.storage.list_documents(OWNER), [])
        self.assertEqual(self.storage.search_chunks([1.0]+[0.0]*383, 10, owner=OWNER), [])

    def test_api_stays_responsive_and_accepts_uploads_while_worker_embeds(self):
        started=threading.Event();release=threading.Event()
        def busy(texts,check,progress=lambda d,t:None):
            started.set();release.wait(5);check();return [[1.0]+[0.0]*383 for _ in texts]
        first=self.post()
        self.assertEqual(first.status_code,202)
        with patch('embeddings.create_embeddings',side_effect=busy), ThreadPoolExecutor() as pool:
            future=pool.submit(self.worker.run_once)
            try:
                self.assertTrue(started.wait(2))
                for path in ('/','/metrics','/documents'):
                    begin=time.monotonic()
                    response=pool.submit(self.api.get,path,headers=self.headers).result(timeout=.75)
                    self.assertEqual(response.status_code,200)
                    self.assertLess(time.monotonic()-begin,.75)
                status=self.api.get('/documents/'+first.json()['id'],headers=self.headers).json()
                self.assertEqual((status['status'],status['stage'],status['progress']),('processing','embedding',20))
                # The same document cannot be queued twice; a different one can.
                self.assertEqual(self.post().status_code,409)
                self.assertEqual(self.post(name='another.pdf').status_code,202)
            finally:release.set()
            self.assertTrue(future.result(timeout=5))
        self.assertEqual(self.database.get_document(OWNER,first.json()['id'])['status'],'ready')
        self.assertTrue(self.worker.run_once())
        self.assertFalse(self.worker.run_once())
        names={d['name']:d['status'] for d in self.api.get('/documents',headers=self.headers).json()['documents']}
        self.assertEqual(names,{'existing.pdf':'ready','another.pdf':'ready'})

    def test_progress_is_reported_through_each_stage(self):
        stages=[]
        original=self.database.report_progress
        def record(document_id,stage,progress):
            stages.append((stage,progress));original(document_id,stage,progress)
        with patch.object(self.database,'report_progress',side_effect=record):
            done=self.upload(pdf(3))
        self.assertEqual(done['status'],'ready');self.assertEqual(done['progress'],100)
        self.assertEqual((done['page_count'],done['chunk_count']),(3,3))
        self.assertEqual([stage for stage,_ in stages],['reading pages','embedding','indexing'])

    def test_limits_and_scans_fail_the_job_and_leave_old_revision_unchanged(self):
        old=self.old()
        cases=[('MAX_PAGES',1,pdf(2),'pages'),('MAX_TEXT',5,pdf(),'more text'),
               ('MAX_PAGE_TEXT',5,pdf(),'more text'),('MAX_CHUNKS',1,pdf(2),'more text')]
        for limit,value,data,message in cases:
            with self.subTest(limit=limit),patch.object(self.uploads,limit,value):
                done=self.upload(data)
                self.assertEqual(done['status'],'failed');self.assertIn(message,done['error'])
                self.assertEqual({str(p.id) for p in self.visible()},old)
        self.assertIn('OCR',self.upload(pdf(text=''))['error'])
        self.assertEqual(self.post(b'broken PDF').status_code,400)
        self.assertEqual(self.upload(b'%PDF-broken')['error'],'Could not read this PDF.')
        self.assertEqual({str(p.id) for p in self.visible()},old)

    def test_embedding_failure_preserves_existing_points_and_hides_exception_text(self):
        old=self.old()
        with patch('embeddings.create_embeddings',side_effect=RuntimeError('sensitive-value-must-not-appear')):
            with self.assertLogs('doclens',level='WARNING') as logs:done=self.upload()
        self.assertEqual(done['status'],'failed')
        self.assertNotIn('sensitive-value',str(done)+' '.join(logs.output))
        self.assertIn('RuntimeError',' '.join(logs.output))
        self.assertEqual({str(p.id) for p in self.visible()},old)
        # A failed document can be uploaded again.
        self.assertEqual(self.upload()['status'],'ready')

    def test_processing_time_limit_fails_job_and_never_publishes(self):
        old=self.old()
        def slow(texts,check,progress=lambda d,t:None):
            time.sleep(.2);check();return [[1.0]+[0.0]*383 for _ in texts]
        with patch.object(self.uploads,'PROCESSING_SECONDS',.1),patch('embeddings.create_embeddings',side_effect=slow):
            done=self.upload()
        self.assertEqual(done['status'],'failed');self.assertIn('longer than',done['error'])
        self.assertEqual({str(p.id) for p in self.visible()},old)

    def test_worker_that_died_mid_job_is_retried_then_given_up(self):
        from datetime import timedelta
        queued=self.post().json()
        self.assertIsNotNone(self.database.claim_next())  # a worker claims it, then "dies"
        self.assertIsNone(self.database.claim_next())     # not stale yet
        for attempt in (2,3):
            self.assertIsNotNone(self.database.claim_next(stale_after=timedelta(0)))
        self.assertIsNone(self.database.claim_next(stale_after=timedelta(0)))
        done=self.database.get_document(OWNER,queued['id'])
        self.assertEqual(done['status'],'failed');self.assertIn('repeatedly',done['error'])

    def test_storage_failure_marks_document_failed(self):
        class Broken:
            def put(self,key,fileobj):raise ConnectionError('synthetic storage outage')
        with patch.object(self.files,'_store',Broken()):
            response=self.post()
        self.assertEqual(response.status_code,503)
        [document]=self.database.list_documents(OWNER)
        self.assertEqual(document['status'],'failed')
        self.assertEqual(self.upload()['status'],'ready')

    def test_partial_batch_and_pointer_failure_preserve_all_read_paths(self):
        old=self.old()
        chunks=[{'text':'Replacement hidden wording', 'metadata':{'document_name':'existing.pdf','page_number':2,'chunk_id':f'p2-c{i}'}} for i in range(205)]
        vectors=[[1.0]+[0.0]*383 for _ in chunks]
        upsert=self.storage.client.upsert;count=0
        def fail_second(collection_name,*args,**kwargs):
            nonlocal count
            if collection_name==self.storage.COLLECTION_NAME:
                count+=1
                if count==2:raise ConnectionError('synthetic batch outage')
            return upsert(collection_name,*args,**kwargs)
        with patch.object(self.storage.client,'upsert',side_effect=fail_second):
            with self.assertRaises(ConnectionError):self.storage.replace_document('existing.pdf',chunks,vectors,owner=OWNER)
        self.assertEqual({str(p.id) for p in self.visible()},old)
        self.assertEqual({str(p.id) for p in self.storage.search_chunks(vectors[0],10,'existing.pdf',owner=OWNER)},old)
        self.assertEqual({str(p.id) for p in self.storage.search_chunks_bm25('Original',10,'existing.pdf',owner=OWNER)},{str(p.id) for p in self.visible() if 'Original' in p.payload['text']})
        self.assertEqual(self.storage.list_documents(OWNER),[{'name':'existing.pdf','status':'Ready','chunks':len(old)}])
        def fail_pointer(collection_name,*args,**kwargs):
            if collection_name==self.publication.CATALOG:raise ConnectionError('synthetic pointer outage')
            return upsert(collection_name,*args,**kwargs)
        with patch.object(self.storage.client,'upsert',side_effect=fail_pointer):
            with self.assertRaises(ConnectionError):self.storage.replace_document('existing.pdf',chunks[:1],vectors[:1],owner=OWNER)
        self.assertEqual({str(p.id) for p in self.visible()},old)
        self.storage.replace_document('existing.pdf',chunks[:1],vectors[:1],owner=OWNER)
        self.assertEqual(len(self.visible()),1)
        self.assertTrue(all(p.payload['text']=='Replacement hidden wording' for p in self.visible()))
        raw=self.storage.client.retrieve(self.storage.COLLECTION_NAME,ids=list(old),with_payload=True)
        self.assertEqual(len(raw),len(old))

    def test_catalog_survives_reopen_and_existing_citation_metadata_is_preserved(self):
        old=self.old()
        self.storage.client.close()
        self.storage.client=QdrantClient(path=self.temp.name,force_disable_check_same_thread=True)
        self.assertEqual({str(p.id) for p in self.visible()},old)
        self.assertEqual({p.payload['chunk_id'] for p in self.visible()},{'p1-c1','p1-c2','p1-c3'})
        self.addCleanup(self.storage.client.close)

    def test_staging_cancellation_keeps_old_publication(self):
        old=self.old();calls=0
        def check():
            nonlocal calls
            calls+=1
            if calls>=3:raise TimeoutError('synthetic cancellation')
        chunks=[{'text':'hidden', 'metadata':{'document_name':'existing.pdf','page_number':2,'chunk_id':f'p2-c{i}'}} for i in range(205)]
        with self.assertRaises(TimeoutError):self.storage.replace_document('existing.pdf',chunks,[[1.0]+[0.0]*383 for _ in chunks],check=check,owner=OWNER)
        self.assertEqual({str(p.id) for p in self.visible()},old)

    def test_auth_declared_size_chunked_size_and_body_deadline_before_parsing(self):
        async def run(headers, messages):
            reads=0;sent=[]
            async def receive():
                nonlocal reads
                reads+=1
                if messages:
                    return messages.pop(0)
                await asyncio.sleep(1)
                return {'type':'http.disconnect'}
            async def send(message):sent.append(message)
            scope={'type':'http','method':'POST','path':'/documents/process','headers':headers}
            async def downstream(*args):raise AssertionError('Oversized/unauthorized body reached parser')
            await self.uploads.UploadGate(downstream)(scope,receive,send)
            return sent[0]['status'],reads
        status,reads=asyncio.run(run([],[]));self.assertEqual((status,reads),(401,0))
        status,reads=asyncio.run(run([(b'x-doclens-internal-key',b'synthetic-limits-key')],[]));self.assertEqual((status,reads),(400,0))
        auth=[(b'x-doclens-internal-key',b'synthetic-limits-key'),(b'x-doclens-user',OWNER.encode())]
        status,reads=asyncio.run(run(auth+[(b'content-length',b'999999999')],[]));self.assertEqual((status,reads),(413,0))
        with patch.object(self.uploads,'MAX_BODY_BYTES',1024):
            status,reads=asyncio.run(run(auth,[{'type':'http.request','body':b'x'*1025,'more_body':True}]))
            self.assertEqual((status,reads),(413,1))
        with patch.object(self.uploads,'BODY_SECONDS',.01):
            status,reads=asyncio.run(run(auth,[]));self.assertEqual(status,408)
        self.assertEqual(self.upload()['status'],'ready')

    def test_openapi_preserves_multipart_upload_and_required_auth_header(self):
        schema=self.api.get('/openapi.json').json()
        for path in ('/documents/process',):
            operation=schema['paths'][path]['post']
            body=operation['requestBody']['content']['multipart/form-data']['schema']
            self.assertEqual(body['properties']['file']['format'],'binary')
            self.assertEqual(body['required'],['file'])
            self.assertTrue(any(p['in']=='header' and p['name']=='X-DocLens-Internal-Key' and p['required'] for p in operation['parameters']))

    def test_exact_file_byte_limit_and_one_byte_over_preserve_index(self):
        with patch.object(self.uploads,'MAX_FILE_BYTES',len(self.data)):
            self.assertEqual(self.upload()['status'],'ready')
            old={str(p.id) for p in self.visible()}
            self.assertEqual(self.post(self.data+b' ').status_code,413)
            self.assertEqual({str(p.id) for p in self.visible()},old)

    def test_lost_publication_acknowledgement_retains_old_and_only_complete_new_revision(self):
        old=self.old()
        chunks=[{'text':'Complete new evidence', 'metadata':{'document_name':'existing.pdf','page_number':2,'chunk_id':f'p2-c{i}'}} for i in (1,2)]
        original=self.storage.client.upsert
        def lose_ack(collection,*args,**kwargs):
            result=original(collection,*args,**kwargs)
            if collection==self.publication.CATALOG:raise ConnectionError('synthetic acknowledgement loss after commit')
            return result
        with patch.object(self.storage.client,'upsert',side_effect=lose_ack):
            with self.assertRaises(ConnectionError):self.storage.replace_document('existing.pdf',chunks,[[1.0]+[0.0]*383]*2,owner=OWNER)
        self.assertEqual(len(self.visible()),2)
        self.assertTrue(all(p.payload['text']=='Complete new evidence' for p in self.visible()))
        self.assertEqual(len(self.storage.client.retrieve(self.storage.COLLECTION_NAME,ids=list(old))),len(old))

    def test_disconnect_during_transfer_stores_and_queues_nothing(self):
        import requests
        prepared=requests.Request('POST','http://testserver/documents/process',headers=self.headers,
            files={'file':('existing.pdf',self.data,'application/pdf')}).prepare()
        async def run():
            sent=[];messages=[{'type':'http.request','body':prepared.body[:100],'more_body':True},
                               {'type':'http.disconnect'}]
            async def receive():return messages.pop(0)
            async def send(message):sent.append(message)
            scope={'type':'http','http_version':'1.1','method':'POST','scheme':'http',
                'path':'/documents/process','raw_path':b'/documents/process','query_string':b'',
                'root_path':'','server':('testserver',80),'client':('127.0.0.1',1),
                'headers':[(k.lower().encode(),v.encode()) for k,v in prepared.headers.items()]}
            await self.main.app(scope,receive,send)
            return sent
        self.assertEqual(asyncio.run(run()),[])
        self.assertEqual(self.database.list_documents(OWNER),[])
        self.assertFalse(self.worker.run_once())
        # The upload slot was given back.
        self.assertEqual(self.upload()['status'],'ready')

if __name__=='__main__':unittest.main(verbosity=2)
