"""FIMEVAL-BE48: ``DELETE api/jobs/{id}`` removes a run, its outputs and (when no
other run shares it) its uploaded inputs."""
import json
from unittest.mock import MagicMock, patch

from django.utils import timezone
from tethys_sdk.testing import TethysTestCase

CTRL = 'tethysapp.fimeval_gui.controllers'


class TestDeleteJobEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='del', password='pw', email='d@b.com')
        self.other = self.create_test_user(username='other', password='pw', email='o@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

        self.app_patcher = patch(f'{CTRL}.App')
        self.mock_app = self.app_patcher.start()
        self.dj_patcher = patch(f'{CTRL}.DaskJob')
        self.mock_dj = self.dj_patcher.start()
        self.storage = MagicMock()
        self.storage.etag.return_value = None  # no markers unless a test sets them
        self.storage.list_prefix.return_value = []
        self.storage_patcher = patch(f'{CTRL}._get_storage', return_value=self.storage)
        self.storage_patcher.start()

    def tearDown(self):
        self.storage_patcher.stop()
        self.dj_patcher.stop()
        self.app_patcher.stop()
        super().tearDown()

    def _job(self, jid, upload_id='u1', run_id='r1', status='COM', user=None):
        from tethys_sdk.jobs import DaskJob
        j = MagicMock(spec=DaskJob)
        j.id = jid
        j.user = user if user is not None else self.user
        props = {'upload_id': upload_id, 'user_id': str(j.user.id)}
        if run_id:
            props['run_id'] = run_id
        j.extended_properties = props
        j._status = status
        j.creation_time = timezone.now()
        return j

    def _setup(self, target, others=()):
        """*target* is the job being deleted; *others* are the user's other runs."""
        self.mock_dj.objects.get.return_value = target
        self.mock_dj.DoesNotExist = type('DoesNotExist', (Exception,), {})
        self.mock_app.get_job_manager.return_value.list_jobs.return_value = [target, *others]

    def _delete(self, jid):
        return self.client.delete(f'/apps/fimeval-gui/api/jobs/{jid}/')

    def _deleted_keys(self):
        keys = []
        for call in self.storage.delete_keys.call_args_list:
            keys.extend(call.args[0])
        return keys

    def test_deletes_outputs_uploads_and_row(self):
        uid = str(self.user.id)
        job = self._job(7)
        self._setup(job)
        out = [f'outputs/{uid}/u1/r1/_SUCCESS', f'outputs/{uid}/u1/r1/EvaluationMetrics.csv']
        up = [f'uploads/{uid}/u1/benchmark.tif', f'uploads/{uid}/u1/candidates/c_0.tif']
        self.storage.list_prefix.side_effect = lambda p: {
            f'outputs/{uid}/u1/r1/': out, f'uploads/{uid}/u1/': up,
        }.get(p, [])

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content), {'deleted': 7})
        self.assertCountEqual(self._deleted_keys(), out + up)
        job.delete.assert_called_once()

    def test_keeps_shared_upload_when_another_run_uses_it(self):
        # FE41 Re-evaluate: two runs on one upload_id; deleting one keeps the inputs.
        uid = str(self.user.id)
        job = self._job(7, run_id='r1')
        sibling = self._job(8, run_id='r2')
        self._setup(job, [sibling])
        self.storage.list_prefix.side_effect = lambda p: {
            f'outputs/{uid}/u1/r1/': [f'outputs/{uid}/u1/r1/_SUCCESS'],
            f'uploads/{uid}/u1/': [f'uploads/{uid}/u1/benchmark.tif'],
        }.get(p, [])

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._deleted_keys(), [f'outputs/{uid}/u1/r1/_SUCCESS'])
        listed = [c.args[0] for c in self.storage.list_prefix.call_args_list]
        self.assertNotIn(f'uploads/{uid}/u1/', listed)
        job.delete.assert_called_once()

    def test_legacy_run_spares_other_runs_outputs_under_its_prefix(self):
        # A run_id-less (legacy) run's outputs live at outputs/<user>/<upload>/,
        # which also holds a later re-evaluation's <run_id>/ folder.
        uid = str(self.user.id)
        legacy = self._job(7, run_id=None)
        rerun = self._job(8, run_id='r2')
        self._setup(legacy, [rerun])
        self.storage.list_prefix.side_effect = lambda p: {
            f'outputs/{uid}/u1/': [
                f'outputs/{uid}/u1/_SUCCESS',
                f'outputs/{uid}/u1/case_study/EvaluationMetrics.csv',
                f'outputs/{uid}/u1/r2/_SUCCESS',
            ],
        }.get(p, [])

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 200)
        self.assertCountEqual(self._deleted_keys(), [
            f'outputs/{uid}/u1/_SUCCESS',
            f'outputs/{uid}/u1/case_study/EvaluationMetrics.csv',
        ])

    def test_other_users_job_is_404_and_untouched(self):
        job = self._job(7, user=self.other)
        self._setup(job)

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 404)
        self.storage.delete_keys.assert_not_called()
        job.delete.assert_not_called()

    def test_unknown_job_is_404(self):
        self.mock_dj.DoesNotExist = type('DoesNotExist', (Exception,), {})
        self.mock_dj.objects.get.side_effect = self.mock_dj.DoesNotExist

        resp = self._delete(999)

        self.assertEqual(resp.status_code, 404)

    def test_active_run_is_409_and_untouched(self):
        job = self._job(7, status='RUN')  # fresh, no terminal marker → still running
        self._setup(job)

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 409)
        self.assertIn('still running', json.loads(resp.content)['error'])
        self.storage.delete_keys.assert_not_called()
        job.delete.assert_not_called()

    def test_storage_failure_is_503_and_keeps_the_row(self):
        from botocore.exceptions import BotoCoreError
        job = self._job(7)
        self._setup(job)
        self.storage.list_prefix.side_effect = BotoCoreError()

        resp = self._delete(7)

        self.assertEqual(resp.status_code, 503)
        job.delete.assert_not_called()  # the user can retry

    def test_get_still_returns_status(self):
        # DELETE shares the URL with the status endpoint; GET must be unaffected.
        job = self._job(7)
        job.key = None
        job.completion_time = None
        self.storage.get_object.side_effect = KeyError  # no inputs.json
        self._setup(job)

        resp = self.client.get('/apps/fimeval-gui/api/jobs/7/')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content)['job_id'], 7)

    def test_put_is_405(self):
        self._setup(self._job(7))
        self.assertEqual(self.client.put('/apps/fimeval-gui/api/jobs/7/').status_code, 405)
