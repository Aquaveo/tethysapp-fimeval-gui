# Spec: FIMbench → FIMeval Handoff

Status: draft / not scheduled. Lets a user, from **FIMbench**, launch **FIMeval**
with a chosen benchmark FIM already loaded — they then add candidate(s), pick a
method, and run.

## Approach

Use the [Tethys Handoff API](https://docs.tethysplatform.org/en/stable/tethys_sdk/handoff.html):
- **FIMeval = receiving app** — registers a handoff handler that stages the
  incoming benchmark and redirects into its SPA.
- **FIMbench = sending app** — a "Run in FIMeval" action links to FIMeval's
  handoff URL, passing the benchmark as a **query-param reference** (Handoff
  passes query params only, no file bodies).
- Both apps run on the **same Tethys portal**.

## Key constraint: separate object stores

**FIMbench reads directly from an S3 bucket (SDML); FIMeval reads/writes a local
MinIO instance — they do NOT share storage.** So the handoff cannot do a
same-store `copy_object`. FIMeval's handler must transfer the benchmark
**S3 → MinIO server-side**: download from the benchmark's S3 URL and `put` it into
MinIO under the upload prefix. (Presigned uploads don't help here — the fetch is
server-side, not browser-side.)

## Data passed on handoff

- `benchmark_url` — the FIMbench benchmark `.tif`'s S3 URL (FIMbench already
  exposes direct download URLs). Must be reachable by the FIMeval server
  (public SDML bucket → fine; if private, FIMbench must pass a signed URL).
- Optional: `benchmark_name` / record id for display in the FIMeval UI.

## FIMeval changes (receiving app)

1. **`app.py`** — add `handoff_handlers()` returning
   `HandoffHandler(name='run-evaluation', handler='tethysapp.fimeval_gui.handoff.run_evaluation')`.
2. **`handoff.py`** (new) — `run_evaluation(request, benchmark_url, benchmark_name=None)`:
   - mint a new `upload_id`; `user_id = request.user.id`
   - stream-download `benchmark_url` and `put` it into MinIO at
     `uploads/<user_id>/<upload_id>/benchmark.tif` (stored as `benchmark.tif` so
     fimeval detects it by name, regardless of the source filename)
   - on failure (unreachable/oversized/non-raster) redirect to the SPA with an
     error indicator instead of 500-ing
   - `return` a redirect to the SPA:
     `reverse('fimeval_gui:home') + f'?upload_id={upload_id}&from=fimbench'`
3. **Upload-flow change (shared foundation — see Dependencies):** support
   *appending* candidates (+ optional AOI) to an **existing** `upload_id` whose
   benchmark is already staged. Either extend `api_upload` with an
   "existing upload_id" mode or add `POST /api/uploads/<upload_id>/candidates`.
   The endpoint must verify the `upload_id` prefix belongs to `request.user`.
4. **Frontend** — on load with `?upload_id=<id>&from=fimbench`:
   - detect the pre-staged benchmark; replace the benchmark dropzone with a
     read-only "Benchmark: from FIMbench (<name>)" chip
   - user adds candidate(s) + method as usual
   - `handleSubmit` uploads candidates to the existing `upload_id`, then submits
   - the FE18 pop-up job-view flow still applies

## FIMbench changes (sending app)

1. Add a **"Run in FIMeval"** action on each benchmark record (table row + map
   popup) where a `.tif` exists.
2. Build the handoff URL:
   `${portalOrigin}/handoff/fimeval-gui/run-evaluation/?benchmark_url=${encodeURIComponent(tifUrl)}&benchmark_name=...`
3. Open it in a new tab.
4. FIMbench is read-only/unauthenticated; the handoff lands in FIMeval, which
   requires portal login → the user is prompted to sign in if not already.

## End-to-end flow

```
FIMbench "Run in FIMeval"
  → GET /handoff/fimeval-gui/run-evaluation/?benchmark_url=...
    → (portal login if needed)
    → FIMeval handler: download benchmark S3 → MinIO, stage upload_id
    → redirect to FIMeval SPA  ?upload_id=...&from=fimbench
      → user adds candidate(s) + method → Run
        → job runs; results open in the FE18 pop-up
```

## Caveats / decisions

- **Auth:** FIMeval requires login; anonymous FIMbench users hit the portal login.
- **S3→MinIO transfer:** server-side download+put; large benchmarks add a staging
  delay. Show a "Staging benchmark…" state; consider a size guard.
- **Private S3:** if the SDML object isn't public-read, FIMbench must hand off a
  pre-signed URL (or FIMeval needs read creds).
- **Security:** `upload_id` is minted server-side and tied to `request.user`; the
  candidates-append endpoint must enforce that ownership.

## Dependencies / sequencing

The **"append to an existing `upload_id`"** upload-flow change is shared with the
**presigned-uploads** task (FIMEVAL-BE16). Decide that flow **once** as a shared
foundation, then layer both presigned uploads and this handoff on top — avoids
reworking the upload path twice.

## Rough task breakdown

**FIMeval**
- BE: `app.py` handoff registration + `handoff.py` staging (S3→MinIO)
- BE: "append candidates to existing `upload_id`" mode + tests
- FE: pre-staged-benchmark UI + submit against the existing `upload_id`

**FIMbench**
- FE: "Run in FIMeval" action + handoff-URL builder

## Out of scope

- Handing off candidates, AOI, or PWB from FIMbench (benchmark only)
- Bulk / multi-benchmark handoff
