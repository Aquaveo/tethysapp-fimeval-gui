# Bounded Worker Pool + Queued Status — Design

**Date:** 2026-07-16
**Tickets:** FIMEVAL-BE16, FIMEVAL-BE17, FIMEVAL-BE18, FIMEVAL-FE13, FIMEVAL-DEMO1
**Motivation:** [PERF-1](../../specs/perf-profiling-findings.md) (OOM root cause),
[PERF-3](../../specs/desktop-app-comparison-findings.md) (bounded concurrency is
the fix worth having; per-job peak ≈ 4.5 GB on fimeval 0.1.64).

## Problem

Heavy evaluation jobs (~4.5 GB peak each) run concurrently in one shared Dask
worker process. At 3+ concurrent jobs the machine crosses its RAM ceiling and
the kernel OOM-killer silently terminates the worker or the web server
(PERF-1 §3.5). Additionally, once jobs *can* queue, the UI cannot distinguish
"waiting for a worker" from "computing" — Dask's `Future.status` reports
`pending` for both.

## Design

### 1. Bounded process pool (config only — FIMEVAL-BE16)

Launch the worker as:

```bash
dask worker tcp://127.0.0.1:8786 --nworkers 2 --nthreads 1 --memory-limit 6GB
```

- `--nworkers 2 --nthreads 1`: two isolated processes, one job each. Excess
  jobs queue at the scheduler. True parallelism (no GIL contention, PERF-1
  §3.3); worst case 2 × 4.5 GB + web server ≈ 11 GB on a 15.6 GiB box.
- `--memory-limit 6GB`, not 5: Dask pauses a worker at ~80 % and kills it at
  ~95 % of the limit. A 4.5 GB peak on a 5 GB limit (90 %) would trip those
  thresholds; on 6 GB it sits at 75 %.
- No application code depends on the pool shape — this is a launch-command and
  README change. Each worker process needs fimeval ≥ 0.1.64 (unchanged).

### 2. `_RUNNING` marker (FIMEVAL-BE17)

`run_evaluate_fim_task` (job_types/evaluate_fim.py) puts an empty `_RUNNING`
object at `outputs/<user_id>/<upload_id>/_RUNNING` as its **first** action,
before downloading inputs. This extends the existing terminal-marker pattern
(`_SUCCESS`/`_FAILED` written last) with a start-of-execution signal.

- Written best-effort *before* the `TemporaryDirectory` block; if the put
  fails, the job proceeds (status degrades to the current behavior, never
  blocks compute).
- Not cleaned up on completion: the status endpoint checks terminal markers
  first, so a lingering `_RUNNING` is inert. Deletion folds into the existing
  storage-lifecycle work (HARDENING.md P2), out of scope here.

### 3. `queued` status (FIMEVAL-BE18)

`api_job_status` (controllers.py) currently maps Dask `pending` → `running`.
New resolution order when the live Dask status is non-terminal (`pending`, or
fallback `submitted`/`running`):

1. `_FAILED` in the output prefix → `error`
2. `_SUCCESS` → `complete`
3. `_RUNNING` → `running`
4. none → `queued`

Concretely: `_DASK_TO_STATUS['pending']` becomes `'queued'`, the existing
S3-marker fallback block extends its trigger tuple to
`('running', 'submitted', 'queued')`, and the marker check (already listing
the prefix once) additionally promotes `queued` → `running` when `_RUNNING`
is present. One `list_prefix` call as today — no extra S3 round-trips.

The ephemeral-future case (scheduler forgot a finished job → `pending`) is
preserved: such jobs have terminal markers, which win at steps 1–2.
A forgotten job that somehow lacks all markers now reads `queued` instead of
`running` — equally wrong, equally rare, and terminal markers are written as
the worker's final act precisely to make this window small.

API response is unchanged in shape; `status` gains one possible value:
`queued`. Existing consumers treating unknown statuses as "in progress" are
unaffected.

### 4. Running-step UI (FIMEVAL-FE13)

`RunningStep.tsx` (poll loop unchanged, same endpoint):

- `queued` → "Queued — waiting for a worker slot" (distinct icon/tone from
  running).
- `running` → existing spinner plus elapsed time computed from the response's
  `created` timestamp, with a static hint: "heavy methods typically take
  ~1 minute" (PERF-3 measurements).
- `error`/`complete` transitions unchanged.
- Unknown/new statuses render as "in progress" (defensive default, current
  behavior).

## Error handling

- Marker put fails → job still runs; UI shows `queued` until a terminal
  marker appears (degraded but truthful-ish; never blocks).
- Dask unreachable → existing Tethys-status fallback path unchanged.
- Worker killed by nanny (memory-limit breach) → Dask retries/errors the
  future; surfaces as `error` via the existing paths. The 6 GB limit is sized
  so this does not happen at current per-job peaks.

## Testing

- **BE17:** moto-mocked test that the marker object exists after task start
  and coexists with terminal markers (extend tests/test_job_types.py).
- **BE18:** unit tests for the four marker states × dask-status combinations
  (extend tests/test_api.py; existing status tests must pass unmodified
  except where they asserted `running` for markerless pending jobs).
- **FE13:** `npm run build` clean; manual verification against a live queue
  (part of DEMO1 rehearsal).
- **BE16/DEMO1:** live rehearsal — 5 concurrent heavy jobs, all complete,
  `dmesg` clean, server responsive.

## Out of scope

- Dask resource tags (per-method capacity), queue position/ETA in the API,
  cancel/abort, `_RUNNING` cleanup, true % progress (needs upstream fimeval
  callbacks), fimeval stdout streaming (stretch, separate ticket).
