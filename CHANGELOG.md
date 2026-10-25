# Changelog

## [0.13.0](https://github.com/Leon180/chill-work/compare/v0.12.0...v0.13.0) (2026-10-25)


### Features

* **p1:** bus-maintenance covers every instance and is installed by converge (PR-6) ([13aef53](https://github.com/Leon180/chill-work/commit/13aef530eb75abb6c183f948fde57add7706909a))
* **p1:** bus-maintenance per instance, installed by converge (PLAN-P1 PR-6) ([cfd87d3](https://github.com/Leon180/chill-work/commit/cfd87d3d13a8d890ba0874fd6a6a3358104f56d5))
* **p1:** daily reconciliation + metrics by attempt (PLAN-P1 PR-5) ([97da861](https://github.com/Leon180/chill-work/commit/97da8616b193f3d0b84eb200634627988d064374))
* **p1:** daily reconciliation across records; metrics by attempt (PR-5) ([ed3948f](https://github.com/Leon180/chill-work/commit/ed3948f0d5468fdb5811f7dfca72c2e6d7c7221a))

## [0.12.0](https://github.com/Leon180/chill-work/compare/v0.11.0...v0.12.0) (2026-10-25)


### Features

* **p1:** per-attempt cost into the bus + current-model prices (PLAN-P1 PR-4a) ([5ea3e29](https://github.com/Leon180/chill-work/commit/5ea3e29597d21b6a44519eae34262637bdb06def))
* **p1:** per-attempt cost into the bus, current-model prices (PR-4a) ([d9cbd94](https://github.com/Leon180/chill-work/commit/d9cbd94b2bd8a4539d2038591490c62794d33cdb))
* **p1:** stage_runs projection + outcome/fail_reason + replies_view fix (PLAN-P1 PR-4b) ([b3c5361](https://github.com/Leon180/chill-work/commit/b3c5361e095d33b7f5fff465860ed90512346eb5))
* **p1:** stage_runs projection with outcome and fail_reason; replies_view fix (PR-4b) ([6e2a33c](https://github.com/Leon180/chill-work/commit/6e2a33cdc74055eb084bfa1a7ad555cdfce0063b))

## [0.11.0](https://github.com/Leon180/chill-work/compare/v0.10.0...v0.11.0) (2026-10-25)


### Features

* **p1:** close records on every closing path (PLAN-P1 PR-3) ([1102857](https://github.com/Leon180/chill-work/commit/1102857c4f5cda512ab709ef38c2a0e1240b6f15))
* **p1:** every close path writes close records (PR-3) ([598cce6](https://github.com/Leon180/chill-work/commit/598cce6ef0cd99c9d619952876336bfa948c262a))

## [0.10.0](https://github.com/Leon180/chill-work/compare/v0.9.0...v0.10.0) (2026-10-25)


### Features

* **p1:** attempt id across all records (PLAN-P1 PR-1) ([e65fc5a](https://github.com/Leon180/chill-work/commit/e65fc5abcd226c778cc566c17d14bfb9988d25f0))
* **p1:** attempt id ties intent, task.attempt, eval and verify records together (PR-1) ([c73b9a9](https://github.com/Leon180/chill-work/commit/c73b9a9c4c544ca32a6827fb807f72f9ce4bd9be))
* **p1:** task dedup + per-instance spool + cleanup (PLAN-P1 PR-2) ([c3aa3a0](https://github.com/Leon180/chill-work/commit/c3aa3a09dd1d5b857a2825cc46a23c57d4e60438))
* **p1:** task dedup, per-instance spool, one-off cleanup command (PR-2) ([74183ba](https://github.com/Leon180/chill-work/commit/74183ba0ac2e160f66d1867730b6677175d8e420))

## [0.9.0](https://github.com/Leon180/chill-work/compare/v0.8.0...v0.9.0) (2026-10-24)


### Features

* **config:** per-role model for orchestrator, worker and AI functions (§5.5 [#8](https://github.com/Leon180/chill-work/issues/8)) ([9e913ec](https://github.com/Leon180/chill-work/commit/9e913ec12be7af07431181b2619a4907585fa5ed))
* **config:** per-role model setting (§5.5 [#8](https://github.com/Leon180/chill-work/issues/8)) ([8b2a564](https://github.com/Leon180/chill-work/commit/8b2a5646c184f717f5c4bd9ac13c6434f3e9868c))
* **hooks:** generic secret-file guard (§5.2, §5.5 [#7](https://github.com/Leon180/chill-work/issues/7)) ([c8c97ec](https://github.com/Leon180/chill-work/commit/c8c97ec9a3e12596b333ec5406a542b4a512c46e))
* **hooks:** generic secret-file guard replaces the content-farm .env guard (§5.2, §5.5 [#7](https://github.com/Leon180/chill-work/issues/7)) ([f34650c](https://github.com/Leon180/chill-work/commit/f34650c68a0ea78b78655fc463abbd11a2cd6c7d))
* **tools:** PR/CI tools into the repo, configured not hardcoded (§5.2) ([152f51d](https://github.com/Leon180/chill-work/commit/152f51d36cae24f9abb12c2e136af516452946d8))
* **tools:** PR/CI tools move into the repo, repo and patterns from config (§5.2) ([b7d2133](https://github.com/Leon180/chill-work/commit/b7d21334c04f294da2c6fa38bf94932d677f2ad1))


### Bug Fixes

* **config:** data paths come from config, not hardcoded ~/lab (§5.2) ([5ffc125](https://github.com/Leon180/chill-work/commit/5ffc12559f844416b77938a2768e9729f7b4c1d2))
* **config:** data paths from config instead of hardcoded ~/lab (§5.2) ([5b6aed8](https://github.com/Leon180/chill-work/commit/5b6aed8caa3a7a50be6099cb20dd6488c31895a8))
* **tools:** escape \\d in ghconf docstring (SyntaxWarning) ([8c0c015](https://github.com/Leon180/chill-work/commit/8c0c01520c116014509fa88e86297fdbeeaf6a99))

## [0.8.0](https://github.com/Leon180/chill-work/compare/v0.7.2...v0.8.0) (2026-10-24)


### Features

* **panel:** auto-mode warning banner (§5.1 item 6, P0) ([72fc526](https://github.com/Leon180/chill-work/commit/72fc526e7fc9b9d024354335e09f5b0047a3f9d5))
* **release:** converge apply runs on its own; low-confidence actions ask a human ([1c4c275](https://github.com/Leon180/chill-work/commit/1c4c27532d2abd24a963028f44e0f65014711a78))
* **release:** converge repoints chill-guards marketplace to the release (P0) ([fcfa061](https://github.com/Leon180/chill-work/commit/fcfa06151b079ac182984cc9dd5deecd90e9e108))
* **release:** converge.py apply — fix drift rows with backup (P0) ([cb04e87](https://github.com/Leon180/chill-work/commit/cb04e875fe8d481d1f0632973062246070425699))

## [0.7.2](https://github.com/Leon180/chill-work/compare/v0.7.1...v0.7.2) (2026-10-24)


### Bug Fixes

* **dispatch:** point worker/orchestrator instructions at the release, not ~/orchestrator ([c16510b](https://github.com/Leon180/chill-work/commit/c16510bdeca9818990a2346da6bcb370701b0f9d))
* **dispatch:** point worker/orchestrator instructions at the release, not ~/orchestrator ([0cff497](https://github.com/Leon180/chill-work/commit/0cff4972b2f907d0e5f2f6633c8069b85bc03978))
* **orchestrator:** keep test mail out of the live desktop orchestrator's inbox ([8b68b26](https://github.com/Leon180/chill-work/commit/8b68b268f3d7181d89ec05a712499807b037c4c8))
* **orchestrator:** keep test mail out of the live desktop orchestrator's inbox ([7609fac](https://github.com/Leon180/chill-work/commit/7609fac275b178d8d2ef66d57fe34e21e8ca7202))

## [0.7.1](https://github.com/Leon180/chill-work/compare/v0.7.0...v0.7.1) (2026-10-24)


### Bug Fixes

* **orchestrator:** make borrowed v1 modules import under v2 (--doctor) ([e1e7f17](https://github.com/Leon180/chill-work/commit/e1e7f17d6a1ec680826ed0627edef818a5d7e306))
* **orchestrator:** make borrowed v1 modules import under v2 (--doctor) ([fff23f6](https://github.com/Leon180/chill-work/commit/fff23f683e8737412a751b30e1fb009b72c357ce))
* **panel:** only scan git risk for this instance's worktrees ([03a366a](https://github.com/Leon180/chill-work/commit/03a366ad748d09f977c266cd434728450054fad1))
* **panel:** only scan git risk for this instance's worktrees ([95e22e9](https://github.com/Leon180/chill-work/commit/95e22e9b1a1cdc25d4356064d76bfa577001a16a))
* **panel:** recognise the desktop app's claude binary in proctree ([4977e86](https://github.com/Leon180/chill-work/commit/4977e86206684064b1974450219669afabf06e1f))
* **panel:** recognise the desktop app's claude binary in proctree ([afce8e6](https://github.com/Leon180/chill-work/commit/afce8e6bb8db53c785ac0163e803210ead6189b7))

## [0.7.0](https://github.com/Leon180/chill-work/compare/v0.6.1...v0.7.0) (2026-10-24)


### Features

* **engine:** let a desktop-app session be an instance's orchestrator ([cf8735c](https://github.com/Leon180/chill-work/commit/cf8735c0648f059640eb267ba9017d122986e31d))
* **engine:** register orchestrators of any kind (bg job, desktop session) ([d517e2a](https://github.com/Leon180/chill-work/commit/d517e2a755c7a0242e7b9ca2e3c02b8b9f382d1b))
* **panel:** show a desktop-app orchestrator without a terminal ([ba5a464](https://github.com/Leon180/chill-work/commit/ba5a4645a64db931935a303b4b24c45d3c9facc5))
* **panel:** show a registered interactive (desktop-app) orchestrator without a terminal ([40dc2f7](https://github.com/Leon180/chill-work/commit/40dc2f7d809a82034c6c72374efe5eefa207858d))

## [0.6.1](https://github.com/Leon180/chill-work/compare/v0.6.0...v0.6.1) (2026-10-23)


### Bug Fixes

* **release:** converge no longer requires panel.local_git_dir ([444b939](https://github.com/Leon180/chill-work/commit/444b9397c9824ef55ca049f38084b449d1650a0e))
* **release:** converge R2 key optional; T6 waits one hwmon interval ([3680abe](https://github.com/Leon180/chill-work/commit/3680abe31d0ab1795b9ff22b35347343785be753))
* **release:** T6 waits one hwmon sample interval, not a fixed 30s ([f134b50](https://github.com/Leon180/chill-work/commit/f134b500fcfe535ab55a053b7955a9c40ce84d5f))

## [0.6.0](https://github.com/Leon180/chill-work/compare/v0.5.0...v0.6.0) (2026-10-23)


### Features

* **dispatch:** permission-mode switch for workers, default auto ([0cd91a8](https://github.com/Leon180/chill-work/commit/0cd91a8bc9fce9da79140d7dc6e722fcef25ec93))
* **dispatch:** permission-mode switch for workers, default auto ([30e8a02](https://github.com/Leon180/chill-work/commit/30e8a02ecd9eb8619bf337019a48025c8040d9fb))
* **release:** selftest and converge cover the B3/B5 end state ([42c6a8d](https://github.com/Leon180/chill-work/commit/42c6a8dfa57f68f133b5e705360f8d9bc7ca4b20))
* **release:** selftest and converge cover the B3/B5 end state ([db825e6](https://github.com/Leon180/chill-work/commit/db825e6c57e73032f3156f4f30c9febb618684ae))


### Bug Fixes

* **engine:** find private files when running from a read-only release ([3b7dde9](https://github.com/Leon180/chill-work/commit/3b7dde94895eedca6afad38c27cfba099fb86ec5))
* **engine:** find private files when running from a read-only release ([70e383f](https://github.com/Leon180/chill-work/commit/70e383f608cf7af5ce29cfc61607aebd854824c6))
* **orchestrator:** point engine tools at the release, add --review-common ([1fc1a03](https://github.com/Leon180/chill-work/commit/1fc1a03f0a1e62817ea9be5769dc14fc5b180399))
* **orchestrator:** point engine tools at the release, add --review-common ([307e02b](https://github.com/Leon180/chill-work/commit/307e02b118a982aa8fd6d3c1ea2661ea898e8ef2))

## [0.5.0](https://github.com/Leon180/chill-work/compare/v0.4.0...v0.5.0) (2026-10-23)


### Features

* **release:** converge check reports machine drift against the release layout ([d270947](https://github.com/Leon180/chill-work/commit/d27094709ee4435fc73ce1b16bd03f3f39baae1f))
* **release:** converge check reports machine drift against the release layout ([79a627f](https://github.com/Leon180/chill-work/commit/79a627f3594da3405849d0592d6a4b3c8ec94b43))
* **release:** switch any registered instance; scripts run from their own dir ([a23d839](https://github.com/Leon180/chill-work/commit/a23d839bccfff96bd35c45d2850bb762390cd586))
* **release:** switch any registered instance; scripts run from their own dir ([2b7bc93](https://github.com/Leon180/chill-work/commit/2b7bc93dfa991c86f9ac0d48555a79e5d880ef10))


### Bug Fixes

* **config:** one source of defaults, matching live tuning ([4fb9f25](https://github.com/Leon180/chill-work/commit/4fb9f2551ac25878761d3c8dd56385759efeaa92))
* **config:** one source of defaults, matching live tuning ([806c9b1](https://github.com/Leon180/chill-work/commit/806c9b1fb77b9118c47c5ffe9b02148b927516cd))
* **panel:** bound worker-pets state refresh ([f3c053c](https://github.com/Leon180/chill-work/commit/f3c053c1cadf5a3066e986aa9b1000b97210e932))
* **panel:** keep worker-pets state refresh responsive ([50f48f4](https://github.com/Leon180/chill-work/commit/50f48f424fb0f785a4d11e5f2e7c04ad3d377a9e))


### Performance Improvements

* **panel:** cut /api/state cost — transcript mtime index, bounded risk scans, single-flight state() ([3a31a21](https://github.com/Leon180/chill-work/commit/3a31a213504a5c084b181f7d4825540ef673b1f3))
* **panel:** cut /api/state cost — transcript mtime index, bounded risk scans, single-flight state() ([7eb0570](https://github.com/Leon180/chill-work/commit/7eb0570d551c3b0792d713191953717bfb5a1007))

## [0.4.0](https://github.com/Leon180/chill-work/compare/v0.3.0...v0.4.0) (2026-10-22)


### Features

* **bus:** one event-bus DB per instance (instances bus_path; panel binds EVENT_BUS_DB) ([043ec8b](https://github.com/Leon180/chill-work/commit/043ec8bed10c3bee9fff57fa323cb943fc13a98d))
* **delivery:** handle worker interrupts between tool calls ([395613d](https://github.com/Leon180/chill-work/commit/395613dc2aeb34905436f56169987819b9676348))
* **delivery:** inbox|interrupt modes; Leon's review comments always point the orchestrator ([956cd80](https://github.com/Leon180/chill-work/commit/956cd804fde6e00d6753a7a14d9f0c9febac23a7))
* **delivery:** wake queue for interrupt messages, run by the orchestrator ([e7987a4](https://github.com/Leon180/chill-work/commit/e7987a4259a90e838168ebc77a8b8dc1598d9441))
* **hwmon:** route alerts by instance (process tree -&gt; session -&gt; instance) ([b3fb4dd](https://github.com/Leon180/chill-work/commit/b3fb4dd7463a34530e825c5300020dda4a7b61ad))
* **instances:** export/import an instance + move-to-new-HOME rehearsal ([1b08f99](https://github.com/Leon180/chill-work/commit/1b08f99b64695c3191ef698082bd77671938cb6f))
* **instances:** instance root layout, CHILL_INSTANCE, orchestrator memory in the instance root ([c206079](https://github.com/Leon180/chill-work/commit/c20607993ca2592ca6cb0783f69a4914c784ca07))
* **instances:** migrate tool into the instance root (dry-run / apply / rollback) ([31517e7](https://github.com/Leon180/chill-work/commit/31517e724cd1b5e3134edeaa83d24e90ba6fa671))
* **orch-mail:** one store per instance; put routes by recipient/sender session ([0355457](https://github.com/Leon180/chill-work/commit/0355457246b947e795274629193e0b39db6f1ffb))
* **orch-mail:** resolve dispatch slugs / session names to an instance; assign command ([99aa384](https://github.com/Leon180/chill-work/commit/99aa384ccfb9db1917c2f976948c04d2d83c2d1d))
* **panel:** add worker-pets desktop overlay ([53e8d07](https://github.com/Leon180/chill-work/commit/53e8d07babc2b5b71ed1fd80dd2d5eda0cd57517))
* **panel:** work status counts only this instance; system load split into machine vs this orchestrator ([110818b](https://github.com/Leon180/chill-work/commit/110818b306f28bb9fe4bf2c80c2ea2169a504a0d))
* **pets:** add interactive worker pet fleet ([1d3bf83](https://github.com/Leon180/chill-work/commit/1d3bf8374371488ee875537332d0e464fddd0a44))
* **release:** chill-release tool, panel version/switch UI, pin processes to their release ([7f2726a](https://github.com/Leon180/chill-work/commit/7f2726a0d3e21393a3b4c4029c1eefdcc6c2aa61))
* **release:** config and rendered settings outside the release; stable hook paths; deny ~/.chill-work ([e44ad87](https://github.com/Leon180/chill-work/commit/e44ad87430fde69058a9b465dbbda5f2c2c3d592))
* **tracking:** adaptive poll interval and ClickUp 429 backoff ([6f8d3d3](https://github.com/Leon180/chill-work/commit/6f8d3d34215c534e5b630351050c3b3ecbc5ab05))
* **tracking:** ClickUp change feed -&gt; one orch-mail batch per round for the work orchestrator ([41934d3](https://github.com/Leon180/chill-work/commit/41934d37172df2d26a458e0aa1aecd446993f123))


### Bug Fixes

* **ci:** restore branch checks and release gates ([28f382e](https://github.com/Leon180/chill-work/commit/28f382e92e40fdad8f6115cbd759714a5eeba2ee))
* **ci:** seed panel configs and make temp path portable ([477adbc](https://github.com/Leon180/chill-work/commit/477adbc9e771898f2b321b309779bc77e1e7b965))
* **instances:** owner record at dispatch + evidence-based attribution; backfill tool ([c014db2](https://github.com/Leon180/chill-work/commit/c014db2efa1fca65e226f19611cdcce583d985e5))
* **isolation:** awaiting-human per instance, owner-based quotas; askguard and decisions CLI per instance ([f74d3f6](https://github.com/Leon180/chill-work/commit/f74d3f6466632feb174864c47f03a1f14071b3bf))
* **orch-mail:** put without a resolvable sender follows the calling session; lineage isolated with jobs dir ([a2037b3](https://github.com/Leon180/chill-work/commit/a2037b365dbcf42a13f4f708f113a0ca6145fe3d))
* **panel:** split hidden backlog and missing ids by instance too ([401be6f](https://github.com/Leon180/chill-work/commit/401be6f0a22ca2355b193b3e856eb3961463f811))
* **panel:** strict instance attribution in A-1; unattributed group; move misfiled decisions; clear stale deploy failure ([5fdd5f9](https://github.com/Leon180/chill-work/commit/5fdd5f90c97d56aafff6b80cc817da1cd3d9d83b))
* **release:** linked shared state dir; hwmon local config overlay ([544a48a](https://github.com/Leon180/chill-work/commit/544a48af35a7522dc65ab98721dc4b18e8aa4097))
