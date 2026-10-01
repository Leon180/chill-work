# P2 status — orchestrator + dispatch + hooks + eval brought in

Done (ADR 0022 / BOUNDARY-DESIGN P2):

- **Bundled** `dispatch/` (dispatch engine + hooks + worker contract/settings template),
  `orchestrator/` (orch.sh, control, capacity wiring, projects registry logic),
  `hooks/` (block-cd, block-dangerous-git, deliver-inbox — dereferenced from symlinks),
  `eval/` (events + metrics + schema).
- **Scrub: verified clean** — zero company identifiers / secrets / PII across all four dirs
  (removed the dispatch skill's nested `.git` + worktrees, real `config.json`,
  `worker-settings.json` artifact, board fixture; genericized slugs/orgs/IDs/paths/colleague
  names; `cat-cafe-panel` → `chill-work`).
- **Self-contained**: the panel now defaults `DISPATCH_DIR` to the bundled `dispatch/`;
  `demo.sh` seeds `config.json` from `config.example.json` on first run. Panel boots
  HTTP 200 with no external install.
- **Config templates**: `dispatch/config.example.json`, `orchestrator/config.example.json`
  (real `config.json` / `worker-settings.json` are gitignored, local-only).
- **Orchestrator ↔ dispatch wiring**: `config.V1_LIB` defaults to the sibling `dispatch/`
  so `capacity` / `inbox` resolve without configuration.

## Tests

Green (in CI):
- panel: 20 unit-test files (per-file).
- dispatch: `test_k2` (23), `test_next_action` (51), `test_wake_stuck` (17),
  `test_regression` (13).
- orchestrator: `test_k2_orch` (6).
- eval: `test_eval` (9).

## Known follow-ups (not yet in CI)

- **`orchestrator/test_v2.py`** (3 assertions) and **`dispatch/test_k2b.py`** (2 of 27) are
  **config-coupled integration tests** — they assert against a real projects registry,
  branch-drift state, and control flags. With the generic `config.example`, those specific
  scenarios don't hold. They need **hermetic fixtures** (each test sets up its own temp
  config + repos) before they can run in CI. Tracked here; excluded from CI meanwhile.
- Bringing in the generic skills (P3) and `install.sh` (P4) are the next phases.
