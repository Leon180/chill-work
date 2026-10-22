# Modules and local profiles

This repository has two versioning layers. Keep executable behavior in versioned source; keep machine-, account-, and project-specific values in a local profile.

## What belongs where

| Kind | Current location | Versioning rule |
|---|---|---|
| Reusable Claude Code extension with its own install/remove lifecycle | `mods/<name>/` | Own `plugin.json` version, `CHANGELOG.md`, tests, and a `<name>--vX.Y.Z` tag when behavior changes. |
| Agent instruction bundles | `skills/` | Track versions and history in `skills/VERSIONS.json`; add evals where behavior warrants them. |
| Core application behavior and scripts | `dispatch/`, `orchestrator/`, `hooks/`, `panel/`, `pets/` | Version with the repository release. Do not create a separate mod just because a component happens to be a shell script. |
| Personal machine, account, integration, or project values | Local `config.json`, `*.local.*`, user config directory | Keep out of Git. Track only examples, schemas, and generic defaults. |
| Temporary migration or live-state patch | Local patch/archive files | Do not treat a patch as a package. Once the behavior is understood and reusable, move its implementation into core or a mod and retire the patch. |

## Current inventory

- `mods/chill-guards` is the existing standalone mod. Its `plugin.json` is the version source; its changelog records behavior changes; its install/uninstall scripts preserve settings-hook ordering. The documented rollback anchor is `chill-guards--vX.Y.Z`.
- `skills/` already has a central version/history file at `skills/VERSIONS.json`.
- `dispatch/`, `orchestrator/`, and `hooks/` are shipped as part of Chill Work. Their scripts and templates are covered by the repository commit and release tag, not by an independent mod version.
- `dispatch/config.json` and `orchestrator/config.json` are ignored local configuration. They contain environment-specific integration and project registration values. The tracked `*.example.json` files are the shareable starting point.
- The private overlay patterns `worker-settings.local.json`, `worker-contract.local.md`, and `review-common.local.md` are described in `docs/PHASE1-SYNC.md`. Keep their project-specific rules local; promote only generic, reusable behavior into a tracked module.

## Promotion rule

Promote a local script or setting into `mods/<name>/` when it has reusable behavior and an independent enable/disable or upgrade lifecycle. A mod should include:

1. A manifest with its name and version.
2. A changelog entry describing the behavior change.
3. A reversible installer/uninstaller, or an explicit statement that no install step is needed.
4. Tests or a documented manual verification procedure.
5. Configuration examples with placeholders, never real credentials or account-specific values.

Keep values such as repository identities, team/user IDs, local paths, backup destinations, and project-specific command allowlists in the local profile. The mod may define the schema and defaults, but must read those values from the local profile. When the mod changes, bump its own version and tag it; when the core app changes, use the repository release. This lets a machine keep a chosen mod version while the app advances.

## Snapshot boundary

Repository snapshot tags preserve tracked source only. They do not include ignored local configuration, generated state, or untracked migration material. To reproduce a setup on another machine, install the tagged source and fill in the local profile from the tracked examples; never copy a real profile into a public release.
