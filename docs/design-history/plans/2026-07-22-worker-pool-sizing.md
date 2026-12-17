# Configurable Worker-Pool Limits + Sizing Guide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Dask worker pool's size configurable per environment via env vars + a launch wrapper, and ship a guide for sizing it to a host.

**Architecture:** Workers run standalone (separate from Django), so config lives in environment variables consumed by a shell wrapper `start_worker.sh` that composes the `dask worker` command. A tracked markdown guide documents the reserve-then-divide sizing math, backed by a one-off measurement of Daphne's memory footprint.

**Tech Stack:** Bash, Dask distributed, Markdown docs. No Python/app-code changes.

## Global Constraints

- Dev defaults MUST reproduce today's exact pool: `--nworkers 2 --nthreads 1 --memory-limit 6GB`.
- Wrapper is manual — NO auto-sizing from detected RAM (soft over-commit *warning* only).
- Scripts live in `tethysapp/fimeval_gui/scripts/` (repo convention).
- Stage commits with `git add .` (CLAUDE.md). Do not commit without the user's go-ahead.
- The design spec (`docs/superpowers/specs/2026-07-22-worker-pool-sizing-design.md`) is gitignored; the guide (`docs/specs/worker-sizing-guide.md`) is tracked.

---

### Task 1: Launch wrapper `start_worker.sh`

**Files:**
- Create: `tethysapp/fimeval_gui/scripts/start_worker.sh`
- Modify: `README.md` (swap the raw `dask worker …` command under Prerequisites for the wrapper)

**Interfaces:**
- Produces: env-var contract `FIMEVAL_SCHEDULER` (default `tcp://127.0.0.1:8786`), `FIMEVAL_WORKERS` (2), `FIMEVAL_THREADS` (1), `FIMEVAL_WORKER_MEMORY` (6GB); a `--dry-run` flag that prints the composed command and exits 0.

- [ ] **Step 1: Write the script**

```bash
#!/usr/bin/env bash
#
# Launch the bounded Dask worker pool with env-configurable limits.
# Choose values with docs/specs/worker-sizing-guide.md.
#
#   FIMEVAL_SCHEDULER      (default tcp://127.0.0.1:8786)
#   FIMEVAL_WORKERS        (default 2)      -> --nworkers
#   FIMEVAL_THREADS        (default 1)      -> --nthreads  (one job/process)
#   FIMEVAL_WORKER_MEMORY  (default 6GB)    -> --memory-limit
#
# Pass --dry-run to print the composed command without launching.
#
set -euo pipefail

SCHEDULER="${FIMEVAL_SCHEDULER:-tcp://127.0.0.1:8786}"
WORKERS="${FIMEVAL_WORKERS:-2}"
THREADS="${FIMEVAL_THREADS:-1}"
MEMORY="${FIMEVAL_WORKER_MEMORY:-6GB}"

cmd=(dask worker "$SCHEDULER" --nworkers "$WORKERS" --nthreads "$THREADS" --memory-limit "$MEMORY")

# Echo effective config so a misconfiguration is visible.
echo "FIMeval worker pool: ${WORKERS} worker(s) x ${MEMORY} (threads=${THREADS}) -> ${SCHEDULER}" >&2

# Best-effort soft over-commit warning (reserve ~2.5GB for web server + OS).
mem_gb="$(printf '%s' "$MEMORY" | grep -oiE '^[0-9.]+' || true)"
if [[ -n "$mem_gb" && -r /proc/meminfo ]]; then
  kb="$(awk '/^MemTotal:/{print $2}' /proc/meminfo)"
  if [[ -n "$kb" ]]; then
    total_gb=$(awk -v k="$kb" 'BEGIN{printf "%.1f", k/1048576}')
    pool=$(awk -v w="$WORKERS" -v m="$mem_gb" 'BEGIN{printf "%.1f", w*m}')
    avail=$(awk -v t="$total_gb" 'BEGIN{printf "%.1f", t-2.5}')
    if [[ "$(awk -v p="$pool" -v a="$avail" 'BEGIN{print (p>a)?1:0}')" == "1" ]]; then
      echo "WARNING: pool wants ~${pool}GB but only ~${avail}GB is free after a ~2.5GB web+OS reserve on this ${total_gb}GB host. Lower FIMEVAL_WORKERS or FIMEVAL_WORKER_MEMORY (see docs/specs/worker-sizing-guide.md)." >&2
    fi
  fi
fi

if [[ "${1:-}" == "--dry-run" ]]; then
  printf '%q ' "${cmd[@]}"; echo
  exit 0
fi
exec "${cmd[@]}"
```

- [ ] **Step 2: Make executable + syntax check**

Run: `chmod +x tethysapp/fimeval_gui/scripts/start_worker.sh && bash -n tethysapp/fimeval_gui/scripts/start_worker.sh && echo OK`
Expected: `OK`

- [ ] **Step 3: Verify defaults reproduce today's command**

Run: `tethysapp/fimeval_gui/scripts/start_worker.sh --dry-run 2>/dev/null`
Expected (contains): `dask worker tcp://127.0.0.1:8786 --nworkers 2 --nthreads 1 --memory-limit 6GB`

- [ ] **Step 4: Verify env overrides take effect**

Run: `FIMEVAL_WORKERS=1 FIMEVAL_WORKER_MEMORY=5GB tethysapp/fimeval_gui/scripts/start_worker.sh --dry-run 2>/dev/null`
Expected (contains): `--nworkers 1 --nthreads 1 --memory-limit 5GB`

- [ ] **Step 5: Verify the over-commit warning fires**

Run: `FIMEVAL_WORKERS=100 tethysapp/fimeval_gui/scripts/start_worker.sh --dry-run 2>&1 >/dev/null | grep -c WARNING`
Expected: `1`

- [ ] **Step 6: Update README launch command**

In `README.md` under Prerequisites, replace the raw worker line:
```
  dask worker tcp://127.0.0.1:8786 --nworkers 2 --nthreads 1 --memory-limit 6GB
```
with:
```
  # Env-configurable; defaults reproduce the 2-worker / 6GB pool.
  # See docs/specs/worker-sizing-guide.md to size it to your host.
  ./tethysapp/fimeval_gui/scripts/start_worker.sh
```
Keep the existing explanatory paragraph that follows.

- [ ] **Step 7: Commit** (await user go-ahead)

```bash
git add . && git restore --staged FIMeval-Performance-Story.pdf
git commit -m "feat: env-configurable worker pool launch wrapper (FIMEVAL-BE22)"
```

---

### Task 2: Measure Daphne's footprint + write the sizing guide

**Files:**
- Create: `docs/specs/worker-sizing-guide.md`
- Modify: `README.md` (add a pointer to the guide near the worker config)

**Interfaces:**
- Consumes: the env-var contract from Task 1 (guide references `FIMEVAL_WORKERS` / `FIMEVAL_WORKER_MEMORY`).

- [ ] **Step 1: Measure Daphne idle RSS**

With the Tethys dev server running, run:
`ps -o rss= -C daphne 2>/dev/null | awk '{s+=$1} END{printf "daphne RSS: %.0f MB\n", s/1024}'`
(If the process is `python`/`gunicorn` instead, identify the web-server PID from `ss -ltnp | grep :8000` and `ps -o rss= -p <pid>`.)
Record the number.

- [ ] **Step 2: Measure Daphne RSS during a ZIP download**

Trigger a results "Download all" (or `curl -s .../download-all/ >/dev/null`) for a completed job while sampling:
`for i in $(seq 1 10); do ps -o rss= -C daphne | awk '{s+=$1} END{printf "%.0f MB\n", s/1024}'; sleep 0.5; done`
Record the peak. (This is the heaviest web-server op now that presigned uploads bypass Daphne.)

- [ ] **Step 3: Write the guide** using the measured numbers

Create `docs/specs/worker-sizing-guide.md`:

```markdown
# Worker-Pool Sizing Guide

The bounded Dask worker pool must fit its host alongside the web server (Daphne)
and the OS. This guide picks `FIMEVAL_WORKERS` and `FIMEVAL_WORKER_MEMORY` for
`tethysapp/fimeval_gui/scripts/start_worker.sh`.

## The formula

    workers = floor( (total_RAM − daphne_reserve − os_reserve) / per_worker_memory )

- **daphne_reserve ≈ 1.5 GB.** Measured: Daphne idle ≈ <IDLE> MB, peak during a
  results ZIP download ≈ <PEAK> MB. Presigned uploads (FIMEVAL-BE16) keep file
  bytes out of the web server, so this stays small and stable; 1.5 GB is safe headroom.
- **os_reserve ≈ 1 GB.**
- **per_worker_memory ≥ 6 GB.** Heavy methods peak ~4.5 GB per job; 6 GB keeps a
  worker below Dask's ~80% pause threshold while the nanny can still restart a
  runaway. On a small host, cut *concurrency* (fewer workers) rather than dropping
  per-worker memory below the ~4.5 GB peak — a lower limit risks OOM-ing single jobs.

## Worked examples

**16 GB host (dev default):**
`floor((16 − 1.5 − 1) / 6) = 2` → `FIMEVAL_WORKERS=2 FIMEVAL_WORKER_MEMORY=6GB` (today's pool).

**8 GB host:**
`floor((8 − 1.5 − 1) / 6) = 0` heavy workers — 6 GB doesn't fit twice. Options:
- Run **1** worker at ~5 GB: `FIMEVAL_WORKERS=1 FIMEVAL_WORKER_MEMORY=5GB` (serialize heavy jobs; 5 GB still clears the ~4.5 GB peak).
- Or move workers to a separate host (below).

## Dev vs production topology

- **Co-located (dev):** web server + workers share one machine, so you MUST
  reserve for Daphne + OS as above. This is the configuration that OOM-killed
  the server on 2026-07-20.
- **Separate hosts (production):** run workers on a different machine from the
  web server. The worker host has no Daphne to reserve for — size it as
  `floor((total_RAM − os_reserve) / per_worker_memory)`. In this topology the
  shared-memory OOM cannot happen.
```
Replace `<IDLE>` and `<PEAK>` with the Step 1–2 numbers. If a number can't be
captured, state that and keep the 1.5 GB reserve as a conservative default.

- [ ] **Step 4: Add README pointer**

In `README.md`, right after the worker launch command block, add:
```
> Sizing the pool for your host (RAM → worker count/memory): see
> [`docs/specs/worker-sizing-guide.md`](docs/specs/worker-sizing-guide.md).
```

- [ ] **Step 5: Commit** (await user go-ahead)

```bash
git add . && git restore --staged FIMeval-Performance-Story.pdf
git commit -m "docs: worker-pool sizing guide + Daphne footprint measurement (FIMEVAL-BE22)"
```

---

## Self-Review

**Spec coverage:**
- Config via env vars + wrapper → Task 1 ✓
- Dev defaults reproduce current pool → Task 1 Step 3 ✓
- Startup echo + soft over-commit warning → Task 1 Steps 1/5 ✓
- Daphne footprint measurement (Rec #2) → Task 2 Steps 1–2 ✓
- Sizing guide: formula, reserves, per-worker guidance, 8/16 GB examples, dev-vs-separate-host → Task 2 Step 3 ✓
- README swap + guide pointer → Task 1 Step 6, Task 2 Step 4 ✓
- Testing: bash -n + --dry-run assertions → Task 1 Steps 2–5 ✓; no pytest (no app code) ✓

**Placeholder scan:** the guide's `<IDLE>`/`<PEAK>` are intentional fill-from-measurement markers with an explicit fallback, not open TODOs.

**Type consistency:** env-var names (`FIMEVAL_SCHEDULER/WORKERS/THREADS/WORKER_MEMORY`) are identical across the wrapper, README, and guide.
