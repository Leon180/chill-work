# chill-work

A local, single-screen **work panel** for supervising a fleet of background AI coding agents —
see what each session is doing, what's waiting on you, decide in place, and keep the fleet healthy.

Private, personal project. Extracted from a larger orchestration system into a clean,
self-contained repo. See [docs/BOUNDARY-DESIGN.md](docs/BOUNDARY-DESIGN.md) for the plan.

> **Status: self-contained, synced with the live install as of 2026-10-07 (Phase 1).**
> Panel + dispatch engine + orchestrator (multi-instance, hardware monitor) + hooks + eval +
> tech radar + a versioned skill library — runs with no external install. See
> [docs/PHASE1-SYNC.md](docs/PHASE1-SYNC.md) (what was synced, what was not, cutover steps).

## Quick start

```bash
./install.sh         # seed config from templates, check deps
./demo.sh            # isolated demo data, opens your browser (port 8910+, not 8787)
```

Requires `python3` (3.12+ recommended). `demo.sh` uses `./demo-data/` and never touches your
real `~/.claude`. To see your real fleet, `export PANEL_SESSIONS_DIR=~/.claude/sessions` (and
`PANEL_JOBS_DIR`) before running.

## What's inside

- `panel/` — the panel: stdlib-only Python HTTP server + vanilla JS front-end (no build step,
  CSP, strong-auth endpoints). 20 unit-test files + browser + mutation tests.
- `dispatch/` — dispatch engine (capacity, verify/auto-verify, inbox, next-action, …) + the
  worker contract/settings template. Script-style tests (`python3 test_*.py`).
- `orchestrator/` — `orch.sh` CLI, control/steer, projects-registry logic, multi-instance
  harness (`orch-instance`), hardware monitor (`hwmon.py`, see `HWMON-DESIGN.md`).
- `hooks/` — guard hooks (block-cd, block-dangerous-git, deliver-inbox).
- `eval/` — append-only event stream + metrics (success-rate / latency).
- `radar/` — weekly external tech radar (first-party sources → candidate proposals).
- `skills/` — 17 agent skills, versioned in `skills/VERSIONS.json` (evals where present).
- `mods/` — reusable extensions with their own install lifecycle and version tags; machine- and project-specific values stay in local config.
- `tools/` — `scrub_scan.py`: company-identifier scan (private rules live outside the repo).
- `docs/` — design, ADRs, status.

## Single-file run

Package the whole repo into one portable file and run it anywhere python3 lives —
no clone, no install:

```bash
python3 build.py            # produces dist/chill-work.pyz (~5 MiB, stdlib only)
python3 dist/chill-work.pyz # copy that one file anywhere, then run it
```

The `.pyz` is a self-extracting launcher, not a naive zipapp: the panel serves its
HTML/JS by opening files relative to `__file__`, which cannot work from inside a zip.
So `__main__.py` extracts the bundle once to `~/.cache/chill-work/<content-hash>/`
(re-runs reuse it), seeds each `config.json` from its `*.example.json`, and launches
`panel/panel.py` from the extracted tree. Env overrides pass through
(`PANEL_PORT`, `PANEL_HEADLESS`, `PANEL_SESSIONS_DIR`, `DISPATCH_DIR`, …). `dist/` is a
build artifact (gitignored); commit `build.py`, not the binary.

## Configuration

Config lives in `config.json` per component (gitignored, local-only); copy from the tracked
`*.example.json`. No secrets in the repo; tokens are entered at runtime.
See [.env.example](.env.example).

## Tests

CI (`.github/workflows/ci.yml`) runs the panel suite per-file, every dispatch / orchestrator /
eval / hook / radar / skills / tools suite, and the identifier scan; hwmon tests run on a macOS
job. 45 suites, all green locally. Private config overlays (`*.local.*`, see
[docs/PHASE1-SYNC.md](docs/PHASE1-SYNC.md) §3) are gitignored.

## Roadmap

P1 panel ✅ · P2 engine (dispatch/orchestrator/hooks/eval) ✅ · P3 generic skills ✅ ·
P4 `install.sh` ✅ · P5 package as an app (single-file `.pyz`) ✅ · Phase 1 live sync ✅ ·
cutover (live → this repo as single source) pending — see PHASE1-SYNC §5.
