# FIMeval GUI — Developer's Guide

For the developer taking over this app. Read this first; it tells you what the
app is, how it is put together, how to run it, and how work gets done here. It
links to the deeper docs rather than repeating them.

> Written in December 2026 by the outgoing developer (last day 2026-12-17).
> Facts marked "as of" were checked on that date; re-check them before relying
> on them.

## Contents

1. [Start here](#1-start-here)
2. [People and where things live](#2-people-and-where-things-live)
3. [The FIM ecosystem in one page](#3-the-fim-ecosystem-in-one-page)
4. [Architecture](#4-architecture)
5. [Local development setup](#5-local-development-setup)
6. [Day-to-day workflow](#6-day-to-day-workflow)
7. [Deployment (CIROH)](#7-deployment-ciroh)
8. [Tickets and process](#8-tickets-and-process)
9. [Current state and in-flight work](#9-current-state-and-in-flight-work)
10. [Roadmap and backlog](#10-roadmap-and-backlog)
11. [Known issues and gotchas](#11-known-issues-and-gotchas)
12. [Appendix](#12-appendix)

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

Design specs and implementation plans for individual features (May–Aug
2026) are in [`docs/design-history/`](design-history/README.md) — useful
history, not required reading.

---

## 2. People and where things live

### Roles

| Role | Who / how to reach | What they do for this app |
|------|-------------------|---------------------------|
| Aquaveo project lead / architect | Nathan Swain (GitHub `swainn`) | Reviews and **merges** PRs (the developer does not merge their own), sets priorities |
| FIMeval developer | Yue Sun, from the new year (2027). Nathan covers until then. Reshma Raghavan built the app until 2026-12-17 | Builds the app: tickets, PRs, this guide |
| CIROH portal / DevOps | Giovanni ("Gio", GitHub `romer8`), handing over to James Dolinar | Builds and deploys the app to the CIROH portal; owns the Kubernetes/Helm deployment and the Dask cluster there |
| Science owners (SDML lab, Univ. of Alabama) | See README "Contact" | Own the fimeval library, the methods and the metrics; test the app and file feature requests |
| FIMbench developer | Reshma Raghavan until 2026-12-17; Supath is the technical contact from January 2027 | Owns the FIMbench app that hands benchmarks to FIMeval (§3) |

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

---

## 7. Deployment (CIROH)

### How production is put together

- **Where it runs.** `https://fimeval.tethys.ciroh.org` is a **standalone,
  single-app Tethys portal** on the CIROH Kubernetes cluster (namespace
  `cirohportal`). It has its own database (`tethys_platform_fimeval`), its own
  in-cluster Dask cluster, and scales to zero with KEDA when idle, so the first
  request after a quiet spell is a **cold start** (tens of seconds; the very
  first request may time out — reload).
- **Sign-in.** Users sign in through the CIROH portal (`tethys.ciroh.org`,
  OpenID Connect, backed by HydroShare accounts). FIMeval and FIMbench are
  separate sites with separate sessions; identity is shared, sessions are not.
- **Storage.** The shared CIROH assets bucket on AWS S3. The pods get access
  through their Kubernetes service account, so the app's S3 key/secret settings
  stay **blank** in production. All FIMeval keys live under the prefix
  `apps/fimeval/` (`FIMEVAL_S3_KEY_PREFIX`, set on the web pod and the Dask
  workers; the web pod also passes it to the worker in `s3_config`). Runs from
  before 2026-10 sit under the old prefix `fimeval/`.
- **Frontend build.** Production serves the SPA at the site root, so the
  image builds it with `VITE_BASE_URL=/`. Locally the default base
  (`/apps/fimeval-gui/`) is used.

### Where the deployment recipe lives

**Not in this repo.** It is in the private repo `CIROH-UA/tethysportal-ciroh`
under `deploy/fimeval/`: the `Dockerfile`, the Helm `chart/` (Tethys app plus
the Dask cluster), `values-prod.yaml` (env vars, replicas, worker count) and a
`README.md` that is the authoritative deploy runbook. Ask the DevOps contact
(§2) for read access.

This app is included there as the git submodule `apps/tethysapp-fimeval-gui`,
tracking `main`.

### Secrets and configuration

There is **nothing secret to hand over** for this app:

- **Local dev.** The repo has no `.env` files. Every `FIMEVAL_*` variable is
  optional and has a built-in default (§4). Your local Tethys secrets
  (`SECRET_KEY`, `SALT_KEY`, database password in
  `~/.tethys/portal_config.yml`) and the FIMeval app settings (MinIO endpoint,
  keys, bucket, Dask scheduler) are per-machine: create your own (§5).
- **Production.** The OIDC client, database credentials and HydroShare keys
  are in the Kubernetes secret `ciroh-portal-secrets`, managed by the DevOps
  contact (§2). S3 access comes from the pod's service account. Its policy
  allows get, put and delete under `apps/fimeval/` only, so there are no S3
  keys at all. Non-secret settings are in `values-prod.yaml` in the portal repo.
- **Personal access** (GitHub, OpenProject API token, CIROH login) is per
  person; request your own (§12 checklist).

### How a change reaches production

1. Your PR is merged into `main` here (by the project lead).
2. Someone bumps the submodule in a **portal-repo PR** (in practice the DevOps
   contact does this; commits look like "Update fimeval to `<sha>`").
3. Portal CI builds and tests the image; the deploy job rolls it out and
   recreates the Dask cluster so the workers run the same code as the web pod.

So "merged" does not mean "live". To see what is live, look at the latest
"Update fimeval to …" commit in the portal repo, e.g.
`gh api "repos/CIROH-UA/tethysportal-ciroh/commits?path=deploy/fimeval&per_page=5"`.
**As of 2026-12-15, production runs `main` @ `22412fa`** (everything on `main`,
including the FIMbench handoff and PRs #33/#34).

### Production facts that differ from dev

| Topic | Production | Why it matters |
|------|------------|----------------|
| Worker code updates | The Dask operator only applies worker-count changes to a running cluster. After any other spec change the cluster must be deleted and recreated (the CI deploy does it; a manual `helm upgrade` does not) | Otherwise old workers run old code and new jobs fail on them |
| Scheduler record | The Tethys Dask scheduler must have a **positive** `timeout` (e.g. 60) | A zero timeout breaks the Tethys Dask client |
| Backend tests in Docker | The portal Dockerfile has a `test` target, but the runner **exits 0 even when tests fail** | Read the summary line, not the exit code |
| Analytics | Umami page-view analytics is on for FIMeval and FIMbench | — |
| AGU 2026 settings | During AGU week (Dec 2026) prod was pinned to 3 warm web replicas and 6 fixed on-demand workers, with Karpenter disruption off. Tracker task #24971 reverts them after the event | If prod is still sized like this in 2027, that revert hasn't happened |
| FIMbench "Run in FIMeval" | The live FIMbench build must set `VITE_FIMEVAL_ORIGIN=https://fimeval.tethys.ciroh.org` | Without it the button links to FIMbench's own host |

---

## 8. Tickets and process

### The tracker

OpenProject at `scrum.aquaveo.com`, project **CIROH I**. FIMeval tickets hang
under *FIMeval-BE – Backend API* (#22748) and *FIMeval-FE – Frontend React SPA*
(#22749), sometimes via a Task Group.

**Title format:**
`BYU CIROH: FIMeval GUI – [Feature|Bug|Improvement|Docs|Task] <Area>: <What> (FIMEVAL-BE55)`.

**Body format** (keep it short):

```
Description: 2–3 sentences.
[ ] acceptance criterion (3–5 of them)
Implementation tasks: files/components touched
Out of scope: 1–2 bullets
```

The long-form reasoning for each ticket lives in
[`docs/tickets/backlog.md`](tickets/backlog.md); keep its rows in step.

### Ticket numbers

- **Never guess the next number.** Search the tracker for both `FIMEVAL` and
  `FIMeval` in subjects (some tickets use one spelling, some the other) and take
  the next free one. **As of 2026-12-15 the next free numbers are BE55 and
  FE66.**
- Some numbers were used twice before this rule existed: BE19, BE21, BE26, BE36,
  BE38, BE39, BE43, FE13, FE20, FE42, FE46, FE48. Always quote the work-package
  id (`#23160`) as well as the key when it matters.
- FE61/FE62 are burned (rejected duplicates; only an admin can delete work
  packages).

### Conventions used so far

| Rule | Detail |
|------|--------|
| Ticket size | **≤ 16 h of Work**; split anything bigger. Estimates in hours |
| Sprints | Weekly, dated Wednesdays. Set *Sprint Date* only on tickets being worked that week |
| Focus | On for what you're actively doing this sprint |
| Closing | Status Closed, % Complete 100, Focus off, **Sprint Date cleared** |
| Status flow | New → In development → Closed (also On hold). To reject, step back to New first; the workflow forbids In development → Rejected for a developer |
| Capacity | The previous developer split 40 h/week across FIMbench (20), FIMsim (10), FIMeval (10); confirm your own split with the project lead |

### From ticket to production

1. Ticket exists (or file one) →
2. branch `feat/<ticket>-<slug>` off a fresh `main` →
3. PR with the ticket key in the title, tests and lint green (§6) →
4. project lead reviews and merges →
5. DevOps bumps the portal submodule and deploys (§7) →
6. close the ticket and update `backlog.md`.

Demos to the SDML lab and the CIROH FIM group happen every few weeks. Use a
**local** `test/<topic>` branch merging the unmerged PRs you want to show, and
rebuild the frontend before demoing (§5).

---

## 9. Current state and in-flight work

*As of 2026-12-15.*

### What's live and working

Everything on `main` is deployed (§7): all five evaluation methods, bootstrap
parameters, the workspace UI (Runs list, wizard, run detail, Re-evaluate),
contingency map, results downloads, sign-out, the FIMbench handoff, and the
reliability work (pre-clip, pixel-budget guard, bounded pool, timeouts, markers).

### Finished but not merged

These were built and tested together and shown in the 2026-12-03 demos, and
opened as PRs on 2026-12-17 (each passes all the gates in §6). They are **not on
`main` until the project lead merges them**. Any merge order works; they merge
cleanly with each other.

| Ticket(s) | What it does | Notes |
|-----------|--------------|-------|
| **FE63** #23587 ([PR #37](https://github.com/Aquaveo/tethysapp-fimeval-gui/pull/37)) | Results table lists raw counts (TP/FP/FN/TN) first, then CSI and the other scores (`bootstrapMetrics.ts`, `ResultsView.tsx`). Also makes the Runs-list count white so it stays readable | Small |
| **BE48** #23470 + **FE58** #23471 ([PR #35](https://github.com/Aquaveo/tethysapp-fimeval-gui/pull/35)) | Delete a run. `DELETE api/jobs/<id>` returns 404 for another user's run and 409 while the run is active. It deletes the run's outputs, and the upload too unless another run still uses it. It returns 503 and keeps the job record if S3 refuses. `S3Storage.delete_keys` batches deletes. The Runs list gets an × per card with an inline confirm | **Open decision:** run numbers are positional (see §11), so deleting run #2 renumbers later runs. Fix = store `run_number` at submit (~2 h) |
| **BE49** #23472 ([PR #36](https://github.com/Aquaveo/tethysapp-fimeval-gui/pull/36)) | Rejects an AOI boundary bundle missing `.shx`/`.dbf`/`.prj` at presign and at submit. Sets `SHAPE_RESTORE_SHX=YES` in the worker so a damaged `.shx` is rebuilt | Root cause of the "AOI doesn't work" reports was users uploading only the `.shp` |
| **FE42** #23160 + **FE43** #23161 ([PR #38](https://github.com/Aquaveo/tethysapp-fimeval-gui/pull/38)) | Folder and `.zip` drops in the upload Dropzone: candidate rasters and the AOI shapefile are expanded in the browser (`expandInputs.ts`, `@zip.js/zip.js`). Run is blocked until the shapefile bundle is complete | Merges cleanly with the bootstrap validation in `NewEvaluation.tsx` (both checks must pass) |


### Tracker housekeeping still to do

- **Superseded, can be closed:** BE18 #22865, BE19 #22866, FE18 #22867 (shipped
  as BE52/BE53/FE65); FE15 #22860 (FIMbench "FEMA B" rename — FIMeval shows no
  tier names, nothing to do).
- **"In development" with no code behind them:** BE41 #23215 (63 %), FE45
  #23155 (25 %) and FE46 #23158 (68 %) have no branches in this repo, only
  write-ups. BE42 #23239 and FE48 #23240 are at 0 %. Reset them to New or On hold
  when you plan a sprint.
- Tasks #24361–#24366, #24402, #24478 and #24484 were added in Nov 2026 by
  splitting older tickets (BE21, FE20, BE26, BE43, FE46) into smaller pieces.
  Ask the project lead before reshaping them.

---

## 10. Roadmap and backlog

Full ticket bodies are in [`docs/tickets/backlog.md`](tickets/backlog.md).
The order below is a suggestion; the project lead and the SDML lab set the real
priorities.

| Priority | Item | Ticket | Size |
|----------|------|--------|------|
| 1 | Merge the finished work in §9 | PRs #35–#38 | Review only |
| 2 | Store run numbers at submit so they don't shift after a delete | new (BE) | ~2 h |
| 3 | Check and fix the queued-job timeout (§11, first row) | new (BE) | ~4 h |
| 4 | Fail early when benchmark and candidate don't overlap: a check at submit using the pixel-guard bounds, then a check in the browser before upload | BE17 #22864 (+ new FE) | ~3 h + ~8 h |
| 5 | Output retention and cleanup — production storage grows without limit | BE26 #23099, #24363 | ~16 h, split |
| 6 | User-chosen target CRS and resolution (desktop parity; needed for non-CONUS areas) | BE42 #23239, FE48 #23240 | ~16 h each |
| 7 | Building-footprint evaluation; permanent water body layer | BE43 #23475 (+ #24364/#24478/#24484), BE44 #23476 | Large |
| 8 | Folder upload that detects benchmark vs candidates on its own | BE21 #22933/#24361, FE20 #22934/#24362 | Large |
| 9 | UI items: label benchmark vs candidate, two-column results, per-class map controls, mobile, dark mode, inline plot previews | FE25, FE45, FE46 (+b/c), FE33, FE34, FE35 | Small–medium |
| 10 | Infrastructure: WebSocket status (replace polling), rename `minio_*` settings, reproject memory | BE41 (+ #22869–#22872), BE40, BE39 #23210 | Medium |

**The client's bigger direction** (§3): reference-based ingestion (evaluate
files by S3 URL without uploading) and batch scale (hundreds of events). Both
build on presigned uploads, the handoff's server-side fetch, and the worker pool.
Neither has a ticket yet.

---

## 11. Known issues and gotchas

### Open issues

| Issue | Detail | What to do |
|-------|--------|------------|
| **Queued jobs may be reported as failed** (suspected, not yet reproduced) | `_resolve_marker_status` (`controllers.py`) marks any job still queued after `FIMEVAL_JOB_START_TIMEOUT_SECONDS` (120 s) as an error ("no worker picked it up"). It doesn't tell "no workers" apart from "all workers busy". With a full pool, a job waiting behind long runs would show an error even though Dask runs it later. Status is recomputed on every poll, so the Runs list may later flip it to complete. **Production is most exposed:** outside AGU week the worker autoscaler idles at 0, and starting a worker node can take longer than 120 s | Reproduce with `FIMEVAL_WORKERS=1` and two heavy runs. Quick mitigation: set `FIMEVAL_JOB_START_TIMEOUT_SECONDS=600` on the web pod. Real fix: apply the timeout only when the scheduler has no workers and none are starting |
| **Run numbers shift** | `_run_numbers()` numbers a user's runs by position on every request. Deleting a run (BE48) renumbers every later run | Store `run_number` on the job at submit |
| **Storage is never cleaned up** | Nothing deletes old uploads or outputs (BE26) | Watch bucket size under `apps/fimeval/` |
| **No CI for backend tests** in this repo | The only GitHub Action here is the weekly docs sync | Run the gates yourself before every PR (§6) |
| **AOI with only a `.shp`** | Until BE49/FE43 land, a user who uploads only the `.shp` gets a failed run, not a clear error | Tell users to upload all four files (`.shp .shx .dbf .prj`) |

### Gotchas

- **The S3 markers are the truth** about a run, not the Tethys job status (whose
  monitor never ticks in dev) or the Dask future (finished futures are
  garbage-collected, and looking one up again creates a new "pending" future).
- **Restart the workers after changing `job_types/`** — they import the code
  once. In production, recreate the Dask cluster (§7).
- **Never code-split the frontend** (no `React.lazy`, no dynamic `import()`):
  chunk URLs hit the catch-all route and come back as HTML, which gives a blank
  page. ECharts must be imported from `echarts-for-react/esm/core`, not
  `lib/core`, or the box plots fail silently.
- **The handoff from FIMbench's Vite dev server (`:5173`) doesn't work.**
  FIMbench's dev proxy forwards only `/apps` and `/static`, not `/handoff`. Test
  the handoff by opening FIMbench through Tethys
  (`http://localhost:8000/apps/fimbench-gui/`), or add a `/handoff` proxy entry
  to FIMbench's `vite.config.ts`. Both apps must be running.
- **Handoff benchmark names** come from the `.tif` file name in
  `benchmark_url`, not from `benchmark_name`. FIMbench sends a site id there,
  which failed the benchmark naming check (BE37).
- **Huge rasters**: the pixel-budget guard rejects jobs over
  `FIMEVAL_MAX_EVAL_PIXELS`, and pre-clip keeps memory down. Don't remove either
  without re-reading `docs/specs/performance-story.md`.
- **`PROJ_NETWORK=OFF`** must stay set for web and workers, or the contingency
  map renders intermittently as a blank world map (BE47).
- **The docs-sync Action** can only open its PR if the repo setting "Allow GitHub
  Actions to create and approve pull requests" is on.
- **Shared local Tethys**: if other Tethys apps on your machine use encrypted
  settings, the portal config needs `django-fernet-encrypted-fields` and a
  `SALT_KEY` (§5).
- **Production cold start**: the first request after idle can take ~45 s or
  time out (KEDA scale-from-zero). It is not an app bug.

---

## 12. Appendix

### Glossary

| Term | Meaning |
|------|---------|
| FIM | Flood inundation map — a raster of wet/dry cells |
| Benchmark | The reference ("truth") FIM, e.g. satellite-observed. By convention its file name contains `BM` |
| Candidate | A modelled FIM being scored against the benchmark |
| Contingency map | Per-cell TP (both wet), FP (candidate only), FN (benchmark only), TN (both dry) |
| CSI / POD / FAR / F1 | Critical Success Index, Probability of Detection, False Alarm Ratio, F1 score — the headline agreement metrics |
| Evaluation method | Which area is scored: smallest extent, convex hull, intersection, AOI (user boundary shapefile), or bootstrap (resampled, gives distributions/box plots) |
| AOI | Area of interest — a user-supplied boundary shapefile |
| PWB / BF | Permanent water bodies / building footprints — optional layers in fimeval, not yet in the app |
| SDML | Surface Dynamics Modeling Lab, University of Alabama — fimeval's authors and the science owners |
| CIROH | Cooperative Institute for Research to Operations in Hydrology — the funding consortium and portal owner |
| KEDA | Kubernetes autoscaler that scales the app pods to zero when idle |

### API reference (all under `/apps/fimeval-gui/`; the site root in production)

| Method + path | Purpose |
|---------------|---------|
| `GET api/csrf` | Set the CSRF cookie (only unauthenticated endpoint) |
| `GET api/basemaps` | Basemap layer list for the map |
| `POST api/upload/presign` | Mint `upload_id` + presigned PUT URLs (can append to an existing upload) |
| `POST api/upload` | Legacy multipart upload (unused by the UI) |
| `POST api/jobs` / `GET api/jobs` | Submit a run / list my runs |
| `GET api/jobs/<id>` | Status (+ failure reason, inputs, run number) |
| `GET api/jobs/<id>/metrics` · `/bootstrap` · `/outputs` | Parsed metrics, box-plot stats, output listing |
| `GET api/jobs/<id>/download?file=<key>` · `/download-all` | One file (303 to presigned URL) / zip of all |
| `GET api/jobs/<id>/tiles.json` · `/tiles/{z}/{x}/{y}` | Contingency map tiles |
| `GET /handoff/fimeval-gui/run-evaluation/?benchmark_url=…&benchmark_name=…` | FIMbench handoff (§3) |

### S3 key layout (after `FIMEVAL_S3_KEY_PREFIX`)

```
uploads/<user_id>/<upload_id>/manifest.json, benchmark.tif, candidate_<n>.tif, boundary/…
outputs/<user_id>/<upload_id>/<run_id>/  fimeval outputs, EvaluationMetrics.csv,
                                         inputs.json, contingency.cog.tif,
                                         _RUNNING, then _SUCCESS or _FAILED
```

### First-week checklist for the new developer

- [ ] Get access: GitHub `Aquaveo/tethysapp-fimeval-gui` (write),
      `CIROH-UA/tethysportal-ciroh` (read), OpenProject project CIROH I, a CIROH
      portal login for the live app.
- [ ] Do the local setup (§5) and run one evaluation of each method.
- [ ] Run the four gates (§6) on `main` and confirm they pass.
- [ ] Find the §9 in-flight PRs and get them reviewed.
- [ ] Meet the project lead, DevOps contact and SDML lab contact (§2).
- [ ] Skim `backlog.md` and agree the next sprint (§10).
