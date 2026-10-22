# Release process

Chill Work uses two coordinated steps: GitHub creates the versioned source release, then the local release manager builds and switches an immutable install.

## Version and GitHub release

1. Merge feature work into `main` with Conventional Commit messages (`feat:`, `fix:`, `feat!:` / `BREAKING CHANGE:`).
2. The existing CI suites must pass on the `main` push before the release job runs.
3. Release Please opens or updates a release PR with the next semantic version and changelog. Merging that PR creates a `vX.Y.Z` tag and GitHub Release.
4. The manifest uses `0.3.0` as the starting version; the bootstrap SHA excludes older repository history. Release Please chooses the first tag above that baseline from Conventional Commits after the current main baseline (the included `feat` commits normally produce a minor bump).

Version rules follow Conventional Commits: `fix` increments patch, `feat` increments minor, and breaking changes increment major. A plain merge or non-release commit does not force a release.

## Local install and rollback

The GitHub tag identifies the source commit. It does not restart a local service. Build the immutable local release from that tagged commit with `release/chill_release.py build <tag> --repo <checkout> --version <version>`, verify it, inspect the diff against the current install, and use the local switch flow. The switch tool runs a self-test and automatically restores the previous release if that check fails. Control-plane changes still require an explicit switch; UI-only auto-switch remains disabled by default.

Port `8799` is currently a separately launched canary checkout and is not registered as a `chill-release` switch target. The automated version workflow does not touch it. After the tag is published, update it through a separate controlled canary step: preserve the current checkout, start the tagged release on the canary port, run its smoke check, and only then retire the old process. Do not use the `work` target for `8799`; that target points at the regular work install.

## First release review

The repository has `8799-baseline-2026-10-22` and `worker-pets-2026-10-22` snapshot tags. They identify the canary baseline and pet build; they are not semantic `vX.Y.Z` releases. Review the first Release Please PR and changelog before merging it. The manifest value `0.3.0` is a baseline, not a promise that the first published release will be exactly `v0.3.0`; verify the generated version and release notes in the PR.
