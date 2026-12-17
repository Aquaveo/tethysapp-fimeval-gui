import io
import os
import tempfile
import unittest
from contextlib import contextmanager

import boto3
from moto import mock_aws


@contextmanager
def _no_region_env():
    """Drop ambient AWS region env vars, mimicking the real app process where no
    region is set — the condition under which botocore falls back to SigV2."""
    saved = {k: os.environ.pop(k) for k in ('AWS_DEFAULT_REGION', 'AWS_REGION') if k in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)

os.environ.setdefault('AWS_ACCESS_KEY_ID', 'test')
os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'test')
os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')

BUCKET = 'fimeval-test'


def _make_storage():
    from tethysapp.fimeval_gui.storage import S3Storage
    return S3Storage(endpoint_url=None, access_key='test', secret_key='test', bucket=BUCKET)


def _make_bucket():
    boto3.client('s3', region_name='us-east-1').create_bucket(Bucket=BUCKET)


class TestUpload(unittest.TestCase):
    @mock_aws
    def test_upload_bytes_returns_key(self):
        _make_bucket()
        storage = _make_storage()
        key = storage.upload_bytes(b'fake tiff', 'uploads/1/abc/benchmark.tif')
        self.assertEqual(key, 'uploads/1/abc/benchmark.tif')

    @mock_aws
    def test_upload_bytes_stores_data(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'fake tiff', 'uploads/1/abc/benchmark.tif')
        obj = boto3.client('s3', region_name='us-east-1').get_object(
            Bucket=BUCKET, Key='uploads/1/abc/benchmark.tif'
        )
        self.assertEqual(obj['Body'].read(), b'fake tiff')

    @mock_aws
    def test_upload_fileobj(self):
        _make_bucket()
        storage = _make_storage()
        key = storage.upload_fileobj(io.BytesIO(b'tiff data'), 'uploads/1/abc/candidate_0.tif')
        self.assertEqual(key, 'uploads/1/abc/candidate_0.tif')
        obj = boto3.client('s3', region_name='us-east-1').get_object(
            Bucket=BUCKET, Key='uploads/1/abc/candidate_0.tif'
        )
        self.assertEqual(obj['Body'].read(), b'tiff data')


class TestList(unittest.TestCase):
    @mock_aws
    def test_list_prefix_returns_matching_keys(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'a', 'uploads/1/abc/benchmark.tif')
        storage.upload_bytes(b'b', 'uploads/1/abc/candidate_0.tif')
        storage.upload_bytes(b'c', 'uploads/2/xyz/benchmark.tif')

        keys = storage.list_prefix('uploads/1/abc/')
        self.assertCountEqual(keys, [
            'uploads/1/abc/benchmark.tif',
            'uploads/1/abc/candidate_0.tif',
        ])

    @mock_aws
    def test_list_prefix_empty(self):
        _make_bucket()
        self.assertEqual(_make_storage().list_prefix('uploads/99/nope/'), [])

    @mock_aws
    def test_list_prefix_with_sizes_returns_key_size_pairs(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'abc', 'uploads/1/abc/benchmark.tif')  # 3 bytes
        storage.upload_bytes(b'', 'uploads/1/abc/candidate_0.tif')   # 0 bytes
        pairs = dict(storage.list_prefix_with_sizes('uploads/1/abc/'))
        self.assertEqual(pairs['uploads/1/abc/benchmark.tif'], 3)
        self.assertEqual(pairs['uploads/1/abc/candidate_0.tif'], 0)

    @mock_aws
    def test_list_prefix_with_sizes_empty(self):
        _make_bucket()
        self.assertEqual(_make_storage().list_prefix_with_sizes('uploads/99/nope/'), [])


class TestDeleteKeys(unittest.TestCase):
    """BE48: run deletion purges a run's objects."""

    @mock_aws
    def test_deletes_only_the_given_keys(self):
        _make_bucket()
        storage = _make_storage()
        for k in ('outputs/1/u/r1/a.csv', 'outputs/1/u/r1/_SUCCESS', 'outputs/1/u/r2/a.csv'):
            storage.upload_bytes(b'x', k)
        storage.delete_keys(['outputs/1/u/r1/a.csv', 'outputs/1/u/r1/_SUCCESS'])
        self.assertEqual(storage.list_prefix('outputs/'), ['outputs/1/u/r2/a.csv'])

    @mock_aws
    def test_batches_more_than_1000_keys(self):
        _make_bucket()
        storage = _make_storage()
        keys = [f'outputs/1/u/r1/{i:04d}' for i in range(1001)]
        for k in keys:
            storage.upload_bytes(b'', k)
        storage.delete_keys(keys)
        self.assertEqual(storage.list_prefix('outputs/'), [])

    @mock_aws
    def test_empty_list_is_a_no_op(self):
        _make_bucket()
        _make_storage().delete_keys([])

    def test_per_key_errors_raise(self):
        from unittest.mock import MagicMock
        from tethysapp.fimeval_gui.storage import StorageDeleteError
        storage = _make_storage()
        storage._client = MagicMock()
        storage._client.delete_objects.return_value = {
            'Errors': [{'Key': 'outputs/1/u/r1/a.csv', 'Code': 'AccessDenied'}],
        }
        with self.assertRaises(StorageDeleteError) as ctx:
            storage.delete_keys(['outputs/1/u/r1/a.csv'])
        self.assertIn('outputs/1/u/r1/a.csv', str(ctx.exception))


class TestKeyExists(unittest.TestCase):
    @mock_aws
    def test_existing_key_returns_true(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'data', 'uploads/1/abc/benchmark.tif')
        self.assertTrue(storage.key_exists('uploads/1/abc/benchmark.tif'))

    @mock_aws
    def test_missing_key_returns_false(self):
        _make_bucket()
        self.assertFalse(_make_storage().key_exists('uploads/1/abc/nope.tif'))


class TestDownload(unittest.TestCase):
    @mock_aws
    def test_download_to_path(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'hello', 'uploads/1/abc/benchmark.tif')

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, 'benchmark.tif')
            storage.download_to_path('uploads/1/abc/benchmark.tif', dest)
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'hello')


class TestPresignedUrl(unittest.TestCase):
    @mock_aws
    def test_presigned_url_is_string_containing_key(self):
        _make_bucket()
        storage = _make_storage()
        storage.upload_bytes(b'data', 'outputs/1/abc/EvaluationMetrics.csv')
        url = storage.presigned_url('outputs/1/abc/EvaluationMetrics.csv')
        self.assertIsInstance(url, str)
        self.assertIn('EvaluationMetrics.csv', url)


class TestPresignedPutUrl(unittest.TestCase):
    @mock_aws
    def test_presigned_put_url_is_string_containing_key(self):
        _make_bucket()
        url = _make_storage().presigned_put_url('uploads/1/abc/benchmark.tif')
        self.assertIsInstance(url, str)
        self.assertIn('uploads/1/abc/benchmark.tif', url)

    @mock_aws
    def test_presigned_put_url_uses_public_endpoint_when_set(self):
        from tethysapp.fimeval_gui.storage import S3Storage
        _make_bucket()
        storage = S3Storage(
            endpoint_url='http://internal-minio:9000',
            access_key='test', secret_key='test', bucket=BUCKET,
            public_endpoint_url='http://minio.example.org:9000',
        )
        url = storage.presigned_put_url('uploads/1/abc/benchmark.tif')
        self.assertIn('minio.example.org:9000', url)
        self.assertNotIn('internal-minio', url)

    @mock_aws
    def test_presigned_get_url_uses_public_endpoint_when_set(self):
        from tethysapp.fimeval_gui.storage import S3Storage
        _make_bucket()
        storage = S3Storage(
            endpoint_url='http://internal-minio:9000',
            access_key='test', secret_key='test', bucket=BUCKET,
            public_endpoint_url='http://minio.example.org:9000',
        )
        url = storage.presigned_url('outputs/1/abc/EvaluationMetrics.csv')
        self.assertIn('minio.example.org:9000', url)


class TestPresignSignatureVersion(unittest.TestCase):
    def test_presigned_put_url_is_sigv4_even_without_ambient_region(self):
        # Regression: with no ambient region (the real app process), botocore
        # defaulted to SigV2, which folds Content-Type into the signature. A
        # browser PUT always sends Content-Type, so the signature never matched
        # -> 403. The presign client must be pinned to SigV4 regardless of env.
        from tethysapp.fimeval_gui.storage import S3Storage
        with _no_region_env():
            storage = S3Storage(
                endpoint_url='http://localhost:9000',
                access_key='k', secret_key='s', bucket='b',
            )
            url = storage.presigned_put_url('uploads/1/abc/benchmark.tif')
        self.assertIn('X-Amz-Algorithm=AWS4-HMAC-SHA256', url)
        self.assertNotIn('AWSAccessKeyId', url)
