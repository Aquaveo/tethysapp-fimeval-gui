# FIMeval Workspace UI Overhaul — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the pop-up run flow with a single-page workspace — FIM-family chrome, a persistent Runs list, a detail pane, and a guided New-Evaluation wizard — with re-run and downloads.

**Architecture:** Add `react-router-dom`. An `AppShell` renders header + nav + Runs list + `<Outlet/>` detail pane + footer. Routes: `/new` (wizard), `/runs/:jobId` (detail by status), `/docs`. A new `GET api/jobs` lists the user's persisted `DaskJob` records. The underlying presign→upload→submit→poll flow is unchanged; only its presentation moves out of `window.open`.

**Tech Stack:** React + TS (Vite), react-router-dom (new), existing ECharts box-plots + MapLibre `ContingencyMap` + `InputFiles`; Django/Tethys backend, per-user `DaskJob` records.

**Visual/structural source of truth:** the approved combo mockup at
`<scratchpad>/fimeval-shell-mockup-combo.html` (published artifact
`656c4f54-be67-43c2-94f1-db4154e1dafe`). Port its markup, CSS tokens, and layout
verbatim into the React components below; this plan specifies the React/data wiring.

## Global Constraints

- Base branch `feat/map-ux`; rebase onto `main` once #8/#9 land. Do **not** invent
  FIMEVAL-BE*/FE* ticket numbers — pull them from the tracker (see `reference_ticket_registry.md`).
- Match FIMbench chrome: branded navy header (logo + "FIMeval" + tagline "Evaluate
  candidate flood maps against benchmarks" + Documentation link) and footer
  (MapLibre/Esri attribution · CIROH·UA·SDML·BYU·Aquaveo · "© 2026 SDML | CC BY 4.0").
  Theme tokens ported from FIMbench (`brand #25C2DF`, `ink #152428`, …), light+dark.
- No change to evaluation behavior, the worker/job contract, or the S3 key layout.
- Re-run resubmits the stored `upload_id + method` — never re-uploads.
- All API endpoints stay `login_required` and per-user-isolated via `request.user`.
- After each task: `npx tsc -b`, `npm run lint`, `npm run build` all clean; backend tasks also run their targeted tests with `yes yes | tethys manage test <label>`.

## File Structure

- Backend: `tethysapp/fimeval_gui/controllers.py` — add GET handling to the `api/jobs` controller (`api_jobs`), plus a `_list_user_jobs()` helper. Test: `tethysapp/fimeval_gui/tests/test_api.py`.
- Frontend (new): `reactapp/src/AppShell.tsx`, `Header.tsx`, `Footer.tsx`, `theme.ts`, `RunsList.tsx`, `NewEvaluation.tsx`, `RunDetail.tsx`, `router.tsx`, matching `.css` files.
- Frontend (modified): `reactapp/src/App.tsx` (becomes the router root), `api.ts` (add `fetchJobs`, `Job` types, box-plot PNG helper), reuse `ContingencyMap.tsx`, `BootstrapBoxPlots.tsx`, `InputFiles.tsx`, `ResultsStep.tsx` internals.
- Frontend (removed at the end): `Stepper.tsx` and the pop-up/stepper machinery in `App.tsx`.

---

### Task 1: Backend `GET api/jobs` — list the user's runs

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py` (the `api_jobs_submit` controller at `api/jobs`)
- Test: `tethysapp/fimeval_gui/tests/test_api.py`

**Interfaces:**
- Produces: `GET api/jobs` → `{ "jobs": [{ job_id:int, method:str, status:str, created:str|null, upload_id:str, candidates:string[] }] }`, newest first, only `request.user`'s jobs. `status` uses the same vocabulary as `api_job_status` (submitted/queued/running/complete/error).

- [ ] **Step 1: Write the failing test**

```python
# in test_api.py, new class TestListJobsEndpoint(TethysTestCase)
# setUp mirrors TestStatusEndpoint: patch App, create user, force_login.
def test_get_jobs_lists_only_my_jobs_newest_first(self):
    from tethys_sdk.jobs import DaskJob
    mine_a = MagicMock(spec=DaskJob); mine_a.id=51; mine_a.user=self.user
    mine_a.extended_properties={'upload_id':'ua','user_id':str(self.user.id),'method':'bootstrap'}
    mine_a.creation_time=timezone.now(); mine_a._status='COM'
    mine_b = MagicMock(spec=DaskJob); mine_b.id=52; mine_b.user=self.user
    mine_b.extended_properties={'upload_id':'ub','user_id':str(self.user.id),'method':'AOI'}
    mine_b.creation_time=timezone.now(); mine_b._status='RUN'
    with patch('tethysapp.fimeval_gui.controllers.App') as MA:
        MA.get_job_manager.return_value.list_jobs.return_value = [mine_a, mine_b]
        resp = self.client.get('/apps/fimeval-gui/api/jobs/')
    self.assertEqual(resp.status_code, 200)
    jobs = json.loads(resp.content)['jobs']
    self.assertEqual([j['job_id'] for j in jobs], [52, 51])   # newest first
    self.assertEqual(jobs[1]['method'], 'bootstrap')
    self.assertEqual(jobs[0]['status'], 'running')
```

- [ ] **Step 2: Run it — expect FAIL** (`GET` currently returns 405).
  `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_api.TestListJobsEndpoint`

- [ ] **Step 3: Implement.** Rename the controller to `api_jobs` and branch on method; add `_list_user_jobs`. (Confirm the job manager's list API — Tethys exposes `get_job_manager().list_jobs(user=...)`; if the signature differs, filter the returned list by `job.user == request.user`.)

```python
@controller(url='api/jobs', login_required=True, name='api_jobs')
def api_jobs(request):
    if request.method == 'GET':
        return _list_user_jobs(request)
    if request.method == 'POST':
        return _submit_job(request)   # existing body, extracted unchanged
    return JsonResponse({'error': 'Method not allowed'}, status=405)


def _list_user_jobs(request):
    try:
        jobs = App.get_job_manager().list_jobs(user=request.user)
    except TypeError:
        jobs = [j for j in App.get_job_manager().list_jobs() if j.user == request.user]
    except Exception as exc:
        logger.error('list_jobs failed: %s', exc)
        return JsonResponse({'error': 'could not list jobs'}, status=503)
    out = []
    for j in jobs:
        props = j.extended_properties or {}
        status = _TETHYS_TO_STATUS.get(getattr(j, '_status', None), 'submitted')
        out.append({
            'job_id': j.id, 'method': props.get('method'),
            'status': status,
            'created': j.creation_time.isoformat() if getattr(j, 'creation_time', None) else None,
            'upload_id': props.get('upload_id'),
        })
    out.sort(key=lambda r: r['job_id'], reverse=True)
    return JsonResponse({'jobs': out})
```

- [ ] **Step 4: Run tests — expect PASS.** Also re-run `TestSubmitEndpoint` (POST path unchanged).
- [ ] **Step 5: Commit** (`git add .`; exclude the stray PDF). Ticket: _tracker # TBD_.

---

### Task 2: Frontend data layer — `fetchJobs()` + types

**Files:** Modify `reactapp/src/api.ts`

**Interfaces:**
- Produces: `interface Job { job_id:number; method:string|null; status:JobStatus['status']; created:string|null; upload_id:string; }` and `fetchJobs(): Promise<Job[]>`.

- [ ] **Step 1:** Add the type + fetcher (pattern matches existing `fetchTileJson`):

```ts
export interface Job {
  job_id: number;
  method: string | null;
  status: JobStatus['status'];
  created: string | null;
  upload_id: string;
}
export async function fetchJobs(): Promise<Job[]> {
  const r = await fetch(`${API_BASE}/jobs/`, { credentials: 'same-origin' });
  if (!r.ok) return parseError(r);
  return (await r.json()).jobs as Job[];
}
```

- [ ] **Step 2:** `npx tsc -b` clean. **Step 3: Commit.**

---

### Task 3: FIM chrome — theme tokens, `Header`, `Footer`

**Files:** Create `reactapp/src/theme.ts`, `Header.tsx`, `Footer.tsx`, `chrome.css`. Add partner/logo assets under `tethysapp/fimeval_gui/public/frontend/images/` (or reuse FIMbench's — copy the PNGs in).

**Interfaces:** Produces `<Header/>` and `<Footer/>` default exports; `theme.ts` exports the CSS-variable token set used app-wide.

- [ ] **Step 1:** Port FIMbench's `theme.ts` tokens and the header/footer markup + CSS from the **combo mockup** (`.header`, `.footer`, `.brand*`, `.doc-pill`, `.footer .logos`, token `:root`/dark blocks). Swap copy to "FIMeval" + tagline; Documentation link target = _tracker decision (link out vs `/docs` stub)_.
- [ ] **Step 2:** `tsc` + `lint` + `build` clean; visually confirm header/footer render in light+dark. **Step 3: Commit.**

---

### Task 4: Router + `AppShell` layout

**Files:** Create `reactapp/src/router.tsx`, `AppShell.tsx`, `AppShell.css`. Modify `App.tsx` (mount the router) and `main.tsx` if needed. Add `react-router-dom` to `package.json`.

**Interfaces:**
- Consumes: `<Header/>`, `<Footer/>` (Task 3).
- Produces: `AppShell` renders the fixed grid (header / body[nav + `<RunsList/>` slot + `<Outlet/>`] / footer). Routes: `/` → redirect `/new`; `/new`; `/runs/:jobId`; `/docs`. `RunsList` and detail components are filled in Tasks 5–7 (stub them now so the shell builds).

- [ ] **Step 1:** `npm i react-router-dom`. Build the router with the shell as the layout route and child routes; port the `.body/.nav/.runlist/.detail` structure and CSS from the combo mockup into `AppShell.css`. Nav items: **＋ New Evaluation** (→`/new`), **Runs**, **Documentation**.
- [ ] **Step 2:** Replace `App.tsx`'s stepper machine with `<RouterProvider/>`. Keep `ensureCsrf()` on load. Temporary stubs for `RunsList`/`NewEvaluation`/`RunDetail` so it compiles.
- [ ] **Step 3:** `tsc`/`lint`/`build` clean; app renders the shell with empty panes. **Step 4: Commit.**

---

### Task 5: `RunsList` (persistent list column)

**Files:** Create `reactapp/src/RunsList.tsx`, `RunsList.css`. Rendered by `AppShell` in the runlist column.

**Interfaces:** Consumes `fetchJobs` (Task 2), `useNavigate`/`useParams` (router). Highlights the `:jobId` in the route; polls while any job is queued/running.

- [ ] **Step 1:** Fetch jobs on mount; render run cards (port `.run-item` markup/CSS from the mockup: `#id`, method, status pill, candidates/relative-time, click → `navigate('/runs/'+id)`). Selected = matches route `:jobId`. Poll `fetchJobs` every 3 s while any row is queued/running; stop otherwise. Non-blocking error state if the fetch fails.
- [ ] **Step 2:** `tsc`/`lint`/`build`; manual: list shows seeded jobs, selection highlights, clicking routes. **Step 3: Commit.**

---

### Task 6: New Evaluation wizard

**Files:** Create `reactapp/src/NewEvaluation.tsx`, `NewEvaluation.css`. Reuse the presign/upload/submit logic and the FE24 modal currently in `UploadStep.tsx` (extract shared helpers rather than duplicate).

**Interfaces:** Route `/new`. On success, `navigate('/runs/'+job_id)`. Consumes `presignUpload`, `putFile`, `submitJob`, `SubmitTooLargeError` (all existing in `api.ts`).

- [ ] **Step 1:** Build the 3-step wizard (port `.stepper`, `.step-body`, `.method-list`, `.review-row`, `.wizard-nav` from the mockup): ① Upload (benchmark + candidate dropzones via existing `Dropzone`; AOI boundary when method=AOI), ② Method (radio cards, 5 methods), ③ Review + **Run evaluation**.
- [ ] **Step 2:** Wire "Run evaluation" to the existing flow: `presignUpload` → `putFile` (progress) → `submitJob(upload_id, method)`; on `SubmitTooLargeError` show the existing Accept/Reject modal (Accept → `submitJob(…, true)`); on success `navigate('/runs/'+job_id)`. **Remove `window.open`** — no pop-up.
- [ ] **Step 3:** `tsc`/`lint`/`build`; manual: complete a run end-to-end, land on its detail. **Step 4: Commit.**

---

### Task 7: `RunDetail` (status-driven detail pane)

**Files:** Create `reactapp/src/RunDetail.tsx`, `RunDetail.css`. Reuse `ContingencyMap`, `BootstrapBoxPlots`, `InputFiles`, and the results markup from `ResultsStep.tsx` (extract a `ResultsView` if cleaner).

**Interfaces:** Route `/runs/:jobId`. Polls `getJobStatus(jobId)`; renders by status — **queued/running** → progress + elapsed (today's `RunningStep` content); **error** → reason (BE27) + Re-run (Task 8); **complete** → results in FE21 order (map first, then box-plot/metrics), `InputFiles`, headline cards, metrics table, then Export (Task 8).

- [ ] **Step 1:** Implement the status switch + poll; mount the reused result components. Auto-open behavior is inherent (routing to `/runs/:id` after submit). **Step 2:** `tsc`/`lint`/`build`; manual across a complete, a running, and an errored job. **Step 3: Commit.**

---

### Task 8: Re-run + Export

**Files:** Modify `RunDetail.tsx`; add a box-plot PNG helper to `api.ts` or a `chartExport.ts`.

**Interfaces:** Re-run → `submitJob(upload_id, method)` (from the job's status payload) → `navigate` to the new job. Export: contingency GeoTIFF via existing `downloadUrl`; box-plot PNG from the ECharts instance; existing all-results zip.

- [ ] **Step 1: Re-run.** Button on error + completed states → `submitJob(upload_id, method)`, then `navigate('/runs/'+new_id)`; guard/modal reused. Test manually with the errored seed job.
- [ ] **Step 2: Export.** Port the `.detail-actions` Export row. Contingency = link to the output GeoTIFF (`downloadUrl`). Box-plot PNG: hold a ref to the ECharts instance in `BootstrapBoxPlots` (expose via callback/ref) and export:

```ts
// getEchartsInstance() from echarts-for-react; SVG renderer -> render to canvas for PNG
export function downloadChartPng(inst: echarts.ECharts, name: string) {
  const url = inst.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: '#fff' });
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
}
```

  (If the SVG renderer's `getDataURL` doesn't yield PNG in this ECharts build, fall back to serializing the SVG and drawing it onto a `<canvas>` before `toDataURL('image/png')`.)
- [ ] **Step 3:** `tsc`/`lint`/`build`; manual: re-run an errored job; download box-plot PNG + contingency GeoTIFF. **Step 4: Commit.**

---

### Task 9: Remove the old flow + polish

**Files:** Delete `Stepper.tsx`; remove the stepper/pop-up machinery and now-dead code from `App.tsx`/`UploadStep.tsx` (keep any helpers moved into the wizard). Responsive + a11y pass.

- [ ] **Step 1:** Delete dead code; ensure no `window.open` remains. **Step 2:** Responsive check (nav/runlist collapse), keyboard focus states, light/dark. **Step 3:** Full `tsc`/`lint`/`build`; run the manual script from the spec's Testing section. **Step 4: Commit.**

## Self-Review

- **Spec coverage:** shell+routing (T4), chrome (T3), Runs list + `GET api/jobs` (T1/T2/T5), wizard (T6), run detail (T7), re-run + downloads (T8), cleanup (T9), out-of-scope retention untouched. ✓
- **Type consistency:** `Job.status` reuses `JobStatus['status']`; `_TETHYS_TO_STATUS` reused server-side; `fetchJobs` shape matches the endpoint. ✓
- **Placeholders:** two deliberate open decisions flagged for the tracker/user — Documentation link target and the box-plot PNG export fallback; both have a concrete default. Ticket numbers intentionally deferred to the tracker per the numbering rule.

## Execution Handoff

Recommended: **subagent-driven-development** — dispatch Task 1 first (backend, isolated), then 2→9 in order (each builds on the prior shell). Start each frontend task by pointing the implementer at the combo mockup file as the visual source of truth.
