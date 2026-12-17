# Task: Profile the Job-Execution Pipeline (FIMEVAL-PERF-1)

Status: draft / not scheduled. Investigation ("profiling") task.

## Description

Runs are both **slow** and **intermittently fail** (success is a coin-flip),
yet `fimeval` itself runs fast and reliably when invoked directly in a Jupyter
notebook. This task **profiles the pipeline layer by layer** — Tethys `DaskJob`,
plain Dask (outside Tethys), and `fimeval` invoked directly inside Tethys with no
Dask — measuring **both latency and success rate over repeated runs**, to
pinpoint where the time and the flakiness originate. **Measurement only; fixes are
follow-ups.**

**Key observations (2026-07-06):** The split is not random. `smallest_extent` and
`convex_hull` (light, single-raster bbox/hull) are **fast and reliable** in the
app. `intersected_extent`, `bootstrap`, and `AOI` — which do **heavier geometry**
(valid-data footprint intersection, or boundary clipping) on large rasters — are
the **slow + intermittently-failing** ones. Critically, **all methods run fast and
reliably in the fimeval *desktop* app with local processing.** This shifts primary
suspicion to the **Dask-worker environment running the heavy-geometry methods**
(GIL-blocked event loop → dropped heartbeats/timeouts; memory pressure on large
rasters → intermittent failure), rather than fimeval itself.

## Working hypotheses (to confirm/refute)

- **(Primary) Heavy-geometry methods overload the Dask worker:** footprint
  intersection (`intersected_extent`/`bootstrap`) and boundary clipping (`AOI`) on
  large rasters are CPU/memory-heavy → the worker's event loop blocks (the
  "unresponsive" warnings) → missed heartbeats/timeouts and possible OOM → both
  slow *and* flaky. The light methods (`smallest_extent`/`convex_hull`) don't
  stress it, and the desktop app (no Dask worker) runs everything fast.
- The **status endpoint opens a new `distributed.Client` on every 3-second poll**
  (`Client(scheduler.host, timeout='5s')`) — a likely latency/variance source.
- The **per-run PWB fetch** inside `fimeval.EvaluateFIM` is an external **ArcGIS
  REST call** — variable latency, can time out/fail (a strong candidate for
  *both* symptoms).
- **Dask worker instability** ("event loop unresponsive" spikes → dropped
  heartbeats / lost tasks).
- **MinIO transfer** and/or **WSL networking to the scheduler IP**
  (`tcp://172.31.45.158`) adding variable latency.

## Acceptance criteria

- [ ] Controlled setup documented: same machine, a fixed small input pair staged
  in MinIO, and the state of each service (scheduler/worker/MinIO/Tethys) recorded
  per run.
- [ ] **Experiment A — Plain Dask, no Tethys:** a standalone script times
  `distributed.Client` creation, a trivial `submit()`→`result()` round-trip, and
  throughput of N trivial tasks — against **both** a `LocalCluster` and the
  configured scheduler. Report latency min/median/max/stddev + success count over
  ≥10 repeats.
- [ ] **Experiment B — Tethys DaskJob (isolated, trivial task):** submit a trivial
  delayed job via the Tethys job manager ≥10×; record submission latency,
  time-to-complete, and success rate; separately measure the cost of **one** status
  check (which creates a `Client`).
- [ ] **Experiment C — fimeval directly in Tethys, NO Dask:** call the worker's
  fimeval path in-process on the fixed dataset ≥10×; record total time + success
  rate, broken into phases: (1) MinIO download, (2) PWB fetch, (3) `EvaluateFIM`
  compute, (4) MinIO upload. **Focus on the 3 heavy methods** (intersected_extent,
  bootstrap, AOI) and monitor worker **RSS** + "event loop unresponsive" occurrences.
- [ ] **Experiment D — the 3 flaky methods in a notebook (control):** run
  `intersected_extent`, `bootstrap`, and `AOI` locally in a Jupyter notebook on the
  **same data**, matching the worker's args (`target_crs='EPSG:5070'`;
  `sub_method='random'` for bootstrap; `shapefile_dir` for AOI); time each + note
  success. Also run **with and without** `target_crs='EPSG:5070'` to test whether
  the forced reprojection is a factor. This separates "fimeval+data is just
  heavy/flaky" (reproduces in the notebook) from "the Dask-worker environment is
  the culprit" (fast+reliable in the notebook, slow/flaky only via the app).
- [ ] Every experiment repeated enough to capture the success/failure "coin flip"
  — report a **success/failure count**, not just averages.
- [ ] A short written report identifying where the **latency** and the
  **intermittent failures** come from, with a prioritized recommendation (e.g.,
  reuse/cache a Dask Client, provide a local PWB layer, worker sizing/process
  isolation, etc.).

## Implementation tasks

- Stage a fixed, small benchmark+candidate pair in MinIO (constant input size).
- **Exp A** — standalone `benchmark_dask.py`: `LocalCluster` + `Client(scheduler_host)`;
  time `Client()` connect, `submit(add).result()`, and N-task throughput; loop with
  try/except to count failures.
- **Exp B** — via `tethys manage shell`: `job_manager.create_job(... DaskJob ...)` +
  `job.execute(delayed(trivial))`; poll to completion; time submit + completion; time
  one `Client`-based status check; loop.
- **Exp C** — standalone script reusing `run_evaluate_fim_task`'s steps with
  per-phase timers (wrap the PWB step / toggle a local `PWB_dir` to isolate the
  ArcGIS call); loop over the 3 heavy methods, capturing per-phase times + failures
  + peak worker RSS.
- **Exp D** — a notebook cell per method calling `fimeval.EvaluateFIM` with the
  worker's exact args (and a with/without `target_crs` variant), timed; run each a
  few times; record time + success. Compare directly against Exp C (same methods
  via the Tethys worker).
- Aggregate into a results table (latency stats + success rate per experiment/phase)
  + a findings/recommendation summary.

## Out of scope

- **Fixing** the bottleneck (separate follow-ups once the culprit is known).
- Deep profiling *inside* fimeval (treated as a black box — known fast in a notebook).
- Multi-user / concurrent load testing (separate — see `docs/HARDENING.md`).

**Estimate: ~5–6 h** (harness setup + repeated runs + analysis + write-up).
