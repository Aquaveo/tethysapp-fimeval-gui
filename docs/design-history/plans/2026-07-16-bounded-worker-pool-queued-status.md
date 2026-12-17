# Bounded Worker Pool + Queued Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make concurrent heavy FIMeval jobs safe (bounded, process-isolated Dask worker pool) and honest in the UI (queued → running → complete), per the 2026-07-16 design spec.

**Architecture:** No new components. The worker task gains a `_RUNNING` start marker (extending the existing `_SUCCESS`/`_FAILED` S3-marker pattern); the status endpoint resolves Dask's ambiguous `pending` into `queued`/`running` via those markers; the frontend renders the new state plus an elapsed-time readout. The pool itself is a worker launch-command change documented in the README.

**Tech Stack:** Tethys 4 / Django, Dask Distributed, boto3 + moto (tests), React/TypeScript (Vite).

## Global Constraints

- Spec: `docs/superpowers/specs/2026-07-16-bounded-worker-pool-design.md`
- Backend tests: `tethys manage test tethysapp/fimeval_gui/tests` (active tethys conda env; single test: `tethys manage test tethysapp.fimeval_gui.tests.test_api.TestStatusEndpoint`)
- Frontend checks: `cd reactapp && npx tsc -b && npm run lint && npm run build`
- Stage commits with `git add .` (repo convention, CLAUDE.md)
- Work on branch `feat/bounded-worker-pool`; merge to main only after all tests + rehearsal pass
- Status vocabulary (API + UI): `submitted | queued | running | complete | error`
- Worker launch command (exact): `dask worker tcp://127.0.0.1:8786 --nworkers 2 --nthreads 1 --memory-limit 6GB`
- The `_RUNNING` marker put is best-effort: a failure must never prevent the evaluation from running.

---

### Task 1: `_RUNNING` marker in the worker task (FIMEVAL-BE17)

**Files:**
- Modify: `tethysapp/fimeval_gui/job_types/evaluate_fim.py:48` (before the `tempfile.TemporaryDirectory()` block)
- Test: `tethysapp/fimeval_gui/tests/test_job_types.py`

**Interfaces:**
- Produces: S3 object `outputs/<user_id>/<upload_id>/_RUNNING` (empty body), written before input download. Task 2 excludes it from listings; Task 3 reads it for status.

- [ ] **Step 1: Write the failing tests** — append to `TestRunEvaluateFIMTask` in `test_job_types.py`:

```python
    @mock_aws
    @patch('fimeval.EvaluateFIM')
    def test_running_marker_written_before_compute(self, mock_eval):
        s3 = boto3.client('s3', region_name='us-east-1')
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/benchmark.tif', Body=b'b')
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/candidate_0.tif', Body=b'c')

        captured = {}

        def fake_eval(main_dir, method, output_dir, **kwargs):
            # The start marker must already be in S3 while compute runs — it is
            # how the status endpoint distinguishes 'running' from 'queued'.
            keys = [
                obj['Key']
                for page in s3.get_paginator('list_objects_v2').paginate(
                    Bucket=BUCKET, Prefix='outputs/1/abc/'
                )
                for obj in page.get('Contents', [])
            ]
            captured['marker_during_compute'] = any(
                k.endswith('/_RUNNING') for k in keys
            )
            _emit_success_outputs(output_dir)

        mock_eval.side_effect = fake_eval

        from tethysapp.fimeval_gui.job_types.evaluate_fim import run_evaluate_fim_task
        run_evaluate_fim_task('abc', '1', 'smallest_extent', S3_CONFIG)

        self.assertTrue(captured.get('marker_during_compute', False))

    @mock_aws
    @patch('fimeval.EvaluateFIM')
    def test_running_marker_coexists_with_terminal_marker_on_failure(self, mock_eval):
        s3 = boto3.client('s3', region_name='us-east-1')
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/benchmark.tif', Body=b'b')
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/candidate_0.tif', Body=b'c')

        def fake_eval(main_dir, method, output_dir, **kwargs):
            os.makedirs(output_dir, exist_ok=True)  # no metrics → failure path

        mock_eval.side_effect = fake_eval

        from tethysapp.fimeval_gui.job_types.evaluate_fim import run_evaluate_fim_task
        with self.assertRaises(RuntimeError):
            run_evaluate_fim_task('abc', '1', 'bootstrap', S3_CONFIG)

        keys = [
            obj['Key']
            for page in s3.get_paginator('list_objects_v2').paginate(
                Bucket=BUCKET, Prefix='outputs/1/abc/'
            )
            for obj in page.get('Contents', [])
        ]
        # Both markers present; terminal wins at the status endpoint (Task 3).
        self.assertTrue(any(k.endswith('/_RUNNING') for k in keys), keys)
        self.assertTrue(any(k.endswith('/_FAILED') for k in keys), keys)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `tethys manage test tethysapp.fimeval_gui.tests.test_job_types.TestRunEvaluateFIMTask`
Expected: the two new tests FAIL (no `_RUNNING` key); existing tests PASS.

- [ ] **Step 3: Write minimal implementation** — in `evaluate_fim.py`, immediately after `output_prefix = f'outputs/{user_id}/{upload_id}/'` and before `with tempfile.TemporaryDirectory() as tmpdir:`:

```python
    # Signal that a worker has actually picked this job up (vs. queued at the
    # scheduler): the status endpoint reads this to report 'running' instead of
    # 'queued'. Best-effort — a failed put must never block the evaluation.
    try:
        client.put_object(Bucket=bucket, Key=output_prefix + '_RUNNING', Body=b'')
    except Exception:
        pass
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `tethys manage test tethysapp.fimeval_gui.tests.test_job_types`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add . && git commit -m "feat: worker writes _RUNNING marker at execution start (FIMEVAL-BE17)"
```

---

### Task 2: Exclude `_RUNNING` from output listings

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py:171` (`JOB_MARKERS`)
- Test: `tethysapp/fimeval_gui/tests/test_api.py`

**Interfaces:**
- Consumes: `_RUNNING` key convention from Task 1.
- Produces: `JOB_MARKERS = {'_SUCCESS', '_FAILED', '_RUNNING'}` — the one set both the outputs endpoint (controllers.py:369) and download-all (controllers.py:491) already filter on.

- [ ] **Step 1: Write the failing tests** — in `test_api.py`, extend the two existing marker-exclusion tests. In `TestOutputsEndpoint.test_outputs_excludes_terminal_markers`, change the mocked key list to:

```python
        mock_storage.list_prefix.return_value = [
            'outputs/1/uid1/case_study/smallest_extent/EvaluationMetrics.csv',
            'outputs/1/uid1/_SUCCESS',
            'outputs/1/uid1/_RUNNING',
        ]
```

and add after the existing assertions:

```python
        self.assertNotIn('_RUNNING', names)
```

In `TestDownloadAllEndpoint.test_download_all_excludes_markers`, change the mocked list to:

```python
        mock_storage.list_prefix.return_value = self.KEYS + [
            'outputs/1/uid1/_SUCCESS',
            'outputs/1/uid1/_RUNNING',
        ]
```

and add after the existing assertion:

```python
        self.assertNotIn('_RUNNING', zf.namelist())
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `tethys manage test tethysapp.fimeval_gui.tests.test_api.TestOutputsEndpoint tethysapp.fimeval_gui.tests.test_api.TestDownloadAllEndpoint`
Expected: the two modified tests FAIL (`_RUNNING` leaks into listings).

- [ ] **Step 3: Write minimal implementation** — controllers.py:171:

```python
JOB_MARKERS = {'_SUCCESS', '_FAILED', '_RUNNING'}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: same command as Step 2. Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add . && git commit -m "feat: exclude _RUNNING marker from output listings and ZIPs"
```

---

### Task 3: Status endpoint reports `queued` (FIMEVAL-BE18)

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py:254-327` (`_DASK_TO_STATUS`, marker-fallback block in `api_job_status`)
- Test: `tethysapp/fimeval_gui/tests/test_api.py` (`TestStatusEndpoint`)

**Interfaces:**
- Consumes: `_RUNNING` marker (Task 1).
- Produces: `status` may now be `'queued'`. Resolution for a non-terminal Dask status: `_FAILED` → `error`; `_SUCCESS` → `complete`; any other key under the prefix (incl. `_RUNNING`) while Dask says pending → `running`; empty prefix → `queued`. Tethys fallback statuses (`submitted`/`running`) keep their current meaning when the prefix is empty.

- [ ] **Step 1: Update/add tests** — in `TestStatusEndpoint`:

**(a)** `test_status_returns_200_with_dask_running` currently asserts `'running'` for a pending future with no `extended_properties` (marker check unreachable). That job is now honestly `queued`. Rename the test and change the final assertion:

```python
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
```

**(b)** `test_status_returns_running_when_no_outputs_in_s3` asserts `'running'` for an empty prefix — now the whole point of the feature is that this reads `queued`. Rename + update:

```python
    def test_status_returns_queued_when_no_outputs_in_s3(self):
        # Pending future + empty output prefix = waiting for a worker slot.
        self.assertEqual(self._status_with_keys([]), 'queued')
```

**(c)** Add two new tests after `_status_with_keys`:

```python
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
```

**(d)** `test_status_running_when_outputs_but_no_marker` stays byte-identical (partial outputs under a pending future must still read `running` — covers pre-deployment jobs with no `_RUNNING` marker).

- [ ] **Step 2: Run tests to verify the new/changed ones fail**

Run: `tethys manage test tethysapp.fimeval_gui.tests.test_api.TestStatusEndpoint`
Expected: (a), (b), (c) FAIL; all others PASS.

- [ ] **Step 3: Implement** — three edits in `controllers.py`:

**(1)** `_DASK_TO_STATUS` (line 254): change the `pending` mapping:

```python
_DASK_TO_STATUS = {
    'pending':   'queued',
    'processing': 'running',
    'finished':  'complete',
    'error':     'error',
    'cancelled': 'error',
    'lost':      'error',
}
```

**(2)** Update the fallback-block comment and trigger tuple (lines 306-313). Replace the comment paragraph and condition with:

```python
    # Dask futures are ephemeral: once the scheduler forgets a finished/errored
    # future, Future(key) comes back 'pending' → 'queued'. And a live 'pending'
    # is ambiguous — queued at the scheduler OR executing on a worker. Both
    # cases resolve via the markers the worker writes: _RUNNING as its first
    # action, _SUCCESS/_FAILED as its last. _SUCCESS guarantees the full output
    # set is present (so /metrics and /bootstrap won't race), and _FAILED makes
    # a no-output run terminal instead of polling forever. (Live Dask
    # 'finished'/'error' are trusted directly — the worker returns only on
    # success and raises on failure.)
    if status in ('running', 'submitted', 'queued'):
```

**(3)** Extend the marker resolution (lines 322-325):

```python
                if '_FAILED' in names:
                    status = 'error'
                elif '_SUCCESS' in names:
                    status = 'complete'
                elif status == 'queued' and names:
                    # _RUNNING marker — or partial outputs from a pre-marker
                    # worker — means a worker has picked the job up.
                    status = 'running'
```

Also update the endpoint docstring (line 275) to mention the new value:

```python
    """GET: the job's current status (submitted / queued / running / complete / error).
```

- [ ] **Step 4: Run the full backend suite**

Run: `tethys manage test tethysapp/fimeval_gui/tests`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add . && git commit -m "feat: status endpoint distinguishes queued from running via markers (FIMEVAL-BE18)"
```

---

### Task 4: Frontend queued state + elapsed time (FIMEVAL-FE13)

**Files:**
- Modify: `reactapp/src/api.ts:80` (`JobStatus.status` union)
- Modify: `reactapp/src/RunningStep.tsx` (full component below)
- Modify: `reactapp/src/RunningStep.css` (append styles)

**Interfaces:**
- Consumes: `status: 'queued'` and `created` (ISO timestamp) from `GET /jobs/<id>/`.
- Produces: UI only.

- [ ] **Step 1: Update the API type** — api.ts line 80:

```typescript
  status: 'submitted' | 'queued' | 'running' | 'complete' | 'error';
```

- [ ] **Step 2: Replace `RunningStep.tsx`** with:

```tsx
// reactapp/src/RunningStep.tsx
import { useEffect, useState } from 'react';
import { getJobStatus } from './api';
import './RunningStep.css';

interface RunningStepProps {
  jobId: number;
  onComplete: () => void;
  onReset: () => void;
}

function formatElapsed(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function RunningStep({ jobId, onComplete, onReset }: RunningStepProps) {
  const [errored, setErrored] = useState(false);
  const [phase, setPhase] = useState<'submitted' | 'queued' | 'running'>('submitted');
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    let cancelled = false;
    let timeout: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const status = await getJobStatus(jobId);
        if (cancelled) return;
        if (status.status === 'complete') {
          onComplete();
          return;
        }
        if (status.status === 'error') {
          setErrored(true);
          return;
        }
        if (status.status === 'queued' || status.status === 'running') {
          setPhase(status.status);
        }
        // Elapsed counts from job creation; fall back to first-poll time if
        // the backend didn't record a creation timestamp.
        if (status.created) {
          const created = Date.parse(status.created);
          if (!Number.isNaN(created)) setStartedAt(created);
        } else {
          setStartedAt((prev) => prev ?? Date.now());
        }
        // submitted / queued / running — keep polling
        timeout = setTimeout(poll, 3000);
      } catch {
        // transient request failure — tolerate and keep polling
        if (cancelled) return;
        timeout = setTimeout(poll, 3000);
      }
    };

    poll();

    return () => {
      cancelled = true;
      if (timeout !== undefined) clearTimeout(timeout);
    };
  }, [jobId, onComplete]);

  // 1s tick so the elapsed readout advances between polls.
  useEffect(() => {
    if (phase !== 'running') return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [phase]);

  if (errored) {
    return (
      <div className="step-placeholder running-step">
        <h2>Evaluation Failed</h2>
        <p className="running-error">The evaluation failed.</p>
        <div className="running-actions">
          <button type="button" className="button-primary" onClick={onReset}>
            Start Over
          </button>
        </div>
      </div>
    );
  }

  if (phase === 'queued') {
    return (
      <div className="step-placeholder running-step">
        <h2>Queued</h2>
        <div className="running-queued-dot" aria-hidden="true" />
        <p className="running-message">Waiting for a worker slot&hellip;</p>
        <p className="running-hint">
          Jobs run two at a time so heavy evaluations never exhaust memory.
        </p>
        <p className="running-jobid">(Job #{jobId})</p>
      </div>
    );
  }

  return (
    <div className="step-placeholder running-step">
      <h2>Running</h2>
      <div className="running-spinner" aria-hidden="true" />
      <p className="running-message">Evaluation in progress&hellip;</p>
      {phase === 'running' && startedAt !== null && (
        <p className="running-elapsed">
          {formatElapsed(now - startedAt)} elapsed — heavy methods typically
          finish in about a minute
        </p>
      )}
      <p className="running-jobid">(Job #{jobId})</p>
    </div>
  );
}

export default RunningStep;
```

- [ ] **Step 3: Append styles** to `RunningStep.css`:

```css
.running-queued-dot {
  width: 1rem;
  height: 1rem;
  margin: 1.5rem auto 0;
  border-radius: 50%;
  background: var(--color-primary);
  animation: running-pulse 1.4s ease-in-out infinite;
}
@keyframes running-pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }
  50% {
    opacity: 1;
    transform: scale(1);
  }
}

.running-hint,
.running-elapsed {
  margin: 0.4rem 0 0;
  font-size: 0.85rem;
  color: var(--color-text-muted);
}
```

- [ ] **Step 4: Verify frontend builds clean**

Run: `cd reactapp && npx tsc -b && npm run lint && npm run build`
Expected: no type errors, no lint errors, build succeeds (outputs to `../tethysapp/fimeval_gui/public/frontend/`).

- [ ] **Step 5: Commit**

```bash
git add . && git commit -m "feat: Running step shows queued state and elapsed time (FIMEVAL-FE13)"
```

---

### Task 5: Document the bounded worker pool (FIMEVAL-BE16)

**Files:**
- Modify: `README.md` (Prerequisites section, the Dask bullet)

- [ ] **Step 1: Replace the Dask prerequisite bullet** (currently "A **Dask** scheduler and worker (the worker must have fimeval ≥ 0.1.64 installed)") with:

```markdown
- A **Dask** scheduler and a **bounded worker pool** (each worker process must have
  [`fimeval`](https://pypi.org/project/fimeval/) ≥ 0.1.64 installed):

  ```bash
  dask scheduler --port 8786
  dask worker tcp://127.0.0.1:8786 --nworkers 2 --nthreads 1 --memory-limit 6GB
  ```

  `--nworkers 2 --nthreads 1` runs each job in its own process (no GIL contention)
  and queues everything beyond two concurrent jobs — heavy evaluations peak at
  ~4.5 GB each, so an unbounded shared worker OOMs at 3+ concurrent heavy jobs
  (see `docs/specs/perf-profiling-findings.md` and
  `docs/specs/desktop-app-comparison-findings.md`). `--memory-limit 6GB` keeps a
  4.5 GB peak below Dask's ~80 % pause threshold while letting the nanny restart
  a truly runaway worker. Scale `--nworkers` with available RAM
  (≈ 6 GB per worker + headroom for the web server).
```

- [ ] **Step 2: Commit**

```bash
git add . && git commit -m "docs: document bounded Dask worker pool launch (FIMEVAL-BE16)"
```

---

### Task 6: Live rehearsal (FIMEVAL-BE16 verification + FIMEVAL-DEMO1)

**Files:**
- Create (scratchpad, not repo): `rehearsal.py` — submits N `run_evaluate_fim_task` futures directly to the live scheduler and polls the S3 markers until all terminal.

**Interfaces:**
- Consumes: everything above, plus live MinIO + Dask scheduler + bounded worker.

- [ ] **Step 1: Check memory headroom** — `free -h`. Need ≈ 10 GB available for 2 workers; if less, rehearse with `--nworkers 1` (queueing is still demonstrated: 1 running, rest queued) and note it.

- [ ] **Step 2: Stage rehearsal inputs** — upload Tier_2 rasters (benchmark + candidate) to MinIO under `uploads/<user>/<rehearsal-upload-id-N>/` for N = 1..5, via boto3 against the MinIO endpoint/credentials from the app settings.

- [ ] **Step 3: Start the bounded pool** (if no worker is running) with the exact README command, in the tethys conda env.

- [ ] **Step 4: Run the rehearsal script** — submit 5 `intersected_extent` jobs via `distributed.Client.submit(run_evaluate_fim_task, ...)`; poll each prefix's markers every 5 s; print a status table (queued/running/complete per job) until all terminal.
Expected: at most 2 jobs hold `_RUNNING` without a terminal marker at any instant; all 5 end `_SUCCESS`; wall ≈ 3 × single-job time for 5 jobs on 2 workers.

- [ ] **Step 5: Verify no OOM** — `dmesg | grep -iE "out of memory|oom-kill|killed process"` shows nothing new; note peak `free` during the run.

- [ ] **Step 6: Record results + write the demo script** — save the rehearsal output; write a step-by-step demo walkthrough (what to start, what to click, what to say) for the user.

- [ ] **Step 7: Merge and push** (only if Tasks 1-6 all green):

```bash
git checkout main && git merge --no-ff feat/bounded-worker-pool -m "feat: bounded worker pool + queued status (BE16-18, FE13)" && git push origin main feat/bounded-worker-pool
```

---

## Self-Review

- **Spec coverage:** §1 pool → Tasks 5+6; §2 marker → Task 1; §3 queued status → Task 3 (+ Task 2 for listing hygiene, implied by "response unchanged in shape"); §4 UI → Task 4; error handling → Task 1 Step 3 (best-effort put) + Task 3 (fallbacks unchanged); testing section → each task's test steps. No gaps.
- **Placeholder scan:** none — every code step shows the code.
- **Type consistency:** `_RUNNING` key spelled identically in Tasks 1-3; status union in Task 4 matches Task 3's vocabulary; `JOB_MARKERS` name matches controllers.py:171.
