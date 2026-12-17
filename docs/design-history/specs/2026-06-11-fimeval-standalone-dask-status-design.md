# FIMeval — Standalone Dask Execution + Live Future Status

**Date:** 2026-06-11
**Status:** Approved, ready for implementation plan
**Note:** This doc lives under the gitignored `docs/superpowers/` (local only, not committed).

## Goal

Make the Running-step status signal trustworthy and failure-aware by executing the
evaluation through our **own** Dask `distributed.Client` and reading the held
`Future`'s status, instead of relying on the Tethys job monitor (which doesn't
tick in this setup). Keep the MinIO output cross-check as a fallback, and **log
on the Tethys server whenever we fall back**, so a degraded live-status path is
visible.

This is the "Option 2" path. The durable alternative ("Option 1": a task-written
status marker in MinIO) is intentionally kept as a documented backup, not built
now.

## Why / Honest Caveats (on record)

- The live `future.status` path is reliable only while the submitting **process**
  holds the Future in memory. Completed Futures are GC'd once dereferenced (the
  scheduler then forgets the key, and reconstructing `Future(key)` returns
  `'pending'` — the bug the current code hits). So we must hold the Future in an
  in-memory registry.
- That registry is per-process. In single-process dev (`tethys manage start` =
  one daphne process) submit + polls share it, so it works. In multi-process /
  restarted production, status polls can hit a worker without the Future →
  the registry misses → we fall back to MinIO. Hence the fallback + its log.
- Net: this is a **superset of today's behavior** — better in dev (crisp
  `running→complete` + real `error` detection), no worse in prod (falls back to
  the current MinIO check).

## Architecture

### New `tethysapp/fimeval_gui/job_runner.py`

Owns standalone Dask submission + the in-memory future registry.

- `_client` — module-level cached `distributed.Client`, created lazily from the
  `dask_primary` scheduler address (`App.get_scheduler('dask_primary').host`) and
  reused across requests (keeps submitted Futures alive).
- `_FUTURES: dict[int, Future]` — maps `job_id` → held Future.
- `_fallback_logged: set[int]` — job_ids we've already logged a fallback for
  (dedupe, see status endpoint).
- `submit_evaluation(job_id, upload_id, user_id, method, s3_config) -> None` —
  builds the s3_config, `future = client.submit(run_evaluate_fim_task, upload_id,
  user_id, method, s3_config, key=f'evaluate_fim_{job_id}')`, stores
  `_FUTURES[job_id] = future`. (We hold the reference — do NOT `fire_and_forget`.)
- `future_state(job_id) -> str | None` — `f = _FUTURES.get(job_id)`; if `None`,
  return `None`; else map `f.status`:
  `finished → 'complete'`, `error → 'error'`, anything else (`pending`,
  `processing`, …) → `'running'`.
- `note_fallback(job_id) -> bool` — returns `True` the first time it's called for
  a given `job_id` (and records it in `_fallback_logged`), `False` thereafter — so
  the status endpoint logs the fallback once per job, not every poll.

`run_evaluate_fim_task` is unchanged (still imported from `job_types.evaluate_fim`).

### `api_jobs_submit` (controllers.py) — change

Keep creating the Tethys `DaskJob` record for identity + `extended_properties`
(`upload_id`, `user_id`, `method`) that the status/outputs/download/metrics
endpoints already read. Then **replace** the Dask execution:

- Remove: `delayed = REGISTRY[...].build_delayed(...)` and `job.execute(delayed)`.
- Keep: `job.save()`.
- Add: `from tethysapp.fimeval_gui import job_runner` and
  `job_runner.submit_evaluation(job.id, upload_id, user_id, method, s3_config)`.
- The `try/except` around submission stays (return 503 `job submission failed`
  on error). Still returns `202 {job_id, status: 'submitted'}`.

(The `DaskJob` row is now a lightweight identity/metadata record; its `_status`
is no longer used for status. The scheduler is still the Tethys-configured
`dask_primary`.)

### `api_job_status` (controllers.py) — change

After the `DaskJob.objects.get(id=job_id)` lookup + ownership 403:

1. `state = job_runner.future_state(job.id)`.
2. If `state is not None` → that's the live, failure-aware signal; use it
   (`running` / `complete` / `error`).
3. If `state is None` → **fallback path**:
   - `if job_runner.note_fallback(job.id): logger.warning('Job %s: no live Dask future held (different worker or process restart) — falling back to MinIO output check', job.id)`
   - Then run the existing MinIO cross-check logic (outputs present ⇒ `complete`,
     else `running`), exactly as today.
4. Response shape unchanged: `{job_id, status, created, completed, method, upload_id}`.

The current Dask-`Future(key)`-reconstruction block and the
`_TETHYS_TO_STATUS`/`job._status` fallback are removed (superseded by
`future_state` + the MinIO fallback). `_DASK_TO_STATUS` mapping logic moves into
`job_runner.future_state`.

### Unchanged

`api_job_outputs`, `api_job_download`, `api_job_metrics` (all use `DaskJob` +
MinIO) and the entire frontend. FE4 already maps `status: 'error'` to the error +
"Start Over" screen, so **failure detection works end-to-end with no frontend
change** — the concrete dev win.

## Data Flow

```
POST /api/jobs/  → create DaskJob (id + extended_properties), save,
                   job_runner.submit_evaluation(job.id, …) → client.submit(...), hold Future
GET  /api/jobs/{id}/ → future_state(id):
        held    → future.status → running | complete | error      (live, failure-aware)
        None    → log fallback (once/job) → MinIO outputs check    (== today's behavior)
```

## Error Handling

- `submit_evaluation` failure → 503 `job submission failed` (unchanged contract).
- Held Future in `error` state → status `error` → FE shows failure + Start Over.
- Future not held (restart / other worker) → MinIO fallback + one-time
  `logger.warning` per job on the Tethys server.

## Out of Scope

- Option 1 (task-written MinIO status marker) — kept as the documented durable
  backup; not built now.
- Future registry eviction / memory reclamation — held Futures accumulate in the
  process for the session; acceptable for dev/demo (noted as a minor follow-up).
- Granular per-stage progress (download/reproject/evaluate/upload) — explicitly
  not the goal (goal is trustworthy binary status + failure detection).
- Multi-process/production durability of the live path — covered by the MinIO
  fallback, not solved here.

## Testing

- **Backend (`tethys manage test tethysapp/fimeval_gui/tests`):**
  - `TestSubmitEndpoint`: update — mock `job_runner.submit_evaluation` (instead of
    `job.execute`); assert it's called with `(job.id, upload_id, user_id, method,
    s3_config)` and that a 202 `{job_id, status:'submitted'}` is returned; invalid
    method / missing upload_id / unknown upload_id / 405 / login unchanged.
  - `TestStatusEndpoint`: update — patch `job_runner.future_state`:
    returns `'running'`/`'complete'`/`'error'` → response status matches (no MinIO
    call); returns `None` → MinIO fallback path runs (outputs present ⇒ complete;
    empty ⇒ running) AND a fallback warning is logged once.
  - Add a focused `job_runner` unit test where feasible (e.g. `future_state`
    mapping with a fake future object exposing `.status`; `note_fallback` returns
    True once then False).
- **Frontend:** unchanged; `npx tsc -b` + `npm run lint` still pass (no edits).
- **Manual:** run an evaluation in dev; confirm Running → Results still works and
  the server log shows NO fallback warning (future held in single-process dev).
  Force a failure (e.g. a job that errors) and confirm status flips to `error` and
  the UI shows the failure + Start Over. (Optionally, restart Tethys mid-run to
  see the fallback warning + MinIO path engage.)
