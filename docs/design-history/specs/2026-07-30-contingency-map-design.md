# FIMEVAL-FE15 — Interactive Contingency Map Viewer (Design)

**Date:** 2026-07-30 · **Branch:** `feat/contingency-map` (stacked on PR #7)
**Scope of this spec:** MVP only (scope "A"). Layer toggles, basemap switcher, and
zoom-to-extent polish (scopes "B"/"C") are explicit follow-ups, stacked later.

## Goal

Let a user *see* a run's contingency result on an interactive map in the results
view — the TP/FP/FN/TN raster over a basemap, with a legend and pan/zoom — instead
of only reading metric numbers. This is the core "explore results visually" value
(roadmap "Version A").

## Approach

Server-side raster tiles. fimeval already produces the contingency raster per run;
the worker writes a **COG** copy, a Django endpoint serves **rio-tiler**-rendered
Web-Mercator PNG tiles from it, and the frontend shows them on a **MapLibre GL**
map. Chosen over a single pre-rendered PNG overlay (doesn't scale past a small
extent) and client-side COG rendering (heavier frontend, MapLibre isn't native to
GeoTIFF).

## Architecture & data flow

1. **Worker** (`job_types/evaluate_fim.py`): after the evaluation, locate fimeval's
   `ContingencyMAP_*.tif` in the outputs and write a COG copy to a flat, predictable
   key `outputs/<user_id>/<upload_id>/contingency.cog.tif`. Best-effort — a failure
   never fails the run (same resilience as `inputs.json`).
2. **Backend** (`controllers.py`): two ownership-checked endpoints —
   - `GET api/jobs/{id}/tiles.json` → TileJSON.
   - `GET api/jobs/{id}/tiles/{z}/{x}/{y}.png` → rio-tiler-rendered tile.
3. **Frontend** (`ResultsStep`): a MapLibre panel — raster basemap + the contingency
   raster source from the TileJSON, fit to bounds, plus a legend.

Flow: results view mounts → fetches `tiles.json` → adds a MapLibre raster source
using the tile template → MapLibre requests tiles → Django endpoint → rio-tiler
reads the COG from S3, reprojects to Web Mercator, applies the colormap → PNG.

## Components

### A. Worker — COG output
- After uploading outputs, find `ContingencyMAP_*.tif` (fimeval writes it under
  `case_study/<method>/ContingencyMaps/`). Re-write it as a COG via rasterio's
  built-in `driver='COG'` (GDAL COG driver — no extra dependency) to
  `contingency.cog.tif` at the output-prefix root. The clipped raster is small
  (BE31), so this is cheap.
- Best-effort try/except; log on failure, never raise.

### B. Contingency classes & colormap (shared constant)
fimeval encoding (from `ContingencyMap/metrics.py`): **1=TN, 2=FP, 3=FN, 4=TP**;
**0**=nodata/outside; **5**=permanent water body (excluded from metrics).

| Class | Meaning | Color (RGBA) |
|------:|---------|--------------|
| 0 | nodata / outside | transparent `(0,0,0,0)` |
| 1 | TN (correct dry) | light grey `(210,210,210,140)` |
| 2 | FP (over-prediction) | red `(214,39,40,220)` |
| 3 | FN (missed flood) | orange `(255,140,0,220)` |
| 4 | TP (correct flood) | blue `(31,119,180,220)` |
| 5 | permanent water | dark navy `(20,40,80,220)` |

Defined once on the backend (rio-tiler `colormap`) and mirrored in the frontend
legend. Colors are placeholders for a palette pass but are semantically correct
(red = false alarm, orange = miss, blue = hit).

### C. Backend endpoints (`controllers.py`)
Both use `_get_owned_job` (403 other user, 404 unknown), matching the existing job
endpoints.

- **`api/jobs/{id}/tiles.json`** → `{ "tilejson": "2.2.0", "tiles":
  ["…/api/jobs/{id}/tiles/{z}/{x}/{y}.png"], "bounds": [w,s,e,n] (EPSG:4326),
  "minzoom": …, "maxzoom": … }`. Reads the COG's bounds/zooms via rio-tiler.
  `404` if `contingency.cog.tif` is absent.
- **`api/jobs/{id}/tiles/{z}/{x}/{y}.png`** → `rio_tiler.io.Reader(cog).tile(x,y,z)`
  → apply colormap → PNG (`HttpResponse`, `image/png`). `204` on
  `TileOutsideBounds`; `404` if no COG; log + `404` on read error.
- **COG-path resolver** — a small helper returning the COG location, so tests can
  point it at a local file (moto doesn't intercept GDAL `/vsis3`). Production reads
  `/vsis3/<bucket>/<key>` with GDAL S3 env from app settings.

### D. Frontend (`ContingencyMap.tsx` + `ResultsStep`)
- New `ContingencyMap.tsx`: a MapLibre GL map with a raster **basemap** — **ESRI
  World Imagery** (keyless satellite, good context for flood extents; with
  attribution); a basemap switcher is scope "C". Plus a **raster source** from the
  TileJSON tile template, `fitBounds` to the TileJSON bounds, and a **`Legend`**
  (color swatches → TP/FP/FN/TN + water).
- Mounted as a new panel in `ResultsStep`. If `tiles.json` 404s or MapLibre fails to
  init, the panel doesn't mount — results metrics/table/downloads are unaffected.
- Adds `maplibre-gl` + its CSS.

### E. Dependencies
- Backend: **`rio-tiler`** in `install.yml` / `pyproject.toml`. (The COG write uses
  rasterio's built-in COG driver — no extra dependency.)
- Frontend: **`maplibre-gl`** in `package.json`.

## Error handling

- No COG → `tiles.json` `404` → frontend hides the map panel. Map is additive; it
  never blocks the rest of the results view.
- Tile out of bounds → `204`. rio-tiler/S3 read error → `404` + log.
- Ownership/auth via `_get_owned_job`.
- Worker COG-write is best-effort: no map ≠ failed run.

## Testing

- **Backend (`test_api`, moto):** `tiles.json` returns correct bounds/template with
  a COG present, `404` when absent, ownership (403/404). Tile endpoint returns a PNG
  in-bounds, `204` out-of-bounds, `404` no-COG. The COG-path resolver is pointed at a
  **real small local COG** (written to a temp file) so rio-tiler's actual
  render/colormap/204/404 logic is exercised without GDAL-over-moto; the S3-fetch leg
  is integration/manual.
- **Worker (`test_job_types`, moto):** a `fake_eval` that emits a `ContingencyMAP`
  raster → assert `contingency.cog.tif` is written to outputs and is a valid COG.
- **Colormap:** unit test that classes map to the expected RGBA.
- **Frontend:** no React test harness (as with FE14) → `tsc`/`lint`/`build` + a
  manual run; map-component logic (fit-bounds, source config) confirmed by build +
  manual.

## Out of scope (stacked follow-ups)

- **B** — toggleable clipped-benchmark / clipped-candidate overlays.
- **C** — basemap switcher (street/topo/satellite), zoom-to-extent control, palette
  polish.
- Larger-extent performance tuning (only if extents ever grow past the BE31 clip).
