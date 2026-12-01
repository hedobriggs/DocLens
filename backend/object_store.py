"""Where uploaded PDFs are kept: MinIO/S3 in production, a local folder for tests.

Set S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY to use
MinIO (or AWS S3 when S3_ENDPOINT_URL is empty and S3_BUCKET is set). Otherwise
files go under DOCLENS_FILES_DIR. Keys always start with the owner's user ID.
"""
import os
from pathlib import Path
import shutil


class LocalStore:
    def __init__(self, root):
        self.root = Path(root)

    def _path(self, key):
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError('Invalid object key')
        return path

    def put(self, key, fileobj):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.partial')
        with open(temporary, 'wb') as target:
            shutil.copyfileobj(fileobj, target, 1024 * 1024)
        temporary.replace(path)

    def get(self, key):
        return self._path(key).read_bytes()

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)


class S3Store:
    def __init__(self, bucket, endpoint_url=None, access_key=None, secret_key=None, region=None):
        import boto3
        from botocore.config import Config
        self.bucket = bucket
        self.client = boto3.client(
            's3', endpoint_url=endpoint_url or None, aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None, region_name=region or 'us-east-1',
            config=Config(retries={'max_attempts': 3, 'mode': 'standard'},
                          connect_timeout=5, read_timeout=60,
                          s3={'addressing_style': 'path'}))
        self._bucket_ready = False

    def _ensure_bucket(self):
        if self._bucket_ready:
            return
        from botocore.exceptions import ClientError
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)
        self._bucket_ready = True

    def put(self, key, fileobj):
        self._ensure_bucket()
        self.client.upload_fileobj(fileobj, self.bucket, key)

    def get(self, key):
        return self.client.get_object(Bucket=self.bucket, Key=key)['Body'].read()

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=key)


_store = None


def store():
    global _store
    if _store is None:
        bucket = os.getenv('S3_BUCKET')
        if bucket:
            _store = S3Store(bucket, os.getenv('S3_ENDPOINT_URL'), os.getenv('S3_ACCESS_KEY_ID'),
                             os.getenv('S3_SECRET_ACCESS_KEY'), os.getenv('S3_REGION'))
        else:
            _store = LocalStore(os.getenv('DOCLENS_FILES_DIR', '/data/files'))
    return _store


def use_store(new_store):
    """Point the module at another store (tests)."""
    global _store
    _store = new_store
