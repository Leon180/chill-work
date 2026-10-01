# chill-work

A local, single-screen **work panel** for supervising a fleet of background AI coding agents —
see what each session is doing, what's waiting on you, decide in place, and keep the fleet healthy.

Private, personal project. Extracted from a larger orchestration system into a clean,
self-contained repo. See [docs/BOUNDARY-DESIGN.md](docs/BOUNDARY-DESIGN.md) for the plan.

> **Status: self-contained (P1–P3 done).** Panel + dispatch engine + orchestrator + hooks +
> eval + a generic skill library are all bundled — runs with no external install. See
> [docs/P2-STATUS.md](docs/P2-STATUS.md).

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
- `orchestrator/` — `orch.sh` CLI, control/steer, projects-registry logic.
- `hooks/` — guard hooks (block-cd, block-dangerous-git, deliver-inbox).
- `eval/` — append-only event stream + metrics (success-rate / latency).
- `skills/` — 12 generic agent skills (research, grilling, verify-premises, codebase-sweep, …).
- `docs/` — design, ADRs, status.

## Configuration

Config lives in `config.json` per component (gitignored, local-only); copy from the tracked
`*.example.json`. No secrets in the repo; tokens are entered at runtime.
See [.env.example](.env.example).

## Tests

CI (`.github/workflows/ci.yml`) runs the panel suite per-file + dispatch/orchestrator/eval
green suites (~130 tests). Config-coupled integration tests (`test_v2`, `test_k2b`) need
hermetic fixtures first — see [docs/P2-STATUS.md](docs/P2-STATUS.md).

## Roadmap

P1 panel ✅ · P2 engine (dispatch/orchestrator/hooks/eval) ✅ · P3 generic skills ✅ ·
P4 `install.sh` ✅ · **P5 package as an app** (next) · plus the hermetic-fixture follow-up.
