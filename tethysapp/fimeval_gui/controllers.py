import csv
import functools
import io
import json as json_module
import logging
import math
import os
import re
import statistics
import tempfile
import uuid
import zipfile

from botocore.exceptions import BotoCoreError, ClientError
from distributed import Client, Future
from django.db import DatabaseError
from django.http import FileResponse, HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from tethys_sdk.jobs import DaskJob
from tethys_sdk.routing import controller

from tethysapp.fimeval_gui.app import App
from tethysapp.fimeval_gui.storage import S3_KEY_PREFIX, StorageDeleteError

logger = logging.getLogger(__name__)


def _get_storage():
    """Build an S3Storage client from the app's MinIO/S3 custom settings."""
    from tethysapp.fimeval_gui.storage import S3Storage
    return S3Storage(
        endpoint_url=App.get_custom_setting('minio_endpoint_url'),
        access_key=App.get_custom_setting('minio_access_key'),
        secret_key=App.get_custom_setting('minio_secret_key'),
        bucket=App.get_custom_setting('s3_bucket'),
        public_endpoint_url=App.get_custom_setting('s3_public_endpoint_url'),
    )


def _output_prefix(user_id, upload_id, run_id=None):
    """S3 prefix for a run's outputs. Runs are namespaced by ``run_id`` so
    re-evaluating the same upload doesn't collide with (or read back) a prior
    run's results; legacy runs (no run_id) fall back to the flat prefix."""
    base = f'{S3_KEY_PREFIX}outputs/{user_id}/{upload_id}/'
    return f'{base}{run_id}/' if run_id else base


_UPLOAD_ID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def _is_upload_id(value):
    """True for the uuid4 strings this app mints (never a path fragment)."""
    return isinstance(value, str) and bool(_UPLOAD_ID_RE.fullmatch(value.lower()))


def _upload_prefix(user_id, upload_id):
    """S3 prefix for a job's uploaded inputs."""
    return f'{S3_KEY_PREFIX}uploads/{user_id}/{upload_id}/'


def _get_owned_job(request, job_id):
    """Look up a DaskJob by id and confirm the requester owns it.

    Returns ``(job, None)`` on success, or ``(None, response)`` where *response*
    is the ``JsonResponse`` to return: 404 if no such job exists, 403 if it
    belongs to another user.
    """
    try:
        job = DaskJob.objects.get(id=job_id)
    except DaskJob.DoesNotExist:
        return None, JsonResponse({'error': 'job not found'}, status=404)
    if job.user != request.user:
        return None, JsonResponse({'error': 'access denied'}, status=403)
    return job, None


@controller(login_required=True)
@never_cache
def home(request):
    """App home page (SPA catch-all); login-gated so expired sessions redirect to sign-in.

    ``never_cache`` (BE51): the shell is rendered per user ("Signed in as …"), so it
    must not be served from the browser cache. Without ``no-store`` the Back button
    after sign-out restores the stale shell, whose API calls then fail as anonymous
    (empty Runs list, no user). With it, Back re-requests the page and the
    ``login_required`` redirect takes the user to sign-in instead.
    """
    return App.render(request, 'index.html')


@controller(url='api/csrf', login_required=False, name='api_csrf')
@ensure_csrf_cookie
def api_csrf(request):
    """Set the csrftoken cookie so the SPA can send X-CSRFToken on POSTs."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return JsonResponse({'detail': 'CSRF cookie set'})


# Basemap layers the contingency-map viewer can show (FE19). Keyed by the short
# name an operator lists in the `basemap_layers` custom setting; each maps to a
# keyless ESRI raster tile source. Order here is the default order (Satellite
# first) when the setting is blank.
BASEMAP_PRESETS = {
    'satellite': {
        'label': 'Satellite',
        'url': 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
        'attribution': 'Esri, Maxar, Earthstar Geographics',
    },
    'street': {
        'label': 'Street',
        'url': 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
        'attribution': 'Esri',
    },
    'topographic': {
        'label': 'Topographic',
        'url': 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',
        'attribution': 'Esri',
    },
}


def _resolve_basemaps():
    """Resolve the `basemap_layers` custom setting into the layer list the SPA
    renders. The setting is a comma-separated list of preset keys; blank (or
    all-unknown) falls back to every preset. Unknown keys are dropped, order is
    preserved, and duplicates are collapsed. Satellite is the default selection
    when present, else the first configured layer."""
    raw = App.get_custom_setting('basemap_layers')
    keys = [k.strip().lower() for k in raw.split(',')] if raw else []
    ordered = []
    for k in keys:
        if k in BASEMAP_PRESETS and k not in ordered:
            ordered.append(k)
    if not ordered:
        ordered = list(BASEMAP_PRESETS)
    layers = [{'key': k, **BASEMAP_PRESETS[k]} for k in ordered]
    default = 'satellite' if 'satellite' in ordered else ordered[0]
    return {'layers': layers, 'default': default}


@controller(url='api/basemaps', login_required=True, name='api_basemaps')
def api_basemaps(request):
    """GET: the basemap layers the contingency-map viewer may show, resolved from
    the `basemap_layers` custom setting, plus the default selection."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return JsonResponse(_resolve_basemaps())


# Components of an ESRI shapefile bundle (only used by the AOI method).
ALLOWED_BOUNDARY_EXT = {'.shp', '.shx', '.dbf', '.prj', '.cpg', '.sbn', '.sbx', '.qpj'}

def _env_int(name, default):
    """Read a positive int from the environment, falling back to *default* when
    unset or unparseable. Lets operators tune limits per deployment without a
    code change (boss review: these were hardcoded)."""
    try:
        val = int(os.environ[name])
        return val if val > 0 else default
    except (KeyError, ValueError):
        return default


# Upload acceptance limits. Each is overridable via an env var so a deployment
# can size them to its worker pool / storage without editing code.
RASTER_EXT = {'.tif', '.tiff'}
MAX_CANDIDATES = _env_int('FIMEVAL_MAX_CANDIDATES', 10)
MAX_UPLOAD_BYTES = _env_int('FIMEVAL_MAX_UPLOAD_BYTES', 2 * 1024 * 1024 * 1024)  # 2 GB/file (BE38)

# The worker clips candidates to the benchmark extent (BE31), so the benchmark's
# own pixel count bounds the working memory. A benchmark above this budget would
# OOM the worker even clipped. ~200 Mpx ≈ a heavy job that still fits two-up in
# the default 6 GB-per-worker pool (a 304 Mpx run measured ~4.6 GB).
MAX_EVAL_PIXELS = _env_int('FIMEVAL_MAX_EVAL_PIXELS', 200_000_000)


def _read_raster_geo(storage, key):
    """Header-only geo of the raster at *key*: ``{bounds, crs, width, height}``,
    or ``None`` if it can't be read. Streams the object to a temp file and reads
    only the header (a range read isn't portable across the MinIO/S3 mocks;
    ``/vsis3`` is a future optimization). Never raises — the guard must not block
    on an I/O hiccup."""
    import rasterio
    try:
        with tempfile.NamedTemporaryFile(suffix='.tif') as tmp:
            storage.download_to_path(key, tmp.name)
            with rasterio.open(tmp.name) as ds:
                return {
                    'bounds': tuple(ds.bounds),
                    'crs': ds.crs,
                    'width': ds.width,
                    'height': ds.height,
                }
    except Exception:
        return None


# Aim a downsample at this fraction of the ceiling so the resampled job lands
# comfortably under it rather than right at the edge.
_DOWNSAMPLE_TARGET_FRACTION = 0.9


def _estimate_working_pixels(storage, prefix, candidate_names):
    """Estimate the pixel count fimeval will actually process.

    fimeval's ``MakeFIMsUniform`` resamples every input to the *coarsest* input
    resolution before evaluating, and (post-BE31) each candidate is clipped to
    the benchmark extent. So the working set per candidate is roughly the
    benchmark∩candidate overlap area divided by the coarsest pixel size squared —
    NOT the benchmark's raw pixel count, which over-rejects fine-resolution
    rasters that fimeval would coarsen anyway (the "Tier_1 rejected" bug).

    Returns ``{'pixels': float, 'fit_resolution_m': float}`` for the
    largest-working-set candidate (``fit_resolution_m`` is the resolution that
    would bring it under the budget), or ``None`` if any header can't be read
    (guard skipped) or nothing overlaps.
    """
    import math
    from rasterio.warp import transform_bounds

    METRIC_CRS = 'EPSG:5070'  # meters; matches the worker's TARGET_CRS
    bench = _read_raster_geo(storage, f'{prefix}benchmark.tif')
    if not bench or bench['crs'] is None:
        return None

    def geo_metric(geo):
        """(bounds, coarsest-side resolution) for a raster, projected to meters."""
        left, bottom, right, top = transform_bounds(geo['crs'], METRIC_CRS, *geo['bounds'])
        res = max((right - left) / geo['width'], (top - bottom) / geo['height'])
        return (left, bottom, right, top), res

    b_bounds, b_res = geo_metric(bench)
    best = None
    for name in candidate_names:
        cand = _read_raster_geo(storage, f'{prefix}{name}')
        if not cand or cand['crs'] is None:
            return None
        c_bounds, c_res = geo_metric(cand)
        coarsest = max(b_res, c_res)
        ol_left = max(b_bounds[0], c_bounds[0])
        ol_bottom = max(b_bounds[1], c_bounds[1])
        ol_right = min(b_bounds[2], c_bounds[2])
        ol_top = min(b_bounds[3], c_bounds[3])
        if ol_right <= ol_left or ol_top <= ol_bottom:
            continue  # no overlap — the worker drops this candidate (BE31)
        area = (ol_right - ol_left) * (ol_top - ol_bottom)
        pixels = area / (coarsest ** 2)
        if best is None or pixels > best['pixels']:
            fit = math.sqrt(area / (MAX_EVAL_PIXELS * _DOWNSAMPLE_TARGET_FRACTION))
            best = {'pixels': pixels, 'fit_resolution_m': max(fit, coarsest)}
    return best


def _validate_upload(f, allowed_exts):
    """Return an error message if uploaded file *f* is unacceptable, else None.

    Rejects a disallowed extension, an empty (0-byte) file, or one over the
    per-file size limit. (Lightweight checks only — no deep raster/GeoTIFF
    inspection; that's a possible future addition.)
    """
    ext = os.path.splitext(f.name)[1].lower()
    if ext not in allowed_exts:
        return f"'{f.name}': unsupported file type (allowed: {', '.join(sorted(allowed_exts))})"
    if not f.size:
        return f"'{f.name}': file is empty"
    if f.size > MAX_UPLOAD_BYTES:
        return f"'{f.name}': exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB per-file limit"
    return None


def _validate_filename(name, allowed_exts):
    """Return an error message if *name* has a disallowed extension, else None.

    Extension-only check for the presigned-upload path, where the bytes go
    straight to storage and the server never sees the file object.
    """
    ext = os.path.splitext(name)[1].lower()
    if ext not in allowed_exts:
        return f"'{name}': unsupported file type (allowed: {', '.join(sorted(allowed_exts))})"
    return None


def _has_bm_token(filename: str) -> bool:
    """True if *filename* has a distinct ``bm`` token (splitting on ``_-.`` and
    whitespace), mirroring how fimeval recognizes a benchmark (BE37).
    ``Region_BM.tif`` -> True; ``BLEBM_24947028.tif`` -> False (``bm`` isn't a
    separate token)."""
    stem = os.path.splitext(os.path.basename(filename or ''))[0].lower()
    return 'bm' in re.split(r'[_\-.\s]+', stem)


@controller(url='api/upload', login_required=True, name='api_upload')
def api_upload(request):
    """POST: store the benchmark, candidate(s), and optional AOI shapefile bundle
    in object storage under a fresh ``upload_id``; returns the id + S3 keys.

    Multipart fields: ``benchmark`` (one file), ``candidates`` (one or more),
    ``boundary`` (optional shapefile parts, AOI only). 400 on missing benchmark/
    candidates or an invalid boundary bundle; 503 if storage is unavailable.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    benchmark_file = request.FILES.get('benchmark')
    candidate_files = request.FILES.getlist('candidates')
    boundary_files = request.FILES.getlist('boundary')

    if not benchmark_file:
        return JsonResponse({'error': 'benchmark file is required'}, status=400)
    if not candidate_files:
        return JsonResponse({'error': 'at least one candidate file is required'}, status=400)
    if len(candidate_files) > MAX_CANDIDATES:
        return JsonResponse(
            {'error': f'too many candidates (max {MAX_CANDIDATES})'}, status=400,
        )

    # Validate every file (type / non-empty / size) before uploading anything.
    for f in [benchmark_file, *candidate_files]:
        err = _validate_upload(f, RASTER_EXT)
        if err:
            return JsonResponse({'error': err}, status=400)
    if boundary_files:
        for f in boundary_files:
            err = _validate_upload(f, ALLOWED_BOUNDARY_EXT)
            if err:
                return JsonResponse({'error': err}, status=400)
        if not any(os.path.splitext(f.name)[1].lower() == '.shp' for f in boundary_files):
            return JsonResponse(
                {'error': 'shapefile bundle must include a .shp file'}, status=400,
            )

    upload_id = str(uuid.uuid4())
    user_id = str(request.user.id)
    storage = _get_storage()

    try:
        benchmark_key = _upload_prefix(user_id, upload_id) + 'benchmark.tif'
        storage.upload_fileobj(benchmark_file, benchmark_key)

        candidate_keys = []
        for i, cfile in enumerate(candidate_files):
            key = _upload_prefix(user_id, upload_id) + f'candidate_{i}.tif'
            storage.upload_fileobj(cfile, key)
            candidate_keys.append(key)

        # Boundary components keep their original basenames so the shapefile
        # stem stays consistent across .shp/.shx/.dbf/.prj.
        boundary_keys = []
        for bfile in boundary_files:
            name = os.path.basename(bfile.name)
            key = _upload_prefix(user_id, upload_id) + f'boundary/{name}'
            storage.upload_fileobj(bfile, key)
            boundary_keys.append(key)
    except (ClientError, BotoCoreError) as exc:
        # Partial uploads under this upload_id may remain; a scheduled sweep of
        # uploads/ keys with no corresponding job record handles cleanup.
        logger.error('S3 upload failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    return JsonResponse({
        'upload_id': upload_id,
        'benchmark_key': benchmark_key,
        'candidate_keys': candidate_keys,
        'boundary_keys': boundary_keys,
    })


@controller(url='api/upload/presign', login_required=True, name='api_upload_presign')
def api_upload_presign(request):
    """POST ``{benchmark, candidates[], boundary[]}`` (filenames): mint a fresh
    ``upload_id`` and a presigned PUT URL per file so the browser uploads
    directly to MinIO — Django never receives the file bytes.

    Returns ``{upload_id, targets: [{field, filename, key, url}]}`` where
    ``field`` is ``benchmark`` / ``candidate`` / ``boundary``. 400 on a bad
    manifest; 503 if storage is unavailable.

    Note: extension and count are validated here, but a plain presigned PUT
    cannot enforce a per-file size cap server-side (the browser talks straight
    to MinIO), so ``MAX_UPLOAD_BYTES`` is advisory/client-side for this path.

    **Append mode (FIMEVAL-BE53):** with ``upload_id`` in the body the benchmark
    is already staged (e.g. by the FIMbench handoff, BE52) and the request only
    adds candidates (+ optional boundary) to that upload. The prefix must belong
    to the requesting user and hold ``benchmark.tif`` (404 otherwise — no
    existence leak), ``benchmark`` must be absent, candidate numbering continues
    after any existing ``candidate_N.tif``, and ``manifest.json`` names are
    merged. Validation is the same code path as a fresh upload.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    try:
        body = json_module.loads(request.body)
    except Exception:
        return JsonResponse({'error': 'Invalid JSON body'}, status=400)

    benchmark = body.get('benchmark')
    candidates = body.get('candidates') or []
    boundary = body.get('boundary') or []
    existing_upload_id = body.get('upload_id')

    if existing_upload_id is not None:
        if not _is_upload_id(existing_upload_id):
            return JsonResponse({'error': 'invalid upload_id'}, status=400)
        if benchmark:
            return JsonResponse(
                {'error': 'this upload already has a benchmark; send candidates only'},
                status=400,
            )
    elif not benchmark:
        return JsonResponse({'error': 'benchmark file is required'}, status=400)
    if not candidates:
        return JsonResponse({'error': 'at least one candidate file is required'}, status=400)
    if len(candidates) > MAX_CANDIDATES:
        return JsonResponse({'error': f'too many candidates (max {MAX_CANDIDATES})'}, status=400)

    for name in [*([benchmark] if benchmark else []), *candidates]:
        err = _validate_filename(name, RASTER_EXT)
        if err:
            return JsonResponse({'error': err}, status=400)
    if boundary:
        for name in boundary:
            err = _validate_filename(name, ALLOWED_BOUNDARY_EXT)
            if err:
                return JsonResponse({'error': err}, status=400)
        if not any(os.path.splitext(n)[1].lower() == '.shp' for n in boundary):
            return JsonResponse(
                {'error': 'shapefile bundle must include a .shp file'}, status=400,
            )

    user_id = str(request.user.id)
    storage = _get_storage()
    existing_names = {}
    first_index = 0
    if existing_upload_id is not None:
        upload_id = existing_upload_id
        prefix = _upload_prefix(user_id, upload_id)
        try:
            # Ownership is implicit in the prefix (it embeds the user id): another
            # user's upload_id simply doesn't exist under this user's prefix → 404.
            staged = storage.list_prefix(prefix)
        except (ClientError, BotoCoreError) as exc:
            logger.error('Presign (append) listing failed for %s: %s', upload_id, exc)
            return JsonResponse({'error': 'storage unavailable'}, status=503)
        if not staged:
            return JsonResponse({'error': 'upload not found'}, status=404)
        if f'{prefix}benchmark.tif' not in staged:
            return JsonResponse({'error': 'no benchmark staged for this upload'}, status=400)
        first_index = sum(
            1 for k in staged if re.fullmatch(r'candidate_\d+\.tif', k[len(prefix):])
        )
        try:
            existing_names = json_module.loads(
                storage.get_object(f'{prefix}manifest.json')['Body'].read()
            ) or {}
        except Exception:  # no/unreadable manifest: names start fresh
            existing_names = {}
    else:
        upload_id = str(uuid.uuid4())
        prefix = _upload_prefix(user_id, upload_id)

    try:
        targets = []
        if benchmark:
            targets.append({
                'field': 'benchmark',
                'filename': benchmark,
                'key': f'{prefix}benchmark.tif',
                'url': storage.presigned_put_url(f'{prefix}benchmark.tif'),
            })
        for i, name in enumerate(candidates, start=first_index):
            key = f'{prefix}candidate_{i}.tif'
            targets.append({
                'field': 'candidate', 'filename': name, 'key': key,
                'url': storage.presigned_put_url(key),
            })
        # Boundary components keep their original basenames so the shapefile
        # stem stays consistent across .shp/.shx/.dbf/.prj.
        for name in boundary:
            key = f'{prefix}boundary/{os.path.basename(name)}'
            targets.append({
                'field': 'boundary', 'filename': name, 'key': key,
                'url': storage.presigned_put_url(key),
            })
    except (ClientError, BotoCoreError) as exc:
        logger.error('Presign failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    # Persist the original filenames so the worker can label its input metadata
    # with them (the stored keys are renamed benchmark.tif / candidate_i.tif).
    # Control-plane metadata only — no uploaded file bytes pass through Django.
    try:
        names = dict(existing_names.get('names') or {})
        names.update({os.path.basename(t['key']): t['filename'] for t in targets})
        manifest = dict(existing_names, names=names)
        storage.upload_bytes(
            json_module.dumps(manifest).encode('utf-8'),
            f'{prefix}manifest.json',
        )
    except (ClientError, BotoCoreError) as exc:
        logger.warning('Manifest write failed for upload_id=%s: %s', upload_id, exc)

    return JsonResponse({'upload_id': upload_id, 'targets': targets})


# Smallest Extent was removed (FE37) — the UI no longer offers it and the backend
# rejects it. Full Domain = convex_hull / intersected_extent / AOI; sampling = bootstrap.
VALID_METHODS = {'convex_hull', 'bootstrap', 'intersected_extent', 'AOI'}
# Bootstrap sampling approaches fimeval's run_bootstrap accepts (BE36).
VALID_SUB_METHODS = {'random', 'systematic', 'stratified'}

# FE36: advanced bootstrap parameters. Names mirror fimeval's EvaluateFIM /
# run_bootstrap kwargs so nothing is renamed on the way through. Defaults are
# fimeval's own (n_iterations/n_points) and its documented systematic example
# (spacing_range). The caps bound worker cost, which scales with
# n_iterations × n_points.
BOOTSTRAP_DEFAULTS = {
    'n_iterations': 100,
    'n_points': 500,
    'spacing_range': [100, 1000],
    'seed': None,
}
MAX_N_ITERATIONS = 1000
MAX_N_POINTS = 50000


def _is_int(v):
    # bool is an int subclass; a JSON ``true`` must not pass as 1.
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and not math.isnan(v) and not math.isinf(v))


def _parse_bootstrap_params(body):
    """Validate the optional bootstrap knobs in a submit body.

    Returns ``(params, None)`` with every key present (defaults filled in), or
    ``(None, message)`` naming the offending field.
    """
    params = dict(BOOTSTRAP_DEFAULTS)
    for key, cap in (('n_iterations', MAX_N_ITERATIONS), ('n_points', MAX_N_POINTS)):
        if key in body and body[key] is not None:
            v = body[key]
            if not _is_int(v) or not 1 <= v <= cap:
                return None, f'{key} must be an integer between 1 and {cap}'
            params[key] = v
    if 'spacing_range' in body and body['spacing_range'] is not None:
        sr = body['spacing_range']
        if (not isinstance(sr, (list, tuple)) or len(sr) != 2
                or not all(_is_number(x) for x in sr)
                or sr[0] <= 0 or sr[0] >= sr[1]):
            return None, 'spacing_range must be [min, max] in metres with 0 < min < max'
        params['spacing_range'] = [sr[0], sr[1]]
    if 'seed' in body and body['seed'] is not None:
        if not _is_int(body['seed']):
            return None, 'seed must be an integer'
        params['seed'] = body['seed']
    return params, None

# Control-plane objects the worker writes to the output prefix (terminal markers
# + the input-metadata file + the internal contingency tiling COG); not
# user-facing output files.
JOB_MARKERS = {'_SUCCESS', '_FAILED', '_RUNNING', 'inputs.json', 'contingency.cog.tif'}

# Contingency raster class -> RGBA (fimeval: 1=TN 2=FP 3=FN 4=TP; 0=nodata; 5=water).
CONTINGENCY_COLORMAP = {
    0: (0, 0, 0, 0),
    1: (210, 210, 210, 140),
    2: (214, 39, 40, 220),
    3: (255, 140, 0, 220),
    4: (31, 119, 180, 220),
    5: (20, 40, 80, 220),
}


def _contingency_cog_src(user_id, upload_id, run_id=None):
    """rio-tiler source for a job's contingency COG. Production reads it from S3
    via GDAL /vsis3 with the app's S3 credentials in the environment."""
    import os as _os
    access_key = App.get_custom_setting('minio_access_key')
    secret_key = App.get_custom_setting('minio_secret_key')
    if access_key and secret_key:
        _os.environ.setdefault('AWS_ACCESS_KEY_ID', access_key)
        _os.environ.setdefault('AWS_SECRET_ACCESS_KEY', secret_key)
    endpoint = App.get_custom_setting('minio_endpoint_url')
    if endpoint:
        _os.environ['AWS_S3_ENDPOINT'] = endpoint.replace('http://', '').replace('https://', '')
        _os.environ['AWS_HTTPS'] = 'YES' if endpoint.startswith('https') else 'NO'
        _os.environ['AWS_VIRTUAL_HOSTING'] = 'FALSE'
    bucket = App.get_custom_setting('s3_bucket')
    return f'/vsis3/{bucket}/{_output_prefix(user_id, upload_id, run_id)}contingency.cog.tif'


@controller(url='api/jobs', login_required=True, name='api_jobs_submit')
def api_jobs_submit(request):
    """POST ``{upload_id, method}``: submit a FIMeval evaluation as a Dask job.

    Validates the method and that the upload exists (and, for AOI, that a ``.shp``
    is present), then creates and executes a DaskJob. Returns ``{job_id, status}``
    (202). 400 on bad input, 404 unknown upload, 503 if storage/scheduler is down.

    GET lists the requesting user's jobs (for the Runs list) — see ``_list_user_jobs``.
    """
    if request.method == 'GET':
        return _list_user_jobs(request)
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    try:
        body = json_module.loads(request.body)
    except Exception:
        return JsonResponse({'error': 'Invalid JSON body'}, status=400)

    upload_id = body.get('upload_id')
    method = body.get('method')

    if not upload_id:
        return JsonResponse({'error': 'upload_id is required'}, status=400)
    if method not in VALID_METHODS:
        return JsonResponse({'error': f'method must be one of {sorted(VALID_METHODS)}'}, status=400)

    # Bootstrap sampling approach (BE36). Only meaningful for the bootstrap
    # method; ignored by the others. Defaults to 'stratified' when unspecified.
    sub_method = body.get('sub_method') or 'stratified'
    if sub_method not in VALID_SUB_METHODS:
        return JsonResponse(
            {'error': f'sub_method must be one of {sorted(VALID_SUB_METHODS)}'},
            status=400,
        )
    # FE36: advanced bootstrap knobs. Parsed only for bootstrap; the other
    # methods ignore them and store nothing.
    bootstrap_params = None
    if method == 'bootstrap':
        bootstrap_params, err = _parse_bootstrap_params(body)
        if err:
            return JsonResponse({'error': err}, status=400)

    user_id = str(request.user.id)
    storage = _get_storage()

    try:
        sizes = dict(storage.list_prefix_with_sizes(_upload_prefix(user_id, upload_id)))
    except (ClientError, BotoCoreError) as exc:
        logger.error('S3 check failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    if not sizes:
        return JsonResponse({'error': 'upload_id not found'}, status=404)

    # Integrity check. With presigned uploads the bytes bypass Django, so this
    # is the only server-side proof the files actually landed: confirm the
    # benchmark and at least one candidate exist and are non-empty (a silently
    # failed/expired PUT would otherwise submit a job that dies on the worker).
    prefix = _upload_prefix(user_id, upload_id)

    def _basename(key):
        return key.rsplit('/', 1)[-1]

    has_benchmark = sizes.get(f'{prefix}benchmark.tif', 0) > 0
    has_candidate = any(
        _basename(k).startswith('candidate_') and k.endswith('.tif') and size > 0
        for k, size in sizes.items()
    )
    if not has_benchmark or not has_candidate:
        return JsonResponse(
            {'error': 'upload incomplete — please re-upload'}, status=400,
        )
    if method == 'AOI':
        has_shp = any(
            f'{prefix}boundary/' in k and k.endswith('.shp') and size > 0
            for k, size in sizes.items()
        )
        if not has_shp:
            return JsonResponse(
                {'error': 'AOI requires a shapefile (.shp + sidecars)'}, status=400,
            )

    # Guard against a job too large for the worker to process, and offer a
    # downsample path when it is. The working set is estimated post-uniformization
    # (benchmark∩candidate at the coarsest input resolution) rather than from the
    # benchmark's raw pixel count — fimeval downsamples inputs to the coarsest
    # resolution anyway, so raw pixels wrongly reject coarsenable rasters. If the
    # user accepts a downsample (``downsample: true``), we thread the fit
    # resolution to the worker so it actually coarsens instead of OOMing again.
    candidate_names = sorted(
        _basename(k) for k, size in sizes.items()
        if _basename(k).startswith('candidate_') and k.endswith('.tif') and size > 0
    )

    # BE37: benchmark input validation. Read the presign manifest (original
    # filenames). The "BM" naming checks are best-effort — skipped for legacy
    # uploads with no manifest — but the byte-identical check always runs.
    try:
        names = json_module.loads(
            storage.get_object(f'{prefix}manifest.json')['Body'].read()
        ).get('names', {})
    except (ClientError, BotoCoreError, ValueError):
        names = {}

    if names:
        bench_name = names.get('benchmark.tif', '')
        if not _has_bm_token(bench_name):
            return JsonResponse({'error': (
                'The benchmark file name must include a distinct "BM" marker '
                f"(e.g. Region_BM.tif) so it's clearly the benchmark — '{bench_name}' "
                'does not. Rename it and re-upload.'
            )}, status=400)
        for cname in candidate_names:
            orig = names.get(cname, '')
            if _has_bm_token(orig):
                return JsonResponse({'error': (
                    f'"{orig}" looks like a benchmark (its name contains "BM"). '
                    'Did you mean to add it as the Benchmark raster? Add it as the '
                    'Benchmark, or rename the candidate.'
                )}, status=400)

    # Reject a candidate byte-identical to the benchmark (same raster in both
    # slots → the BE29 OOM/timeout case). ETag = content MD5 for our single-PUT
    # uploads, so identical files share it.
    bench_key = f'{prefix}benchmark.tif'
    try:
        bench_etag = storage.etag(bench_key)
        bench_size = sizes.get(bench_key, 0)
        if bench_etag is not None:
            for cname in candidate_names:
                ckey = f'{prefix}{cname}'
                if sizes.get(ckey, 0) == bench_size and storage.etag(ckey) == bench_etag:
                    return JsonResponse({'error': (
                        'A candidate is identical to the benchmark — choose a '
                        'different candidate.'
                    )}, status=400)
    except (ClientError, BotoCoreError):
        pass  # storage hiccup on the integrity check — don't block the run

    downsample = bool(body.get('downsample'))
    target_resolution = None
    est = _estimate_working_pixels(_get_storage(), prefix, candidate_names)
    if est and est['pixels'] > MAX_EVAL_PIXELS:
        if not downsample:
            return JsonResponse({
                'error': (
                    'This evaluation is too large to run at full resolution '
                    f'(about {est["pixels"] / 1e6:.0f} megapixels of overlapping '
                    'area). You can run it at a coarser resolution instead.'
                ),
                'too_large': True,
                'estimated_mpixels': round(est['pixels'] / 1e6),
                'limit_mpixels': MAX_EVAL_PIXELS // 1_000_000,
            }, status=400)
        target_resolution = est['fit_resolution_m']

    s3_config = {
        'endpoint_url': App.get_custom_setting('minio_endpoint_url'),
        'access_key': App.get_custom_setting('minio_access_key'),
        'secret_key': App.get_custom_setting('minio_secret_key'),
        'bucket': App.get_custom_setting('s3_bucket'),
        'key_prefix': S3_KEY_PREFIX,
    }

    try:
        scheduler = App.get_scheduler('dask_primary')
    except Exception:
        return JsonResponse({'error': 'Dask scheduler not configured'}, status=503)

    from tethysapp.fimeval_gui.job_types import REGISTRY

    job_manager = App.get_job_manager()
    job_kwargs = dict(
        name=f'evaluate_fim_{upload_id}',
        user=request.user,
        job_type=DaskJob,
        scheduler=scheduler,
    )
    try:
        job = job_manager.create_job(**job_kwargs)
    except FileExistsError:
        # Tethys creates the user's workspace with exists()-then-mkdir(), so two
        # first submissions racing on one pod raise here; the folder exists now.
        job = job_manager.create_job(**job_kwargs)
    # Per-run output namespace so re-evaluating the same upload (new method /
    # sampling) doesn't collide with or read back a prior run's results.
    run_id = uuid.uuid4().hex
    job.extended_properties = {
        'upload_id': upload_id,
        'user_id': user_id,
        'method': method,
        'target_resolution': target_resolution,
        'sub_method': sub_method,
        'bootstrap_params': bootstrap_params,
        'run_id': run_id,
    }
    delayed = REGISTRY['evaluate_fim'].build_delayed(
        upload_id=upload_id, user_id=user_id, method=method, s3_config=s3_config,
        target_resolution=target_resolution, sub_method=sub_method,
        bootstrap_params=bootstrap_params, run_id=run_id,
    )

    try:
        job.save()
        job.execute(delayed)
    except Exception as exc:
        logger.error('Job submission failed for upload_id=%s: %s', upload_id, exc)
        return JsonResponse({'error': 'job submission failed'}, status=503)

    return JsonResponse({'job_id': job.id, 'status': 'submitted'}, status=202)


_DASK_TO_STATUS = {
    'pending':   'queued',
    'processing': 'running',
    'finished':  'complete',
    'error':     'error',
    'cancelled': 'error',
    'lost':      'error',
}

_TETHYS_TO_STATUS = {
    'SUB': 'submitted',
    'RUN': 'running',
    'COM': 'complete',
    'ERR': 'error',
    'ABT': 'error',
    'VAR': 'running',
}


def _run_numbers(jobs, user):
    """Per-user run number (oldest = 1) keyed by job id. The shared
    tethys_compute_tethysjob PK is global, so it can't be the visible label."""
    ids = sorted(j.id for j in jobs if getattr(j, 'user', None) == user)
    return {jid: n for n, jid in enumerate(ids, start=1)}


def _list_user_jobs(request):
    """GET ``api/jobs``: the requesting user's evaluations, newest first, for the
    Runs list. A read over the persisted Tethys ``DaskJob`` records — filtered to
    ``request.user`` (with a belt-and-suspenders ownership check so another user's
    jobs can never leak)."""
    try:
        jobs = App.get_job_manager().list_jobs(user=request.user)
    except TypeError:
        # Older job-manager signature without a user filter — filter below.
        jobs = App.get_job_manager().list_jobs()
    except Exception as exc:
        logger.error('list_jobs failed: %s', exc)
        return JsonResponse({'error': 'could not list jobs'}, status=503)

    # One S3 client for the whole list, built only if some run needs a marker read.
    get_storage = functools.cache(_get_storage)
    out = []
    for j in jobs:
        if getattr(j, 'user', None) != request.user:
            continue
        props = j.extended_properties or {}
        created = getattr(j, 'creation_time', None)
        # Tethys leaves the stored status at 'submitted', so resolve it from the
        # worker's S3 markers and save it once a marker settles it, so later polls
        # skip S3. A timeout is only a guess (a slow run can still finish): not saved.
        # shortcut: a run that only timed out is re-checked on every poll; save it too
        # if such runs pile up.
        raw = _TETHYS_TO_STATUS.get(getattr(j, '_status', None), 'submitted')
        status, timed_out, never_started = _resolve_marker_status(raw, j, props, get_storage)
        if status != raw and status in ('complete', 'error') and not (timed_out or never_started):
            j._status = 'COM' if status == 'complete' else 'ERR'
            try:
                j.save(update_fields=['_status'])
            except DatabaseError as exc:
                logger.warning('Could not save status %s for job %s: %s', status, j.id, exc)
        out.append({
            'job_id': j.id,
            'method': props.get('method'),
            'sub_method': props.get('sub_method'),
            'bootstrap_params': props.get('bootstrap_params'),
            'status': status,
            'created': created.isoformat() if created else None,
            'upload_id': props.get('upload_id'),
            # FE56: label each run with its owning user (runs are per-user).
            'username': getattr(getattr(j, 'user', None), 'username', None),
        })
    numbers = _run_numbers(jobs, request.user)
    for r in out:
        r['run_number'] = numbers.get(r['job_id'])
    out.sort(key=lambda r: r['job_id'], reverse=True)
    return JsonResponse({'jobs': out})

# A running job that never reaches a terminal state — e.g. a worker OOM-killed
# mid-task that never wrote a _FAILED marker, or one stuck in a restart loop —
# would otherwise poll as 'running' forever. Past this wall-clock age it is
# reported as a terminal error so the UI stops polling. Overridable per
# deployment (long-running pools may want a higher ceiling).
_JOB_TIMEOUT_SECONDS = _env_int('FIMEVAL_JOB_TIMEOUT_SECONDS', 30 * 60)

# A much shorter ceiling for a job no worker ever picked up — still queued/submitted
# with no _RUNNING marker (e.g. the Dask worker is down, or the pool is saturated).
# Kept separate from the running timeout so a legitimate heavy run isn't cut off (BE35).
_JOB_START_TIMEOUT_SECONDS = _env_int('FIMEVAL_JOB_START_TIMEOUT_SECONDS', 120)


def _resolve_marker_status(status, job, props, get_storage=None):
    """Resolve a non-terminal status against the S3 markers the worker writes
    (_RUNNING / _SUCCESS / _FAILED) and the wall-clock timeouts. Shared by the
    single-job status endpoint and the Runs-list endpoint so both report the real
    terminal state (not a stale 'submitted'). Storage is built lazily — only a
    non-terminal status needs a marker read — by ``get_storage`` when given (the
    Runs list passes one that builds a single client per request). Returns
    ``(status, timed_out, never_started)``."""
    if status in ('running', 'submitted', 'queued'):
        upload_id = props.get('upload_id')
        user_id = props.get('user_id')
        if upload_id and user_id:
            prefix = _output_prefix(user_id, upload_id, props.get('run_id'))
            try:
                storage = (get_storage or _get_storage)()
                # Probe the exact marker keys the worker writes (<prefix>_RUNNING /
                # _SUCCESS / _FAILED) rather than listing the whole prefix. Two
                # reasons: (1) the Runs list resolves every job on each poll, and
                # persisted status stays 'submitted', so a prefix listing per job
                # would paginate all outputs on every refresh — exact HEADs are
                # O(1); (2) a legacy (run_id-less) job's prefix is
                # outputs/<user>/<upload>/, whose listing also contains a later
                # re-evaluation's <run_id>/ markers — matching those by basename
                # would misreport its status. Exact keys stay scoped to this run.
                if storage.etag(prefix + '_FAILED') is not None:
                    status = 'error'
                elif storage.etag(prefix + '_SUCCESS') is not None:
                    status = 'complete'
                elif storage.etag(prefix + '_RUNNING') is not None:
                    # A worker has picked the job up (it writes _RUNNING first).
                    # Promote 'submitted' too, not just 'queued': the Runs list
                    # can't distinguish them (persisted status is always
                    # 'submitted'), so keying only on 'queued' left a live run
                    # stuck 'submitted' until the never-started timeout wrongly
                    # failed it.
                    status = 'running'
            except (ClientError, BotoCoreError) as exc:
                logger.warning('S3 marker check failed for job %s: %s', getattr(job, 'id', '?'), exc)

    timed_out = False
    never_started = False
    creation_time = getattr(job, 'creation_time', None)
    if status == 'running' and creation_time:
        if (timezone.now() - creation_time).total_seconds() > _JOB_TIMEOUT_SECONDS:
            status, timed_out = 'error', True
    elif status in ('queued', 'submitted') and creation_time:
        if (timezone.now() - creation_time).total_seconds() > _JOB_START_TIMEOUT_SECONDS:
            status, never_started = 'error', True
    return status, timed_out, never_started


@controller(url='api/jobs/{job_id}', login_required=True, name='api_job_status')
def api_job_status(request, job_id):
    """GET: the job's current status (submitted / queued / running / complete / error).
    DELETE: remove the run (BE48) — see ``_delete_job``.

    Prefers the live Dask future; for the ephemeral-future case it falls back to
    the worker's terminal ``_SUCCESS`` / ``_FAILED`` marker in object storage.
    """
    if request.method == 'DELETE':
        return _delete_job(request, job_id)
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    # Try to get live status from the Dask scheduler via the stored future key.
    status = None
    if job.key:
        try:
            client = Client(job.scheduler.host, timeout='5s')
            try:
                dask_status = Future(job.key, client=client).status
                status = _DASK_TO_STATUS.get(dask_status, 'running')
            finally:
                client.close()
        except Exception as exc:
            logger.warning('Dask status check failed for job %s: %s', job_id, exc)

    # Fall back to Tethys stored status if Dask is unreachable or key missing.
    if status is None:
        status = _TETHYS_TO_STATUS.get(job._status, 'submitted')

    props = job.extended_properties or {}

    # Dask futures are ephemeral: once the scheduler forgets a finished/errored
    # future, Future(key) comes back 'pending' → 'queued'. And a live 'pending'
    # is ambiguous — queued at the scheduler OR executing on a worker. Both
    # cases resolve via the markers the worker writes: _RUNNING as its first
    # action, _SUCCESS/_FAILED as its last. _SUCCESS guarantees the full output
    # set is present (so /metrics and /bootstrap won't race), and _FAILED makes
    # a no-output run terminal instead of polling forever. (Live Dask
    # 'finished'/'error' are trusted directly — the worker returns only on
    # success and raises on failure.) The same resolution powers the Runs list.
    status, timed_out, never_started = _resolve_marker_status(status, job, props)

    # On failure, surface the reason the worker wrote into the _FAILED marker
    # (fimeval's captured error) so the UI can show it instead of a generic
    # message. Best-effort — a read failure must not break the status response.
    reason = None
    if status == 'error':
        upload_id = props.get('upload_id')
        user_id = props.get('user_id')
        if upload_id and user_id:
            try:
                reason = (
                    _get_storage()
                    .get_object(_output_prefix(user_id, upload_id, props.get('run_id')) + '_FAILED')['Body']
                    .read()
                    .decode('utf-8', 'replace')
                    .strip()
                ) or None
            except (ClientError, BotoCoreError, KeyError) as exc:
                logger.warning('Failed to read _FAILED reason for job %s: %s', job_id, exc)
        if reason is None and never_started:
            reason = (
                'No worker picked this evaluation up in time — the Dask worker '
                'may not be running. Start it and submit again.'
            )
        if reason is None and timed_out:
            reason = (
                'Evaluation did not complete in time — the worker may have run '
                'out of memory or the job is too large.'
            )

    # Input metadata (FE14): the names + resolution/CRS the worker published, so
    # the UI can show which files a run is evaluating. Best-effort.
    inputs = None
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    if upload_id and user_id:
        try:
            inputs = json_module.loads(
                _get_storage()
                .get_object(_output_prefix(user_id, upload_id, props.get('run_id')) + 'inputs.json')['Body']
                .read()
            )
        except (ClientError, BotoCoreError, KeyError, ValueError) as exc:
            logger.debug('No inputs.json for job %s: %s', job_id, exc)

    # Same per-user label as the Runs list, so "#1" there opens "Run #1" here.
    run_number = None
    try:
        run_number = _run_numbers(
            App.get_job_manager().list_jobs(user=request.user), request.user
        ).get(job.id)
    except Exception as exc:
        logger.warning('Run number lookup failed for job %s: %s', job_id, exc)

    return JsonResponse({
        'job_id': job.id,
        'run_number': run_number,
        'status': status,
        'created': job.creation_time.isoformat() if job.creation_time else None,
        'completed': job.completion_time.isoformat() if job.completion_time else None,
        'method': props.get('method'),
        'sub_method': props.get('sub_method'),
        'bootstrap_params': props.get('bootstrap_params'),
        'upload_id': props.get('upload_id'),
        'reason': reason,
        'inputs': inputs,
    })


def _delete_job(request, job_id):
    """DELETE ``api/jobs/{id}`` (BE48): purge the run's outputs, its uploaded
    inputs when no other run of this user shares the ``upload_id`` (FE41
    Re-evaluate reuses uploads), then the DaskJob row.

    404 for an unknown job *or another user's* (don't reveal that it exists);
    409 while the run is still active (the worker would write outputs back into
    a purged prefix); 503 if storage fails — the row is kept so the user can retry.
    """
    job, err = _get_owned_job(request, job_id)
    if err:
        return JsonResponse({'error': 'job not found'}, status=404)

    props = job.extended_properties or {}
    raw = _TETHYS_TO_STATUS.get(getattr(job, '_status', None), 'submitted')
    status, _, _ = _resolve_marker_status(raw, job, props)
    if status in ('submitted', 'queued', 'running'):
        return JsonResponse(
            {'error': 'This run is still running — wait for it to finish, then delete it.'},
            status=409,
        )

    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    run_id = props.get('run_id')
    try:
        siblings = [
            j for j in App.get_job_manager().list_jobs(user=request.user)
            if getattr(j, 'user', None) == request.user and j.id != job.id
            and (j.extended_properties or {}).get('upload_id') == upload_id
        ]
    except Exception as exc:
        logger.error('list_jobs failed while deleting job %s: %s', job_id, exc)
        return JsonResponse({'error': 'could not delete the run — try again'}, status=503)

    if upload_id and user_id:
        try:
            storage = _get_storage()
            out_prefix = _output_prefix(user_id, upload_id, run_id)
            keys = list(storage.list_prefix(out_prefix))
            if not run_id:
                # A legacy run's prefix also holds later re-evaluations' <run_id>/ folders.
                spared = tuple(
                    f'{out_prefix}{(j.extended_properties or {}).get("run_id")}/'
                    for j in siblings if (j.extended_properties or {}).get('run_id')
                )
                keys = [k for k in keys if not k.startswith(spared)] if spared else keys
            if not siblings:
                keys = keys + list(storage.list_prefix(_upload_prefix(user_id, upload_id)))
            if keys:
                storage.delete_keys(keys)
        except (ClientError, BotoCoreError, StorageDeleteError) as exc:
            logger.error('Failed to purge storage for job %s: %s', job_id, exc)
            return JsonResponse({'error': 'could not delete the run\'s files — try again'}, status=503)

    job.delete()
    return JsonResponse({'deleted': job.id})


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
    src = _contingency_cog_src(props.get('user_id'), props.get('upload_id'), props.get('run_id'))
    from rio_tiler.constants import WGS84_CRS
    from rio_tiler.io import Reader
    try:
        with Reader(src) as cog:
            bounds = list(cog.get_geographic_bounds(WGS84_CRS))
            minzoom, maxzoom = cog.minzoom, cog.maxzoom
    except Exception as exc:
        logger.info('No contingency tilejson for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'no contingency map'}, status=404)
    if not all(math.isfinite(b) for b in bounds) or bounds == [-180.0, -90.0, 180.0, 90.0]:
        logger.error(
            'Contingency COG bounds for job %s could not be transformed to WGS84 '
            '(got %s); check PROJ_NETWORK / PROJ data. Source: %s', job_id, bounds, src,
        )
        return JsonResponse({'error': 'contingency map bounds unresolvable'}, status=404)
    base = request.build_absolute_uri(request.path.replace('tiles.json', 'tiles'))
    return JsonResponse({
        'tilejson': '2.2.0',
        'tiles': [base + '{z}/{x}/{y}.png/'],
        'bounds': bounds,
        'minzoom': minzoom,
        'maxzoom': maxzoom,
    })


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
    src = _contingency_cog_src(props.get('user_id'), props.get('upload_id'), props.get('run_id'))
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


@controller(url='api/jobs/{job_id}/outputs', login_required=True, name='api_job_outputs')
def api_job_outputs(request, job_id):
    """GET: list the job's output files as ``{name, key}`` (internal
    ``_SUCCESS`` / ``_FAILED`` markers excluded). 404 if no outputs exist yet.
    """
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    props = job.extended_properties or {}
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')

    if not upload_id or not user_id:
        return JsonResponse({'error': 'job has no outputs'}, status=404)

    try:
        keys = _get_storage().list_prefix(_output_prefix(user_id, upload_id, props.get('run_id')))
    except (ClientError, BotoCoreError) as exc:
        logger.error('S3 list failed for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    if not keys:
        return JsonResponse({'error': 'no outputs yet'}, status=404)

    files = [
        {'name': k.split('/')[-1], 'key': k}
        for k in keys if k.rsplit('/', 1)[-1] not in JOB_MARKERS
    ]
    return JsonResponse({'job_id': job.id, 'files': files})


@controller(url='api/jobs/{job_id}/download', login_required=True, name='api_job_download')
def api_job_download(request, job_id):
    """GET ``?file=<key>``: 303-redirect to a presigned URL for one output file.
    The key must fall under the job's own ``outputs/`` prefix, else 403.
    """
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    file_key = request.GET.get('file')
    if not file_key:
        return JsonResponse({'error': 'file parameter is required'}, status=400)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    props = job.extended_properties or {}
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    if not file_key.startswith(_output_prefix(user_id, upload_id, props.get('run_id'))):
        return JsonResponse({'error': 'access denied'}, status=403)

    storage = _get_storage()
    try:
        exists = storage.key_exists(file_key)
    except (ClientError, BotoCoreError) as exc:
        logger.error('S3 check failed for job %s key %s: %s', job_id, file_key, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    if not exists:
        return JsonResponse({'error': 'file not found'}, status=404)

    response = HttpResponseRedirect(storage.presigned_url(file_key))
    response.status_code = 303
    return response


@controller(url='api/jobs/{job_id}/metrics', login_required=True, name='api_job_metrics')
def api_job_metrics(request, job_id):
    """GET: ``EvaluationMetrics.csv`` parsed to JSON — ``{candidates, metrics:
    [{metric, values: {candidate: float|null}}]}``. Non-finite values become null.
    """
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    props = job.extended_properties or {}
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    if not upload_id or not user_id:
        return JsonResponse({'error': 'metrics not available yet'}, status=404)

    storage = _get_storage()
    try:
        keys = storage.list_prefix(_output_prefix(user_id, upload_id, props.get('run_id')))
        metrics_key = next(
            (k for k in keys if k.split('/')[-1] == 'EvaluationMetrics.csv'), None
        )
        if not metrics_key:
            return JsonResponse({'error': 'metrics not available yet'}, status=404)
        raw = storage.get_object(metrics_key)['Body'].read().decode('utf-8', errors='replace')
    except (ClientError, BotoCoreError) as exc:
        logger.error('S3 metrics fetch failed for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    rows = [r for r in csv.reader(io.StringIO(raw)) if r]
    if not rows:
        return JsonResponse({'error': 'metrics not available yet'}, status=404)

    candidates = rows[0][1:]
    metrics = []
    for row in rows[1:]:
        name = row[0]
        if name.endswith('_values'):
            name = name[: -len('_values')]
        values = {}
        for i, cand in enumerate(candidates):
            try:
                v = float(row[i + 1])
                values[cand] = v if math.isfinite(v) else None
            except (ValueError, IndexError):
                values[cand] = None
        metrics.append({'metric': name, 'values': values})

    return JsonResponse({'job_id': job.id, 'candidates': candidates, 'metrics': metrics})


@controller(url='api/jobs/{job_id}/download-all', login_required=True, name='api_job_download_all')
def api_job_download_all(request, job_id):
    """GET: stream all of the job's outputs as a single ZIP (markers excluded)."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    props = job.extended_properties or {}
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    method = props.get('method') or 'results'
    if not upload_id or not user_id:
        return JsonResponse({'error': 'no outputs yet'}, status=404)

    prefix = _output_prefix(user_id, upload_id, props.get('run_id'))
    storage = _get_storage()

    # Stream every output object into a ZIP backed by a temp file (rolled to
    # disk), so the whole archive is never held in memory. FileResponse closes
    # and removes the temp file once the response has been fully sent.
    tmp = tempfile.TemporaryFile()
    try:
        keys = [
            k for k in storage.list_prefix(prefix)
            if not k.endswith('/') and k.rsplit('/', 1)[-1] not in JOB_MARKERS
        ]
        if not keys:
            tmp.close()
            return JsonResponse({'error': 'no outputs yet'}, status=404)
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
            for key in keys:
                arcname = key[len(prefix):]
                zf.writestr(arcname, storage.get_object(key)['Body'].read())
    except (ClientError, BotoCoreError) as exc:
        tmp.close()
        logger.error('S3 zip build failed for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    tmp.seek(0)
    return FileResponse(
        tmp, as_attachment=True,
        filename=f'fimeval_results_{method}_{job_id}.zip',
        content_type='application/zip',
    )


# Metrics visualized as bootstrap distributions. These match the column headers
# fimeval writes in <Approach>_Sampling/<approach>_<candidate>.csv.
# Columns in a bootstrap sampling CSV that are not skill scores (an iteration/row
# index), so they're excluded from the box-plot stats. Everything else in the
# header is treated as a score and gets a median + box stats — so the endpoint
# auto-covers whatever scores fimeval writes (Dipsikha, 2026-09-08) without a
# code change when the score set grows.
_BOOTSTRAP_NON_SCORE_COLS = {'iteration', 'index', 'sample', ''}


def _bootstrap_score_columns(fieldnames):
    """Score columns from a sampling-CSV header: every column that isn't an
    iteration/index column (case-insensitive; also drops pandas' unnamed index).
    Original names are preserved for row lookup; CSV order is preserved."""
    cols = []
    for name in fieldnames or []:
        key = (name or '').strip().lower()
        if key in _BOOTSTRAP_NON_SCORE_COLS or key.startswith('unnamed'):
            continue
        cols.append(name)
    return cols

# fimeval writes each bootstrap sampling approach to its own dir + filename stem
# (FE50 — the endpoint used to hard-code only Random_Sampling/random_, so
# stratified/systematic runs returned no box plots).
_SAMPLING_DIRS = (
    ('Random_Sampling', 'random_'),
    ('Systematic_Sampling', 'systematic_'),
    ('Stratified_Sampling', 'stratified_'),
)


def _bootstrap_candidate_name(key):
    """If ``key`` is a bootstrap sampling CSV (any approach), return the
    candidate name (filename minus the ``<approach>_`` prefix and ``.csv``);
    otherwise None."""
    if not key.endswith('.csv'):
        return None
    fname = key.split('/')[-1]
    for folder, prefix in _SAMPLING_DIRS:
        if f'/{folder}/' in key and fname.startswith(prefix):
            return fname[len(prefix):-len('.csv')]
    return None


def _box_stats(values):
    """Tukey box-plot summary for a list of floats: quartiles, whiskers (the
    extreme values within 1.5*IQR of the box), and outliers beyond them."""
    data = sorted(values)
    n = len(data)
    if n == 0:
        return None
    if n == 1:
        v = data[0]
        return {'min': v, 'q1': v, 'median': v, 'q3': v, 'max': v, 'outliers': [], 'n': 1}
    q1, q2, q3 = statistics.quantiles(data, n=4, method='inclusive')
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    within = [v for v in data if lo <= v <= hi]
    outliers = [v for v in data if v < lo or v > hi]
    return {
        'min': within[0] if within else data[0],
        'q1': q1,
        'median': q2,
        'q3': q3,
        'max': within[-1] if within else data[-1],
        'outliers': outliers,
        'n': n,
    }


@controller(url='api/jobs/{job_id}/bootstrap', login_required=True, name='api_job_bootstrap')
def api_job_bootstrap(request, job_id):
    """GET: bootstrap distribution as box-plot stats per candidate per metric
    (min/q1/median/q3/max/outliers/n), parsed from the ``Random_Sampling`` CSVs.
    404 for non-bootstrap jobs (which have no such CSVs).
    """
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    job, err = _get_owned_job(request, job_id)
    if err:
        return err

    props = job.extended_properties or {}
    upload_id = props.get('upload_id')
    user_id = props.get('user_id')
    if not upload_id or not user_id:
        return JsonResponse({'error': 'no bootstrap results'}, status=404)

    storage = _get_storage()
    try:
        # Match the sampling CSVs of whichever approach this job ran (random /
        # systematic / stratified), not just random (FE50).
        matched = sorted(
            (name, k)
            for k in storage.list_prefix(_output_prefix(user_id, upload_id, props.get('run_id')))
            if (name := _bootstrap_candidate_name(k)) is not None
        )
        if not matched:
            return JsonResponse({'error': 'no bootstrap results'}, status=404)

        candidates = []
        stats = {}
        metric_order = []  # score columns that had data, in first-seen CSV order
        for name, key in matched:
            raw = storage.get_object(key)['Body'].read().decode('utf-8', errors='replace')
            reader = csv.DictReader(io.StringIO(raw))
            cols = _bootstrap_score_columns(reader.fieldnames)
            series = {m: [] for m in cols}
            for row in reader:
                for m in cols:
                    try:
                        v = float(row[m])
                    except (TypeError, ValueError, KeyError):
                        continue
                    if math.isfinite(v):
                        series[m].append(v)
            candidates.append(name)
            cand_stats = {m: _box_stats(vals) for m, vals in series.items() if vals}
            stats[name] = cand_stats
            for m in cols:
                if m in cand_stats and m not in metric_order:
                    metric_order.append(m)
    except (ClientError, BotoCoreError) as exc:
        logger.error('S3 bootstrap fetch failed for job %s: %s', job_id, exc)
        return JsonResponse({'error': 'storage unavailable'}, status=503)

    return JsonResponse({
        'job_id': job.id,
        'candidates': candidates,
        'metrics': metric_order,
        'stats': stats,
    })
