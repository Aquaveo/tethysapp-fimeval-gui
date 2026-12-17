# FIMEVAL-FE6 — Production Build + Tethys Serving

**Date:** 2026-06-08
**Status:** Approved, ready for implementation plan

## Goal

Make the production frontend build reproducible on deploy and verify the
Tethys-served app works end-to-end. The SPA bundle must land in
`public/frontend/` on a clean `tethys install`, and the served page at the
Tethys app URL must load and run the full wizard with no console/asset errors.

## Context

- FE1–FE5 built the full React SPA (Upload → Running → Results) on Tethys/Django.
- `vite.config.ts`: production `base: '/apps/fimeval-gui/'`,
  `build.outDir = ../tethysapp/fimeval_gui/public/frontend`, `entryFileNames: 'main.js'`,
  CSS → `main.css`, `chunkFileNames: 'chunks/[name].js'`.
- The Tethys template `tethysapp/fimeval_gui/templates/fimeval_gui/index.html`
  loads the bundle via `{% static tethys_app|public:'frontend/main.css' %}` and
  `frontend/main.js`, into `<div id="root">`.
- **Recon:** `npm run build` succeeds and emits `index.html` (~0.4kB), `main.css`
  (~8kB), `main.js` (~201kB) — a single bundle, no chunks.
- `public/frontend/*` is gitignored (only `.gitkeep` tracked); build artifacts are
  not committed.
- `install.yml` lists `nodejs` as a conda dependency but its `post:` section is
  **empty** — so a clean `tethys install` installs Node but never builds the
  frontend, leaving `public/frontend/` empty and the SPA unservable.
- **Tethys `post:` mechanism** (confirmed in `tethys_cli/install_commands.py`):
  each `post` entry is resolved as `install.yml_dir / <entry>`; `.py` entries run
  via `sys.executable <path>`, everything else via `Popen(str(path), shell=True)`
  with no explicit cwd. So a shell post-script must be executable, have a shebang,
  and not assume a working directory.

## Decision

Build the frontend at install time via a `post:` hook (chosen over committing the
generated bundle or relying on a manual build). Node is already an `install.yml`
conda dep — this was the intent. Artifacts stay out of git; the build is
reproducible from source via the committed `package-lock.json`.

## Changes

### 1. `scripts/build_frontend.sh` (new, repo root, mode 100755)

Self-locating (works regardless of the `tethys install` cwd):

```bash
#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../reactapp"
npm ci
npm run build
```

- `npm ci` for a reproducible install from `package-lock.json`.
- `npm run build` = `tsc -b && vite build` → emits to `public/frontend/`.
- Committed executable (mode `100755`) so Tethys' `Popen(..., shell=True)` can run
  it directly via its shebang.

### 2. `install.yml` — wire the post hook

Replace the empty `post:` with:

```yaml
post:
  - scripts/build_frontend.sh
```

The entry resolves to `<repo>/scripts/build_frontend.sh` (relative to `install.yml`).

## Production-Serve Verification (no code change expected)

- The Tethys template's two `{% static %}` references (`frontend/main.css`,
  `frontend/main.js`) match the build's emitted filenames. ✓
- Single bundle, no code-split chunks; the Alan Sans `@import` is an absolute
  Google-Fonts URL; all API calls use absolute `/apps/fimeval-gui/api/...` paths —
  so `base: '/apps/fimeval-gui/'` has no fragile relative-asset references to
  resolve at runtime. ✓
- CSRF: the Tethys-served page is same-origin, so Django's Origin check passes
  (unlike the Vite `:5173` dev origin); `ensureCsrf()` seeds the `csrftoken`
  cookie on mount.

## Out of Scope / Notes

- The Vite-built `index.html` in `public/frontend/` is unused (Tethys serves its
  own template) and is gitignored/regenerated — left as-is.
- Build artifacts remain gitignored (built at install).
- No frontend test framework; no backend changes (69 backend tests unaffected).
- A full `tethys install -d` to watch the post-hook fire end-to-end is **optional**
  for now (heavy; demo is today) — the standalone script run proves the build.

## Testing / Verification

- Run `scripts/build_frontend.sh` standalone → confirms it produces
  `public/frontend/main.js` + `main.css`.
- Confirm `install.yml` is valid YAML and the committed script mode is `100755`
  (`git ls-files --stage scripts/build_frontend.sh` → `100755`).
- Backend suite still green: `tethys manage test tethysapp/fimeval_gui/tests` (69).
- **Manual end-to-end on the Tethys-served page (`:8000`)**: hard-refresh; run a
  full Upload → Running → Results evaluation; download an output; confirm
  DevTools → Console has no errors and Network shows all assets (and `main.js` /
  `main.css`) returning 200.
- *(Optional)* `tethys install -d` and confirm "Running post installation
  tasks…" builds the frontend.
