# FIMeval — Standalone Dask Execution + Live Future Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> NOTE: design specs/plans under `docs/superpowers/` are gitignored (local only) — do NOT commit them.

**Goal:** Execute the evaluation via our own Dask `Client` and report status from the held `Future` (with a MinIO fallback that logs when it engages), so the Running step gets a trustworthy `running/complete/error` signal instead of relying on the non-ticking Tethys job monitor.

**Architecture:** A new `job_runner.py` owns a cached `distributed.Client` + an in-memory `{job_id: Future}` registry. `api_jobs_submit` keeps the Tethys `DaskJob` record (identity + `extended_properties`) but submits via `job_runner` instead of `job.execute`. `api_job_status` reads `job_runner.future_state(job.id)`; when no Future is held it logs once and falls back to the existing MinIO output check.

**Tech Stack:** Tethys 4 / Django, `distributed` (Dask), MinIO. Backend only — no frontend changes.

---

## Project-Specific Constraints (read before starting)

- Module-level imports for testability: tests patch `tethysapp.fimeval_gui.job_runner.<fn>`. `controllers.py` imports the module (`from tethysapp.fimeval_gui import job_runner`) and calls `job_runner.future_state(...)` etc., so patching the module attribute works.
- The held-Future registry + cached client are module-level globals in `job_runner`. Unit tests must `.clear()` them in `setUp` to isolate.
- Do NOT `fire_and_forget` — we must HOLD the Future reference (a dereferenced Future is GC'd; the scheduler then forgets the key and `Future(key)` reports `pending`).
- Backend test suite is currently 69 tests via `tethys manage test tethysapp/fimeval_gui/tests`. Each task must leave it green.
- Frontend is unchanged (FE4 already maps `status:'error'` → error screen). Confirm `npx tsc -b` + `npm run lint` still pass (no edits expected) at the end.

## File Structure

- **Create `tethysapp/fimeval_gui/job_runner.py`** — Dask client + future registry + `submit_evaluation` / `future_state` / `note_fallback`.
- **Create `tethysapp/fimeval_gui/tests/test_job_runner.py`** — unit tests for the above.
- **Modify `tethysapp/fimeval_gui/controllers.py`** — `api_jobs_submit` (submit via job_runner), `api_job_status` (future_state + logged MinIO fallback), import cleanup, remove the two status-map constants.
- **Modify `tethysapp/fimeval_gui/tests/test_api.py`** — update `TestSubmitEndpoint` + `TestStatusEndpoint`.

## Git / Commit Convention (project-specific)

**Commits require explicit user go-ahead; the user tests manually first.** No per-task commits. Implement all tasks, run the gates, then hand off for manual browser verification. One commit at the end after the user approves (Task 4). Do NOT commit the gitignored `docs/superpowers/` files.

---

### Task 1: `job_runner.py` + unit tests

**Files:**
- Create: `tethysapp/fimeval_gui/job_runner.py`
- Create: `tethysapp/fimeval_gui/tests/test_job_runner.py`

- [ ] **Step 1: Create `job_runner.py`**

```python
# tethysapp/fimeval_gui/job_runner.py
import logging

from distributed import Client

from tethysapp.fimeval_gui.app import App
from tethysapp.fimeval_gui.job_types.evaluate_fim import run_evaluate_fim_task

logger = logging.getLogger(__name__)

# In-memory job state. Lives in the submitting process only — status polls served
# by a different worker (or after a restart) won't see it, which is exactly when
# api_job_status falls back to the MinIO output check.
_client = None
_FUTURES = {}
_fallback_logged = set()

_DASK_TO_STATUS = {
    'pending':    'running',
    'processing': 'running',
    'finished':   'complete',
    'error':      'error',
    'cancelled':  'error',
    'lost':       'error',
}


def _get_client():
    """Lazily create and cache a Dask client to the configured scheduler.

    Reused across requests so submitted Futures stay referenced (and therefore
    readable) for the process's lifetime.
    """
    global _client
    if _client is None:
        scheduler = App.get_scheduler('dask_primary')
        _client = Client(scheduler.host, timeout='5s')
    return _client


def submit_evaluation(job_id, upload_id, user_id, method, s3_config):
    """Submit the evaluation directly to Dask and HOLD the Future.

    We keep the Future in `_FUTURES` so it isn't garbage-collected — a
    dereferenced Future is released and the scheduler forgets the key, after
    which its status is unrecoverable.
    """
    client = _get_client()
    future = client.submit(
        run_evaluate_fim_task,
        upload_id,
        user_id,
        method,
        s3_config,
        key=f'evaluate_fim_{job_id}',
    )
    _FUTURES[job_id] = future


def future_state(job_id):
    """Return 'running' | 'complete' | 'error' from the held Future, or None if
    we aren't holding one for this job (different worker / process restart)."""
    future = _FUTURES.get(job_id)
    if future is None:
        return None
    return _DASK_TO_STATUS.get(future.status, 'running')


def note_fallback(job_id):
    """Return True the first time a MinIO fallback is recorded for `job_id`
    (so the caller logs it once, not on every poll); False thereafter."""
    if job_id in _fallback_logged:
        return False
    _fallback_logged.add(job_id)
    return True
```

- [ ] **Step 2: Create `test_job_runner.py`**

```python
# tethysapp/fimeval_gui/tests/test_job_runner.py
import unittest
from unittest.mock import MagicMock, patch

from tethysapp.fimeval_gui import job_runner


class TestFutureState(unittest.TestCase):
    def setUp(self):
        job_runner._FUTURES.clear()

    def test_none_when_not_held(self):
        self.assertIsNone(job_runner.future_state(123))

    def test_finished_maps_to_complete(self):
        f = MagicMock(); f.status = 'finished'
        job_runner._FUTURES[1] = f
        self.assertEqual(job_runner.future_state(1), 'complete')

    def test_error_maps_to_error(self):
        f = MagicMock(); f.status = 'error'
        job_runner._FUTURES[2] = f
        self.assertEqual(job_runner.future_state(2), 'error')

    def test_pending_maps_to_running(self):
        f = MagicMock(); f.status = 'pending'
        job_runner._FUTURES[3] = f
        self.assertEqual(job_runner.future_state(3), 'running')


class TestNoteFallback(unittest.TestCase):
    def setUp(self):
        job_runner._fallback_logged.clear()

    def test_true_once_then_false(self):
        self.assertTrue(job_runner.note_fallback(5))
        self.assertFalse(job_runner.note_fallback(5))
        self.assertFalse(job_runner.note_fallback(5))


class TestSubmitEvaluation(unittest.TestCase):
    def setUp(self):
        job_runner._FUTURES.clear()

    def test_submits_and_holds_future(self):
        mock_client = MagicMock()
        mock_future = MagicMock()
        mock_client.submit.return_value = mock_future
        with patch('tethysapp.fimeval_gui.job_runner._get_client', return_value=mock_client):
            job_runner.submit_evaluation(
                7, 'uid', '1', 'smallest_extent', {'bucket': 'b'},
            )
        mock_client.submit.assert_called_once()
        args, kwargs = mock_client.submit.call_args
        # args[0] is run_evaluate_fim_task; the rest are passed through positionally
        self.assertEqual(args[1:], ('uid', '1', 'smallest_extent', {'bucket': 'b'}))
        self.assertEqual(kwargs.get('key'), 'evaluate_fim_7')
        self.assertIs(job_runner._FUTURES[7], mock_future)
```

- [ ] **Step 3: Run the new unit tests**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys manage test tethysapp/fimeval_gui/tests.test_job_runner`
Expected: 8 tests pass. (The full suite is run in Task 4.)

---

### Task 2: Rewire `api_jobs_submit` + update its tests

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py`
- Modify: `tethysapp/fimeval_gui/tests/test_api.py`

- [ ] **Step 1: Add the `job_runner` import**

In `controllers.py`, add to the app imports (after `from tethysapp.fimeval_gui.app import App`):

```python
from tethysapp.fimeval_gui import job_runner
```

- [ ] **Step 2: Replace the delayed-build + execute with `submit_evaluation`**

In `api_jobs_submit`, the block currently reads:

```python
    from tethysapp.fimeval_gui.job_types import REGISTRY

    job_manager = App.get_job_manager()
    job = job_manager.create_job(
        name=f'evaluate_fim_{upload_id}',
        user=request.user,
        job_type=DaskJob,
        scheduler=scheduler,
    )
    job.extended_properties = {
        'upload_id': upload_id,
        'user_id': user_id,
        'method': method,
    }
    delayed = REGISTRY['evaluate_fim'].build_delayed(
        upload_id=upload_id, user_id=user_id, method=method, s3_config=s3_config,
    )

    try:
        job.save()
        job.execute(delayed)
    except Exception as exc:
        logger.error('Job submission failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'job submission failed'}, status=503)
```

Replace it with (drop the `REGISTRY` import + `build_delayed`; submit via `job_runner`):

```python
    job_manager = App.get_job_manager()
    job = job_manager.create_job(
        name=f'evaluate_fim_{upload_id}',
        user=request.user,
        job_type=DaskJob,
        scheduler=scheduler,
    )
    job.extended_properties = {
        'upload_id': upload_id,
        'user_id': user_id,
        'method': method,
    }

    try:
        job.save()
        job_runner.submit_evaluation(job.id, upload_id, user_id, method, s3_config)
    except Exception as exc:
        logger.error('Job submission failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'job submission failed'}, status=503)
```

(The `scheduler = App.get_scheduler('dask_primary')` block above is unchanged — still needed for `create_job`. `job.save()` runs before `submit_evaluation` so `job.id` is set.)

- [ ] **Step 3: Update `TestSubmitEndpoint`**

In `test_api.py` `TestSubmitEndpoint.setUp`, after the job-manager mock lines, add a patcher for `submit_evaluation` so tests never open a real Dask client:

```python
        # Mock job manager to avoid hitting real Tethys DaskJob infrastructure
        self.mock_job = MagicMock()
        self.mock_job.id = 99
        self.mock_app.get_job_manager.return_value.create_job.return_value = self.mock_job

        self.submit_patcher = patch('tethysapp.fimeval_gui.job_runner.submit_evaluation')
        self.mock_submit = self.submit_patcher.start()
```

And in `tearDown`, stop it (add as the first line):

```python
    def tearDown(self):
        self.submit_patcher.stop()
        self.app_patcher.stop()
        self.mock_s3.stop()
        super().tearDown()
```

Replace `test_submit_calls_job_execute` ENTIRELY with:

```python
    def test_submit_calls_submit_evaluation(self):
        self._put_upload('u2')
        self.client.post(
            '/apps/fimeval-gui/api/jobs/',
            data=json.dumps({'upload_id': 'u2', 'method': 'convex_hull'}),
            content_type='application/json',
        )
        self.mock_submit.assert_called_once_with(
            99, 'u2', str(self.user.id), 'convex_hull',
            {
                'endpoint_url': None,
                'access_key': 'test',
                'secret_key': 'test',
                'bucket': BUCKET,
            },
        )
```

(`test_submit_returns_job_id_and_status` and the validation tests are unchanged — they now run with `submit_evaluation` mocked.)

- [ ] **Step 4: Run the API + job_runner tests**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys manage test tethysapp/fimeval_gui/tests`
Expected: all pass. `api_job_status` is still on the old code here (its tests still pass); submit tests reflect the new path.

---

### Task 3: Rewire `api_job_status` + remove dead code + update its tests

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py`
- Modify: `tethysapp/fimeval_gui/tests/test_api.py`

- [ ] **Step 1: Remove the two status-map constants**

In `controllers.py`, delete the `_DASK_TO_STATUS` and `_TETHYS_TO_STATUS` module-level dicts (the `_DASK_TO_STATUS` logic now lives in `job_runner`; `_TETHYS_TO_STATUS` is no longer used).

- [ ] **Step 2: Replace the status-resolution body**

In `api_job_status`, replace everything from the `# Try to get live status...` comment through the end of the MinIO cross-check block (i.e. the `status = None` / `if job.key:` Client+Future block, the `_TETHYS_TO_STATUS` fallback, and the existing `if status == 'running':` MinIO block) with:

```python
    props = job.extended_properties or {}

    # Prefer the live status from the Dask Future we're holding.
    status = job_runner.future_state(job.id)

    # No Future held (status poll hit a different worker, or the process
    # restarted). Fall back to the MinIO output cross-check — and log once per
    # job so a degraded live-status path is visible on the server.
    if status is None:
        if job_runner.note_fallback(job.id):
            logger.warning(
                'Job %s: no live Dask future held (different worker or process '
                'restart) — falling back to MinIO output check', job.id,
            )
        status = 'running'
        upload_id = props.get('upload_id')
        user_id = props.get('user_id')
        if upload_id and user_id:
            try:
                if _get_storage().list_prefix(f'outputs/{user_id}/{upload_id}/'):
                    status = 'complete'
            except (ClientError, BotoCoreError) as exc:
                logger.warning('S3 output check failed for job %s: %s', job_id, exc)
```

The existing `return JsonResponse({...})` block (with `job_id`, `status`, `created`, `completed`, `method`, `upload_id`) stays exactly as-is below this.

- [ ] **Step 3: Remove the now-unused `distributed` import**

In `controllers.py`, delete the line:

```python
from distributed import Client, Future
```

(`Client`/`Future` were only used in the block just removed. `BotoCoreError`/`ClientError` and the other imports stay.)

- [ ] **Step 4: Update `TestStatusEndpoint`**

In `test_api.py` `TestStatusEndpoint.setUp`, add registry isolation (so module globals don't leak across tests) — append after `self.client.force_login(self.user)`:

```python
        from tethysapp.fimeval_gui import job_runner
        job_runner._FUTURES.clear()
        job_runner._fallback_logged.clear()
```

Replace the five Future/Client-based tests (`test_status_returns_200_with_dask_running`, `test_status_returns_complete_when_dask_finished`, `test_status_falls_back_to_tethys_when_dask_unreachable`, `test_status_returns_complete_when_outputs_exist_in_s3`, `test_status_returns_running_when_no_outputs_in_s3`) ENTIRELY with these:

```python
    def test_status_running_from_live_future(self):
        job = self._make_job(self.user)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value='running'):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['status'], 'running')

    def test_status_complete_from_live_future(self):
        job = self._make_job(self.user)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value='complete'):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(json.loads(response.content)['status'], 'complete')

    def test_status_error_from_live_future(self):
        job = self._make_job(self.user)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value='error'):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(json.loads(response.content)['status'], 'error')

    def test_status_fallback_complete_when_outputs_exist(self):
        props = {'upload_id': 'uid1', 'user_id': '1'}
        job = self._make_job(self.user, extended_properties=props)
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = ['outputs/1/uid1/result.csv']
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value=None), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['status'], 'complete')

    def test_status_fallback_running_when_no_outputs(self):
        props = {'upload_id': 'uid2', 'user_id': '1'}
        job = self._make_job(self.user, extended_properties=props)
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = []
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value=None), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            response = self._get(42)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['status'], 'running')

    def test_status_fallback_logs_once(self):
        props = {'upload_id': 'uid3', 'user_id': '1'}
        job = self._make_job(self.user, extended_properties=props)
        mock_storage = MagicMock()
        mock_storage.list_prefix.return_value = []
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.job_runner.future_state', return_value=None), \
             patch('tethysapp.fimeval_gui.controllers._get_storage', return_value=mock_storage):
            MockDJ.objects.get.return_value = job
            with self.assertLogs('tethysapp.fimeval_gui.controllers', level='WARNING') as cm:
                self._get(42)
                self._get(42)
        fallback_lines = [m for m in cm.output if 'falling back to MinIO' in m]
        self.assertEqual(len(fallback_lines), 1)  # logged once despite two polls
```

(The unchanged tests — `test_status_returns_404_for_unknown_job`, `test_status_returns_403_for_other_users_job`, `test_status_wrong_method_returns_405`, `test_status_requires_login` — return before reaching `future_state`, so they need no changes. `_make_job` can keep its now-unused `key`/`scheduler`/`_status` attributes; they're harmless.)

- [ ] **Step 5: Run the full backend suite**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys manage test tethysapp/fimeval_gui/tests`
Expected: all pass (was 69; now 69 − 1 removed submit test + 1 new submit test − 5 removed status tests + 6 new status tests + 8 new job_runner tests = **78**).

---

### Task 4: Verify and commit (await user go-ahead)

**Files:** none (verification + git)

- [ ] **Step 1: Backend gate**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys manage test tethysapp/fimeval_gui/tests`
Expected: all pass (78).

- [ ] **Step 2: Frontend unaffected (sanity)**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui/reactapp && npx tsc -b && npm run lint`
Expected: both PASS (no frontend edits in this change).

- [ ] **Step 3: Manual browser walkthrough**

Prereq: Tethys (`:8000`), Dask scheduler + worker, MinIO running; logged in. **Restart the Tethys server** (controllers + new module changed). Then run an evaluation:
- Upload → Running → auto-advances to Results on completion (live `future.status` → `complete`).
- DevTools/Network: status polls return `running` then `complete`.
- **Server log shows NO fallback warning** during a normal single-process dev run (the Future is held).
- Force a failure (a job that errors in the worker) → status flips to `error` → the Running step shows the failure + "Start Over" (FE4, unchanged).
- *(Optional)* restart Tethys mid-run and confirm the **one-time** `WARNING … falling back to MinIO output check` appears and the MinIO path still resolves to `complete` once outputs land.

Report results and **wait for go-ahead before committing.**

- [ ] **Step 4: Commit (only after user approval)**

```bash
git add .
git commit -m "feat: standalone Dask execution with live future-based job status

Submit evaluations through our own distributed.Client (job_runner.py) and hold
the Future so api_job_status can report running/complete/error from
future.status, instead of relying on the non-ticking Tethys job monitor. When
no Future is held (different worker / process restart) it logs once and falls
back to the existing MinIO output cross-check. Adds failure detection
end-to-end (FE4 already renders status 'error'). Keeps the DaskJob row purely
as the id + extended_properties record.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

- [ ] **Step 5: Push (only after user approval)**

```bash
git push
```

---

## Self-Review

**Spec coverage** (against `2026-06-11-fimeval-standalone-dask-status-design.md`):
- `job_runner.py`: cached client, `_FUTURES`, `_fallback_logged`, `submit_evaluation` (holds future, no fire_and_forget, `key=evaluate_fim_{job_id}`), `future_state` mapping + None, `note_fallback` once-per-job → Task 1 ✓
- `api_jobs_submit`: keep DaskJob record + save; replace build_delayed/execute with `submit_evaluation(job.id, …)`; keep 503 path; 202 unchanged → Task 2 ✓
- `api_job_status`: `future_state` first; on None → log once + MinIO fallback; remove old Client/Future block + `_TETHYS_TO_STATUS`; response shape unchanged → Task 3 ✓
- Import cleanup (`from distributed import Client, Future` removed) → Task 3 Step 3 ✓
- Unchanged: outputs/download/metrics, `run_evaluate_fim_task`, frontend → not touched ✓
- Tests: submit mocks `submit_evaluation`; status patches `future_state` (running/complete/error/None paths) + fallback-logged-once; job_runner unit tests → Tasks 1–3 ✓
- Fallback log on the Tethys server (the user's explicit request) → Task 3 Step 2 (`logger.warning`) + verified in Task 3 Step 4 (`test_status_fallback_logs_once`) ✓

**Placeholder scan:** No plan-placeholders; every code/edit step is complete.

**Type/consistency:** `submit_evaluation(job_id, upload_id, user_id, method, s3_config)` signature matches the `api_jobs_submit` call site and the submit test's `assert_called_once_with(99, 'u2', str(user.id), 'convex_hull', s3_config_dict)`. `future_state` returns `'running'|'complete'|'error'|None`, consumed exactly in `api_job_status`. Patch targets use the module path `tethysapp.fimeval_gui.job_runner.<fn>` (controllers calls them via the imported module, so the patch applies). `note_fallback` dedupe verified by `test_status_fallback_logs_once`. Registry globals cleared in both `TestStatusEndpoint.setUp` and the job_runner unit tests to prevent cross-test leakage.

**Ordering:** Task 1 (job_runner) before Tasks 2–3 (which import/call it). Task 2 (submit) and Task 3 (status) both edit controllers.py but independent regions; each leaves the suite green (Task 2 leaves the old status code + its old tests intact; Task 3 swaps both together). The `distributed` import is removed only in Task 3, after the last use is gone.
