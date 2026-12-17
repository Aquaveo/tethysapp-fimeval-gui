# Design: Presigned Direct-to-MinIO Uploads (FIMEVAL-BE16)

**Date:** 2026-07-22 · **Author:** Reshma Raghavan · **Status:** for review
**Related:** `docs/specs/upload-server-incident-2026-07-20.md` (OOM root cause),
PR #3 (bounded worker pool), FIMEVAL-BE19 (worker-pool sizing — separate ticket).

## Problem

Uploads currently flow **browser → Django (Daphne) → MinIO**: Daphne receives
the entire multipart body in memory before boto3 streams it to storage. With
the bounded worker pool fencing the Dask workers, the web server became the
weakest link — on 2026-07-21 the OS OOM-killed Daphne (a single python process
at ~14.7 GiB RSS) while it buffered an AOI upload on top of two workers holding
un-released memory. Symptoms: slow/failed large uploads (`ERR_EMPTY_RESPONSE`)
and, worse, the whole app going offline with nothing to restart it.

## Goal

Take the file bytes out of Django's path. The browser uploads each file
**directly to MinIO** using short-lived presigned `PUT` URLs; Django only mints
URLs (small JSON) and, at submit time, confirms the files landed. Daphne's
memory then stays flat regardless of file size.

## Scope

**In scope (this pass):**
- Presigned `PUT` upload path, dev-first but prod-aware (an optional
  browser-facing endpoint setting).
- Per-file upload progress in the UI (real percentage).
- A minimal submit-time integrity check (files actually arrived).
- MinIO CORS setup, documented and reproducible.

**Out of scope (deliberately, to stay true to the ticket):**
- `PUT` → presigned `POST` with a `content-length-range` policy (server-enforced
  size cap). With plain `PUT`, the per-file size cap is **advisory / client-side
  only**; documented, not enforced.
- Resumable / chunked uploads; deep GeoTIFF validation.
- Constraining or removing the multipart fallback (belongs with FIMEVAL-BE19).
- Worker-pool sizing / dev-vs-prod resource guide (FIMEVAL-BE19).

## Design decisions (from brainstorming)

1. **Endpoint scope:** dev-first, prod-aware. Presign against a new optional
   `minio_public_endpoint_url`; when unset, fall back to `minio_endpoint_url`
   (dev `http://127.0.0.1:9000`, already proven browser-reachable — the download
   path 303-redirects the browser to presigned GET URLs on the same host today).
2. **Progress UX:** per-file percentage via `XMLHttpRequest` (`fetch` cannot
   report upload progress). Matters most on the multi-GB files that caused the OOM.
3. **Submit guard:** minimal per-key presence + non-empty check, since Django no
   longer sees the bytes and the current loose prefix check would let a partial
   upload spawn a doomed job.

## Request flow

```
Browser (UploadStep)                Django                        MinIO
  │  POST /api/upload/presign  ────────▶ validate manifest,
  │      {benchmark, candidates[],       mint upload_id + keys,
  │       boundary[]}                    presign a PUT URL per file
  │  ◀── {upload_id, targets:[{field,filename,key,url}]}
  │
  │  PUT bytes ────────────────────────────────────────────────▶ (1 XHR/file, % bar)
  │
  │  POST /api/jobs {upload_id, method} ─▶ verify keys landed → create Dask job
  │  ◀── {job_id, status:'submitted'}                     (or 400 'upload incomplete')
```

## Components

### Backend

**`app.py`** — add optional custom setting `minio_public_endpoint_url`
(TYPE_STRING, blank default). Documented as: the MinIO URL the *browser* can
reach; leave blank in dev to reuse `minio_endpoint_url`.

**`storage.py`** — two additions:
- `presigned_put_url(key, expiry_seconds=3600)` — mirrors the existing
  `presigned_url` but for `put_object`. 1-hour TTL to survive a large file on a
  slow link.
- `S3Storage` gains an optional `public_endpoint_url`. When set, presign methods
  (`presigned_url`, `presigned_put_url`) use a client bound to that endpoint so
  the returned host is browser-facing; all other operations keep using the
  internal client. When unset, behaviour is unchanged.
- `list_prefix_with_sizes(prefix) -> list[(key, size)]` (or extend `list_prefix`)
  to support the submit guard without a `head_object` per key.

**`controllers.py`** — new controller `api_upload_presign`
(`url='api/upload/presign'`, POST, `login_required=True`, CSRF):
- Body: JSON manifest `{benchmark: str, candidates: [str], boundary: [str]}`
  (filenames only).
- Validate with the existing constants: extension via `RASTER_EXT` /
  `ALLOWED_BOUNDARY_EXT`, count via `MAX_CANDIDATES`, and `.shp` present if a
  boundary is supplied. Same 400 shapes as `api_upload`.
- Mint `upload_id` (uuid4); build the **same key layout** used today:
  `uploads/<user_id>/<upload_id>/benchmark.tif`, `.../candidate_<i>.tif`,
  `.../boundary/<original_name>`.
- Return `{upload_id, targets: [{field, filename, key, url}]}` where `url` is a
  presigned PUT URL. `field` ∈ {`benchmark`, `candidate`, `boundary`}.
- Code comment: `MAX_UPLOAD_BYTES` is **not** enforceable with a plain presigned
  PUT — advisory only, matching the ticket's PUT choice.

**`controllers.py` — `api_jobs_submit` guard:** replace the loose
"prefix non-empty" check with an integrity check using
`list_prefix_with_sizes`:
- `benchmark.tif` exists and size > 0,
- at least one `candidate_*.tif` exists and size > 0,
- for AOI: a `.shp` under `boundary/` exists and size > 0.
Return `400 {'error': 'upload incomplete — please re-upload'}` otherwise. The
existing method/upload-id validation is unchanged.

**Fallback:** the current multipart `api_upload` controller is left exactly as
is, per the ticket.

### Frontend

**`api.ts`:**
- `presignUpload(manifest) -> {upload_id, targets}` — POST JSON, X-CSRFToken.
- `putFile(url, file, onProgress) -> Promise<void>` — `XMLHttpRequest` PUT;
  `xhr.upload.onprogress` drives `onProgress(loadedPct)`; resolves on 2xx,
  rejects otherwise. No CSRF header (cross-origin to MinIO).
- New orchestration used by the UI: presign → `Promise.all(putFile per file)`
  with progress callbacks → existing `submitJob(upload_id, method)`.

**`UploadStep.tsx`:** per-file progress rows (name + percentage bar +
done/failed state). On a failed PUT, mark that file failed and offer a retry
that re-presigns and re-PUTs. `submitJob` fires only after all files reach 100%.

### CORS (infra, not app code)

MinIO must allow browser `PUT` from the app origin. Add a documented setup
snippet (`mc admin`/`mc anonymous`-style or a small boto script) under
`scripts/`, scoped to the app origin (not `*`), covering `PUT` and the headers
the browser sends, plus a README pointer. Reproducible in dev; portable to prod
by changing the origin.

## Error handling

| Failure | Behaviour |
|---------|-----------|
| Presign request fails | Error message in UploadStep; nothing uploaded. |
| A single PUT fails / URL expired | That file marked failed; user retries (re-presign + re-PUT). |
| Submit integrity check fails | 400 "upload incomplete"; UI asks user to re-upload. |
| Storage unavailable at presign | 503, same shape as existing `api_upload`. |

## Testing

Backend (`moto @mock_aws`, matching existing test style):
- presign returns a URL + key per manifest file;
- bad manifest rejected: unsupported extension, too many candidates, boundary
  without a `.shp`;
- submit succeeds with a fully-populated presigned `upload_id`;
- submit returns 400 when a required key is missing or zero-byte.

Frontend: no test harness exists in this repo; verify with `npx tsc -b`,
`npm run lint`, and a manual multi-file upload showing per-file progress.

## Success criteria

- A multi-GB upload completes with Daphne RSS staying flat (spot-check `free -h`).
- The three heavy-job sequence that previously OOM-killed Daphne now uploads and
  queues without killing the server.
- All new backend tests pass; `tsc`/lint clean.
