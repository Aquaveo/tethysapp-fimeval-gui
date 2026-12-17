# FIMEVAL-FE6 — Production Build + Tethys Serving Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the production SPA build reproducible on a clean `tethys install` (via a post-install hook) and verify the Tethys-served app runs end-to-end.

**Architecture:** Add an executable, self-locating `scripts/build_frontend.sh` that runs `npm ci && npm run build` in `reactapp/`, and wire it into `install.yml`'s `post:` hook. Build artifacts stay gitignored (built from source at install). No application code changes — the rest is verification.

**Tech Stack:** Tethys 4 install pipeline (`install.yml` `post:`); Node/npm + Vite build; bash.

---

## Project-Specific Constraints (read before starting)

- **Tethys `post:` mechanism** (confirmed in `tethys_cli/install_commands.py`): each `post` entry resolves to `install.yml_dir / <entry>` (i.e. relative to the repo root, where `install.yml` lives). `.py` entries run as `sys.executable <path>`; everything else runs as `Popen(str(path), shell=True)` with **no explicit cwd**. So a shell post-script MUST: be executable (mode `100755`), start with a shebang, and NOT assume a working directory (locate itself instead).
- `package-lock.json` is committed → `npm ci` works and is reproducible.
- `public/frontend/*` is gitignored (only `.gitkeep` tracked) and stays that way — the bundle is built at install, not committed.
- No backend code changes; no frontend test framework. The backend suite (69 tests) must remain green (it's unaffected, but we confirm).
- The Vite-built `index.html` inside `public/frontend/` is unused (Tethys serves its own template `templates/fimeval_gui/index.html`) — leave it; it's gitignored and regenerated each build.

## File Structure

- **Create `scripts/build_frontend.sh`** (repo root, mode `100755`) — the install-time frontend build.
- **Modify `install.yml`** — populate the empty `post:` with the script path.

## Git / Commit Convention (project-specific)

**Commits require explicit user go-ahead; the user tests manually first.** No per-task commits. Implement, run the verification, then hand off for the manual `:8000` end-to-end check. One commit at the end after the user approves (Task 3).

---

### Task 1: Add the install-time build script

**Files:**
- Create: `scripts/build_frontend.sh`

- [ ] **Step 1: Create `scripts/build_frontend.sh`**

```bash
#!/usr/bin/env bash
# Build the React SPA into tethysapp/fimeval_gui/public/frontend.
# Invoked by install.yml's `post:` hook on `tethys install`, which runs this via
# Popen(path, shell=True) with no working directory — so locate ourselves and
# never rely on cwd.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../reactapp"

npm ci
npm run build
```

- [ ] **Step 2: Make it executable (mode 100755)**

Run: `chmod +x /home/rragh/tethysdev/tethysapp-fimeval-gui/scripts/build_frontend.sh`
Then stage it so git records the exec bit:
Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && git add scripts/build_frontend.sh && git ls-files --stage scripts/build_frontend.sh`
Expected: the line begins with `100755` (not `100644`).

- [ ] **Step 3: Run the script standalone to confirm it builds**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && ./scripts/build_frontend.sh 2>&1 | tail -8`
Expected: `npm ci` completes, then Vite prints the build summary (`✓ built in …`), emitting `main.js` + `main.css` to `tethysapp/fimeval_gui/public/frontend/`.

- [ ] **Step 4: Confirm the bundle landed**

Run: `ls /home/rragh/tethysdev/tethysapp-fimeval-gui/tethysapp/fimeval_gui/public/frontend/`
Expected: `index.html`, `main.css`, `main.js` (plus `.gitkeep`).

---

### Task 2: Wire the post-install hook

**Files:**
- Modify: `install.yml`

- [ ] **Step 1: Populate the empty `post:` section**

The bottom of `install.yml` currently is:

```yaml
  pip:
    - boto3
    - "moto[s3]"
    - "dask[distributed]"

post:
```

Change the `post:` line to a list with the build script:

```yaml
  pip:
    - boto3
    - "moto[s3]"
    - "dask[distributed]"

post:
  - scripts/build_frontend.sh
```

(The path is resolved relative to `install.yml`'s directory — the repo root — so `scripts/build_frontend.sh` points at the file created in Task 1.)

- [ ] **Step 2: Confirm `install.yml` is valid YAML and the entry parses**

Run:
```bash
cd /home/rragh/tethysdev/tethysapp-fimeval-gui && python -c "import yaml; d = yaml.safe_load(open('install.yml')); print('post =', d['post'])"
```
Expected: `post = ['scripts/build_frontend.sh']`

---

### Task 3: Verify and commit (await user go-ahead)

**Files:** none (verification + git)

- [ ] **Step 1: Backend suite still green**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys manage test tethysapp/fimeval_gui/tests`
Expected: all pass (69) — confirms nothing regressed (no backend change, sanity only).

- [ ] **Step 2: Confirm working tree + script mode**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && git status --short && git ls-files --stage scripts/build_frontend.sh`
Expected: `install.yml` modified, `scripts/build_frontend.sh` added at mode `100755`; `public/frontend/` artifacts do NOT appear (gitignored).

- [ ] **Step 3: Manual end-to-end on the Tethys-served page**

Prereq: Tethys (`:8000`), Dask scheduler + worker, MinIO running; logged in. The bundle is already built (Task 1). Hard-refresh `http://127.0.0.1:8000/apps/fimeval-gui/` and confirm:
- The page loads the SPA (heading "FIMeval", stepper on step 1). DevTools → Network: `main.js` + `main.css` (and the Alan Sans font) return 200; no 404s.
- Full flow works: upload benchmark + candidate(s), method, "Upload & Run" → Running (spinner, polling) → auto-advance to Results.
- Results shows the headline cards + metrics table; a Download saves a file; "Start New Evaluation" resets.
- DevTools → Console shows no errors.

- [ ] **Step 4: (Optional) Confirm the post-hook fires on a real install**

Run: `cd /home/rragh/tethysdev/tethysapp-fimeval-gui && tethys install -d`
Expected: output includes "Running post installation tasks…" and the Vite build summary. (Optional/heavier — the standalone run in Task 1 already proves the build; skip if mid-demo.)

- [ ] **Step 5: Commit (only after user approval)**

```bash
git add .
git commit -m "build: FIMEVAL-FE6 build frontend on install via post hook

Add scripts/build_frontend.sh (npm ci && npm run build in reactapp) and wire
it into install.yml's post: hook so a clean 'tethys install' builds the SPA
into public/frontend (which stays gitignored). Self-locating + executable so
Tethys' Popen(path, shell=True) runs it regardless of cwd. Verified the
production build is served correctly end-to-end on the Tethys page.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

- [ ] **Step 6: Push (only after user approval)**

```bash
git push
```

---

## Self-Review

**Spec coverage** (against `2026-06-08-fimeval-fe6-production-build-serving-design.md`):
- `scripts/build_frontend.sh` (self-locating, `npm ci` + `npm run build`, mode 100755, shebang) → Task 1 ✓
- `install.yml` `post:` → `- scripts/build_frontend.sh` → Task 2 ✓
- Standalone build produces `public/frontend/main.js` + `main.css` → Task 1 Steps 3–4 ✓
- `install.yml` parses; post entry correct → Task 2 Step 2 ✓
- Committed script mode `100755` → Task 1 Step 2 + Task 3 Step 2 ✓
- Backend suite green (69) → Task 3 Step 1 ✓
- Manual `:8000` end-to-end (flow, download, assets 200, no console errors) → Task 3 Step 3 ✓
- Optional `tethys install -d` post-hook check → Task 3 Step 4 ✓
- Artifacts stay gitignored; stray `index.html` left as-is → covered by Task 3 Step 2 (artifacts absent) + Constraints note ✓

**Placeholder scan:** No plan-placeholders; the script and the `install.yml` edit are shown in full with exact commands + expected output.

**Type/consistency:** The `post:` entry `scripts/build_frontend.sh` matches the file created in Task 1 and resolves relative to `install.yml` (repo root). The script `cd "$SCRIPT_DIR/../reactapp"` correctly targets `reactapp/` from `scripts/`. `npm ci` relies on the committed `package-lock.json`. No code symbols to cross-check (no app code changes).

**Ordering note:** Task 1 before Task 2 so the script exists before `install.yml` references it; both must land before the Task 3 commit. No coupling traps (no TS contract changes).
