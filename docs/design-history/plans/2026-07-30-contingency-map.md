# FIMEVAL-FE15 Contingency Map Viewer — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show a run's contingency raster (TP/FP/FN/TN) on an interactive MapLibre map in the results view, with a legend and pan/zoom.

**Architecture:** The worker writes the contingency raster as a COG to the job outputs; two Django endpoints serve a TileJSON + rio-tiler-rendered PNG tiles from it; a MapLibre panel in `ResultsStep` renders those tiles over an ESRI basemap. The map is additive — if there's no COG, it hides and the rest of results is unaffected.

**Tech Stack:** Python/Django (Tethys 4), rasterio + rio-tiler (backend), React/TypeScript + maplibre-gl (frontend), MinIO/S3, moto (tests).

## Global Constraints

- **Scope: MVP only.** No layer toggles, no basemap switcher, no zoom-to-extent control — those are stacked follow-ups (spec scopes B/C).
- **Contingency class codes (fimeval):** `0`=nodata/outside, `1`=TN, `2`=FP, `3`=FN, `4`=TP, `5`=permanent water.
- **Colormap (RGBA):** `{0:(0,0,0,0), 1:(210,210,210,140), 2:(214,39,40,220), 3:(255,140,0,220), 4:(31,119,180,220), 5:(20,40,80,220)}`.
- **COG key:** `outputs/<user_id>/<upload_id>/contingency.cog.tif`.
- **Deps:** `rio-tiler` (backend, already installed — pin it), `maplibre-gl` (frontend). COG write uses rasterio `driver='COG'` — no extra dep.
- **TDD**, frequent commits. Tests run with `yes yes | tethys manage test <label>` (Tethys leaves a stale test DB on interrupt; `yes yes` answers the delete prompt). Run TARGETED test labels, not whole classes (`TestStatusEndpoint` is slow in this env).
- **Branch:** `feat/contingency-map` (stacked on PR #7). Frontend built bundle (`public/frontend/`) is gitignored — never commit it.

---

## File Structure

- `tethysapp/fimeval_gui/job_types/evaluate_fim.py` — **modify**: write `contingency.cog.tif` after outputs upload.
- `tethysapp/fimeval_gui/controllers.py` — **modify**: `CONTINGENCY_COLORMAP`, `_contingency_cog_src`, `api_job_tilejson`, `api_job_tile`.
- `tethysapp/fimeval_gui/tests/test_job_types.py` — **modify**: COG-written test.
- `tethysapp/fimeval_gui/tests/test_api.py` — **modify**: tilejson + tile endpoint tests.
- `reactapp/src/api.ts` — **modify**: `TileJson` type + `fetchTileJson`.
- `reactapp/src/ContingencyMap.tsx` — **create**: MapLibre panel + legend.
- `reactapp/src/ContingencyMap.css` — **create**: styles.
- `reactapp/src/ResultsStep.tsx` — **modify**: mount the panel.
- `install.yml`, `pyproject.toml` — **modify**: pin `rio-tiler`.
- `reactapp/package.json` — **modify**: add `maplibre-gl`.

---

## Task 1: Pin the `rio-tiler` dependency

**Files:**
- Modify: `install.yml`, `pyproject.toml`

- [ ] **Step 1: Confirm it's importable** (already installed in this env)

Run: `python -c "from rio_tiler.io import Reader; import rio_tiler; print(rio_tiler.__version__)"`
Expected: prints `9.0.4` (or similar), no error.

- [ ] **Step 2: Pin it in `pyproject.toml`**

Add `"rio-tiler"` to the `dependencies` list (alongside `boto3`, `dask[distributed]`, etc.).

- [ ] **Step 3: Pin it in `install.yml`**

Add `- rio-tiler` under the pip dependencies section (where `moto[s3]` / `dask[distributed]` are listed).

- [ ] **Step 4: Commit**

```bash
git add pyproject.toml install.yml
git commit -m "FE15: pin rio-tiler dependency"
```

---

## Task 2: Worker writes `contingency.cog.tif`

**Files:**
- Modify: `tethysapp/fimeval_gui/job_types/evaluate_fim.py`
- Test: `tethysapp/fimeval_gui/tests/test_job_types.py`

**Interfaces:**
- Produces: `contingency.cog.tif` at `outputs/<user_id>/<upload_id>/` (a COG copy of fimeval's `ContingencyMAP_*.tif`), consumed by Tasks 3–4 via `_contingency_cog_src`.

- [ ] **Step 1: Write the failing test** (add to `TestRunEvaluateFIMTask` in `test_job_types.py`)

```python
    @mock_aws
    @patch('fimeval.EvaluateFIM')
    def test_writes_contingency_cog(self, mock_eval):
        s3 = boto3.client('s3', region_name='us-east-1')
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/benchmark.tif', Body=b'b')
        s3.put_object(Bucket=BUCKET, Key='uploads/1/abc/candidate_0.tif', Body=b'c')

        def fake_eval(main_dir, method, output_dir, **kwargs):
            import numpy as np, rasterio
            from rasterio.transform import from_origin
            cmap_dir = os.path.join(output_dir, 'case_study', method, 'ContingencyMaps')
            os.makedirs(cmap_dir, exist_ok=True)
            with rasterio.open(
                os.path.join(cmap_dir, 'ContingencyMAP_candidate_0.tif'), 'w',
                driver='GTiff', height=32, width=32, count=1, dtype='uint8',
                crs='EPSG:5070', transform=from_origin(1000, 2000, 10, 10),
            ) as ds:
                ds.write(np.full((32, 32), 4, dtype='uint8'), 1)  # all-TP
            _emit_success_outputs(output_dir)

        mock_eval.side_effect = fake_eval

        from tethysapp.fimeval_gui.job_types.evaluate_fim import run_evaluate_fim_task
        run_evaluate_fim_task('abc', '1', 'smallest_extent', S3_CONFIG)

        # A COG copy is uploaded and is a readable geospatial raster.
        import tempfile, rasterio
        with tempfile.NamedTemporaryFile(suffix='.tif') as tmp:
            s3.download_file(BUCKET, 'outputs/1/abc/contingency.cog.tif', tmp.name)
            with rasterio.open(tmp.name) as ds:
                self.assertEqual((ds.width, ds.height), (32, 32))
                self.assertEqual(str(ds.crs), 'EPSG:5070')
```

- [ ] **Step 2: Run it to verify it fails**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_job_types.TestRunEvaluateFIMTask.test_writes_contingency_cog`
Expected: FAIL — `NoSuchKey` (contingency.cog.tif not uploaded).

- [ ] **Step 3: Add the helper** (module level in `evaluate_fim.py`, near `_clip_candidates_to_benchmark`)

```python
def _write_contingency_cog(output_dir, client, bucket, output_prefix):
    """Find fimeval's ContingencyMAP raster and upload a COG copy for tiling
    (FE15). Best-effort — never fatal to the run."""
    import glob
    import rasterio
    from rasterio.shutil import copy as rio_copy
    try:
        matches = glob.glob(
            os.path.join(output_dir, '**', 'ContingencyMAP*.tif'), recursive=True
        )
        if not matches:
            return
        cog_path = os.path.join(os.path.dirname(output_dir), 'contingency.cog.tif')
        rio_copy(matches[0], cog_path, driver='COG')
        client.upload_file(cog_path, bucket, output_prefix + 'contingency.cog.tif')
    except Exception as exc:  # noqa: BLE001 — map is additive
        print(f'FE15: contingency COG write skipped: {exc}')
```

- [ ] **Step 4: Call it after the outputs upload loop** in `run_evaluate_fim_task`

Immediately AFTER the `for root, _, files in os.walk(output_dir):` upload loop and BEFORE the `succeeded = 'EvaluationMetrics.csv' in produced` line, insert:

```python
        # Contingency map (FE15): upload a COG copy for the tile endpoints.
        _write_contingency_cog(output_dir, client, bucket, output_prefix)
```

- [ ] **Step 5: Run it to verify it passes**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_job_types.TestRunEvaluateFIMTask.test_writes_contingency_cog`
Expected: PASS.

- [ ] **Step 6: Run the full worker suite (no regressions)**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_job_types`
Expected: PASS (all).

- [ ] **Step 7: Commit**

```bash
git add tethysapp/fimeval_gui/job_types/evaluate_fim.py tethysapp/fimeval_gui/tests/test_job_types.py
git commit -m "FE15: worker writes contingency.cog.tif COG for tiling"
```

---

## Task 3: Colormap + `tiles.json` endpoint

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py`
- Test: `tethysapp/fimeval_gui/tests/test_api.py`

**Interfaces:**
- Produces: `CONTINGENCY_COLORMAP` (dict) and `_contingency_cog_src(user_id, upload_id) -> str` (rio-tiler source path), both consumed by Task 4; `GET api/jobs/{id}/tiles.json` consumed by the frontend (Task 5).

- [ ] **Step 1: Write the failing test** (new `TestTileJsonEndpoint` class in `test_api.py`)

```python
class TestTileJsonEndpoint(TethysTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_test_user(username='tj', password='pw', email='t@b.com')
        self.other = self.create_test_user(username='tj2', password='pw', email='t2@b.com')
        self.client = self.get_test_client()
        self.client.force_login(self.user)

    def _make_job(self, user=None):
        from tethys_sdk.jobs import DaskJob
        job = MagicMock(spec=DaskJob)
        job.id = 77
        job.user = user if user is not None else self.user
        job.extended_properties = {'upload_id': 'uid1', 'user_id': '1'}
        return job

    def _local_cog(self):
        """Write a tiny EPSG:5070 COG to a temp file; return its path."""
        import tempfile, numpy as np, rasterio
        from rasterio.transform import from_origin
        from rasterio.shutil import copy as rio_copy
        raw = tempfile.NamedTemporaryFile(suffix='.tif', delete=False).name
        with rasterio.open(
            raw, 'w', driver='GTiff', height=64, width=64, count=1, dtype='uint8',
            crs='EPSG:5070', transform=from_origin(1_600_000, 1_530_000, 10, 10),
        ) as ds:
            ds.write(np.full((64, 64), 4, dtype='uint8'), 1)
        cog = tempfile.NamedTemporaryFile(suffix='.tif', delete=False).name
        rio_copy(raw, cog, driver='COG')
        return cog

    def _get(self, job_id):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/tiles.json')

    def test_tilejson_returns_bounds_and_template(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(len(body['bounds']), 4)
        self.assertTrue(body['tiles'][0].endswith('/tiles/{z}/{x}/{y}.png'))
        self.assertIn('minzoom', body)

    def test_tilejson_404_when_no_cog(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src',
                   return_value='/nonexistent/x.tif'):
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 404)

    def test_tilejson_403_for_other_users_job(self):
        job = self._make_job(user=self.other)
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ:
            MockDJ.objects.get.return_value = job
            response = self._get(77)
        self.assertEqual(response.status_code, 403)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint`
Expected: FAIL — `_contingency_cog_src` / endpoint don't exist (AttributeError / 404 route).

- [ ] **Step 3: Add the colormap + source helper** (module level in `controllers.py`, near `JOB_MARKERS`)

```python
# Contingency raster class -> RGBA (fimeval: 1=TN 2=FP 3=FN 4=TP; 0=nodata; 5=water).
CONTINGENCY_COLORMAP = {
    0: (0, 0, 0, 0),
    1: (210, 210, 210, 140),
    2: (214, 39, 40, 220),
    3: (255, 140, 0, 220),
    4: (31, 119, 180, 220),
    5: (20, 40, 80, 220),
}


def _contingency_cog_src(user_id, upload_id):
    """rio-tiler source for a job's contingency COG. Production reads it from S3
    via GDAL /vsis3 with the app's S3 credentials in the environment."""
    import os as _os
    _os.environ.setdefault('AWS_ACCESS_KEY_ID', App.get_custom_setting('minio_access_key') or '')
    _os.environ.setdefault('AWS_SECRET_ACCESS_KEY', App.get_custom_setting('minio_secret_key') or '')
    endpoint = App.get_custom_setting('minio_endpoint_url')
    if endpoint:
        _os.environ['AWS_S3_ENDPOINT'] = endpoint.replace('http://', '').replace('https://', '')
        _os.environ['AWS_HTTPS'] = 'YES' if endpoint.startswith('https') else 'NO'
        _os.environ['AWS_VIRTUAL_HOSTING'] = 'FALSE'
    bucket = App.get_custom_setting('s3_bucket')
    return f'/vsis3/{bucket}/outputs/{user_id}/{upload_id}/contingency.cog.tif'
```

- [ ] **Step 4: Add the `tiles.json` controller** (in `controllers.py`, near `api_job_status`)

```python
@controller(url='api/jobs/{job_id}/tiles.json', login_required=True, name='api_job_tilejson')
def api_job_tilejson(request, job_id):
    """GET: TileJSON for the job's contingency map (bounds + tile URL template).
    404 when the job has no contingency COG."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    job, err = _get_owned_job(request, job_id)
    if err:
        return err
    props = job.extended_properties or {}
    src = _contingency_cog_src(props.get('user_id'), props.get('upload_id'))
    from rio_tiler.io import Reader
    try:
        with Reader(src) as cog:
            bounds = list(cog.geographic_bounds)
            minzoom, maxzoom = cog.minzoom, cog.maxzoom
    except Exception as exc:
        logger.info('No contingency tilejson for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'no contingency map'}, status=404)
    base = request.build_absolute_uri(f'/apps/fimeval-gui/api/jobs/{job_id}/tiles/')
    return JsonResponse({
        'tilejson': '2.2.0',
        'tiles': [base + '{z}/{x}/{y}.png'],
        'bounds': bounds,
        'minzoom': minzoom,
        'maxzoom': maxzoom,
    })
```

- [ ] **Step 5: Run it to verify it passes**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint`
Expected: PASS (3 tests).

- [ ] **Step 6: Commit**

```bash
git add tethysapp/fimeval_gui/controllers.py tethysapp/fimeval_gui/tests/test_api.py
git commit -m "FE15: contingency colormap + tiles.json endpoint"
```

---

## Task 4: Tile PNG endpoint

**Files:**
- Modify: `tethysapp/fimeval_gui/controllers.py`
- Test: `tethysapp/fimeval_gui/tests/test_api.py`

**Interfaces:**
- Consumes: `CONTINGENCY_COLORMAP`, `_contingency_cog_src` (Task 3).
- Produces: `GET api/jobs/{id}/tiles/{z}/{x}/{y}.png` consumed by the frontend (Task 5).

- [ ] **Step 1: Write the failing test** (add to `TestTileJsonEndpoint` or a new `TestTileEndpoint`; reuses `_local_cog`/`_make_job` — repeat them if in a new class)

```python
    def _get_tile(self, job_id, z, x, y):
        return self.client.get(f'/apps/fimeval-gui/api/jobs/{job_id}/tiles/{z}/{x}/{y}.png')

    def test_tile_in_bounds_returns_png(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 0, 0, 0)  # z0 world tile always intersects
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content[:8] == b'\x89PNG\r\n\x1a\n')

    def test_tile_out_of_bounds_returns_204(self):
        job = self._make_job()
        cog = self._local_cog()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src', return_value=cog):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 12, 0, 0)  # far from CONUS
        self.assertEqual(response.status_code, 204)

    def test_tile_404_when_no_cog(self):
        job = self._make_job()
        with patch('tethysapp.fimeval_gui.controllers.DaskJob') as MockDJ, \
             patch('tethysapp.fimeval_gui.controllers._contingency_cog_src',
                   return_value='/nonexistent/x.tif'):
            MockDJ.objects.get.return_value = job
            response = self._get_tile(77, 0, 0, 0)
        self.assertEqual(response.status_code, 404)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint.test_tile_in_bounds_returns_png`
Expected: FAIL — no tile route (404 from Django, not our 200).

- [ ] **Step 3: Add `HttpResponse` import if missing, then the tile controller**

Ensure `from django.http import ... HttpResponse` is imported (add `HttpResponse` to the existing `django.http` import line). Then add near `api_job_tilejson`:

```python
@controller(url='api/jobs/{job_id}/tiles/{z}/{x}/{tile}', login_required=True, name='api_job_tile')
def api_job_tile(request, job_id, z, x, tile):
    """GET: a rio-tiler-rendered PNG tile of the job's contingency map.
    204 outside the raster's bounds; 404 when there's no COG."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    job, err = _get_owned_job(request, job_id)
    if err:
        return err
    try:
        z, x, y = int(z), int(x), int(str(tile).split('.')[0])
    except (TypeError, ValueError):
        return HttpResponse(status=400)
    props = job.extended_properties or {}
    src = _contingency_cog_src(props.get('user_id'), props.get('upload_id'))
    from rio_tiler.io import Reader
    from rio_tiler.errors import TileOutsideBounds
    try:
        with Reader(src) as cog:
            img = cog.tile(x, y, z)
        png = img.render(img_format='PNG', colormap=CONTINGENCY_COLORMAP)
        return HttpResponse(png, content_type='image/png')
    except TileOutsideBounds:
        return HttpResponse(status=204)
    except Exception as exc:
        logger.warning('Tile render failed for job %s (%s/%s/%s): %s', job_id, z, x, y, exc)
        return HttpResponse(status=404)
```

- [ ] **Step 4: Run it to verify it passes**

Run: `yes yes | tethys manage test tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint.test_tile_in_bounds_returns_png tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint.test_tile_out_of_bounds_returns_204 tethysapp.fimeval_gui.tests.test_api.TestTileJsonEndpoint.test_tile_404_when_no_cog`
Expected: PASS (3).

- [ ] **Step 5: Commit**

```bash
git add tethysapp/fimeval_gui/controllers.py tethysapp/fimeval_gui/tests/test_api.py
git commit -m "FE15: contingency tile PNG endpoint (rio-tiler)"
```

---

## Task 5: Frontend — MapLibre contingency panel

**Files:**
- Modify: `reactapp/package.json` (add `maplibre-gl`)
- Modify: `reactapp/src/api.ts`
- Create: `reactapp/src/ContingencyMap.tsx`
- Create: `reactapp/src/ContingencyMap.css`
- Modify: `reactapp/src/ResultsStep.tsx`

No React unit-test harness — verify via `tsc`/`lint`/`build`.

- [ ] **Step 1: Add the dependency**

Run: `cd reactapp && npm install maplibre-gl`
Expected: `maplibre-gl` added to `package.json` dependencies; `node_modules` updated.

- [ ] **Step 2: Add the TileJSON type + fetch helper to `api.ts`**

```typescript
export interface TileJson {
  tilejson: string;
  tiles: string[];
  bounds: [number, number, number, number];
  minzoom: number;
  maxzoom: number;
}

export async function fetchTileJson(jobId: number): Promise<TileJson> {
  const response = await fetch(`${API_BASE}/jobs/${jobId}/tiles.json`, {
    credentials: 'same-origin',
  });
  if (!response.ok) throw new Error(`no tilejson (HTTP ${response.status})`);
  return response.json();
}
```

- [ ] **Step 3: Create `reactapp/src/ContingencyMap.tsx`**

```tsx
import { useEffect, useRef, useState } from 'react';
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { fetchTileJson, type TileJson } from './api';
import './ContingencyMap.css';

const ESRI_IMAGERY =
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';

const LEGEND = [
  { color: 'rgb(31,119,180)', label: 'TP — correct flood' },
  { color: 'rgb(214,39,40)', label: 'FP — over-prediction' },
  { color: 'rgb(255,140,0)', label: 'FN — missed flood' },
  { color: 'rgb(210,210,210)', label: 'TN — correct dry' },
  { color: 'rgb(20,40,80)', label: 'Permanent water' },
];

export default function ContingencyMap({ jobId }: { jobId: number }) {
  const container = useRef<HTMLDivElement | null>(null);
  const [tj, setTj] = useState<TileJson | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchTileJson(jobId)
      .then((t) => !cancelled && setTj(t))
      .catch(() => !cancelled && setUnavailable(true));
    return () => {
      cancelled = true;
    };
  }, [jobId]);

  useEffect(() => {
    if (!tj || !container.current) return;
    const map = new maplibregl.Map({
      container: container.current,
      style: {
        version: 8,
        sources: {
          basemap: {
            type: 'raster', tiles: [ESRI_IMAGERY], tileSize: 256, attribution: 'Esri',
          },
          contingency: {
            type: 'raster', tiles: tj.tiles, tileSize: 256,
            bounds: tj.bounds, minzoom: tj.minzoom, maxzoom: tj.maxzoom,
          },
        },
        layers: [
          { id: 'basemap', type: 'raster', source: 'basemap' },
          { id: 'contingency', type: 'raster', source: 'contingency' },
        ],
      },
      bounds: tj.bounds,
      fitBoundsOptions: { padding: 24 },
    });
    map.addControl(new maplibregl.NavigationControl(), 'top-right');
    return () => map.remove();
  }, [tj]);

  if (unavailable) return null;

  return (
    <div className="contingency-map">
      <div className="results-panel-title">Contingency Map</div>
      <div ref={container} className="contingency-map-canvas" />
      <ul className="contingency-legend">
        {LEGEND.map((l) => (
          <li key={l.label}>
            <span className="contingency-swatch" style={{ background: l.color }} />
            {l.label}
          </li>
        ))}
      </ul>
    </div>
  );
}
```

- [ ] **Step 4: Create `reactapp/src/ContingencyMap.css`**

```css
.contingency-map {
  margin-top: 1.5rem;
}
.contingency-map-canvas {
  width: 100%;
  height: 420px;
  border-radius: 8px;
  overflow: hidden;
}
.contingency-legend {
  list-style: none;
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1.25rem;
  margin: 0.6rem 0 0;
  padding: 0;
  font-size: 0.85rem;
}
.contingency-legend li {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}
.contingency-swatch {
  display: inline-block;
  width: 0.9rem;
  height: 0.9rem;
  border-radius: 2px;
  border: 1px solid rgba(0, 0, 0, 0.2);
}
```

- [ ] **Step 5: Mount it in `ResultsStep.tsx`**

Add the import at the top with the other imports:

```tsx
import ContingencyMap from './ContingencyMap';
```

Then render it inside the results view, right AFTER the bootstrap box-plots block (the `{bootstrap && bootstrap.candidates.length > 0 && ( … )}` block) and before the downloads/outputs section:

```tsx
      <ContingencyMap jobId={jobId} />
```

- [ ] **Step 6: Type-check, lint, build**

Run: `cd reactapp && npx tsc -b && npm run lint && npm run build`
Expected: `tsc` clean, no lint errors, build succeeds.

- [ ] **Step 7: Commit**

```bash
git add reactapp/src/ContingencyMap.tsx reactapp/src/ContingencyMap.css reactapp/src/ResultsStep.tsx reactapp/src/api.ts reactapp/package.json reactapp/package-lock.json
git commit -m "FE15: MapLibre contingency map panel in results"
```

---

## Manual verification (after Task 5)

1. Start scheduler + worker + Tethys; run one evaluation (e.g. intersection).
2. Open its results pop-up → a "Contingency Map" panel shows the TP/FP/FN/TN overlay on the ESRI basemap, fit to the eval extent, with the legend; pan/zoom works.
3. A run whose COG is absent (or an older run) shows **no** map panel — the rest of results is unaffected.

## Self-review notes

- **Spec coverage:** worker COG (Task 2), colormap + tiles.json (Task 3), tile PNG + 204/404 (Task 4), MapLibre panel + legend + basemap + graceful hide (Task 5), deps (Tasks 1 & 5), tests via local COG to avoid GDAL-over-moto (Tasks 3–4). All spec sections mapped.
- **Placeholder scan:** none — every step has concrete code/commands.
- **Type consistency:** `_contingency_cog_src(user_id, upload_id)`, `CONTINGENCY_COLORMAP`, `TileJson`, `fetchTileJson`, `ContingencyMap` used identically across tasks.
- **Deferred to B/C:** layer toggles, basemap switcher, zoom-to-extent, palette polish.
