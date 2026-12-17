# FIMeval Workspace UI Overhaul — Design

**Date:** 2026-08-11 · **Base branch:** `feat/map-ux` (top of the current stack; `main`
does not yet contain the #8/#9 frontend work — rebase onto `main` once the stack lands).

## Goal

Replace the pop-up-window run flow with a single-page **workspace**: a persistent
FIM-family shell (header, sidebar/nav, footer) around a **master–detail** view — a
pinned **Runs** list beside a **detail pane** — where creating a run is a guided
**wizard** and every past run is remembered, reviewable, re-runnable, and downloadable.

## Approach & architecture

Client-side routing (add `react-router-dom`, as FIMbench uses) turns today's
`Stepper`/`UploadStep`/`RunningStep`/`ResultsStep` state machine into addressable
views inside one shell. Layout: fixed **header** + **footer** (matching FIMbench's
branded chrome), a slim left **nav**, a persistent **Runs list** column, and a
**detail pane**. The detail pane shows one of: the New-Evaluation **wizard**, a run's
**results**, a **running** progress state, or an **error** state with Re-run.

The run flow itself is unchanged under the hood — presign → direct-to-MinIO upload →
`POST api/jobs` (which already carries the BE33 working-set guard + FE24 downsample
modal) → poll `GET api/jobs/{id}` → results. What changes is the *presentation*: no
`window.open`; everything renders in the detail pane, and a new **`GET api/jobs`**
endpoint lists the user's persisted jobs for the Runs column.

**Tech stack:** React + TypeScript (Vite), `react-router-dom` (new), existing ECharts
box-plots + MapLibre contingency map + `InputFiles`; Tethys/Django backend, per-user
`DaskJob` records (already persisted behind Tethys login).

## Confirmed design decisions

- **Layout:** master–detail (persistent Runs list + detail pane) with the New
  Evaluation as an embedded **3-step wizard** (Upload → Method → Run). No pop-ups.
- **After a run completes, auto-open it** in the detail pane; it appears at the top of
  the Runs list (Running → Complete).
- **Running/queued runs** show live progress in the detail pane and a status pill in
  the list (Queued / Running / Complete / Error).
- **Wizard step 3 ("Run")** stays a plain review; submission goes through the existing
  guard, so the FE24 too-large/downsample **Accept/Reject modal** surfaces there
  naturally when it fires.
- **Chrome uniformity:** adopt FIMbench's header/footer/theme structure (branded navy
  banner, partner-logo footer, cyan accent), titled "FIMeval".

## Global constraints

- Match FIMbench's shell: branded header (logo + "FIMeval" + tagline + Documentation
  link), footer (MapLibre/Esri attribution · CIROH·UA·SDML·BYU·Aquaveo logos · "© 2026
  SDML | CC BY 4.0"). Reuse FIMbench's color tokens (brand `#25C2DF`, ink `#152428`,
  etc.) adapted into FIMeval's theme.
- Theme-aware (light/dark) via CSS custom-property tokens.
- No change to evaluation behavior, the job/worker contract, or the S3 key layout.
- Re-run must not re-upload: it resubmits the existing `upload_id` + `method`.
- Backend endpoints stay per-user-isolated (`request.user`) and `login_required`.

## Components

### A. App shell + routing (`App.tsx`, new `AppShell.tsx`, router)
- Add `react-router-dom`. Routes: `/` (redirect to `/new` or last run), `/new`
  (wizard), `/runs/:jobId` (detail — results/running/error by status), `/docs`.
- `AppShell` renders header + nav + Runs list + `<Outlet/>` (detail pane) + footer in
  the fixed grid. The current `Stepper` top-level state machine is removed.

### B. FIM chrome (`Header.tsx`, `Footer.tsx`, theme tokens)
- Port FIMbench's `HeaderBar`/`Footer` structure and `theme.ts` tokens; swap copy to
  FIMeval + its tagline ("Evaluate candidate flood maps against benchmarks"). Assets
  (logo, partner logos) added under `public/`. Documentation link target TBD (link out
  or a `/docs` route stub).

### C. Runs list (`RunsList.tsx`) + **`GET api/jobs`** (backend)
- New backend: extend the `api/jobs` controller so **GET** returns the requesting
  user's jobs — `[{ job_id, method, status, created, upload_id, candidates? }]` —
  from the Tethys job manager filtered by `request.user` (POST still submits). Status
  mapping reuses the existing `_TETHYS_TO_STATUS`/marker logic.
- Frontend: a scrollable list of run cards (`#`, method, status pill, candidates,
  relative time). Selecting one routes to `/runs/:jobId`. In-progress rows poll for
  status; the selected/opened run highlights.

### D. New Evaluation wizard (`NewEvaluation.tsx`, reworking `UploadStep`)
- Three steps in the detail pane: **① Upload** (benchmark + candidate dropzones, AOI
  boundary when method=AOI), **② Method** (radio cards for the 5 methods), **③ Run**
  (review summary + "Run evaluation"). Back/Next; step state local.
- "Run evaluation" runs the existing presign → upload → `submitJob(upload_id, method)`
  path. The FE24 `SubmitTooLargeError` → the existing Accept/Reject modal. On success,
  route to `/runs/:jobId`; the new run appears at the top of the Runs list.
- Reuses the current upload/presign/putFile logic from `UploadStep`; the pop-up
  (`window.open`) is removed.

### E. Run detail (`RunDetail.tsx`, reusing existing result components)
- By job status: **running/queued** → progress + elapsed (today's `RunningStep`
  content); **error** → reason + **Re-run**; **complete** → the existing results
  (headline cards, `ContingencyMap`, `BootstrapBoxPlots`, metrics table, `InputFiles`)
  in the FE21 order (map first). Adds an **Export** section (F) and a **Re-run** button.

### F. Downloads (Export section)
- **Contingency map (GeoTIFF):** link to the existing output raster
  (`contingency.cog.tif` / `ContingencyMAP*.tif`) via the current `downloadUrl` — no
  new backend.
- **Box-plot (PNG):** client-side export from the ECharts instance. ECharts uses the
  SVG renderer here; export via the chart's `getDataURL` (canvas) or an SVG→canvas→PNG
  conversion. Only shown for bootstrap runs.
- Keep the existing **All results (.zip)** download.

### G. Re-run (`RunDetail` action → existing submit)
- Resubmit the run's `upload_id` + `method` via `submitJob` (inputs still in storage).
  Available on both the error state and completed runs. Produces a new job/row; routes
  to it. If the guard now fires, the FE24 modal handles it.

## Data flow

New view mounts → `GET api/jobs` fills the Runs list → user either opens a run
(`/runs/:jobId` → `GET api/jobs/{id}` → detail by status, polling while in-progress) or
clicks New (`/new` → wizard → presign/upload/submit → route to the new job). Re-run and
"run completed → auto-open" both funnel back into `/runs/:jobId`.

## Error handling

- `GET api/jobs` failure → Runs list shows a non-blocking "couldn't load runs" state;
  New Evaluation still works.
- Submit/guard errors surface inline in the wizard (reusing FE24's modal + existing
  error messaging).
- A run in `error` status shows its captured reason (BE27) + Re-run.
- Missing pieces degrade: no contingency COG → map panel hidden (existing behavior);
  no box-plot → no PNG export button.

## Testing

- **Backend (`test_api`, moto/Tethys):** `GET api/jobs` returns only the caller's jobs,
  correct shape/status, ownership (another user's jobs excluded); method-not-allowed
  and empty-list cases.
- **Frontend:** no unit harness (as before) → `tsc` + `lint` + `build` + a manual pass
  at `:8000`. Manual script: create a run through the wizard; watch it land in the list
  and auto-open; open a past run; re-run an errored run; download box-plot + contingency;
  toggle light/dark; confirm no pop-ups.

## Out of scope (explicit follow-ups)

- **Effort 3 — retention & persistence polish:** per-user run cap + expiring old
  inputs/outputs (ties into ticket BE26). The "sign in, see runs 2 days later" behavior
  largely *already works* via persisted per-user `DaskJob` records; this effort only
  adds the cap/cleanup. Deferred.
- **Tabs** layout (rejected in favor of sidebar/master-detail).
- New account/auth system (Tethys login already provides per-user identity).
- Documentation content (link out or stub for now).

## Ticket numbers

⚠ Per `reference_ticket_registry.md` / CLAUDE.md — do **not** invent numbers for these.
Get the next free BE/FE numbers from the tracker before writing the plan's tasks.
