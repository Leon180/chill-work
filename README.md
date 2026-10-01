# chill-work

A local, single-screen **work panel** for supervising a fleet of background AI coding agents —
see what each session is doing, what's waiting on you, decide in place, and keep the fleet healthy.

Private, personal project. Extracted from a larger orchestration system; being rebuilt into a
clean, downloadable repo. See [docs/BOUNDARY-DESIGN.md](docs/BOUNDARY-DESIGN.md) for the plan.

> **Status: P1 — panel extracted and running.** The dispatch/orchestrator engine, skills, hooks
> and eval harness come in later phases (P2–P5 in the design doc). For now the panel runs against
> an installed dispatch skill via `DISPATCH_DIR`.

## Quick demo

```bash
./demo.sh            # isolated demo data, opens your browser
```

Requires `python3` (3.12+ recommended) and an installed orchestrator dispatch skill
(`DISPATCH_DIR`, default `~/.claude/skills/dispatch` — bundled into this repo in P2).
The demo uses `./demo-data/` and never touches your real `~/.claude` data. To see your real
fleet, point `PANEL_SESSIONS_DIR` / `PANEL_JOBS_DIR` at `~/.claude` before running.

## What's inside (P1)

- `panel/` — the panel: a stdlib-only Python HTTP server (`panel.py`) + vanilla JS front-end
  (`js/`, `*.html`), no build step, CSP-enabled, strong-auth endpoints.
- `panel/tests/` — 20 unit-test files + browser tests + mutation tests.
- `docs/` — design docs and ADRs.

## Configuration

The panel is configured by environment (`PANEL_*`) and per-feature `config.json` files.
See [.env.example](.env.example) and [panel/config.example.json](panel/config.example.json).
No secrets live in the repo; tokens (Slack, etc.) are entered at runtime.

## Tests

Each test file is isolated; run them per-file (they share process-global path constants, so a
single `discover` run cross-contaminates — CI runs them per-file):

```bash
cd panel
for f in tests/test_*.py; do python3 -m unittest discover -s tests -p "$(basename "$f")"; done
```

## Roadmap

P1 panel ✅ · P2 orchestrator + dispatch + hooks + eval · P3 generic skills ·
P4 `install.sh` (clone-and-run) · P5 package as an app. Details in the design doc.

## Design

- [docs/BOUNDARY-DESIGN.md](docs/BOUNDARY-DESIGN.md) — engine/config separation, per-component classification.
- [docs/UI-REFERENCES.md](docs/UI-REFERENCES.md) — UI/UX references and the variant-testing rule.
- [panel/docs/adr/](panel/docs/adr/) — architecture decision records.
