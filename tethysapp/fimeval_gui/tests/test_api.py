import io
import json
import os
import uuid
import zipfile
from unittest.mock import MagicMock, patch

import boto3
from botocore.exceptions import ClientError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from moto import mock_aws
from tethys_sdk.testing import TethysTestCase

os.environ.setdefault('AWS_ACCESS_KEY_ID', 'test')
os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'test')
os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')

BUCKET = 'fimeval-test'


def _app_settings_side_effect(name):
    return {
        'minio_endpoint_url': None,
        's3_public_endpoint_url': None,
        'minio_access_key': 'test',
        'minio_secret_key': 'test',
        's3_bucket': BUCKET,
    }[name]


class TestUploadEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.mock_s3 = mock_aws()
        self.mock_s3.start()
        boto3.client('s3', region_name='us-east-1').create_bucket(Bucket=BUCKET)

        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        self.mock_app.get_custom_setting.side_effect = _app_settings_side_effect

        self.user = self.create_test_user(username='alice', password='pw', email='a@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.app_patcher.stop()
        self.mock_s3.stop()
        super().tearDown()

    def test_upload_returns_upload_id_and_keys(self):
        benchmark = SimpleUploadedFile('benchmark_2024.tif', b'bench data', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate_A.tif', b'cand data', content_type='image/tiff')

        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate]},
        )
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertIn('upload_id', body)
        uuid.UUID(body['upload_id'])  # raises ValueError if not a valid UUID
        self.assertIn('benchmark_key', body)
        self.assertIn('candidate_keys', body)
        self.assertEqual(len(body['candidate_keys']), 1)
        self.assertIn('benchmark.tif', body['benchmark_key'])

    def test_upload_stores_boundary_bundle(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        shp = SimpleUploadedFile('aoi.shp', b'shp', content_type='application/octet-stream')
        shx = SimpleUploadedFile('aoi.shx', b'shx', content_type='application/octet-stream')
        dbf = SimpleUploadedFile('aoi.dbf', b'dbf', content_type='application/octet-stream')
        prj = SimpleUploadedFile('aoi.prj', b'prj', content_type='application/octet-stream')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate], 'boundary': [shp, shx, dbf, prj]},
        )
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(len(body['boundary_keys']), 4)
        upload_id = body['upload_id']
        user_id = str(self.user.id)
        s3 = boto3.client('s3', region_name='us-east-1')
        obj = s3.get_object(
            Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/boundary/aoi.shp'
        )
        self.assertEqual(obj['Body'].read(), b'shp')

    def test_upload_no_boundary_returns_empty_list(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['boundary_keys'], [])

    def test_upload_boundary_rejects_unsupported_ext(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        bad = SimpleUploadedFile('aoi.txt', b'x', content_type='text/plain')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate], 'boundary': [bad]},
        )
        self.assertEqual(response.status_code, 400)

    def test_upload_boundary_requires_shp(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        shx = SimpleUploadedFile('aoi.shx', b'x', content_type='application/octet-stream')
        dbf = SimpleUploadedFile('aoi.dbf', b'x', content_type='application/octet-stream')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate], 'boundary': [shx, dbf]},
        )
        self.assertEqual(response.status_code, 400)

    def test_upload_boundary_incomplete_bundle_names_missing_parts(self):
        # BE49: a lone .shp (Dipsikha's case) is rejected here, not on the worker.
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        shp = SimpleUploadedFile('aoi.shp', b'x', content_type='application/octet-stream')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate], 'boundary': [shp]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content)['error'],
            'shapefile bundle incomplete — missing .shx, .dbf, .prj',
        )

    def test_upload_rejects_non_raster_benchmark(self):
        benchmark = SimpleUploadedFile('benchmark.png', b'data', content_type='image/png')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate]},
        )
        self.assertEqual(response.status_code, 400)

    def test_upload_rejects_too_many_candidates(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidates = [
            SimpleUploadedFile(f'c{i}.tif', b'c', content_type='image/tiff') for i in range(11)
        ]
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': candidates},
        )
        self.assertEqual(response.status_code, 400)

    def test_validate_upload_rules(self):
        from types import SimpleNamespace
        from tethysapp.fimeval_gui.controllers import (
            _validate_upload, RASTER_EXT, MAX_UPLOAD_BYTES,
        )
        self.assertIsNone(_validate_upload(SimpleNamespace(name='ok.tif', size=100), RASTER_EXT))
        self.assertIsNotNone(_validate_upload(SimpleNamespace(name='x.png', size=100), RASTER_EXT))
        self.assertIsNotNone(_validate_upload(SimpleNamespace(name='empty.tif', size=0), RASTER_EXT))
        self.assertIsNotNone(
            _validate_upload(SimpleNamespace(name='big.tif', size=MAX_UPLOAD_BYTES + 1), RASTER_EXT)
        )

    def test_default_upload_cap_is_2gb(self):
        # BE38: the team set a 2 GB per-file ceiling (env-overridable).
        from tethysapp.fimeval_gui.controllers import MAX_UPLOAD_BYTES
        self.assertEqual(MAX_UPLOAD_BYTES, 2 * 1024 * 1024 * 1024)

    def test_upload_stores_benchmark_in_s3(self):
        benchmark = SimpleUploadedFile('benchmark_2024.tif', b'bench data', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate_A.tif', b'cand data', content_type='image/tiff')

        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate]},
        )
        body = json.loads(response.content)
        upload_id = body['upload_id']
        user_id = str(self.user.id)

        s3 = boto3.client('s3', region_name='us-east-1')
        obj = s3.get_object(
            Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/benchmark.tif'
        )
        self.assertEqual(obj['Body'].read(), b'bench data')

    def test_upload_stores_candidate_in_s3(self):
        benchmark = SimpleUploadedFile('benchmark_2024.tif', b'bench data', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate_A.tif', b'cand data', content_type='image/tiff')

        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': [candidate]},
        )
        body = json.loads(response.content)
        upload_id = body['upload_id']
        user_id = str(self.user.id)

        s3 = boto3.client('s3', region_name='us-east-1')
        obj = s3.get_object(
            Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/candidate_0.tif'
        )
        self.assertEqual(obj['Body'].read(), b'cand data')

    def test_upload_requires_login(self):
        client = self.get_test_client()  # not logged in
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        response = client.post('/apps/fimeval-gui/api/upload/', {'benchmark': benchmark})
        self.assertIn(response.status_code, [302, 403])

    def test_upload_missing_benchmark_returns_400(self):
        candidate = SimpleUploadedFile('candidate_A.tif', b'c', content_type='image/tiff')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'candidates': [candidate]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', json.loads(response.content))

    def test_upload_missing_candidates_returns_400(self):
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', json.loads(response.content))

    def test_wrong_method_returns_405(self):
        response = self.client.get('/apps/fimeval-gui/api/upload/')
        self.assertEqual(response.status_code, 405)

    def test_upload_multiple_candidates(self):
        benchmark = SimpleUploadedFile('benchmark_2024.tif', b'bench data', content_type='image/tiff')
        candidates = [
            SimpleUploadedFile('cand_A.tif', b'cand A', content_type='image/tiff'),
            SimpleUploadedFile('cand_B.tif', b'cand B', content_type='image/tiff'),
            SimpleUploadedFile('cand_C.tif', b'cand C', content_type='image/tiff'),
        ]
        response = self.client.post(
            '/apps/fimeval-gui/api/upload/',
            {'benchmark': benchmark, 'candidates': candidates},
        )
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(len(body['candidate_keys']), 3)

        s3 = boto3.client('s3', region_name='us-east-1')
        user_id = str(self.user.id)
        upload_id = body['upload_id']
        for i, expected in enumerate([b'cand A', b'cand B', b'cand C']):
            obj = s3.get_object(
                Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/candidate_{i}.tif'
            )
            self.assertEqual(obj['Body'].read(), expected)

    def test_s3_failure_returns_503(self):
        mock_storage = MagicMock()
        mock_storage.upload_fileobj.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'Slow Down'}}, 'PutObject'
        )
        benchmark = SimpleUploadedFile('benchmark.tif', b'b', content_type='image/tiff')
        candidate = SimpleUploadedFile('candidate.tif', b'c', content_type='image/tiff')
        with patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            response = self.client.post(
                '/apps/fimeval-gui/api/upload/',
                {'benchmark': benchmark, 'candidates': [candidate]},
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn('error', json.loads(response.content))


class TestSubmitEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.mock_s3 = mock_aws()
        self.mock_s3.start()
        boto3.client('s3', region_name='us-east-1').create_bucket(Bucket=BUCKET)

        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        self.mock_app.get_custom_setting.side_effect = _app_settings_side_effect

        # Mock job manager to avoid hitting real Tethys DaskJob infrastructure
        self.mock_job = MagicMock()
        self.mock_job.id = 99
        self.mock_app.get_job_manager.return_value.create_job.return_value = self.mock_job

        self.user = self.create_test_user(username='bob', password='pw', email='b@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.app_patcher.stop()
        self.mock_s3.stop()
        super().tearDown()

    def _put_benchmark(self, upload_id, body=b'b'):
        user_id = str(self.user.id)
        boto3.client('s3', region_name='us-east-1').put_object(
            Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/benchmark.tif', Body=body,
        )

    def _put_candidate(self, upload_id, index=0, body=b'c'):
        user_id = str(self.user.id)
        boto3.client('s3', region_name='us-east-1').put_object(
            Bucket=BUCKET, Key=f'uploads/{user_id}/{upload_id}/candidate_{index}.tif', Body=body,
        )

    def _put_geotiff(self, key, width, height, west, north, res, crs='EPSG:5070'):
        """Upload a real (tiny) GeoTIFF with known resolution/extent to the mock
        bucket, so the working-set estimate can read its header."""
        import numpy as np
        import rasterio
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
        with MemoryFile() as mem:
            with mem.open(
                driver='GTiff', height=height, width=width, count=1, dtype='uint8',
                crs=crs, transform=from_origin(west, north, res, res),
            ) as ds:
                ds.write(np.ones((height, width), dtype='uint8'), 1)
            boto3.client('s3', region_name='us-east-1').put_object(
                Bucket=BUCKET, Key=key, Body=mem.read(),
            )

    def _put_upload(self, upload_id):
        """Stage a complete upload: a non-empty benchmark and one candidate."""
        self._put_benchmark(upload_id)
        self._put_candidate(upload_id)

    def _put_manifest(self, upload_id, names):
        """Stage the presign manifest that maps renamed keys -> original names
        (BE30), which BE37's naming checks read."""
        user_id = str(self.user.id)
        boto3.client('s3', region_name='us-east-1').put_object(
            Bucket=BUCKET,
            Key=f'uploads/{user_id}/{upload_id}/manifest.json',
            Body=json.dumps({'names': names}).encode('utf-8'),
        )

    def _submit(self, upload_id, method='intersected_extent', downsample=False,
                sub_method=None, **extra):
        payload = {'upload_id': upload_id, 'method': method}
        if downsample:
            payload['downsample'] = True
        if sub_method is not None:
            payload['sub_method'] = sub_method
        payload.update(extra)
        return self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_submit_rejects_missing_benchmark(self):
        self._put_candidate('u_nob')  # candidate present, benchmark absent
        self.assertEqual(self._submit('u_nob').status_code, 400)

    def test_submit_rejects_missing_candidate(self):
        self._put_benchmark('u_noc')  # benchmark present, candidate absent
        self.assertEqual(self._submit('u_noc').status_code, 400)

    def test_submit_rejects_empty_benchmark(self):
        self._put_benchmark('u_eb', body=b'')
        self._put_candidate('u_eb')
        self.assertEqual(self._submit('u_eb').status_code, 400)

    def test_submit_rejects_empty_candidate(self):
        self._put_benchmark('u_ec')
        self._put_candidate('u_ec', body=b'')
        self.assertEqual(self._submit('u_ec').status_code, 400)

    def test_estimate_uses_coarsest_resolution_not_raw_benchmark(self):
        # The Tier_1 bug: a fine-res benchmark (90k raw px) paired with a coarser
        # candidate. fimeval downsamples both to the coarsest (10 m) resolution
        # before evaluating, so the real working set is ~overlap/coarsest^2 —
        # here ~900 px, NOT the benchmark's 90k. The guard must estimate the
        # former, or huge-but-coarsenable Tier_1 rasters get wrongly rejected.
        from tethysapp.fimeval_gui import controllers
        self._put_geotiff('uploads/%s/u_est/benchmark.tif' % self.user.id,
                          300, 300, west=1_000_000, north=2_000_000, res=1)
        self._put_geotiff('uploads/%s/u_est/candidate_0.tif' % self.user.id,
                          30, 30, west=1_000_000, north=2_000_000, res=10)
        est = controllers._estimate_working_pixels(
            controllers._get_storage(), 'uploads/%s/u_est/' % self.user.id,
            ['candidate_0.tif'],
        )
        self.assertIsNotNone(est)
        self.assertLess(est['pixels'], 5_000)      # ~900, nowhere near 90k
        self.assertGreater(est['pixels'], 100)

    def test_submit_rejects_oversized_working_set_with_reworded_message(self):
        self._put_upload('u_big')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 10_000_000_000, 'fit_resolution_m': 30.0},
        ):
            response = self._submit('u_big')
        self.assertEqual(response.status_code, 400)
        body = json.loads(response.content)
        self.assertTrue(body['too_large'])
        # Reworded (boss): never expose memory internals to the user.
        self.assertNotIn('memory', body['error'].lower())
        self.assertNotIn('fimeval_worker_memory', body['error'].lower())

    def test_submit_allows_small_working_set(self):
        self._put_upload('u_ok')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_ok')
        self.assertEqual(response.status_code, 202)

    def test_submit_downsample_bypasses_guard_and_threads_target_resolution(self):
        self._put_upload('u_ds')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 10_000_000_000, 'fit_resolution_m': 30.0},
        ):
            response = self._submit('u_ds', downsample=True)
        self.assertEqual(response.status_code, 202)
        # The chosen fit resolution is threaded to the job so the worker actually
        # coarsens (otherwise "Accept" would OOM again).
        self.assertEqual(self.mock_job.extended_properties['target_resolution'], 30.0)

    def test_submit_bootstrap_defaults_to_stratified(self):
        # BE36: when no sampling approach is given, bootstrap defaults to
        # stratified (replacing the previously hardcoded 'random').
        self._put_upload('u_bs')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_bs', method='bootstrap')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.mock_job.extended_properties['sub_method'], 'stratified')

    def test_submit_sets_run_id(self):
        # Each submission gets a unique run_id so its outputs are isolated from a
        # re-evaluation of the same upload.
        self._put_upload('u_run')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_run')
        self.assertEqual(response.status_code, 202)
        self.assertTrue(self.mock_job.extended_properties.get('run_id'))

    def test_submit_retries_create_job_after_workspace_race(self):
        # Two first submissions from one user can race on the workspace mkdir;
        # the retry finds the folder and the submit still succeeds.
        self._put_upload('u_race')
        create_job = self.mock_app.get_job_manager.return_value.create_job
        create_job.side_effect = [FileExistsError('workspace'), self.mock_job]
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_race')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(create_job.call_count, 2)

    def test_submit_accepts_each_valid_sub_method(self):
        for sm in ('random', 'systematic', 'stratified'):
            self._put_upload(f'u_{sm}')
            with patch(
                'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
                return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
            ):
                response = self._submit(f'u_{sm}', method='bootstrap', sub_method=sm)
            self.assertEqual(response.status_code, 202, sm)
            self.assertEqual(self.mock_job.extended_properties['sub_method'], sm)

    def test_submit_rejects_invalid_sub_method(self):
        self._put_upload('u_badsm')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_badsm', method='bootstrap', sub_method='bogus')
        self.assertEqual(response.status_code, 400)

    # ── FE36: advanced bootstrap parameters ──
    def _submit_small(self, upload_id, **kw):
        self._put_upload(upload_id)
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            return self._submit(upload_id, **kw)

    def test_submit_bootstrap_stores_user_params(self):
        response = self._submit_small(
            'u_bp', method='bootstrap', sub_method='systematic',
            n_iterations=200, n_points=1000, spacing_range=[50, 500], seed=42,
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.mock_job.extended_properties['bootstrap_params'], {
            'n_iterations': 200, 'n_points': 1000,
            'spacing_range': [50, 500], 'seed': 42,
        })

    def test_submit_bootstrap_params_default_when_omitted(self):
        response = self._submit_small('u_bpd', method='bootstrap')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.mock_job.extended_properties['bootstrap_params'], {
            'n_iterations': 100, 'n_points': 500,
            'spacing_range': [100, 1000], 'seed': None,
        })

    def test_submit_non_bootstrap_ignores_params(self):
        response = self._submit_small('u_bpi', method='convex_hull', n_iterations=5)
        self.assertEqual(response.status_code, 202)
        self.assertIsNone(self.mock_job.extended_properties.get('bootstrap_params'))

    def test_submit_rejects_bad_n_iterations(self):
        for bad in (0, 1001, 'abc', 2.5):
            with self.subTest(bad=bad):
                response = self._submit_small('u_bpni', method='bootstrap', n_iterations=bad)
                self.assertEqual(response.status_code, 400)
                self.assertIn('n_iterations', json.loads(response.content)['error'])

    def test_submit_rejects_bad_n_points(self):
        for bad in (0, 50001, 'x'):
            with self.subTest(bad=bad):
                response = self._submit_small('u_bpnp', method='bootstrap', n_points=bad)
                self.assertEqual(response.status_code, 400)
                self.assertIn('n_points', json.loads(response.content)['error'])

    def test_submit_rejects_bad_spacing_range(self):
        for bad in ([1000, 100], [0, 100], [100], 'wide', [100, 100]):
            with self.subTest(bad=bad):
                response = self._submit_small(
                    'u_bpsr', method='bootstrap', sub_method='systematic', spacing_range=bad,
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn('spacing_range', json.loads(response.content)['error'])

    def test_submit_rejects_non_integer_seed(self):
        for bad in ('abc', 1.5, True):
            with self.subTest(bad=bad):
                response = self._submit_small('u_bps', method='bootstrap', seed=bad)
                self.assertEqual(response.status_code, 400)
                self.assertIn('seed', json.loads(response.content)['error'])

    def test_submit_forwards_bootstrap_params_to_job_type(self):
        # REGISTRY is imported inside api_submit, so patch it at its source.
        mock_jt = MagicMock()
        with patch('tethysapp.fimeval_gui.job_types.REGISTRY', {'evaluate_fim': mock_jt}):
            response = self._submit_small(
                'u_bpf', method='bootstrap', n_iterations=7, seed=1,
            )
        self.assertEqual(response.status_code, 202)
        kwargs = mock_jt.build_delayed.call_args.kwargs
        self.assertEqual(kwargs['bootstrap_params']['n_iterations'], 7)
        self.assertEqual(kwargs['bootstrap_params']['seed'], 1)

    # ── BE37: benchmark input validation ──
    def test_submit_rejects_benchmark_without_bm_token(self):
        self._put_upload('u_nobm')
        self._put_manifest('u_nobm', {'benchmark.tif': 'region.tif', 'candidate_0.tif': 'cand.tif'})
        response = self._submit('u_nobm')
        self.assertEqual(response.status_code, 400)
        self.assertIn('BM', json.loads(response.content)['error'])

    def test_submit_accepts_benchmark_with_bm_token(self):
        self._put_upload('u_bm')
        self._put_manifest('u_bm', {'benchmark.tif': 'region_BM.tif', 'candidate_0.tif': 'cand.tif'})
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_bm')
        self.assertEqual(response.status_code, 202)

    def test_submit_rejects_candidate_with_bm_token(self):
        self._put_upload('u_cbm')
        self._put_manifest('u_cbm', {'benchmark.tif': 'region_BM.tif', 'candidate_0.tif': 'other_BM.tif'})
        response = self._submit('u_cbm')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Benchmark', json.loads(response.content)['error'])

    def test_submit_rejects_candidate_identical_to_benchmark(self):
        # Same raster in both slots (the BE29 OOM/timeout case) → reject.
        self._put_benchmark('u_iden', body=b'IDENTICAL-RASTER-BYTES')
        self._put_candidate('u_iden', body=b'IDENTICAL-RASTER-BYTES')
        self._put_manifest('u_iden', {'benchmark.tif': 'region_BM.tif', 'candidate_0.tif': 'cand.tif'})
        response = self._submit('u_iden')
        self.assertEqual(response.status_code, 400)
        self.assertIn('identical', json.loads(response.content)['error'].lower())

    def test_submit_without_manifest_skips_bm_check(self):
        # Legacy/non-presign uploads have no manifest → BM checks are skipped
        # (byte-identical still applies); a normal job still submits.
        self._put_upload('u_nomani')
        with patch(
            'tethysapp.fimeval_gui.controllers._estimate_working_pixels',
            return_value={'pixels': 1000, 'fit_resolution_m': 1.0},
        ):
            response = self._submit('u_nomani')
        self.assertEqual(response.status_code, 202)

    def test_submit_returns_job_id_and_status(self):
        self._put_upload('u1')
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u1', 'method': 'intersected_extent'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 202)
        body = json.loads(response.content)
        self.assertEqual(body['job_id'], 99)
        self.assertEqual(body['status'], 'submitted')

    def test_submit_calls_job_execute(self):
        self._put_upload('u2')
        self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u2', 'method': 'convex_hull'}),
            content_type='application/json',
        )
        self.mock_job.execute.assert_called_once()

    def test_submit_rejects_invalid_method(self):
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u3', 'method': 'not_a_method'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_submit_rejects_smallest_extent(self):
        # FE37: Smallest Extent is removed from the offered methods and from the
        # backend VALID_METHODS, so a submit requesting it is rejected.
        self._put_upload('u_se')
        self.assertEqual(self._submit('u_se', method='smallest_extent').status_code, 400)

    def test_submit_accepts_bootstrap(self):
        self._put_upload('u_bs')
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_bs', 'method': 'bootstrap'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 202)

    def test_submit_accepts_intersected_extent(self):
        self._put_upload('u_int')
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_int', 'method': 'intersected_extent'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 202)

    def _put_boundary_bundle(self, upload_id, exts=('.shp', '.shx', '.dbf', '.prj'), empty=()):
        # BE49: a usable AOI bundle is all four parts, each non-empty. *empty*
        # names parts to store as 0-byte objects (a failed presigned PUT).
        user_id = str(self.user.id)
        s3 = boto3.client('s3', region_name='us-east-1')
        for ext in exts:
            s3.put_object(
                Bucket=BUCKET,
                Key=f'uploads/{user_id}/{upload_id}/boundary/aoi{ext}',
                Body=b'' if ext in empty else b'x',
            )

    def test_submit_accepts_aoi_with_shapefile(self):
        self._put_upload('u_aoi')
        self._put_boundary_bundle('u_aoi')
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_aoi', 'method': 'AOI'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 202)

    def test_submit_aoi_without_shapefile_returns_400(self):
        self._put_upload('u_aoi2')
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_aoi2', 'method': 'AOI'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_submit_aoi_incomplete_bundle_returns_400_naming_parts(self):
        # BE49: only the .shp landed (the API is callable without the SPA).
        self._put_upload('u_aoi3')
        self._put_boundary_bundle('u_aoi3', exts=('.shp',))
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_aoi3', 'method': 'AOI'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content)['error'],
            'shapefile bundle incomplete — missing .shx, .dbf, .prj',
        )

    def test_submit_aoi_empty_sidecar_returns_400(self):
        # BE49: all four keys exist but a presigned PUT failed and left .shx empty.
        self._put_upload('u_aoi4')
        self._put_boundary_bundle('u_aoi4', empty=('.shx',))
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u_aoi4', 'method': 'AOI'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content)['error'],
            'shapefile bundle incomplete — missing .shx',
        )

    def test_submit_rejects_missing_upload_id(self):
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'method': 'intersected_extent'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_submit_returns_404_for_unknown_upload_id(self):
        response = self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'nonexistent', 'method': 'intersected_extent'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 404)

    def test_submit_wrong_method_returns_405(self):
        # GET now lists jobs (BE34); an unsupported verb still 405s.
        response = self.client.put('/apps/fimeval-gui/api/jobs/')
        self.assertEqual(response.status_code, 405)

    def test_submit_requires_login(self):
        client = self.get_test_client()  # not logged in
        response = client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u1', 'method': 'intersected_extent'}),
            content_type='application/json',
        )
        self.assertIn(response.status_code, [302, 403])


class TestStatusEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='carol', password='pw', email='c@b.com')
        self.other = self.create_test_user(username='dave', password='pw', email='d@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, user, key='some-future-key', extended_properties=None):
        from tethys_sdk.jobs import DaskJob
        mock_scheduler = MagicMock()
        mock_scheduler.host = 'tcp://localhost:8786'
        job = MagicMock(spec=DaskJob)
        job.id = 42
        job.key = key
        job._status = 'SUB'
        job.user = user
        job.creation_time = None
        job.completion_time = None
        job.scheduler = mock_scheduler
        job.extended_properties = extended_properties or {}
        return job

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/')

    def test_status_returns_queued_for_pending_without_props(self):
        # Dask 'pending' is ambiguous (queued OR executing). With no
        # extended_properties the marker check can't run, so the endpoint
        # reports the un-promoted state: queued.
        job = self._make_job(self.user)
        mock_future = MagicMock()
        mock_future.status = 'pending'
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.__enter__ = lambda s: s
            MockClient.return_value.__exit__ = MagicMock(return_value=False)
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['job_id'], 42)
        self.assertEqual(body['status'], 'queued')

    def test_status_returns_complete_when_dask_finished(self):
        job = self._make_job(self.user)
        mock_future = MagicMock()
        mock_future.status = 'finished'
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(json.loads(response.content)['status'], 'complete')

    def test_status_includes_bootstrap_params(self):
        # FE36: the run detail shows the bootstrap knobs the job ran with.
        params = {'n_iterations': 200, 'n_points': 500, 'spacing_range': [100, 1000], 'seed': 42}
        job = self._make_job(self.user, extended_properties={
            'upload_id': 'uidB', 'user_id': str(self.user.id),
            'method': 'bootstrap', 'sub_method': 'random', 'bootstrap_params': params,
        })
        mock_future = MagicMock()
        mock_future.status = 'finished'
        mock_storage = MagicMock()
        mock_storage.etag.return_value = None
        empty_body = MagicMock()
        empty_body.read.return_value = b''  # no inputs.json -> inputs stays None
        mock_storage.get_object.return_value = {'Body': empty_body}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['bootstrap_params'], params)

    def test_status_falls_back_to_tethys_when_dask_unreachable(self):
        job = self._make_job(self.user)
        job._status = 'SUB'
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client', side_effect=Exception('unreachable')):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['status'], 'submitted')

    def _status_with_keys(self, keys, props=None):
        job = self._make_job(self.user, extended_properties=props or {'upload_id': 'uid1', 'user_id': '1'})
        mock_future = MagicMock()
        mock_future.status = 'pending'  # ephemeral -> running -> marker fallback
        mock_storage = MagicMock()
        # Marker resolution probes exact keys via etag(); a key "exists" iff it's
        # in `keys` (None otherwise, matching S3Storage.etag on a 404).
        present = set(keys)
        mock_storage.etag.side_effect = lambda k: 'etag' if k in present else None
        # The error path reads the _FAILED marker body for a reason; give the
        # mock an empty body so serialization stays valid.
        empty_body = MagicMock()
        empty_body.read.return_value = b''
        mock_storage.get_object.return_value = {'Body': empty_body}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)['status']

    def test_status_complete_with_success_marker(self):
        status = self._status_with_keys([
            'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics/EvaluationMetrics.csv',
            'outputs/1/uid1/_SUCCESS',
        ])
        self.assertEqual(status, 'complete')

    def test_status_error_with_failed_marker(self):
        self.assertEqual(self._status_with_keys(['outputs/1/uid1/_FAILED']), 'error')

    def test_status_error_includes_reason_from_failed_marker(self):
        job = self._make_job(
            self.user, extended_properties={'upload_id': 'uid1', 'user_id': '1'}
        )
        mock_future = MagicMock()
        mock_future.status = 'pending'
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = ['outputs/1/uid1/_FAILED']
        body_stream = MagicMock()
        body_stream.read.return_value = (
            b'Error processing folder case_study: Too many points failed to transform'
        )
        mock_storage.get_object.return_value = {'Body': body_stream}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['status'], 'error')
        self.assertIn('Too many points failed to transform', body.get('reason', ''))
        mock_storage.get_object.assert_any_call('outputs/1/uid1/_FAILED')

    def test_status_times_out_a_stuck_non_terminal_job(self):
        # A worker OOM-killed mid-task never writes a terminal marker, so the job
        # would otherwise poll as 'running' forever. Past the timeout the endpoint
        # must report a terminal 'error' with a reason so the UI stops.
        import datetime
        from django.utils import timezone
        job = self._make_job(
            self.user, extended_properties={'upload_id': 'uid1', 'user_id': '1'}
        )
        job.creation_time = timezone.now() - datetime.timedelta(hours=2)
        mock_future = MagicMock()
        mock_future.status = 'pending'
        mock_storage = MagicMock()
        # Only the _RUNNING marker exists (worker started, then died mid-task);
        # exact-key probing promotes it to 'running', then the running timeout fires.
        mock_storage.etag.side_effect = (
            lambda k: 'etag' if k == 'outputs/1/uid1/_RUNNING' else None
        )
        empty = MagicMock()
        empty.read.return_value = b''
        mock_storage.get_object.return_value = {'Body': empty}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['status'], 'error')
        self.assertIsNotNone(body['reason'])
        self.assertIn('did not complete', body['reason'].lower())

    def _pending_no_marker_job(self, age):
        import datetime
        from django.utils import timezone
        job = self._make_job(
            self.user, extended_properties={'upload_id': 'uid1', 'user_id': '1'}
        )
        job.creation_time = timezone.now() - age
        mock_future = MagicMock()
        mock_future.status = 'pending'  # -> queued
        mock_storage = MagicMock()
        mock_storage.etag.return_value = None  # no worker markers = never started
        empty = MagicMock()
        empty.read.return_value = b''
        mock_storage.get_object.return_value = {'Body': empty}
        return job, mock_future, mock_storage

    def test_status_times_out_a_never_started_job(self):
        # No worker ever picked the job up (queued, no _RUNNING marker). Past the
        # short "never-started" timeout (BE35) it must fail fast — long before the
        # 30-min running timeout — with a worker-oriented reason.
        import datetime
        job, mock_future, mock_storage = self._pending_no_marker_job(
            datetime.timedelta(minutes=5)
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        body = json.loads(response.content)
        self.assertEqual(body['status'], 'error')
        self.assertIn('worker', (body['reason'] or '').lower())

    def test_status_keeps_a_recently_queued_job(self):
        # A job queued only a moment ago (worker may just be busy) must NOT be
        # failed by the never-started timeout.
        import datetime
        job, mock_future, mock_storage = self._pending_no_marker_job(
            datetime.timedelta(seconds=20)
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        self.assertEqual(json.loads(response.content)['status'], 'queued')

    def test_status_returns_inputs_metadata(self):
        job = self._make_job(
            self.user, extended_properties={'upload_id': 'uid1', 'user_id': '1'}
        )
        mock_future = MagicMock()
        mock_future.status = 'finished'  # complete
        mock_storage = MagicMock()
        body = MagicMock()
        body.read.return_value = json.dumps({
            'benchmark': {'name': 'PSS.tif', 'resolution': [10, 10], 'crs': 'EPSG:5070'},
            'candidates': [
                {'name': 'OWP.tif', 'resolution': [10, 10], 'crs': 'EPSG:5070'}
            ],
        }).encode()
        mock_storage.get_object.return_value = {'Body': body}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers.Client') as MockClient, \
             patch('tethysapp.fimeval_gui.controllers.Future', return_value=mock_future), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            MockClient.return_value.close = MagicMock()
            response = self._get(42)
        data = json.loads(response.content)
        self.assertEqual(data['inputs']['benchmark']['name'], 'PSS.tif')
        self.assertEqual(data['inputs']['candidates'][0]['crs'], 'EPSG:5070')
        mock_storage.get_object.assert_called_with('outputs/1/uid1/inputs.json')

    def test_status_stays_queued_without_running_marker(self):
        # Partial outputs but no _RUNNING/_SUCCESS/_FAILED marker: status is
        # resolved by exact marker probes, so this stays 'queued' — and crucially
        # must NOT report 'complete' (the race that blanked Results). Real workers
        # write _RUNNING before any output, so this state doesn't occur in
        # practice; the guarantee that matters is "no marker => not complete".
        self.assertEqual(
            self._status_with_keys(['outputs/1/uid1/case_study/x/ContingencyMap.tif']),
            'queued',
        )

    def test_status_returns_queued_when_no_outputs_in_s3(self):
        # Pending future + empty output prefix = waiting for a worker slot.
        self.assertEqual(self._status_with_keys([]), 'queued')

    def test_status_running_with_running_marker(self):
        self.assertEqual(
            self._status_with_keys(['outputs/1/uid1/_RUNNING']), 'running'
        )

    def test_status_complete_wins_over_running_marker(self):
        self.assertEqual(
            self._status_with_keys([
                'outputs/1/uid1/_RUNNING',
                'outputs/1/uid1/_SUCCESS',
            ]),
            'complete',
        )

    def test_status_returns_404_for_unknown_job(self):
        from tethys_sdk.jobs import DaskJob
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.side_effect = DaskJob.DoesNotExist
            response = self._get(999)
        self.assertEqual(response.status_code, 404)

    def test_status_returns_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(response.status_code, 403)

    def test_status_wrong_method_returns_405(self):
        response = self.client.post('/apps/fimeval-gui/api/jobs/42/')
        self.assertEqual(response.status_code, 405)

    def test_status_requires_login(self):
        client = self.get_test_client()
        response = client.get('/apps/fimeval-gui/api/jobs/42/')
        self.assertIn(response.status_code, [302, 403])


class TestJobsListEndpoint(TethysTestCase):
    """GET api/jobs/ (BE34): the Runs list. The stored DaskJob status stays
    'submitted' forever, so the list must resolve the real terminal state from
    the worker's S3 markers (same as the single-job endpoint) and carry the
    bootstrap sub_method so the UI can label 'Bootstrap (Systematic)'."""

    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='erin', password='pw', email='e@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, props):
        from tethys_sdk.jobs import DaskJob
        from django.utils import timezone
        job = MagicMock(spec=DaskJob)
        job.id = 7
        job._status = 'SUB'
        job.user = self.user
        job.creation_time = timezone.now()  # recent -> no never-started timeout
        job.extended_properties = props
        return job

    def _list(self, job, marker_keys):
        return self._list_jobs([job], marker_keys)[0]

    def _list_jobs(self, jobs, marker_keys):
        """GET the list; returns (rows, the patched _get_storage mock)."""
        mock_storage = MagicMock()
        # Marker resolution probes exact keys via etag(); a key "exists" iff it's
        # in marker_keys (None otherwise, matching S3Storage.etag on a 404).
        present = set(marker_keys)
        mock_storage.etag.side_effect = lambda k: 'etag' if k in present else None
        with patch('tethysapp.fimeval_gui.controllers.App') as MockApp, \
             patch('tethysapp.fimeval_gui.controllers._get_storage',
                   return_value=mock_storage) as get_storage:
            MockApp.get_job_manager.return_value.list_jobs.return_value = jobs
            response = self.client.get('/apps/fimeval-gui/api/jobs/')
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)['jobs'], get_storage

    def _props(self, upload_id, **extra):
        p = {'upload_id': upload_id, 'user_id': str(self.user.id)}
        p.update(extra)
        return p

    def test_list_run_number_is_per_user_one_based(self):
        # Regression: the run number is a per-user 1-based sequence (oldest = 1),
        # not the shared global TethysJob PK, which starts high for a new user.
        from tethys_sdk.jobs import DaskJob
        from django.utils import timezone
        jobs = []
        for jid, uid in [(12, 'uidC'), (7, 'uidA'), (9, 'uidB')]:
            job = MagicMock(spec=DaskJob)
            job.id = jid
            job._status = 'SUB'
            job.user = self.user
            job.creation_time = timezone.now()
            job.extended_properties = self._props(uid)
            jobs.append(job)
        mock_storage = MagicMock()
        mock_storage.etag.side_effect = lambda k: None
        with patch('tethysapp.fimeval_gui.controllers.App') as MockApp, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockApp.get_job_manager.return_value.list_jobs.return_value = jobs
            response = self.client.get('/apps/fimeval-gui/api/jobs/')
        self.assertEqual(response.status_code, 200)
        out = json.loads(response.content)['jobs']
        self.assertEqual({r['job_id']: r['run_number'] for r in out}, {7: 1, 9: 2, 12: 3})

    def test_status_run_number_matches_list(self):
        # The detail endpoint labels a run with the same per-user number as the list.
        from tethys_sdk.jobs import DaskJob
        from django.utils import timezone
        jobs = []
        for jid in (7, 9, 12):
            job = MagicMock(spec=DaskJob)
            job.id = jid
            job.key = None
            job._status = 'SUB'
            job.user = self.user
            job.creation_time = timezone.now()
            job.completion_time = None
            job.extended_properties = self._props(f'uid{jid}')
            jobs.append(job)
        mock_storage = MagicMock()
        mock_storage.etag.side_effect = lambda k: None
        mock_storage.get_object.side_effect = KeyError('no inputs.json')
        with patch('tethysapp.fimeval_gui.controllers.App') as MockApp, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage), \
             patch('tethysapp.fimeval_gui.controllers._get_owned_job', return_value=(jobs[1], None)):
            MockApp.get_job_manager.return_value.list_jobs.return_value = jobs
            response = self.client.get('/apps/fimeval-gui/api/jobs/9/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['run_number'], 2)

    def test_list_resolves_complete_from_success_marker(self):
        job = self._make_job(self._props('uidL', method='bootstrap', sub_method='systematic'))
        jobs = self._list(job, [f'outputs/{self.user.id}/uidL/_SUCCESS'])
        self.assertEqual(jobs[0]['status'], 'complete')

    def test_list_resolves_error_from_failed_marker(self):
        job = self._make_job(self._props('uidF', method='convex_hull'))
        jobs = self._list(job, [f'outputs/{self.user.id}/uidF/_FAILED'])
        self.assertEqual(jobs[0]['status'], 'error')
        self.assertEqual(job._status, 'ERR')

    def test_list_includes_sub_method_and_method(self):
        job = self._make_job(self._props('uidS', method='bootstrap', sub_method='stratified'))
        jobs = self._list(job, [])
        self.assertEqual(jobs[0]['method'], 'bootstrap')
        self.assertEqual(jobs[0]['sub_method'], 'stratified')

    def test_list_includes_bootstrap_params(self):
        params = {'n_iterations': 50, 'n_points': 500, 'spacing_range': [100, 1000], 'seed': None}
        job = self._make_job(self._props('uidP', method='bootstrap', sub_method='random',
                                         bootstrap_params=params))
        jobs = self._list(job, [])
        self.assertEqual(jobs[0]['bootstrap_params'], params)

    def test_list_includes_owner_username(self):
        # FE56: each run carries the owning user's name so runs are attributable.
        job = self._make_job(self._props('uidU', method='convex_hull'))
        jobs = self._list(job, [])
        self.assertEqual(jobs[0]['username'], 'erin')

    def test_list_running_job_not_marked_error(self):
        # Regression (Copilot #16): a genuinely running job — _RUNNING marker
        # present, no _SUCCESS, created longer ago than the never-started timeout —
        # must read 'running', not flip to 'error'. The Runs list only ever sees
        # raw status 'submitted' (persisted SUB), so promotion must treat
        # 'submitted' like 'queued'.
        import datetime
        from django.utils import timezone
        job = self._make_job(self._props('uidR', method='convex_hull'))
        job.creation_time = timezone.now() - datetime.timedelta(minutes=5)
        jobs = self._list(job, [f'outputs/{self.user.id}/uidR/_RUNNING'])
        self.assertEqual(jobs[0]['status'], 'running')

    def test_list_legacy_job_ignores_newer_run_marker(self):
        # Regression (Copilot #16/#15): a legacy job (no run_id) reads prefix
        # outputs/<user>/<upload>/. A later re-evaluation's _SUCCESS lives in a
        # <run_id>/ subtree — exact-key probing must NOT attribute it to the legacy
        # job (basename matching of descendants would).
        job = self._make_job(self._props('uidLegacy', method='convex_hull'))  # no run_id
        newer_run_success = f'outputs/{self.user.id}/uidLegacy/deadbeef/_SUCCESS'
        jobs = self._list(job, [newer_run_success])
        self.assertNotEqual(jobs[0]['status'], 'complete')

    def test_list_saves_status_read_from_success_marker(self):
        # Once a marker settles a run, it is persisted so later polls skip S3.
        job = self._make_job(self._props('uidC', method='convex_hull'))
        jobs = self._list(job, [f'outputs/{self.user.id}/uidC/_SUCCESS'])
        self.assertEqual(jobs[0]['status'], 'complete')
        self.assertEqual(job._status, 'COM')
        job.save.assert_called_once_with(update_fields=['_status'])

    def test_list_does_not_save_a_timeout_error(self):
        # A never-started timeout is a guess (the run may still be picked up), so
        # the list reports 'error' but leaves the stored status alone.
        import datetime
        from django.utils import timezone
        job = self._make_job(self._props('uidT', method='convex_hull'))
        job.creation_time = timezone.now() - datetime.timedelta(hours=1)
        jobs = self._list(job, [])
        self.assertEqual(jobs[0]['status'], 'error')
        self.assertEqual(job._status, 'SUB')
        job.save.assert_not_called()

    def test_list_still_answers_when_saving_the_status_fails(self):
        from django.db import DatabaseError
        job = self._make_job(self._props('uidX', method='convex_hull'))
        job.save.side_effect = DatabaseError('gone')
        jobs = self._list(job, [f'outputs/{self.user.id}/uidX/_SUCCESS'])
        self.assertEqual(jobs[0]['status'], 'complete')

    def test_list_skips_s3_for_a_saved_terminal_status(self):
        job = self._make_job(self._props('uidD', method='convex_hull'))
        job._status = 'COM'
        jobs, get_storage = self._list_jobs([job], [])
        self.assertEqual(jobs[0]['status'], 'complete')
        get_storage.assert_not_called()
        job.save.assert_not_called()

    def test_list_builds_one_storage_client_per_request(self):
        jobs = []
        for jid in (7, 8, 9):
            job = self._make_job(self._props(f'uid{jid}', method='convex_hull'))
            job.id = jid
            jobs.append(job)
        _, get_storage = self._list_jobs(jobs, [])
        get_storage.assert_called_once_with()


class TestOutputsEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='eve', password='pw', email='e@b.com')
        self.other = self.create_test_user(username='oscar', password='pw', email='o@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, upload_id='uid1', user_id='1', status='COM', user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 55
        job._status = status
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': upload_id, 'user_id': user_id}
        return job

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/outputs/')

    def test_outputs_returns_file_list(self):
        job = self._make_job()
        key = 'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics.csv'
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = [key]
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['job_id'], 55)
        self.assertEqual(len(body['files']), 1)
        self.assertEqual(body['files'][0]['key'], key)
        self.assertEqual(body['files'][0]['name'], 'EvaluationMetrics.csv')

    def test_outputs_excludes_terminal_markers(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = [
            'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics.csv',
            'outputs/1/uid1/_SUCCESS',
            'outputs/1/uid1/_RUNNING',
            'outputs/1/uid1/inputs.json',
            'outputs/1/uid1/contingency.cog.tif',
        ]
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        names = [f['name'] for f in json.loads(response.content)['files']]
        self.assertIn('EvaluationMetrics.csv', names)
        self.assertNotIn('_SUCCESS', names)
        self.assertNotIn('_RUNNING', names)
        self.assertNotIn('inputs.json', names)  # metadata, not a downloadable output
        self.assertNotIn('contingency.cog.tif', names)

    def test_outputs_returns_files_even_if_status_not_com(self):
        # Dev job monitor doesn't tick (_status stays SUB/RUN); outputs presence
        # in MinIO is the authoritative completion signal.
        job = self._make_job(status='RUN')
        key = 'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics.csv'
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = [key]
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(json.loads(response.content)['files']), 1)

    def test_outputs_returns_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        self.assertEqual(response.status_code, 403)

    def test_outputs_returns_404_when_no_outputs_yet(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = []
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        self.assertEqual(response.status_code, 404)

    def test_outputs_returns_404_for_unknown_job(self):
        from tethys_sdk.jobs import DaskJob
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.side_effect = DaskJob.DoesNotExist
            response = self._get(999)
        self.assertEqual(response.status_code, 404)

    def test_outputs_returns_503_on_s3_error(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'down'}}, 'ListObjectsV2'
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(55)
        self.assertEqual(response.status_code, 503)

    def test_outputs_wrong_method_returns_405(self):
        response = self.client.post('/apps/fimeval-gui/api/jobs/55/outputs/')
        self.assertEqual(response.status_code, 405)

    def test_outputs_requires_login(self):
        client = self.get_test_client()
        response = client.get('/apps/fimeval-gui/api/jobs/55/outputs/')
        self.assertIn(response.status_code, [302, 403])


class TestDownloadEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='frank', password='pw', email='f@b.com')
        self.other = self.create_test_user(username='gina', password='pw', email='g@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, upload_id='uid1', user_id='1', status='COM', user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 77
        job._status = status
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': upload_id, 'user_id': user_id}
        return job

    VALID_KEY = 'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics.csv'

    def _get(self, job_id, file_key=None):
        url = f'/apps/fimeval-gui/api/jobs/{job_id}/download/'
        if file_key:
            url += f'?file={file_key}'
        return self.client.get(url)

    def test_download_redirects_to_presigned_url(self):
        job = self._make_job()
        presigned = 'http://minio:9000/bucket/key?X-Amz-Signature=abc'
        mock_storage = MagicMock()
        mock_storage.key_exists.return_value = True
        mock_storage.presigned_url.return_value = presigned
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(77, self.VALID_KEY)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], presigned)

    def test_download_rejects_key_outside_prefix(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.objects.get.return_value = job
            response = self._get(77, 'outputs/99/other-uid/secret.csv')
        self.assertEqual(response.status_code, 403)

    def test_download_missing_file_param_returns_400(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 400)

    def test_download_redirects_even_if_status_not_com(self):
        job = self._make_job(status='RUN')
        presigned = 'http://minio:9000/bucket/key?X-Amz-Signature=abc'
        mock_storage = MagicMock()
        mock_storage.key_exists.return_value = True
        mock_storage.presigned_url.return_value = presigned
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(77, self.VALID_KEY)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], presigned)

    def test_download_returns_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(77, self.VALID_KEY)
        self.assertEqual(response.status_code, 403)

    def test_download_unknown_job_returns_404(self):
        from tethys_sdk.jobs import DaskJob
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.side_effect = DaskJob.DoesNotExist
            response = self._get(999, self.VALID_KEY)
        self.assertEqual(response.status_code, 404)

    def test_download_file_not_found_in_s3_returns_404(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.key_exists.return_value = False
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(77, self.VALID_KEY)
        self.assertEqual(response.status_code, 404)

    def test_download_s3_error_returns_503(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.key_exists.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'down'}}, 'HeadObject'
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(77, self.VALID_KEY)
        self.assertEqual(response.status_code, 503)

    def test_download_wrong_method_returns_405(self):
        response = self.client.post(f'/apps/fimeval-gui/api/jobs/77/download/')
        self.assertEqual(response.status_code, 405)

    def test_download_requires_login(self):
        client = self.get_test_client()
        response = client.get(f'/apps/fimeval-gui/api/jobs/77/download/?file={self.VALID_KEY}')
        self.assertIn(response.status_code, [302, 403])


class TestCsrfEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.client = self.get_test_client()

    def test_csrf_get_sets_cookie(self):
        response = self.client.get('/apps/fimeval-gui/api/csrf/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)

    def test_csrf_post_returns_405(self):
        response = self.client.post('/apps/fimeval-gui/api/csrf/')
        self.assertEqual(response.status_code, 405)


class TestMetricsEndpoint(TethysTestCase):
    CSV = (
        'Metrics,candidate_0\n'
        'CSI_values,0.3656507191183279\n'
        'TP_values,283142.0\n'
        'FAR_values,0.4182017683549446\n'
    )
    KEY = 'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics/EvaluationMetrics.csv'

    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='heidi', password='pw', email='h@b.com')
        self.other = self.create_test_user(username='ivan', password='pw', email='i@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, upload_id='uid1', user_id='1', user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 88
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': upload_id, 'user_id': user_id}
        return job

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/metrics/')

    def test_metrics_parsed(self):
        import io as _io
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = [self.KEY]
        mock_storage.get_object.return_value = {'Body': _io.BytesIO(self.CSV.encode('utf-8'))}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(88)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['candidates'], ['candidate_0'])
        csi = next(m for m in body['metrics'] if m['metric'] == 'CSI')
        self.assertAlmostEqual(csi['values']['candidate_0'], 0.3656507191183279)
        tp = next(m for m in body['metrics'] if m['metric'] == 'TP')
        self.assertEqual(tp['values']['candidate_0'], 283142.0)

    def test_metrics_404_when_csv_absent(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = [
            'outputs/1/uid1/case_study/smallest_extent/ContingencyMaps/x.tif'
        ]
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(88)
        self.assertEqual(response.status_code, 404)

    def test_metrics_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(88)
        self.assertEqual(response.status_code, 403)

    def test_metrics_wrong_method_returns_405(self):
        response = self.client.post('/apps/fimeval-gui/api/jobs/88/metrics/')
        self.assertEqual(response.status_code, 405)

    def test_metrics_requires_login(self):
        client = self.get_test_client()
        response = client.get('/apps/fimeval-gui/api/jobs/88/metrics/')
        self.assertIn(response.status_code, [302, 403])

    def test_metrics_404_for_unknown_job(self):
        from tethys_sdk.jobs import DaskJob
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.side_effect = DaskJob.DoesNotExist
            response = self._get(999)
        self.assertEqual(response.status_code, 404)

    def test_metrics_404_when_no_extended_properties(self):
        job = self._make_job()
        job.extended_properties = {}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.objects.get.return_value = job
            response = self._get(88)
        self.assertEqual(response.status_code, 404)

    def test_metrics_503_on_s3_error(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'down'}}, 'ListObjectsV2'
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(88)
        self.assertEqual(response.status_code, 503)


class TestDownloadAllEndpoint(TethysTestCase):
    PREFIX = 'outputs/1/uid1/'
    KEYS = [
        'outputs/1/uid1/case_study/bootstrap/EvaluationMetrics/EvaluationMetrics.csv',
        'outputs/1/uid1/case_study/bootstrap/Random_Sampling/random_candidate_0.csv',
        'outputs/1/uid1/case_study/bootstrap/ContingencyMaps/ContingencyMAP_candidate_0.tif',
    ]

    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='judy', password='pw', email='j@b.com')
        self.other = self.create_test_user(username='karl', password='pw', email='k@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, upload_id='uid1', user_id='1', method='bootstrap', user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 91
        job.user = user if user is not None else self.user
        job.extended_properties = {
            'upload_id': upload_id, 'user_id': user_id, 'method': method,
        }
        return job

    def _storage(self):
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = list(self.KEYS)
        mock_storage.get_object.side_effect = lambda key: {
            'Body': io.BytesIO(b'data:' + key.encode('utf-8'))
        }
        return mock_storage

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/download-all/')

    def test_returns_zip_of_all_outputs(self):
        job = self._make_job()
        mock_storage = self._storage()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(91)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn('fimeval_results_bootstrap_91.zip', response['Content-Disposition'])
        zf = zipfile.ZipFile(io.BytesIO(b''.join(response.streaming_content)))
        self.assertEqual(
            sorted(zf.namelist()),
            sorted(k[len(self.PREFIX):] for k in self.KEYS),
        )
        first = self.KEYS[0][len(self.PREFIX):]
        self.assertEqual(zf.read(first), b'data:' + self.KEYS[0].encode('utf-8'))

    def test_download_all_excludes_markers(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = self.KEYS + [
            'outputs/1/uid1/_SUCCESS',
            'outputs/1/uid1/_RUNNING',
        ]
        mock_storage.get_object.side_effect = lambda key: {'Body': io.BytesIO(b'x')}
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(91)
        zf = zipfile.ZipFile(io.BytesIO(b''.join(response.streaming_content)))
        self.assertNotIn('_SUCCESS', zf.namelist())
        self.assertNotIn('_RUNNING', zf.namelist())

    def test_404_when_no_outputs(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = []
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(91)
        self.assertEqual(response.status_code, 404)

    def test_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(91)
        self.assertEqual(response.status_code, 403)

    def test_405_on_non_get(self):
        response = self.client.post('/apps/fimeval-gui/api/jobs/91/download-all/')
        self.assertEqual(response.status_code, 405)

    def test_requires_login(self):
        client = self.get_test_client()
        response = client.get('/apps/fimeval-gui/api/jobs/91/download-all/')
        self.assertIn(response.status_code, [302, 403])

    def test_503_on_s3_error(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'down'}}, 'ListObjectsV2'
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(91)
        self.assertEqual(response.status_code, 503)


class TestBootstrapEndpoint(TethysTestCase):
    CSV = (
        'CSI,POD,FAR,F1,MCC,Kappa,Accuracy,iteration\n'
        '0.1,0.5,0.4,0.5,0.4,0.4,0.9,1\n'
        '0.2,0.5,0.4,0.5,0.4,0.4,0.9,2\n'
        '0.3,0.5,0.4,0.5,0.4,0.4,0.9,3\n'
        '0.4,0.5,0.4,0.5,0.4,0.4,0.9,4\n'
        '0.5,0.5,0.4,0.5,0.4,0.4,0.9,5\n'
    )
    KEY = 'outputs/1/uid1/case_study/bootstrap/Random_Sampling/random_candidate_0.csv'
    OTHER_KEY = 'outputs/1/uid1/case_study/bootstrap/EvaluationMetrics/EvaluationMetrics.csv'

    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='laura', password='pw', email='l@b.com')
        self.other = self.create_test_user(username='mike', password='pw', email='m@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, upload_id='uid1', user_id='1', user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 92
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': upload_id, 'user_id': user_id, 'method': 'bootstrap'}
        return job

    def _storage(self, csv_text=None, keys=None):
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = keys if keys is not None else [self.OTHER_KEY, self.KEY]
        mock_storage.get_object.side_effect = lambda key: {
            'Body': io.BytesIO((csv_text if csv_text is not None else self.CSV).encode('utf-8'))
        }
        return mock_storage

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/bootstrap/')

    def test_returns_box_stats(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=self._storage()):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['candidates'], ['candidate_0'])
        self.assertEqual(body['metrics'], ['CSI', 'POD', 'FAR', 'F1', 'MCC', 'Kappa', 'Accuracy'])
        csi = body['stats']['candidate_0']['CSI']
        self.assertAlmostEqual(csi['median'], 0.3)
        self.assertAlmostEqual(csi['q1'], 0.2)
        self.assertAlmostEqual(csi['q3'], 0.4)
        self.assertAlmostEqual(csi['min'], 0.1)
        self.assertAlmostEqual(csi['max'], 0.5)
        self.assertEqual(csi['outliers'], [])
        self.assertEqual(csi['n'], 5)

    # Dipsikha (2026-09-08): the sampling CSV now carries more scores; compute
    # medians/box stats for EVERY score column, not a fixed subset. The index
    # column (iteration) must be excluded.
    ALL_SCORES_CSV = (
        'FN,TN,CSI,POD,Accuracy,FNR,Precision,Sensitivity,F1,MCC,Kappa,iteration\n'
        '10,90,0.1,0.5,0.9,0.2,0.6,0.5,0.5,0.4,0.4,1\n'
        '20,80,0.2,0.5,0.9,0.2,0.6,0.5,0.5,0.4,0.4,2\n'
        '30,70,0.3,0.5,0.9,0.2,0.6,0.5,0.5,0.4,0.4,3\n'
        '40,60,0.4,0.5,0.9,0.2,0.6,0.5,0.5,0.4,0.4,4\n'
        '50,50,0.5,0.5,0.9,0.2,0.6,0.5,0.5,0.4,0.4,5\n'
    )

    def test_computes_median_for_all_csv_scores(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage',
                   return_value=self._storage(csv_text=self.ALL_SCORES_CSV)):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        # Every score column, in CSV order; the iteration index column excluded.
        self.assertEqual(
            body['metrics'],
            ['FN', 'TN', 'CSI', 'POD', 'Accuracy', 'FNR', 'Precision', 'Sensitivity', 'F1', 'MCC', 'Kappa'],
        )
        self.assertNotIn('iteration', body['metrics'])
        st = body['stats']['candidate_0']
        self.assertAlmostEqual(st['Precision']['median'], 0.6)
        self.assertAlmostEqual(st['Sensitivity']['median'], 0.5)
        self.assertAlmostEqual(st['FNR']['median'], 0.2)
        self.assertAlmostEqual(st['FN']['median'], 30)   # raw counts get medians too
        self.assertAlmostEqual(st['CSI']['median'], 0.3)

    def test_returns_box_stats_for_stratified(self):
        # FE50: box plots must work for stratified sampling, not just random.
        key = 'outputs/1/uid1/case_study/bootstrap/Stratified_Sampling/stratified_candidate_0.csv'
        job = self._make_job()
        job.extended_properties['sub_method'] = 'stratified'
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage',
                   return_value=self._storage(keys=[self.OTHER_KEY, key])):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['candidates'], ['candidate_0'])
        self.assertAlmostEqual(body['stats']['candidate_0']['CSI']['median'], 0.3)

    def test_returns_box_stats_for_systematic(self):
        # FE50: box plots must work for systematic sampling too.
        key = 'outputs/1/uid1/case_study/bootstrap/Systematic_Sampling/systematic_candidate_0.csv'
        job = self._make_job()
        job.extended_properties['sub_method'] = 'systematic'
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage',
                   return_value=self._storage(keys=[self.OTHER_KEY, key])):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['candidates'], ['candidate_0'])
        self.assertAlmostEqual(body['stats']['candidate_0']['CSI']['median'], 0.3)

    def test_reads_only_this_runs_outputs(self):
        # Re-evaluate isolation: a job with a run_id must read its own run's
        # sampling CSV (outputs/.../<run_id>/...), not a stale one left in the
        # flat / previous-run prefix.
        job = self._make_job()
        job.extended_properties['run_id'] = 'runB'
        keys = [
            'outputs/1/uid1/case_study/bootstrap/Systematic_Sampling/systematic_candidate_0.csv',  # stale, flat prefix
            'outputs/1/uid1/runB/case_study/bootstrap/Random_Sampling/random_candidate_0.csv',      # this run
        ]
        storage = MagicMock()
        storage.list_prefix.side_effect = lambda p: [k for k in keys if k.startswith(p)]
        storage.get_object.side_effect = lambda key: {
            'Body': io.BytesIO(self.CSV.encode('utf-8'))
        }
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=storage):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 200)
        storage.list_prefix.assert_called_with('outputs/1/uid1/runB/')
        self.assertEqual(json.loads(response.content)['candidates'], ['candidate_0'])

    def test_detects_outliers(self):
        csv_text = (
            'CSI,POD,FAR,F1,MCC,Kappa,Accuracy,iteration\n'
            '0.1,0.5,0.4,0.5,0.4,0.4,0.9,1\n'
            '0.2,0.5,0.4,0.5,0.4,0.4,0.9,2\n'
            '0.3,0.5,0.4,0.5,0.4,0.4,0.9,3\n'
            '0.4,0.5,0.4,0.5,0.4,0.4,0.9,4\n'
            '5.0,0.5,0.4,0.5,0.4,0.4,0.9,5\n'
        )
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=self._storage(csv_text=csv_text)):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        csi = json.loads(response.content)['stats']['candidate_0']['CSI']
        self.assertIn(5.0, csi['outliers'])
        self.assertAlmostEqual(csi['max'], 0.4)

    def test_404_when_no_random_sampling(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=self._storage(keys=[self.OTHER_KEY])):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 404)

    def test_403_for_other_users_job(self):
        from tethys_sdk.jobs import DaskJob
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.DoesNotExist = DaskJob.DoesNotExist
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 403)

    def test_405_on_non_get(self):
        response = self.client.post('/apps/fimeval-gui/api/jobs/92/bootstrap/')
        self.assertEqual(response.status_code, 405)

    def test_requires_login(self):
        client = self.get_test_client()
        response = client.get('/apps/fimeval-gui/api/jobs/92/bootstrap/')
        self.assertIn(response.status_code, [302, 403])

    def test_503_on_s3_error(self):
        job = self._make_job()
        mock_storage = MagicMock()
        mock_storage.list_prefix.side_effect = ClientError(
            {'Error': {'Code': 'ServiceUnavailable', 'Message': 'down'}}, 'ListObjectsV2'
        )
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(92)
        self.assertEqual(response.status_code, 503)


class TestPresignAppendToExistingUpload(TethysTestCase):
    """FIMEVAL-BE53: POST /api/upload/presign with an ``upload_id`` adds candidates
    (+ optional boundary) to an upload whose benchmark is already staged — the
    FIMbench handoff (BE52) stages the benchmark first, then the SPA adds the rest."""

    URL = '/apps/fimeval-gui/api/upload/presign/'

    def setUp(self):
        super().setUp()
        self.mock_s3 = mock_aws()
        self.mock_s3.start()
        self.s3 = boto3.client('s3', region_name='us-east-1')
        self.s3.create_bucket(Bucket=BUCKET)
        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        self.mock_app.get_custom_setting.side_effect = _app_settings_side_effect
        self.user = self.create_test_user(username='apnd', password='pw', email='a@b.com')
        self.other = self.create_test_user(username='someone', password='pw', email='s@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.app_patcher.stop()
        self.mock_s3.stop()
        super().tearDown()

    def _stage(self, user=None, upload_id=None, benchmark=True, candidates=0, names=None):
        from tethysapp.fimeval_gui.controllers import _upload_prefix
        user = user or self.user
        upload_id = upload_id or str(uuid.uuid4())
        prefix = _upload_prefix(str(user.id), upload_id)
        if benchmark:
            self.s3.put_object(Bucket=BUCKET, Key=prefix + 'benchmark.tif', Body=b'II*\x00')
        for i in range(candidates):
            self.s3.put_object(Bucket=BUCKET, Key=prefix + f'candidate_{i}.tif', Body=b'II*\x00')
        manifest = {'names': names if names is not None else {'benchmark.tif': 'site 42'}, 'source': 'fimbench'}
        self.s3.put_object(Bucket=BUCKET, Key=prefix + 'manifest.json', Body=json.dumps(manifest).encode())
        return upload_id, prefix

    def _post(self, body):
        return self.client.post(self.URL, data=json.dumps(body), content_type='application/json')

    def _manifest(self, prefix):
        return json.loads(self.s3.get_object(Bucket=BUCKET, Key=prefix + 'manifest.json')['Body'].read())

    def test_append_candidates_to_own_staged_upload(self):
        upload_id, prefix = self._stage()
        r = self._post({'upload_id': upload_id, 'candidates': ['hand_fim.tif', 'model_b.tif']})
        self.assertEqual(r.status_code, 200, r.content)
        body = json.loads(r.content)
        self.assertEqual(body['upload_id'], upload_id)
        fields = [t['field'] for t in body['targets']]
        self.assertEqual(fields, ['candidate', 'candidate'])
        self.assertEqual([t['key'] for t in body['targets']],
                         [prefix + 'candidate_0.tif', prefix + 'candidate_1.tif'])
        for t in body['targets']:
            self.assertIn('candidate_', t['url'])
        m = self._manifest(prefix)
        self.assertEqual(m['names']['benchmark.tif'], 'site 42')   # merged, not overwritten
        self.assertEqual(m['names']['candidate_0.tif'], 'hand_fim.tif')
        self.assertEqual(m['names']['candidate_1.tif'], 'model_b.tif')
        self.assertEqual(m['source'], 'fimbench')

    def test_append_numbering_continues_after_existing_candidates(self):
        upload_id, prefix = self._stage(candidates=2)
        r = self._post({'upload_id': upload_id, 'candidates': ['third.tif']})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(r.content)['targets'][0]['key'], prefix + 'candidate_2.tif')

    def test_append_accepts_boundary_bundle(self):
        upload_id, prefix = self._stage()
        r = self._post({'upload_id': upload_id, 'candidates': ['c.tif'],
                        'boundary': ['aoi.shp', 'aoi.shx', 'aoi.dbf', 'aoi.prj']})
        self.assertEqual(r.status_code, 200)
        keys = [t['key'] for t in json.loads(r.content)['targets'] if t['field'] == 'boundary']
        self.assertEqual(keys, [prefix + 'boundary/' + n for n in ('aoi.shp', 'aoi.shx', 'aoi.dbf', 'aoi.prj')])

    def test_append_to_another_users_upload_is_404(self):
        upload_id, _ = self._stage(user=self.other)
        r = self._post({'upload_id': upload_id, 'candidates': ['c.tif']})
        self.assertEqual(r.status_code, 404)

    def test_append_to_unknown_upload_is_404(self):
        r = self._post({'upload_id': str(uuid.uuid4()), 'candidates': ['c.tif']})
        self.assertEqual(r.status_code, 404)

    def test_append_rejects_malformed_upload_id(self):
        r = self._post({'upload_id': '../../etc', 'candidates': ['c.tif']})
        self.assertEqual(r.status_code, 400)

    def test_append_without_staged_benchmark_is_400(self):
        upload_id, _ = self._stage(benchmark=False)
        r = self._post({'upload_id': upload_id, 'candidates': ['c.tif']})
        self.assertEqual(r.status_code, 400)
        self.assertIn('benchmark', json.loads(r.content)['error'])

    def test_append_requires_candidates(self):
        upload_id, _ = self._stage()
        r = self._post({'upload_id': upload_id, 'candidates': []})
        self.assertEqual(r.status_code, 400)

    def test_append_refuses_a_second_benchmark(self):
        upload_id, _ = self._stage()
        r = self._post({'upload_id': upload_id, 'benchmark': 'other_BM.tif', 'candidates': ['c.tif']})
        self.assertEqual(r.status_code, 400)

    def test_append_validates_like_fresh_path(self):
        upload_id, _ = self._stage()
        bad_ext = self._post({'upload_id': upload_id, 'candidates': ['c.png']})
        self.assertEqual(bad_ext.status_code, 400)
        too_many = self._post({'upload_id': upload_id, 'candidates': [f'c{i}.tif' for i in range(50)]})
        self.assertEqual(too_many.status_code, 400)
        no_shp = self._post({'upload_id': upload_id, 'candidates': ['c.tif'], 'boundary': ['aoi.dbf']})
        self.assertEqual(no_shp.status_code, 400)


class TestPresignEndpoint(TethysTestCase):
    """POST /api/upload/presign mints presigned PUT URLs so the browser uploads
    files directly to MinIO; Django never receives the bytes."""

    URL = '/apps/fimeval-gui/api/upload/presign/'

    def setUp(self):
        super().setUp()
        self.mock_s3 = mock_aws()
        self.mock_s3.start()
        boto3.client('s3', region_name='us-east-1').create_bucket(Bucket=BUCKET)

        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        self.mock_app.get_custom_setting.side_effect = _app_settings_side_effect

        self.user = self.create_test_user(username='pam', password='pw', email='p@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.app_patcher.stop()
        self.mock_s3.stop()
        super().tearDown()

    def _post(self, manifest):
        return self.client.post(
            self.URL, data=json.dumps(manifest), content_type='application/json',
        )

    def _targets_by_field(self, body):
        result = {'benchmark': [], 'candidate': [], 'boundary': []}
        for t in body['targets']:
            result[t['field']].append(t)
        return result

    def test_returns_upload_id_and_targets(self):
        response = self._post({
            'benchmark': 'benchmark_2024.tif',
            'candidates': ['candidate_A.tif'],
        })
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertIn('upload_id', body)
        by_field = self._targets_by_field(body)
        self.assertEqual(len(by_field['benchmark']), 1)
        self.assertEqual(len(by_field['candidate']), 1)

    def test_targets_carry_scoped_keys_and_urls(self):
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': ['c0.tif', 'c1.tif'],
        })
        body = json.loads(response.content)
        upload_id = body['upload_id']
        user_id = str(self.user.id)
        prefix = f'uploads/{user_id}/{upload_id}/'
        by_field = self._targets_by_field(body)

        self.assertEqual(by_field['benchmark'][0]['key'], prefix + 'benchmark.tif')
        cand_keys = sorted(t['key'] for t in by_field['candidate'])
        self.assertEqual(cand_keys, [prefix + 'candidate_0.tif', prefix + 'candidate_1.tif'])
        for t in body['targets']:
            self.assertIsInstance(t['url'], str)
            self.assertIn(t['key'], t['url'])

    def test_presign_stores_no_file_bytes(self):
        """Presigning must not put any uploaded file bytes in storage — the
        browser uploads directly. Only a small manifest.json (original filenames)
        is written; never benchmark.tif / candidate_*.tif bytes."""
        self._post({'benchmark': 'b.tif', 'candidates': ['c0.tif']})
        keys = [
            o['Key']
            for o in boto3.client('s3', region_name='us-east-1')
            .list_objects_v2(Bucket=BUCKET, Prefix='uploads/')
            .get('Contents', [])
        ]
        self.assertTrue(keys, 'expected the manifest to be written')
        self.assertTrue(all(k.endswith('/manifest.json') for k in keys), keys)

    def test_presign_writes_manifest_of_original_names(self):
        response = self._post(
            {'benchmark': 'PSS_bench.tif', 'candidates': ['OWP.tif']}
        )
        upload_id = json.loads(response.content)['upload_id']
        key = f'uploads/{self.user.id}/{upload_id}/manifest.json'
        obj = boto3.client('s3', region_name='us-east-1').get_object(
            Bucket=BUCKET, Key=key
        )
        names = json.loads(obj['Body'].read())['names']
        self.assertEqual(names['benchmark.tif'], 'PSS_bench.tif')
        self.assertEqual(names['candidate_0.tif'], 'OWP.tif')

    def test_boundary_targets_included(self):
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': ['c0.tif'],
            'boundary': ['aoi.shp', 'aoi.shx', 'aoi.dbf', 'aoi.prj'],
        })
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        by_field = self._targets_by_field(body)
        names = sorted(t['key'].rsplit('/', 1)[-1] for t in by_field['boundary'])
        self.assertEqual(names, ['aoi.dbf', 'aoi.prj', 'aoi.shp', 'aoi.shx'])
        for t in by_field['boundary']:
            self.assertIn('/boundary/', t['key'])

    def test_rejects_non_raster_benchmark(self):
        response = self._post({'benchmark': 'notes.txt', 'candidates': ['c0.tif']})
        self.assertEqual(response.status_code, 400)

    def test_rejects_too_many_candidates(self):
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': [f'c{i}.tif' for i in range(11)],
        })
        self.assertEqual(response.status_code, 400)

    def test_boundary_requires_shp(self):
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': ['c0.tif'],
            'boundary': ['aoi.dbf', 'aoi.prj'],
        })
        self.assertEqual(response.status_code, 400)

    def test_boundary_rejects_unsupported_ext(self):
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': ['c0.tif'],
            'boundary': ['aoi.shp', 'aoi.exe'],
        })
        self.assertEqual(response.status_code, 400)

    def test_boundary_incomplete_bundle_names_missing_parts(self):
        # BE49: the SPA uploads via presign, so this is where Dipsikha's lone
        # .shp must be stopped.
        response = self._post({
            'benchmark': 'b.tif',
            'candidates': ['c0.tif'],
            'boundary': ['aoi.shp', 'aoi.dbf'],
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content)['error'],
            'shapefile bundle incomplete — missing .shx, .prj',
        )

    def test_missing_benchmark_returns_400(self):
        response = self._post({'candidates': ['c0.tif']})
        self.assertEqual(response.status_code, 400)

    def test_missing_candidates_returns_400(self):
        response = self._post({'benchmark': 'b.tif'})
        self.assertEqual(response.status_code, 400)

    def test_invalid_json_returns_400(self):
        response = self.client.post(
            self.URL, data='not json', content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_wrong_method_returns_405(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)

    def test_requires_login(self):
        client = self.get_test_client()
        response = client.post(
            self.URL, data=json.dumps({'benchmark': 'b.tif', 'candidates': ['c0.tif']}),
            content_type='application/json',
        )
        self.assertIn(response.status_code, [302, 403])


class TestTileJsonEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='tj', password='pw', email='t@b.com')
        self.other = self.create_test_user(username='tj2', password='pw', email='t2@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 77
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': 'uid1', 'user_id': '1'}
        return job

    def _local_cog(self):
        """Write a tiny EPSG:5070 COG to a temp file; return its path."""
        import tempfile, numpy as np, rasterio
        from rasterio.transform import from_origin
        from rasterio.shutil import copy as rio_copy
        raw = tempfile.NamedTemporaryFile(suffix='.tif', delete=False).name
        with rasterio.open(
            raw, 'w', driver='GTiff', height=64, width=64, count=1, dtype='uint8',
            crs='EPSG:5070', transform=from_origin(1_600_000, 1_530_000, 10, 10),
        ) as ds:
            ds.write(np.full((64, 64), 4, dtype='uint8'), 1)
        cog = tempfile.NamedTemporaryFile(suffix='.tif', delete=False).name
        rio_copy(raw, cog, driver='COG')
        return cog

    def _get(self, job_id):
        # Tethys always forces a trailing slash onto registered routes (see the
        # sibling endpoint tests above), so the resolved path is .../tiles.json/.
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/tiles.json/')

    def test_tilejson_returns_bounds_and_template(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(len(body['bounds']), 4)
        self.assertTrue(body['tiles'][0].endswith('/tiles/{z}/{x}/{y}.png/'))
        self.assertIn('minzoom', body)

    def test_tilejson_bounds_are_finite_and_local(self):
        # Regression: with PROJ_NETWORK=ON (conda's default) PROJ tries to fetch a
        # NAD83 datum grid from its CDN for EPSG:5070 -> WGS84; when that fetch
        # fails/times out the transform yields inf and rio-tiler silently falls back
        # to whole-world bounds + zoom 0 -> the UI shows a blank world map. The app
        # must force PROJ_NETWORK=OFF (as the worker does, BE28) so the bounds are
        # the raster's real footprint.
        import math
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertTrue(all(math.isfinite(b) for b in body['bounds']), body['bounds'])
        self.assertNotEqual(body['bounds'], [-180.0, -90.0, 180.0, 90.0])
        # The test COG sits in CONUS (Albers 1_600_000, 1_530_000): lon in (-125, -65).
        self.assertTrue(-125 < body['bounds'][0] < -65, body['bounds'])
        self.assertGreater(body['minzoom'], 0)

    def test_tilejson_404_when_bounds_unresolvable(self):
        # Defense in depth: if the geographic bounds still come back as the
        # whole-world fallback, refuse to serve a TileJSON (the frontend hides the
        # panel) rather than rendering a misleading blank world map.
        job = self._make_job()
        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.get_geographic_bounds.return_value = (-180.0, -90.0, 180.0, 90.0)
        fake.minzoom, fake.maxzoom = 0, 24
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value='/x.tif'), \
             patch('rio_tiler.io.Reader', return_value=fake):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 404)

    def test_tilejson_404_when_no_cog(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src',
                   return_value='/nonexistent/x.tif'):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 404)

    def test_tilejson_403_for_other_users_job(self):
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 403)

    def test_tilejson_template_resolves_to_tile_endpoint(self):
        # End-to-end consistency: the tile URL template the frontend receives
        # must resolve directly to the tile endpoint (200), not a redirect or
        # 404, so MapLibre never has to follow a per-tile 301.
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            tilejson_response = self._get(77)
            template = json.loads(tilejson_response.content)['tiles'][0]
            tile_url = template.replace('{z}/{x}/{y}', '0/0/0')
            response = self.client.get(tile_url)
        self.assertEqual(response.status_code, 200)

    def _get_tile(self, job_id, z, x, y):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/tiles/{z}/{x}/{y}.png/')

    def test_tile_in_bounds_returns_png(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 0, 0, 0)  # z0 world tile always intersects
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content[:8] == b'\x89PNG\r\n\x1a\n')

    def test_tile_out_of_bounds_returns_204(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 12, 0, 0)  # far from CONUS
        self.assertEqual(response.status_code, 204)

    def test_tile_404_when_no_cog(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src',
                   return_value='/nonexistent/x.tif'):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 0, 0, 0)
        self.assertEqual(response.status_code, 404)


class TestBasemapsEndpoint(TethysTestCase):
    URL = '/apps/fimeval-gui/api/basemaps/'

    def setUp(self):
        super().setUp()
        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        self.user = self.create_test_user(username='bm', password='pw', email='bm@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.app_patcher.stop()
        super().tearDown()

    def _set_setting(self, value):
        self.mock_app.get_custom_setting.side_effect = (
            lambda name: value if name == 'basemap_layers' else None
        )

    def _get(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.content)

    def test_blank_setting_returns_all_presets_satellite_first(self):
        self._set_setting(None)
        body = self._get()
        keys = [layer['key'] for layer in body['layers']]
        self.assertEqual(keys, ['satellite', 'street', 'topographic'])
        self.assertEqual(body['default'], 'satellite')
        # Each layer carries what the frontend needs to render it.
        for layer in body['layers']:
            self.assertTrue(layer['label'])
            self.assertIn('{z}', layer['url'])
            self.assertTrue(layer['attribution'])

    def test_setting_selects_and_orders_layers(self):
        self._set_setting('street, satellite')
        body = self._get()
        self.assertEqual([l['key'] for l in body['layers']], ['street', 'satellite'])
        # Satellite is present -> it stays the default selection.
        self.assertEqual(body['default'], 'satellite')

    def test_unknown_keys_filtered_default_is_first_present(self):
        self._set_setting('street, bogus, topographic')
        body = self._get()
        self.assertEqual([l['key'] for l in body['layers']], ['street', 'topographic'])
        # Satellite absent -> default falls back to the first configured layer.
        self.assertEqual(body['default'], 'street')

    def test_all_unknown_keys_falls_back_to_all_presets(self):
        self._set_setting('bogus, nope')
        body = self._get()
        self.assertEqual([l['key'] for l in body['layers']], ['satellite', 'street', 'topographic'])
        self.assertEqual(body['default'], 'satellite')

    def test_post_not_allowed(self):
        self._set_setting(None)
        resp = self.client.post(self.URL)
        self.assertEqual(resp.status_code, 405)


class TestListJobsEndpoint(TethysTestCase):
    URL = '/apps/fimeval-gui/api/jobs/'

    def setUp(self):
        super().setUp()
        self.app_patcher = patch('tethysapp.fimeval_gui.controllers.App')
        self.mock_app = self.app_patcher.start()
        # The list resolves every non-terminal job against the worker's S3 markers
        # (_resolve_marker_status). With App mocked, a real S3 client can't be built
        # from the mock settings, so stub storage with no markers present: a 'RUN'
        # job then stays 'running' on its (fresh) creation time.
        self.storage_patcher = patch('tethysapp.fimeval_gui.controllers._get_storage')
        self.storage_patcher.start().return_value.etag.return_value = None
        self.user = self.create_test_user(username='lister', password='pw', email='l@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def tearDown(self):
        self.storage_patcher.stop()
        self.app_patcher.stop()
        super().tearDown()

    def _job(self, jid, method, status_code, user=None):
        from tethys_sdk.jobs import DaskJob
        from django.utils import timezone
        j = MagicMock(spec=DaskJob)
        j.id = jid
        j.user = user if user is not None else self.user
        j.extended_properties = {
            'upload_id': f'u{jid}', 'user_id': str(j.user.id), 'method': method,
        }
        j.creation_time = timezone.now()
        j._status = status_code
        return j

    def _set_jobs(self, jobs):
        self.mock_app.get_job_manager.return_value.list_jobs.return_value = jobs

    def test_get_jobs_lists_mine_newest_first(self):
        self._set_jobs([self._job(51, 'bootstrap', 'COM'), self._job(52, 'AOI', 'RUN')])
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        jobs = json.loads(resp.content)['jobs']
        self.assertEqual([j['job_id'] for j in jobs], [52, 51])   # newest first
        self.assertEqual(jobs[1]['method'], 'bootstrap')
        self.assertEqual(jobs[0]['status'], 'running')
        self.assertEqual(jobs[0]['upload_id'], 'u52')

    def test_get_jobs_excludes_other_users(self):
        other = self.create_test_user(username='intruder', password='pw', email='i@b.com')
        self._set_jobs([
            self._job(60, 'bootstrap', 'COM'),
            self._job(61, 'AOI', 'COM', user=other),
        ])
        resp = self.client.get(self.URL)
        ids = [j['job_id'] for j in json.loads(resp.content)['jobs']]
        self.assertEqual(ids, [60])

    def test_get_jobs_empty(self):
        self._set_jobs([])
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content)['jobs'], [])

    def test_put_not_allowed(self):
        resp = self.client.put(self.URL)
        self.assertEqual(resp.status_code, 405)


class TestMissingShapefileParts(SimpleTestCase):
    """BE49: ``_missing_shapefile_parts`` names which of the four required
    shapefile parts (.shp/.shx/.dbf/.prj, sharing the .shp's stem) are absent,
    so every entry point can reject an incomplete AOI bundle with a message
    the user can act on. Pure function; no storage involved."""

    def _missing(self, names):
        from tethysapp.fimeval_gui.controllers import _missing_shapefile_parts
        return _missing_shapefile_parts(names)

    def test_complete_bundle_has_nothing_missing(self):
        self.assertEqual(self._missing(['aoi.shp', 'aoi.shx', 'aoi.dbf', 'aoi.prj']), [])

    def test_shp_alone_is_missing_the_three_sidecars_in_order(self):
        # Dipsikha's 2026-10-08 case: only the .shp uploaded.
        self.assertEqual(self._missing(['aoi.shp']), ['.shx', '.dbf', '.prj'])

    def test_missing_prj_only(self):
        self.assertEqual(self._missing(['aoi.shp', 'aoi.shx', 'aoi.dbf']), ['.prj'])

    def test_sidecars_without_shp_are_missing_the_shp(self):
        self.assertEqual(self._missing(['aoi.shx', 'aoi.dbf', 'aoi.prj']), ['.shp'])

    def test_sidecar_with_a_different_stem_counts_as_missing(self):
        self.assertEqual(
            self._missing(['aoi.shp', 'other.shx', 'aoi.dbf', 'aoi.prj']), ['.shx'],
        )

    def test_extension_and_stem_matching_is_case_insensitive(self):
        self.assertEqual(self._missing(['AOI.SHP', 'aoi.shx', 'Aoi.DBF', 'aoi.prj']), [])

    def test_optional_sidecars_are_ignored(self):
        self.assertEqual(
            self._missing(['aoi.shp', 'aoi.shx', 'aoi.dbf', 'aoi.prj', 'aoi.cpg', 'aoi.sbn']),
            [],
        )

    def test_accepts_full_storage_keys(self):
        # Submit checks object keys, not bare filenames.
        keys = [f'uploads/7/u1/boundary/aoi{e}' for e in ('.shp', '.shx', '.dbf', '.prj')]
        self.assertEqual(self._missing(keys), [])

    def test_empty_list_is_missing_everything(self):
        self.assertEqual(self._missing([]), ['.shp', '.shx', '.dbf', '.prj'])
