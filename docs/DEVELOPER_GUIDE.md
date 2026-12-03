# FIMeval GUI — Developer's Guide

For the developer taking over this app. Read this first; it tells you what the
app is, how it is put together, how to run it, and how work gets done here. It
links to the deeper docs rather than repeating them.

> Sections 7–12 (deployment, process, in-flight work, roadmap, gotchas,
> appendix) are tracked separately as FIMEVAL-BE54 and are still being written.

## Contents

1. [Start here](#1-start-here)
2. [People and where things live](#2-people-and-where-things-live)
3. [The FIM ecosystem in one page](#3-the-fim-ecosystem-in-one-page)
4. [Architecture](#4-architecture)
5. [Local development setup](#5-local-development-setup)
6. [Day-to-day workflow](#6-day-to-day-workflow)
7. Deployment (CIROH) — *coming (BE54)*
8. Tickets and process — *coming (BE54)*
9. Current state and in-flight work — *coming (BE54)*
10. Roadmap and backlog — *coming (BE54)*
11. Known issues and gotchas — *coming (BE54)*
12. Appendix — *coming (BE54)*

---

## 1. Start here

**What it is.** FIMeval GUI is a web front end for
[`fimeval`](https://github.com/sdmlua/fimeval), a Python library from the
University of Alabama's SDML lab that scores a flood inundation map (FIM)
against a reference map. A user uploads one **benchmark** raster (the
"truth", e.g. a satellite-observed flood extent) and one or more **candidate**
rasters (model output), picks an **evaluation method**, and gets agreement
metrics (CSI, POD, FAR, F1, …), a contingency map, and downloadable results.
The point is that researchers can run fimeval without installing Python or
having a big machine.

**Who it's for.** Hydrology researchers in the CIROH community. It is
deployed on the CIROH Tethys portal at `https://fimeval.tethys.ciroh.org`
(login required). The science owners are the SDML lab (they own the fimeval
library and decide what "correct" means); Aquaveo builds and maintains the
web app.

**What it is built on.** A [Tethys Platform 4](https://docs.tethysplatform.org)
app (Tethys is a Django framework for water-resources web apps) with a
React/TypeScript single-page app built by Vite. Evaluations run asynchronously
on a Dask cluster; every input and output lives in S3-compatible object storage
(MinIO locally, AWS S3 in production). There is no app database beyond the job
records Tethys keeps for you.

**Reading order.**

| Order | Read | Why |
|------|------|-----|
| 1 | This guide, sections 1–6 | The map |
| 2 | [`README.md`](../README.md) | Methods, inputs/outputs, API, settings. Note: its "Current Status" and "Project Structure" sections date from July 2026 — trust the code and this guide where they disagree |
| 3 | The in-app user guide (`/docs` page, source in `reactapp/src/docs/`) | What users see and are told |
| 4 | [`docs/specs/worker-sizing-guide.md`](specs/worker-sizing-guide.md) | How much RAM jobs need and how to size the worker pool |
| 5 | [`docs/specs/performance-story.md`](specs/performance-story.md) | Why the app is shaped the way it is (OOM history, pre-clip, guards) |
| 6 | [`docs/tickets/backlog.md`](tickets/backlog.md) | Every ticket ever written, with its reasoning |
| 7 | [`docs/HARDENING.md`](HARDENING.md), [`docs/ROADMAP.md`](ROADMAP.md) | Older planning notes; partly superseded (presigned uploads, worker pool and guards have shipped) |

Design specs and implementation plans for individual features are in
`docs/superpowers/` (specs) — useful history, not required reading.

---

## 2. People and where things live

### Roles

| Role | Who / how to reach | What they do for this app |
|------|-------------------|---------------------------|
| Aquaveo project lead / architect | ‹fill in› | Reviews and **merges** PRs (the developer does not merge their own), sets priorities |
| CIROH portal / DevOps | ‹fill in› | Builds and deploys the app to the CIROH portal; owns the Kubernetes/Helm deployment and the Dask cluster there |
| Science owners (SDML lab, Univ. of Alabama) | See README "Contact" | Own the fimeval library, the methods and the metrics; test the app and file feature requests |
| FIMbench developer | ‹fill in› | Owns the FIMbench app that hands benchmarks to FIMeval (§3) |

### Where things live

| Thing | Where |
|-------|-------|
| Code (this repo, public) | `github.com/Aquaveo/tethysapp-fimeval-gui` |
| fimeval library | `github.com/sdmlua/fimeval` (PyPI `fimeval`, needs ≥ 0.1.64). **Read-only for us** — report bugs upstream, don't patch it |
| Live app | `https://fimeval.tethys.ciroh.org` |
| Live FIMbench | `https://fimbench.tethys.ciroh.org` |
| CIROH portal deployment config | `CIROH-UA/tethysportal-ciroh` (private repo; the Dockerfile, Helm values and Dask setup for production live there, not here) |
| Ticket tracker | OpenProject, `scrum.aquaveo.com`, project "CIROH I". FIMeval tickets sit under two parents: *FIMeval-BE – Backend API* (#22748) and *FIMeval-FE – Frontend React SPA* (#22749) |
| Ticket write-ups with full reasoning | [`docs/tickets/backlog.md`](tickets/backlog.md) |

---

## 3. The FIM ecosystem in one page

FIMeval is one of several CIROH flood-mapping tools. The client's view is that
FIMeval is the **judge**: in most of their workflows, something else produces
or supplies a flood map and FIMeval scores it.

| Tool | What it does | Relation to FIMeval |
|------|--------------|---------------------|
| **FIMbench** | Catalog/map of benchmark flood events (observed extents), served from the public SDML S3 bucket | Supplies benchmarks. Its **"Run in FIMeval"** button hands a benchmark to FIMeval (built, see below) |
| **FIMsim** | Runs flood simulation models (e.g. LISFLOOD-FP, TRITON) for an area | Produces candidate maps that could be evaluated in FIMeval (no integration yet) |
| **FIMserve** | Operational flood maps | Another candidate source (no integration yet) |
| **FIMbox** | Packaging/deployment of the tools (under development) | — |

**The three integration "seams"** the client's use cases reduce to:

1. **FIMbench → FIMeval handoff — built** (FIMEVAL-BE52/BE53/FE65, PRs
   #30–#32). FIMbench opens
   `https://fimeval.tethys.ciroh.org/handoff/fimeval-gui/run-evaluation/?benchmark_url=…&benchmark_name=…`.
   FIMeval's handler (`tethysapp/fimeval_gui/handoff.py`) downloads that
   benchmark server-side from an allow-listed host (`handoff_allowed_hosts`,
   default `sdmlab.s3.amazonaws.com`), stages it as a normal upload, and
   redirects into the "New evaluation" wizard with the benchmark pre-filled;
   the user adds candidates and runs. The two apps are **separate sites with
   separate logins and separate storage**, which is why the benchmark is
   copied rather than shared.
2. **Reference-based ingestion** (pass an S3 key/URL instead of uploading
   bytes) — partly there: uploads already go browser → storage via presigned
   URLs, and the handoff is a server-side fetch by URL. A general "evaluate
   these URLs" API does not exist yet.
3. **Batch scale** (hundreds of events) — the bounded worker pool and queue
   are the foundation; nothing batch-specific is built.

---

## 4. Architecture

### The pieces

```
Browser (React SPA)
   │  1. presign request            ┌──────────────────────────────┐
   ├──────────────────────────────▶ │ Tethys / Django  (web pod)   │
   │  2. PUT files directly ──┐     │  controllers.py  (JSON API)  │
   │                          │     │  handoff.py      (FIMbench)  │
   │  3. submit job ──────────┼───▶ │  storage.py      (S3 wrapper)│
   │  4. poll status / results│     └──────┬───────────────┬───────┘
   │                          ▼            │ submit        │ read markers,
   │                  ┌───────────────┐    ▼               │ metrics, tiles
   │                  │ S3 / MinIO    │  ┌──────────────┐  │
   │                  │ uploads/…     │◀─│ Dask workers │  │
   └─ 5. downloads ──▶│ outputs/…     │─▶│ evaluate_fim │  │
      (presigned)     └───────────────┘  └──────────────┘  │
                              ▲────────────────────────────┘
```

| Piece | Code | Notes |
|-------|------|-------|
| SPA | `reactapp/src/` | Layout `AppShell.tsx` (sidebar with Runs list + main pane). Routes in `router.tsx`: `/new` (wizard, `NewEvaluation.tsx`), `/runs/:jobId` (`RunDetail.tsx` → `ResultsView.tsx`, `ContingencyMap.tsx`, `BootstrapBoxPlots.tsx`), `/docs`. All HTTP goes through `api.ts` |
| SPA host | `controllers.home` + `templates/fimeval_gui/index.html` | `catch_all` route: any `/apps/fimeval-gui/**` URL returns the SPA shell so deep links survive a refresh. Login required, `never_cache` |
| JSON API | `controllers.py` | All under `/apps/fimeval-gui/api/`, all login-required except `csrf` |
| Storage | `storage.py` (`S3Storage`) | Thin boto3 wrapper, built per request from app settings. `FIMEVAL_S3_KEY_PREFIX` prepends a prefix to every key (production shares a bucket) |
| Job types | `job_types/registry.py`, `job_types/evaluate_fim.py` | A small registry so new kinds of job can be added; `EvaluateFIM` is the only one |
| Worker task | `evaluate_fim.run_evaluate_fim_task` | Runs on a Dask worker: download inputs → pre-clip → `fimeval` → upload outputs → write COG → write marker |
| Handoff | `handoff.py` + `App.handoff_handlers()` | FIMbench entry point (§3) |

### The life of a run

1. **Upload.** `POST api/upload/presign` mints an `upload_id` (a uuid4) and
   returns presigned PUT URLs; the browser PUTs each file **directly to
   storage**, so big rasters never pass through the web server. It also writes
   a `manifest.json` with the original filenames. Keys:
   `uploads/<user_id>/<upload_id>/benchmark.tif`, `candidate_<n>.tif`,
   `boundary/…` (AOI shapefile parts). The old multipart `api/upload` path
   still exists but the UI doesn't use it.
2. **Submit.** `POST api/jobs` with `{upload_id, method, …}`. Before anything
   is queued the controller checks: valid method, upload exists and is
   complete, AOI has a full shapefile, benchmark sanity checks, and the
   **pixel-budget guard** (`_estimate_working_pixels` vs
   `FIMEVAL_MAX_EVAL_PIXELS`) that rejects jobs too big for a worker. Then it
   creates a Tethys `DaskJob`, mints a `run_id`, and hands the delayed task to
   the Dask scheduler.
3. **Run (worker).** Writes a `_RUNNING` marker, downloads inputs to a temp dir, **clips each candidate to
   the benchmark's extent** (FIMEVAL-BE31 — cut peak memory ~8×, identical
   metrics), runs fimeval with the chosen method, uploads everything to
   `outputs/<user_id>/<upload_id>/<run_id>/`, writes `inputs.json` (input
   names, resolution, CRS) and `contingency.cog.tif` (for the map), and as its
   **last** action writes an empty `_SUCCESS` or a `_FAILED` marker containing
   the captured failure reason.
4. **Status.** The SPA polls `GET api/jobs/<id>`. The **markers are the source
   of truth** — not the Tethys job status (whose monitor doesn't tick in dev)
   and not the Dask future (completed futures are garbage-collected). Timeouts
   turn a job that no worker picks up (no `_RUNNING` marker after
   `FIMEVAL_JOB_START_TIMEOUT_SECONDS`, 120 s) or that never finishes (`FIMEVAL_JOB_TIMEOUT_SECONDS`, 30 min) into an error instead
   of an endless spinner.
5. **Results.** `api/jobs/<id>/metrics` (parsed `EvaluationMetrics.csv`),
   `/bootstrap` (box-plot stats, bootstrap only), `/outputs`, `/download`
   (303 to a presigned URL), `/download-all` (zip), and `/tiles.json` +
   `/tiles/{z}/{x}/{y}` (contingency map tiles rendered by rio-tiler from the
   COG). `GET api/jobs` lists the user's runs for the sidebar.

### Design decisions worth knowing (and why)

| Decision | Why |
|----------|-----|
| **One method per run** | That's fimeval's model, confirmed by the science team. "Many" means many candidates (and, in fimeval, many case studies), never many methods |
| **Presigned uploads** | Streaming uploads through Django buffered whole files in memory and timed out; see `docs/specs/upload-server-incident-2026-07-20.md` |
| **Bounded worker pool**, 1 thread per worker, `allowed-failures=1` | Heavy jobs peaked at 3–4.5 GB; unbounded concurrency OOM-killed workers. Extra jobs queue instead. Sizing: `worker-sizing-guide.md` |
| **Pre-clip candidates to the benchmark** | The biggest single memory win (4.6 GB → 0.5 GB on a 300 Mpx input) |
| **Pixel-budget guard at submit** | Reject a job that would OOM a worker up front, with a clear message, instead of failing mysteriously later |
| **S3 markers for job state** | The only completion signal that works in both dev and production |
| **`PROJ_NETWORK=OFF`** (web and worker) | PROJ's CDN fetches failed intermittently and broke reprojection; our CRSs need no grids |
| **Single JS bundle, no code splitting** | Tethys's catch-all route returns HTML for chunk URLs → blank page. Keep one `main.js` + `main.css` |
| **Per-user key prefixes** (`<user_id>/…`) | Users can only see their own uploads and runs; every job endpoint checks ownership |
| **Target CRS EPSG:5070** (`FIMEVAL_TARGET_CRS`) | CONUS Albers; fine for current users, would need to change for non-CONUS areas |

### Configuration

Tethys **app settings** (set in the Tethys admin, or `tethys app_settings`):
`minio_endpoint_url`, `s3_public_endpoint_url`, `minio_access_key`,
`minio_secret_key`, `s3_bucket`, `handoff_allowed_hosts`, `basemap_layers`,
and the scheduler setting `dask_primary` (a `tcp://host:8786` address).
Descriptions are in `app.py` and the README.

**Environment variables** (all optional): `FIMEVAL_S3_KEY_PREFIX`,
`FIMEVAL_MAX_CANDIDATES` (10), `FIMEVAL_MAX_UPLOAD_BYTES` (2 GB),
`FIMEVAL_MAX_EVAL_PIXELS` (200 M), `FIMEVAL_JOB_TIMEOUT_SECONDS`,
`FIMEVAL_JOB_START_TIMEOUT_SECONDS`, `FIMEVAL_TARGET_CRS`; and for the Dask
scripts `FIMEVAL_SCHEDULER`, `FIMEVAL_SCHEDULER_PORT`, `FIMEVAL_WORKERS`,
`FIMEVAL_THREADS`, `FIMEVAL_WORKER_MEMORY`, `FIMEVAL_ALLOWED_FAILURES`.

---

## 5. Local development setup

Developed on Linux (WSL2 works). You need conda, Docker (for MinIO), and
Node (installed into the conda env by `install.yml`).

### One-time

1. **Tethys environment.** Create a conda env with Tethys Platform 4 (see the
   Tethys docs; use the libmamba solver) and activate it. Run
   `tethys gen portal_config` and `tethys db configure` if this is a fresh
   Tethys install.
   - The portal config is shared by every Tethys app on your machine. If you
     also run apps that use encrypted settings, install
     `django-fernet-encrypted-fields` and set a `SALT_KEY` in
     `~/.tethys/portal_config.yml`.
2. **MinIO.**
   ```bash
   docker run -d --name minio -p 9000:9000 -p 9001:9001 \
     -e MINIO_ROOT_USER=<user> -e MINIO_ROOT_PASSWORD=<password> \
     minio/minio server /data --console-address ":9001"
   ```
   Create a bucket (e.g. `fimeval`) in the console at `http://localhost:9001`.
   Local CORS needs no setup (MinIO allows `*` by default).
3. **Install the app** (from the repo root): `tethys install -d`. This installs
   the Python deps (fimeval, boto3, dask, rio-tiler, …) and builds the
   frontend via `scripts/build_frontend.sh`.
4. **App settings.** In the Tethys admin (`http://localhost:8000/admin` →
   Tethys Apps → FIMeval GUI) set `minio_endpoint_url=http://localhost:9000/`,
   the access/secret keys, `s3_bucket=fimeval`; and create a Dask scheduler
   (`tcp://127.0.0.1:8786`) and assign it to `dask_primary`.
   - If `minio_endpoint_url` is blank, boto3 talks to real AWS and every
     upload fails with "storage unavailable" (503).
5. **Frontend deps:** `cd reactapp && npm install`.

### Every session — start in this order

```bash
# 1. MinIO
docker start minio
# 2. Dask scheduler (terminal 1)
./tethysapp/fimeval_gui/scripts/start_scheduler.sh
# 3. Dask workers (terminal 2) — defaults: 2 workers × 6 GB
./tethysapp/fimeval_gui/scripts/start_worker.sh
# 4. Tethys (terminal 3) — http://localhost:8000/apps/fimeval-gui/
tethys manage start
```

Optional: `cd reactapp && npm run dev` for the Vite dev server on
`http://localhost:5173` with hot reload (it proxies `/apps` to Tethys on 8000).

On a machine with less RAM, shrink the pool, e.g.
`FIMEVAL_WORKERS=1 FIMEVAL_WORKER_MEMORY=8GB ./…/start_worker.sh`
(see the worker-sizing guide).

### Test data

Small benchmark/candidate GeoTIFFs and an AOI shapefile are enough for most
work. The SDML team can supply real case studies; FIMbench's public catalog
(`https://sdmlab.s3.amazonaws.com/FIM_Database/FIM_Viz/catalog_core.json`)
links benchmark `.tif`s you can download.

### When something doesn't work

| Symptom | Likely cause |
|---------|--------------|
| Upload fails "storage unavailable" (503) | MinIO not running, or `minio_endpoint_url` / keys not set |
| Submit fails "Dask scheduler not configured" (503) | `dask_primary` not assigned, or scheduler not running |
| Run sits at "queued" then errors after ~2 min | Scheduler up but no workers connected |
| Blank page after a frontend change | You introduced a lazy import / code split (see §4), or the bundle wasn't rebuilt |
| Old UI after `git checkout` | The built bundle in `public/frontend/` is from the previous branch — rebuild |
| `/apps/` portal page 500 (`NoReverseMatch`) | A stale app record from another Tethys app; go straight to `/apps/fimeval-gui/` or delete the orphan app row |

---

## 6. Day-to-day workflow

### Branches and PRs

- Branch off an up-to-date `main` (`git fetch` first), named
  `feat/<ticket>-<slug>` or `fix/<slug>`.
- Put the ticket key in commit messages, e.g.
  `feat: FIMEVAL-FE64 — Runs list refetches at once when a run is routed`.
- Open a PR into `main`. **The project lead merges** — don't merge your own.
  If PRs depend on each other, stack them and state the merge order in the
  descriptions.
- To test several unmerged branches together, merge them into a **local**
  throwaway branch (`test/<topic>`) — never push it.
- **Docs-only changes go straight to `main`** without a PR; PRs are for app
  changes.

### Tests and checks (run before every push)

```bash
# Backend (Django test runner; answer "yes" if asked to delete an old test DB)
tethys manage test tethysapp/fimeval_gui/tests

# Frontend
cd reactapp
npm test          # vitest
npm run lint      # eslint
npx tsc -b        # type check
```

Backend tests mock S3 with `moto` and patch the Dask/Tethys job layer, so they
need no running services. Expect some slowness in the full `test_api.py`
status-endpoint classes; run a single class while iterating, e.g.
`tethys manage test tethysapp.fimeval_gui.tests.test_api.TestStatusEndpoint`.

### Which change needs what

| You changed | Then |
|-------------|------|
| `reactapp/src/**` | `cd reactapp && npm run build` (writes `tethysapp/fimeval_gui/public/frontend/`), then hard-refresh the browser. No restart |
| `controllers.py`, `handoff.py`, `app.py`, templates | Restart Tethys |
| `job_types/**` (worker code) | Restart the **workers** (they import the code once) — and Tethys if you also touched the controller |
| App settings in `app.py` (new setting) | Restart Tethys, then set the value in the admin |
| Python deps | Update **both** `install.yml` and `pyproject.toml`, reinstall |

### Docs to keep in step

- **User-facing behavior changed?** Update `reactapp/src/docs/webapp.md` (the
  in-app guide). Don't hand-edit `reactapp/src/docs/fimeval.md` — it is synced
  from the fimeval README by `npm run sync-docs` (a weekly GitHub Action opens
  a PR when it changes).
- **New or finished ticket?** Update its row in `docs/tickets/backlog.md`.
- **New setting or env var?** Add it to the README and to §4 of this guide.

### Ground rules

- Never commit credentials. Dev MinIO keys belong in your local Tethys
  settings only.
- Don't modify the fimeval library; if it has a bug, reproduce it outside the
  app and report it to the SDML team.
- Ticket numbers (FIMEVAL-FE##/BE##) come from the tracker; check it for the
  next free number rather than guessing (§8).
