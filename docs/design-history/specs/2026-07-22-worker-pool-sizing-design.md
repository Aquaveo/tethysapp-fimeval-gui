# Design: Configurable Worker-Pool Limits + Sizing Guide (FIMEVAL-BE22)

**Date:** 2026-07-22 · **Author:** Reshma Raghavan · **Status:** for review
**Related:** `docs/specs/upload-server-incident-2026-07-20.md` (why headroom
matters), PR #3 (bounded worker pool), PR #4 / FIMEVAL-BE16 (presigned uploads,
which shrank Daphne's footprint). Boss ask (2026-07-22 meeting): make worker
limits configurable per environment and document how to size them for a host.

## Problem

The bounded worker pool hard-codes its limits in the launch command
(`--nworkers 2 --nthreads 1 --memory-limit 6GB`). A deployment can't be sized to
its host without editing that command, and there's no guidance for choosing the
numbers. The 2026-07-20 incident showed why it matters: when web server (Daphne)
and workers share one memory pool, an unconstrained pool leaves no headroom and
the OS OOM-kills Daphne.

## Goal

1. Make worker **count** and **per-worker memory** configurable per environment
   without editing code.
2. Document **how to choose** those values for a given host, including the
   dev-vs-production topology difference.

## Design decisions (from brainstorming)

1. **Config source: environment variables + a launch wrapper.** Workers run as a
   standalone process, separate from Django, so Django app settings can't drive
   them at launch. Env vars are the natural home; different values (or env files)
   give distinct dev and prod configs.
2. **Wrapper is manual; the guide does the math.** The wrapper uses the values
   given (with dev defaults) and echoes the effective limits; it does **not**
   auto-size from detected RAM (auto-detection misreads containers). The sizing
   intelligence lives in the guide.

## Components

### 1. Launch wrapper — `tethysapp/fimeval_gui/scripts/start_worker.sh`

Reads env vars with dev defaults, then execs `dask worker`:

| Env var | Default | Meaning |
|---------|---------|---------|
| `FIMEVAL_SCHEDULER` | `tcp://127.0.0.1:8786` | Dask scheduler address |
| `FIMEVAL_WORKERS` | `2` | worker processes (`--nworkers`) |
| `FIMEVAL_THREADS` | `1` | threads per worker (`--nthreads`) — one job/process, no GIL contention |
| `FIMEVAL_WORKER_MEMORY` | `6GB` | per-worker memory limit (`--memory-limit`) |

The dev defaults reproduce today's exact command. `--dry-run` prints the
composed command and exits without launching (for tests / inspection).

### 2. Startup visibility

Before launching, the wrapper prints the **effective** configuration and the
pool's worst-case footprint (`FIMEVAL_WORKERS × FIMEVAL_WORKER_MEMORY`). If that
exceeds detected total RAM minus a reserve, it prints a **soft warning** (stderr)
but still launches — a misconfiguration is visible, not silently fatal. No
auto-sizing.

### 3. Daphne footprint measurement (incident Recommendation #2)

Measure Daphne RSS on the running app in three states: idle, a page load, and a
results/ZIP download (the heaviest web-server operation now that BE16 removed the
in-memory upload buffer). Record the numbers. Expectation: post-BE16 Daphne is
small and stable (order of a few hundred MB), so a **~1.5 GB reserve** is safe
headroom. The under-upload case no longer applies — presigned uploads bypass
Daphne entirely.

### 4. Sizing guide — `docs/specs/worker-sizing-guide.md`

(Tracked — only `docs/superpowers/` is gitignored.) Contents:

- **Formula:** `workers = floor((total_RAM − daphne_reserve − os_reserve) / per_worker_memory)`
- **Recommended reserves** (from the measurement): Daphne ~1.5 GB, OS ~1 GB.
- **Per-worker memory guidance:** heavy methods peak ~4.5 GB, so ~6 GB/worker is
  the safe target. On a small host, reduce *concurrency* (fewer workers) rather
  than dropping the per-worker limit below the ~4.5 GB peak, which would risk
  OOM-ing individual heavy jobs.
- **Worked examples:** 8 GB host and 16 GB host (showing the resulting
  `FIMEVAL_WORKERS` / `FIMEVAL_WORKER_MEMORY`).
- **Dev vs production topology:** co-located web+workers (must reserve for Daphne
  on the shared box) vs. workers on a separate host (they get the whole machine;
  the Daphne reserve doesn't apply there — this is the case where the 07-20 OOM
  can't happen).
- README gets a pointer to the guide and switches its launch instructions to the
  wrapper.

### 5. Testing

- `bash -n` on the wrapper; `--dry-run` confirms the composed command for the
  defaults and for overridden env vars.
- No pytest additions — there is no Python/app-code change (worker launch is
  shell, not Django).
- The guide's reserve numbers are validated by the measurement in §3.

## Out of scope

- Auto-sizing from detected RAM; autoscaling / dynamic pool resizing.
- Tethys-managed worker lifecycle (workers stay manually launched).
- The scaling/queueing *experiment* (FIMEVAL-BE20) — this ticket sizes a fixed
  host; the experiment is separate.

## Success criteria

- `./scripts/start_worker.sh` with no env vars launches exactly today's pool
  (2 × 6 GB); overriding the env vars changes the pool with no code edits.
- The wrapper echoes effective limits and warns on over-commit.
- The guide lets someone size a worker pool for an 8 GB or 16 GB host from the
  formula, with the Daphne reserve backed by a real measurement.
