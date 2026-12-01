"""The MinIO/S3 store and the local-folder store behave the same way.

S3 is simulated with moto (pip install moto); no real bucket is touched.
"""
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import object_store

try:
    from moto import mock_aws
except ImportError:  # pragma: no cover
    mock_aws = None


class StoreContract:
    def test_put_get_replace_delete(self):
        store = self.make()
        store.put('user-a/doc.pdf', io.BytesIO(b'%PDF-one'))
        self.assertEqual(store.get('user-a/doc.pdf'), b'%PDF-one')
        store.put('user-a/doc.pdf', io.BytesIO(b'%PDF-two'))
        self.assertEqual(store.get('user-a/doc.pdf'), b'%PDF-two')
        store.delete('user-a/doc.pdf')
        with self.assertRaises(Exception):
            store.get('user-a/doc.pdf')
        store.delete('user-a/doc.pdf')  # deleting twice is fine


class LocalStoreTest(StoreContract, unittest.TestCase):
    def make(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return object_store.LocalStore(folder.name)

    def test_keys_cannot_escape_the_folder(self):
        with self.assertRaises(ValueError):
            self.make().put('../outside.pdf', io.BytesIO(b'x'))


@unittest.skipIf(mock_aws is None, 'moto is not installed')
class S3StoreTest(StoreContract, unittest.TestCase):
    def make(self):
        mock = mock_aws()
        mock.start()
        self.addCleanup(mock.stop)
        return object_store.S3Store('doclens-test', access_key='synthetic', secret_key='synthetic')


if __name__ == '__main__':
    unittest.main(verbosity=2)
