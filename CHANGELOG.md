# Changelog

All notable changes to **ForkOps Core** (`forkops-core`) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.9.4] - 2026-12-31

### Added

- **`Quarterly` (Default) | `Monthly` Forecast Horizon & Collapsible 3-Month Goals Breakdown (`src/forkops_core/time.py`, `packages/sales_forecast/*`, `src/forkops_core/goals/drawer.py`, `ui/shared/forecast-surface.js`, `ui/shared/goals-drawer.js`, `ui/design-system/goals-drawer.css`, `ui/dist/*`)**
  - Added canonical `PeriodSpec` and period-unit helpers (`normalize_period_unit`, `period_unit_for_label`, `period_ordinal`, `period_label_for_unit`, `prior_periods`, `resolve_period_spec`) in `time.py`.
  - Added `forecast_period: quarterly | monthly` (default `quarterly`) to `sales_forecast@v1` config, schema, and `Model & rules` → **Model basics**, making deal scoping, cross-period slip counting, create-and-close velocity, pacing run-rate, bitemporal backtesting, longitudinal accuracy, trajectory benchmarks, cadence guardrails (`weekly`/`biweekly` only in monthly mode), and UI copy period-unit-aware.
  - Enhanced the native `Goals & quotas` drawer to preserve explicit monthly periods (`FY27 Dec`, `Next month`, `Prior mo`, `<optgroup>` Quarters/Months picker) and added an Owner/Demo-only collapsible **Monthly breakdown** (`Nov` / `Dec` / `Jan`) inside Quarterly view with live rollup/unallocated reconciliation that auto-rolls up via `v_goals` (`dist/forkops-app.js` at `500,567 B`, within `502 KB` cap).

## [1.9.3] - 2026-12-30

### Added

- **Native `Model & rules` Screen Under `Sales Forecast` `⋯` Menu (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/package-v2-shell.js`, `src/forkops_core/mcp/executor.py`, `packages/sales_forecast/engine/views.py`, `ui/dist/*`)**
  - Added a native narrow-screen **`Model & rules`** view directly under `⋯` alongside `Weekly schedule`, `Team`, and `Goals & quotas` (zero cadence/deadline duplication), showing `Standard`, `Custom knobs`, or `<N> rules · <M> slots` right-aligned in the menu.
  - Surfaced 5 non-schedule **Model basics** upfront (`include_create_and_close`, `current_quarter_only`, `lookback_days` presets, `min_deal_amount`, `exclude_deal_types`) and grouped 20 **Advanced calibration & call triggers** (including `win_rate_multiplier` and `slip_discount_pct`) inside a collapsed disclosure drawer.
  - Exposed sanitized scalar `config` in `ui_payload` (omitting raw SQL/query fields) and wired two-phase `apply_package_edit(..., publish=True)` confirmation + seamless `_meta.package_v2_payload` handoff (`applyEditedMeta`) for auto-forked and forked workspaces, with read-only Viewer projection, raw-SQL redaction, and stock empty-state **`Ask Claude to add a rule`** discovery (`dist/forkops-app.js` at `497,216 B` under `502 KB` cap).

## [1.9.2] - 2026-12-30

### Changed & Fixed

- **Sales Forecast Home Polish (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Added the `%` of quota band to the `Forecast range` hover subline (**`51%–200% of quota · $5.96M spread`** when quota is set, falling back to **`$1.50M spread · 35% of forecast`** without quota) with matching screen-reader `aria-label`.
  - Removed the redundant top-right **Team** and **Goals** buttons from the Home masthead now that both live cleanly inside the `⋯` More menu, leaving only the deadline and `⋯` button.
  - Balanced desktop vertical spacing between **Closed won**, **Forecast**, and **Model P50** on the One Scale bench from lopsided `46px / 36px` to symmetrical `44px / 44px` (`--y0: 35px`, `--y1: 79px`, `--y2: 123px`, `height: 141px`), preserved symmetrical `36px / 36px` on mobile (`<= 570px`), and removed the unintended `transform` transition on `.reading` so mobile first-paint renders flush (`dist/forkops-app.js` at `486,582 B`).

## [1.9.1] - 2026-12-30

### Changed

- **Minimal v1 Sales Forecast `⋯` Menu & Decoupled Team / Weekly Schedule (`ui/shared/forecast-surface.js`, `packages/sales_forecast/engine/notifications.py`, `ui/dist/*`)**
  - Stripped the Sales Forecast `⋯` (`More`) menu down to 4 core items: **Weekly schedule**, **Team** (owners only; `Team roster` in demo), **Goals & quotas**, and **Refresh data** (live mode), removing the 10-item `Views` dump, `Workspace` group, `Field notes`, `Link Claude thread`, `Lock week X`, `Saved changes`, `Package settings`, `Customize view`, and section eyebrow headers while keeping all direct Home card drill-downs intact.
  - Decoupled **Team** (`setup_team`) from **Weekly schedule** (`setup_schedule`) so Team saves directly (**Save team**, preserving existing schedule), Weekly schedule → **Edit** saves directly (**Save schedule**, preserving existing team) and **Cancel** returns to Weekly schedule, with fresh draft isolation between screens.
  - Updated the unlinked reminder email tip in `packages/sales_forecast/engine/notifications.py` to remove the retired `More -> Link Claude thread` reference (`dist/forkops-app.js` at `486,608 B`, saving `1,084 B`).

## [1.9.0] - 2026-12-30

### Added & Changed (ForkOps 17 · M1–M3)

- **Generic Package Customization Runtime & Dynamic Engine Registry (`src/forkops_core/packages/rules.py`, `slots.py`, `registry.py`, `official.py`, `schema.py`, `compiler.py`, `engine_helpers.py`)**
  - Added bounded pure-`Decimal` declarative YAML rules (`rules.yaml`) with Gate 1 anti-bloat guard (11 fixed condition operators, max combinator depth 2, required metadata `id`/`label`/`step`/`reason`/`owner`, advisory `review_by`), per-deal trace recording, and exact sequential Expected Value waterfall attribution.
  - Added generic engine-declared `SqlSlotContract` (`slots:`) executed read-only via `forkops_package_reader` (`SAVEPOINT`, Viewer `row_scope`, `forkops.as_of_date`, 3000ms / 2,000-row Core caps, Gate 2 live dry-run schema/bounds check) across both `sales_analytics` (`deal_scope`, `pacing_curve`, `stage_weights`) and `sales_forecast` (`scope`, `amount`, `forecast_category`, `rollup`, `win_probability`, `create_and_close`, `risk_flags`), retaining `config_hooks.py` as a backwards-compatible deprecation shim.
  - Removed hard-coded `ALLOWED_EXTENDS`, registered `sales_analytics@v1` and `sales_forecast@v1` uniformly in `PackageRegistry` with `forkops.engines` entry-point discovery, wired self-hosted Tier L3 `engine/*.py` loading behind `FORKOPS_ALLOW_LOCAL_ENGINES=1` (Cloud remains fail-closed), and moved shared formatters into `engine_helpers.py` to remove cross-package private imports.
- **Additive Bitemporal & Lineage SQL Migrations (`sql/0009_deals_as_of.sql`, `sql/0010_rulebook_lineage_overrides.sql`)**
  - Added Read ABI v1.0 view `forkops_query.v_deals_as_of` (46 columns, `security_barrier = true`, `SELECT` strictly to `forkops_package_reader`) over GiST-indexed `public.deal_versions` with `public.snapshot_deals` fallback and `forkops.as_of_date` GUC.
  - Added append-only `public.workspace_rulebook_versions` (`immutable_row()` trigger, Core-role `ENABLE/FORCE RLS`, v1 backfill + `AFTER INSERT` sync trigger to `workspace_semantic_profile`), additive `package_runs` lineage columns (`rulebook_version`, `parent_package_version`, `applied_rules_digest`, `rule_impacts`), and `workspace_package_versions.overrides` JSONB column.
- **MECE (6+1) `sales_forecast` Step Decomposition, Honest Backtesting & Low-Noise UI Recourse (`packages/sales_forecast/engine/*`, `ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/editor/edit-assumptions.js`)**
  - Decomposed `sales_forecast` into 6 forecast steps (`scope`, `amount`, `forecast_category`, `rollup`, `win_probability`, `create_and_close` with strictly derived P10/P50/P90) plus `risk_flags` alerts, emitting compact per-deal `calculation_trace`, Viewer-safe SQL redaction, Basic/Advanced `config_schema` tiers, 3-tier backtest field classification, and fail-closed `backtest_unavailable_live_sql_slot` protection against live `v_deals` slots.
  - Added native `forecast-surface` recourse: hidden-by-default Model Forecast hero customization unfurl, Open Deals trace popovers strictly on adjusted values, `deal_detail` inline "How this deal was calculated" section, read-only Diagnostics Active Rules / Rulebook overrides / backtest view (raw SQL omitted for Viewers), and Basic/Advanced folding in `edit-assumptions.js` (`dist/forkops-app.js` at `487,692 B` under `490,000 B` cap).
- **Versioned Workspace Rulebook, Run Lineage & Override-Based Forks (`src/forkops_core/packages/semantic_profile.py`, `overrides.py`, `store.py`, `upgrade.py`, `cli/*`, `mcp/executor.py`)**
  - Wired Workspace Rulebook inheritance (`profile` + `shared_rules`) and `overrides_rulebook` provenance across `sales_analytics` and `sales_forecast`, persisted `package_runs` lineage, stored sparse ID-keyed `overrides` alongside compiled `definition` with lossless Git `forkops pull`/`push` and ID-keyed 3-way merge in `upgrade.py`.

## [1.8.4] - 2026-12-30

### Fixed & Improved

- **Per-Run DB Read Caching for `sales_forecast` & Package Executor (`src/forkops_core/mcp/executor.py`, `packages/sales_forecast/engine/compute.py`, `packages/sales_forecast/engine/human.py`)**
  - Wrapped `execute_package()`, `compute_sales_forecast()`, and `compute_human_forecast()` in `reader.cached_reads()` (matching `sales_analytics` and `goals/drawer.py`), and passed `precomputed_store` from `compute_sales_forecast()` into `compute_human_forecast()` to eliminate ~3× redundant Postgres round-trips per forecast run (`deals` 4× → 1×, `deal_history_stream` 3× → 1×, `reps`/`sync_state`/`goal_*` 4× → 1×, forecast store 2× → 1×).
- **Instant Quarter-Switch Loading Feedback & Client-Side Period Cache (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Enabled the top `.load-bar` progress indicator on `period_pick`, optimistically highlighted the clicked quarter tab with an inline spinner, switched the subtitle to `Loading <period>…`, dimmed `.tj-body` during fetches, and ignored clicks on the already-active quarter.
  - Added a 60-second client-side period payload cache (auto-invalidated on writes, manual refresh, and scenario switches) so returning to a recently viewed quarter switches in 0ms while keeping `forkops-app.js` at `477,784 B` (under the `478,000 B` cap).

## [1.8.3] - 2026-12-30

### Changed & Added

- **Option A Two-Lens Quarter Trajectory & Day-1 Prior-Quarter Bookings Compare (`packages/sales_forecast/engine/*`, `ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Simplified the **Quarter trajectory** card into two clean 1-click lenses inside the card: **Bookings & call** (default landing showing only Forecast step-after, deal-by-deal Closed Won step-ups, and dashed Quota) and **Coverage** (dedicated full-height steel-blue step-after chart with right-gutter `3×` target guide), removing the top comparison banner pill and decoupling Coverage visually from Closed Won.
  - Added quiet, default-off overlay toggles (`Model P50`, `vs Q3`) inside the card header that surface comparison overlays in 1 click and hide honestly whenever no data exists for the active lens.
  - Added deterministic `Decimal` `build_prior_trajectory()` emitting additive `diagnostics["prior_trajectory"]` with full prior-quarter Closed Won `won_steps` from HubSpot deal history (powering a live Day-1 `vs Q3` bookings staircase immediately upon onboarding) plus prior-quarter locked `weeks` snapshots for Coverage comparisons as snapshot history builds.

## [1.8.2] - 2026-12-29

### Fixed

- **Quarter Trajectory Right-Edge Shelf & Same-Day Call Consolidation (`packages/sales_forecast/engine/orchestrator.py`, `ui/shared/forecast-surface.js`, `ui/dist/*`)**
  - Consolidated intraday call revisions in `build_trajectory_steps()` to at most one end-of-day settled call per distinct calendar day strictly between weekly checkpoints, plus an `< 8px` frontend deduplication guard so multiple same-day forecast saves never pile up into overlapping circles.
  - Added a dedicated right-hand active shelf (`xNow -> xEnd`) and right gutter (`pR = 26px`) so the latest week's put/take riser, Forecast plateau, purple Model P50 diamond + dashed shelf, Closed Won plateau, and Coverage plateau render cleanly inside the card with zero right-edge clipping.
  - Moved the Coverage `3×` guide label directly to the right tip of the dashed `3×` line in the right gutter to prevent collisions with high coverage values, and ordered quarter switcher tabs chronologically left-to-right.

## [1.8.1] - 2026-12-29

### Changed & Improved

- **Step-After Deal & Call Trajectory + Synchronized Coverage Strip (`packages/sales_forecast/engine/*`, `ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Replaced diagonal sloped lines in the **Quarter trajectory** SVG with pure 90° horizontal-then-vertical (`H`/`V`) step-after staircases across **Closed won**, **Forecast**, **Model P50**, and **Coverage**, plotted on a true proportional calendar X-axis (revealing skipped weeks honestly).
  - Added `build_trajectory_steps()` and `_load_root_submission_history()` (zero SQL migrations) emitting pure-`Decimal` deal-by-deal Closed Won step-ups (`won_steps` grouped by exact close date with deal counts and top deal names) and discrete Forecast call puts & takes (`call_steps`, including mid-week call revisions from `public.forecast_submissions` version history) with emerald upward / amber downward vertical risers.
  - Added a synchronized steel-blue **Coverage** step-after companion strip directly beneath the dollar trajectory inside the same SVG, sharing one X-axis, a `3×` dashed target guide, and one continuous vertical scrub hairline top-to-bottom across weekly snapshots, individual closed-won deal step-ups, and mid-week call edits.

## [1.8.0] - 2026-12-29

### Added & Improved

- **Point-in-Time Weekly Snapshots & Quarter Trajectory (`src/forkops_core/mcp/forecast_service.py`, `packages/sales_forecast/engine/orchestrator.py`, `packages/sales_forecast/engine/compute.py`)**
  - Enhanced `lock_forecast_cycle()` to freeze a full point-in-time snapshot into existing JSONB `public.forecast_cycles.metadata["snapshot"]` (`closed_won_qtd`, `open_pipeline`, `quota`, `coverage_ratio`, `human_call`, `worst_case`, `best_case`, `model_p50`, `model_p10`, `model_p90`, `submitted_count`, `total_count`, `locked_at`) with zero SQL migrations and 100% Read ABI v1.0 compatibility.
  - Added `build_weekly_trajectory()` in pure `Decimal` with bitemporal `deal_versions_as_of()` fallback for legacy locked cycles, emitting additive `weekly_trajectory` and same-time prior-quarter `prior_same_week` diagnostics.
- **Compact `Week X` Masthead & Interactive `Quarter trajectory` UI (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Slimmed the top masthead pill from `FY27 Q4 · Week 9 ⌄` to compact `Week 9 ⌄` on Home (`Week 9` on sub-screens; short `Q3 · Wk 11` only when viewing a non-current quarter).
  - Upgraded the period picker into an interactive **Quarter trajectory** view featuring inline quarter tabs, a same-time prior-quarter comparison strip (`Won %`, `Coverage`, `Call %`), a hover/pointer/keyboard-scrubbable multi-series SVG trajectory chart (`Forecast`, `Model P50`, `Closed won` shaded area, dashed `Quota` reference line), an honest Day-1 single-week baseline card, and an expandable newest-first week table surfacing range, open pipeline, submissions, and per-leader calls + rationales.
  - Updated self-imposed `forkops-app.js` bundle budget guardrail from `468 KB` → `478 KB` (`568 KB` → `578 KB` combined; built at `474,086 B`).

## [1.7.4] - 2026-12-29

### Fixed & Improved

- **Stale-Session Auto-Sync & 1-Click Conflict Recovery (`src/forkops_core/mcp/executor.py`, `ui/package-v2-shell.js`, `ui/shared/forecast-surface.js`, `ui/dist/*`)**
  - Stamped `generated_at` on `package_v2_payload` and added automatic silent DB-only refresh (`force: false`, zero HubSpot CRM sync) when reopening stale/historical Claude chat cards, returning to an idle tab after > 30s, or opening `Edit forecast` on a stale card—updating smoothly before edits begin and never wiping active user changes.
  - Updated local node version and amounts immediately from `manage_forecast`'s `version` response (and tagged cached `saved[k].ver`) so consecutive saves in one session never self-conflict and `Edit` never restores stale cached drafts over newer server versions.
  - Replaced raw developer version-conflict strings with a calm, above-the-fold confirmation banner (`Forecast updated elsewhere` · `Latest saved call is $X`) preserving the user's draft with 1-click **`Load latest`** (DB-only reload) and **`Save anyway`** (retry with the parsed server `expected_version`).

## [1.7.3] - 2026-12-29

### Changed & Improved

- **3-Handle Draggable Forecast Range & Focused Edit Screen (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Made the left and right endcap grips (`Worst Case` and `Best Case`) on the One Scale Forecast bench directly draggable in Edit mode alongside the center `Forecast (50/50)` dot, clamping live to `0 <= Worst <= Forecast <= Best`, expanding smoothly beyond the visible right edge with automatic rescale on release, highlighting the active numeric input field while dragging, and adding keyboard slider controls (`role="slider"`).
  - Anchored `Cancel` and `Update forecast` (`Submit forecast` / `Save adjustment`) in the top-right slot of the One Scale card (matching the `Edit forecast` CTA slot on home/detail views, stacking cleanly on `<= 440px` mobile screens with zero header wrap).
  - Streamlined the forecast Edit screen to a single focused view (One Scale card + optional `Rationale`), removing the Deal Verdicts and Field Note blocks from forecast submission while keeping leader verdict-only (`Log verdict`) mode intact.

## [1.7.2] - 2026-12-29

### Changed & Improved

- **Unified Top-Level Sales Forecast Home & F1 + S1 One Scale Hero (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/dist/*`)**
  - Unified the top-level `Sales Forecast` roll-up home screen onto the **One Scale** card used on person detail/edit views, removing the legacy tick-bar meter, `[Team call | Model forecast]` segmented toggle, and 5-pill `.cmd-strip` while preserving top-level submission progress, overdue counts, `Nudge`, and `Review <next> →` actions.
  - Upgraded the One Scale card header to the **F1 + S1** layout: uppercase `FORECAST │ 50/50 call` eyebrow with a thin vertical separator and clickable 3-lens cycle (**Forecast** → **Model P50** → **Closed Won**), All-Sans `38px` hero figure optically left-aligned, top-aligned **`Edit forecast`** (`Submit forecast` / `Update forecast`) CTA, tightened header-to-scale spacing, and a default dotted `% of quota` caption (emerald at ≥ 100%, amber `--watch` below 100%) that toggles cleanly on click to dollar variance (`+$300K vs quota`, `−$1.52M vs quota`, `At quota`).
  - Replaced top-right `Worst Case · Best Case` and `+/-X vs model` header callouts with direct hover inspection on the gray Forecast range bar (`FORECAST RANGE │ Worst Case – Best Case` + spread) and left/right endcap ticks (`WORST CASE` / `BEST CASE`).
  - Wired all 4 ledger cells (`Won`, `Model`, `Team sum` / `Quota`, `Judgment` / `vs. model`) and the `Model P50` lane as clickable drill-downs on home, fixed 4-decimal currency truncation (`$M` values round cleanly to 2 decimals), and fixed desktop duplicate period label rendering.

## [1.7.1] - 2026-12-29

### Changed & Improved

- **Minimal Frameless `list_packages` Launcher (Option 3D · `ui/package-switcher.js`, `ui/forkops-app.css`, `ui/dist/*`)**
  - Replaced the dense ~550px Package Library card view with a calm, frameless Forecast Surface launcher (~97px official-only, ~207px with workspace forks, light + dark host theme parity).
  - Rendered every package as a full-tile clickable button (`Sales Analytics →`, `Sales Forecast →`) with `3px` tinted offset soft backplates, inset vertical accent bars, CSS alpha-masked `30×16` pacing/distribution micro-sparks, instant click-loading spinner + double-click lockout, minimal `Default · vN` / `vN` workspace fork rows aligned to the same left rail, and a quiet icon-only refresh button.
- **Faster Package Launch & Switching (`src/forkops_core/mcp/server.py`, `executor.py`, `store.py`, `ui/package-v2-entry.js`)**
  - Tightened `STAGE1_INSTRUCTIONS` and `list_packages` / `run_package` tool descriptions so generic `"run ForkOps"` and official package prompts invoke `run_package` directly in one tool call without chaining `list_packages` + `run_package`.
  - Added `@lru_cache` for compiled official package specs (`_load_official_spec_cached`) and `include_definition=True` in `PackageStore.list_packages()` to eliminate per-fork `get_version()` N+1 queries.
  - Added `listCache` + in-flight request deduplication (`listInFlight`, `inFlightSwitches`), cached unpacked payloads in `switchCache` for immediate back-and-forth switching, and Forecast Surface teardown (`renderPackageV2.cleanup`) when returning to the launcher.

## [1.7.0] - 2026-12-28

### Added & Changed

- **Two Official Packages (`sales_analytics@v1` & `sales_forecast@v1`)**
  - Narrowed ForkOps Core's official package suite strictly to two packages: **`sales_analytics@v1`** (*Sales Analytics*, renamed from `revenue_pulse@v1`, preserving all ForkOps 07 §9 golden acceptance pins) and **`sales_forecast@v1`** (*Sales Forecast*, unifying N-layer human forecast roll-ups, Empirical Bayes stage+slip ML forecasts, and live weekly call orchestration into a single unified package).
  - Retired the legacy split packages (`revenue_pulse`, `human_forecast`, `ml_forecast`, `forecast_call`) and removed all "Coming soon" roadmap placeholders across the MCP catalog, CLI, unified SEP-1865 UI switcher, and docs. Read ABI v1.0 (`forkops_query.v_*`) remains strictly untouched.
- **Production v1 Sales Forecast Workflow (`packages/sales_forecast/`, `src/forkops_core/mcp/forecast_service.py`, `ui/shared/forecast-surface.js`)**
  - **2-Step F-02 Confirmation UX (P0-1):** Added inline confirmation flows in the unified SEP-1865 UI for `lock`, `configure`, and `nudge` (`dry_run: false`) consuming server-issued single-use `confirmation_token`s.
  - **Automatic Post-Lock Week Rollover & Period/Cycle Switcher (P0-2, P1-1):** Locking Week N automatically rolls open Week N+1 with locked Week N preserved as `prior_cycle`, while `available_periods` / `available_cycles` and `cycle_key` selection allow viewing historical quarters and locked weeks cleanly.
  - **Automated Weekly Cadence Worker & Least-Privilege Grants (P0-3):** Wired `run_forecast_cadence_pass` into `forkops_core.connectors.sync.schedule` (`FORKOPS_CADENCE_ENABLED`, default `true`, 15-minute throttle, fault-isolated from CRM sync), enforced `SET LOCAL forkops.team_id` per transaction, and added additive migration `sql/0008_worker_forecast_cadence.sql` granting `forkops_worker` least-privilege access under `NOBYPASSRLS` + `FORCE ROW LEVEL SECURITY`.
  - **Day-1 Unconfigured Onboarding (P0-4):** Added owner setup CTA (`Set up team & schedule`) for `auto_derived` workspaces and automatic default 2-layer program bootstrap on first owner `submit` or `link_thread`.
  - **Full RBAC Parity (P0-5):** Enabled `member` managers/reps to submit forecasts and link Claude threads, enabled `member` managers to nudge direct-report subtrees under `_require_cap(actor, "run")`, kept `viewer` strictly read-only across all tiers, and kept `configure` / `lock` strictly owner-only.
  - **Interactive Call Decisions Ledger, Adaptive SMB Floor, Global Timezones & Bitemporal Bridge (P1-2..P1-5):** Added stable `action_id`s with non-destructive `call_actions` / `field_insights` merging and inline `open ↔ done` toggling; added adaptive SMB deal floor (`min($25K, 0.5 × median)` when unset); expanded setup UI to 18 global IANA timezones preserving custom saved zones; and wired bitemporal `deal_versions_as_of` into the What-Moved bridge (`basis = "deal_timeline"`) so mid-week deleted deals reconcile accurately.

## [1.6.1] - 2026-12-25

### Security & Hardening

- **OAuth 2.1 DCR Proxy Lockdown (`src/forkops_core/auth/oauth_proxy.py`, `sql/0007_security_hardening.sql`)**
  - Failed closed on `POST /oauth/register` whenever `FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS` is unset (requiring an explicit domain allowlist rather than permitting arbitrary `https://` redirect URIs).
  - Replaced silent upstream IdP redirect in `GET /oauth/authorize` with an explicit user consent confirmation page (`200 OK`, strict `default-src 'none'; form-action 'self'; frame-ancestors 'none'` CSP, `X-Frame-Options: DENY`, HTML-escaped client/redirect/scope display, and single-use PostgreSQL + `HttpOnly` cookie CSRF challenge in `forkops_internal.oauth_proxy_consent_requests`) submitted via `POST /oauth/authorize`.
  - Added proxy-aware sliding-window rate limiting across `/oauth/*` endpoints and an atomic per-workspace registered-client cap (`FORKOPS_OAUTH_MAX_REGISTERED_CLIENTS`, default `256`).
- **Server-Side Confirmation on `apply_package_edit` & Multi-Replica Postgres Confirmation Store (`src/forkops_core/mcp/confirm.py`, `server.py`, `harness.py`, `sql/0007_security_hardening.sql`)**
  - Enforced server-side single-use `confirmation_token` validation in `apply_package_edit` whenever `publish=True` (defaulting to draft-only `publish=False` and never relying on `visibility=["app"]` as an access boundary), and restricted `update_package_layout` strictly to allowlisted layout keys.
  - Backed `WriteConfirmationStore` with PostgreSQL `forkops_internal.write_confirmations` (`ENABLE` + `FORCE ROW LEVEL SECURITY`, hashed-only tokens, atomic `FOR UPDATE` single-use consumption, automatic TTL cleanup) so confirmations work seamlessly across multi-replica deployments.
- **Least-Privilege Non-Superuser Docker Stack & Full `NOBYPASSRLS` Parity (`docker/docker-compose.yml`, `docker/init-roles.sql`, `docker/init-role-passwords.sh`, `docker/.env.example`, `src/forkops_core/cli/`)**
  - Dropped PostgreSQL superuser credentials and hardcoded `forkops` fallback passwords from Docker Compose; added dedicated `forkops-migrate` (`forkops_migrator`), `forkops-worker` (`forkops_worker`, `FORKOPS_WORKER_AUTO_MIGRATE=false`), and `forkops-mcp` (`forkops_mcp_server`) runtime roles — all `NOSUPERUSER NOBYPASSRLS` with `FORCE ROW LEVEL SECURITY` active end-to-end.
  - Bound `SET LOCAL forkops.team_id` across `forkops export`, `forkops init`, `forkops pull`, `forkops push`, `read_store`, and notification ledger updates so every CLI and runtime code path operates cleanly under `NOBYPASSRLS`.
  - Hardened `forkops export` (`_sql_literal`) against NUL bytes (`\x00`), non-finite `float`/`Decimal` values (`NaN`/`Infinity`), and backslash-escape breakout under `standard_conforming_strings = off` (`E'...'` escaping + `SET standard_conforming_strings = on;`).
- **Proxy-Aware & Principal-Keyed HTTP Rate Limiting (`src/forkops_core/auth/rate_limit.py`, `src/forkops_core/mcp/transport.py`, `__main__.py`)**
  - Keyed authenticated `/mcp` rate limiting on `(team_id, principal)` rather than raw IP, isolated per-credential auth failures so one misbehaving client behind a shared ALB or corporate NAT cannot lock out other authenticated users, and extracted client IPs strictly from configured `FORKOPS_TRUSTED_PROXY_HOPS` / `FORKOPS_TRUSTED_PROXY_CIDRS` (never trusting spoofable leftmost `X-Forwarded-For` values).

## [1.6.0] - 2026-12-18

### Added & Changed

- **Zero-Copy Daily Snapshots & Bitemporal Open-Core Completion (Slice 3 · `AC-PLT-42`)**
  - Retired heavy daily full-table photocopies into `public.snapshot_deals` inside `take_live_snapshot` (default `write_snapshot_deals=False`), keeping lightweight 1-row daily checkpoints in `public.snapshots` + frozen `public.snapshot_goal_rows` and relying on change-only `public.deal_versions` for ~50× lower historical deal storage.
  - Added idempotent vanilla PostgreSQL 16+ migration `sql/0006_bitemporal_slice3_trim_snapshots.sql` upgrading `forkops_query.v_snapshot_deals` (preserving its exact 23-column Read ABI v1.0 signature & `security_barrier` settings) so legacy/demo snapshots keep reading explicit `public.snapshot_deals` rows while zero-copy live snapshots project point-in-time deals seamlessly from `public.deal_versions` (`valid_during @> s.taken_at AND NOT is_deleted`) with identical tenant isolation, Viewer `row_scope`, and revenue calibration.
  - Updated `Reader.rows("snapshot_deals", snapshot_id)` to project zero-copy snapshots from `deal_versions_as_of` automatically, and added seamless `deal_property_history` pre-timeline fallback in `pulse_adapter` and `ml_forecast` backtests for workspaces whose history predates `earliest_deal_version_at`.
  - Updated `forkops export` (`cli/export_cmd.py`) to include `public.deal_versions` (excluding generated `valid_during` for clean SQL replay), and updated `AUTHORING_GUIDE_MD`, `packages/revenue_pulse/AGENT.md`, and `README.md` with bitemporal timeline guidance.

## [1.5.0] - 2026-12-18

### Added & Changed

- **Bitemporal Core Readers & Stage-History Upgrade (Slice 2 · `AC-PLT-41`)**
  - Added idempotent vanilla PostgreSQL 16+ migration `sql/0005_bitemporal_slice2_readers.sql` upgrading `forkops_query.v_deal_stage_history` (preserving its exact 16-column Read ABI v1.0 signature and `security_barrier` settings) to read `public.deal_versions` first — collapsing consecutive non-stage edits and backfill-to-live handoffs into single contiguous stage visits, preserving soft-deleted deals' prior stage dwell, and falling back seamlessly to `public.deal_property_history` when `deal_versions` is empty.
  - Added memoized bitemporal primitives on `Reader` (`has_deal_versions`, `live_tracking_since`, `earliest_deal_version_at`, `deal_versions_as_of`, `deal_versions_created_at_map`, `deal_versions_history_stream`) and upgraded `deal_created_at_map`, `earliest_history_at`, and `deal_history_stream` to read `public.deal_versions` first with automatic legacy fallback.
  - Wired `revenue_pulse` (`run_pipeline_movement`, `run_coverage_dashboard_view`, and Q+1 `forward_coverage` historical books) and `ml_forecast` (`compute_model_backtest`, `basis = "deal_timeline"`) to resolve historical point-in-time books via direct GiST lookups on `public.deal_versions` when no daily snapshot exists — preserving later-deleted deals, reporting honest `live` vs `reconstructed` provenance, enforcing Viewer `row_scope`, and never fabricating `$0` before tracking began.
- **RLS Hygiene on Migration Ledger**
  - Enabled non-forced Row-Level Security on `forkops_internal.schema_migrations` in `db/migrate.py` and `sql/0005_bitemporal_slice2_readers.sql` (with explicit policy for `forkops_migrator` when present) so hosted PostgreSQL security advisors report zero RLS warnings across all ForkOps tables.

## [1.4.0] - 2026-12-18

### Added

- **Open-Core Bitemporal Deal Timeline (Slice 1 · `AC-PLT-40`)**
  - Added idempotent vanilla PostgreSQL 16+ migration `sql/0004_bitemporal_deal_versions.sql` introducing source-agnostic, change-only interval table `public.deal_versions` (`PRIMARY KEY (team_id, version_id)`, generated `tstzrange` `valid_during`, `recorded_at` system clock, soft-deletion `is_deleted`, 1-word provenance `basis` `'live' | 'backfill' | 'demo'`, GiST range index via `btree_gist`, least-privilege grants, and `ENABLE` + `FORCE ROW LEVEL SECURITY`).
  - Appended fail-closed Read ABI v1.0 view `forkops_query.v_deal_timeline` (`security_barrier = true, security_invoker = false`, 36 columns) respecting `forkops.team_id` and Viewer `row_scope`, with `tstzrange` JSON serialization, `&&` range overlap support, and range helper allowlisting in `db/sql_query.py`.
  - Added `src/forkops_core/connectors/sync/deal_versions.py` and wired atomic dual-write inside `SyncEngine.run_sync()` for live tracked-field changes (excluding noisy `custom_fields`), overnight deletion reconciliation (`is_deleted = true`), deal resurrection, and Day-1 `propertiesWithHistory` backfill trimmed strictly before earliest live capture.
  - Surfaced canonical UTC ISO-8601 `live_tracking_since` in `inspect_workspace` alongside `v_deal_timeline` discovery with zero net-new MCP tools and zero breaking changes to existing snapshots or ForkOps 07 §9 acceptance numbers.

## [1.3.0] - 2026-12-17

Comprehensive security remediation release hardening authentication, SQL/Postgres isolation, sandboxed MCP Apps, HubSpot connectors, CLI safety, CI/CD supply chain, and documentation truthfulness across 5 phases (#17, #18, #19, #20, #29).

### Security & Hardening

- **Authentication, Identity, Confirmation & SQL/Input Bounds (#17 — `F-01`, `F-02`, `F-06`, `F-12`, `F-13`, `F-24`, `F-38`, `F-39`)**
  - Enforced fail-closed `actor_email` / `actor_user_id` attribution on writes, actor-bound single-use write confirmation tokens (`confirm.py`), and HTTP auth failure rate limiting (`CoreHttpMiddleware`).
  - Hardened OAuth 2.1 DCR proxy (`auth/oauth_proxy.py`): required `FORKOPS_OAUTH_ALLOWED_REDIRECT_DOMAINS` / HTTPS redirect validation, bounded DCR client registration, enforced 30-day absolute session cap, and atomic refresh-token replay revocation.
  - Tightened SQL AST validator (`db/sql_query.py`) and numeric bounds (`MAX_FORECAST_AMOUNT < 1e14` matching `MAX_ABS_GOAL_AMOUNT`).
- **Sandboxed UI, Prompt-Injection Defense & Build-Time Hash Pinning (#18 — `F-03`, `F-04`, `F-36`, `F-37`)**
  - Added untrusted CRM data boundaries (`_untrusted_data_notice` / `_untrusted_fields`) across MCP tools, prompt-injection guidance in `STAGE1_INSTRUCTIONS`, and high-impact `workflow_prompt_diffs` / `custom_view_js_diffs` surfacing in `diff_package`.
  - Added server-side `FORKOPS_ALLOW_CUSTOM_VIEW_JS` kill switch (defaults to `false` on HTTP/OIDC deployments, `true` in local `stdio` dev), hardened `syncModelContext` and `frameId` checks in `package-v2-shell.js`, and added `hardenRuntime()` in `package-v2-inner.js` blocking `RTCPeerConnection` / `WebTransport` and `innerHTML` / `outerHTML` / `insertAdjacentHTML`.
  - Generated build-time pinned SHA-256 constants (`src/forkops_core/mcp/_bundle_hashes.py`) verified fail-closed at startup (`verify_bundle_integrity()`) and added real headless Chromium Playwright sandbox tests (`tests/integration/test_sandbox_playwright.py`) to CI.
- **PostgreSQL Defense-in-Depth: 3-Role Model, RLS, Caps, TLS & Append-Only Audits (#19 — `F-07`, `F-08`, `F-09`, `F-14`, `F-17`, `F-25`)**
  - Added `sql/0003_core_roles_rls_audit.sql` and `docker/init-roles.sql` provisioning 3 least-privilege runtime roles (`forkops_migrator`, `forkops_worker`, `forkops_mcp_server`), revoking `PUBLIC` privileges on `public`, verifying `forkops_package_reader` (`NOLOGIN NOSUPERUSER NOBYPASSRLS`), enabling `ENABLE` + `FORCE ROW LEVEL SECURITY` keyed on `forkops.team_id` across all 35 `public.*` and 4 `forkops_internal.oauth_proxy_*` tables, and protecting audit tables (`sync_audit_log`, `forecast_config_audit_log`) with `immutable_row()` triggers.
  - Added checksum-tracked `forkops_internal.schema_migrations` under advisory lock and removed `apply_core_schema()` from the 300s `forkops-worker` polling loop (opt-in `--migrate-on-startup` / `FORKOPS_WORKER_AUTO_MIGRATE`).
  - Pinned `standard_conforming_strings=on`, `work_mem='16MB'`, `temp_file_limit='64MB'`, and server-side named portal cursor row caps in `db/sql_query.py`, verified by a 160-query live PG 16 differential fuzz test.
  - Defaulted all non-local Postgres hosts (`host`, `PGHOST`, `hostaddr`/`PGHOSTADDR`, multi-host CSV) in `observability/db_tls.py` to `sslmode=verify-full` (`sslrootcert=system` or `FORKOPS_PG_SSLROOTCERT`), rejecting insecure modes unless `FORKOPS_ALLOW_INSECURE_LOCAL_DB=true`.
- **HubSpot Scopes/PII/Pagination, CLI Safety & Supply Chain (#20 — `F-10`, `F-11`, `F-15`, `F-16`, `F-18`, `F-29`)**
  - Removed contacts, conversations, calling transcripts, and sales-email scopes from `scopes.json`; added `validate_oauth_scopes()` / `assert_valid_oauth_scopes()`.
  - Blocked free-text `"string"` custom properties by default in `custom_fields.py`, dropped `hs_analytics_source_data_1`/`_2` and unused `products.description`, and added `FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES` (`none` or explicit CSV allowlist still subject to PII token filtering).
  - Added `MAX_PAGINATION_PAGES = 10_000` and repeated-cursor cycle detection across HubSpot pagination loops.
  - Made untrusted package `tests/test_*.py` execution in `forkops test` strictly opt-in (`--run-package-tests`) with credential env scrubbing; enforced path-traversal validation in `spec_to_dir()` and `run_pull()`, and `https://` for remote `--api-url`.
  - Pinned all GitHub Actions in `ci.yml`, `release.yml`, and new `codeql.yml` to immutable 40-char commit SHAs; added `permissions: contents: read`, release tag `origin/main` ancestry verification, `.github/dependabot.yml`, digest-pinned `docker/Dockerfile` with hash-verified `requirements.lock` (`--require-hashes`), and `HEALTHCHECK`.
- **Low Findings & Documentation Truthfulness Sweep (#29 — `F-20`–`F-23`, `F-26`–`F-28`, `F-30`–`F-35`, `F-40`)**
  - Capped `get_package_deals` (`hubspot_ids <= 500`, `offset <= 10_000`); sanitized `/readyz` and unexpected MCP tool errors; updated `run_package` annotations (`read_only_hint=False`) and logged writer audit failures instead of swallowing; rejected `demo=True` combined with any non-demo `auth_provider`.
  - Made `FORKOPS_FEEDBACK=off` strictly block `forkops feedback --send` (exit code 2); tightened recipient email validation, locked `RESEND_API_URL` to `https://api.resend.com/...`, enforced unconditional SMTP TLS (`SMTPS` or mandatory `STARTTLS`), and restricted forecast hierarchy/notification domains to `FORKOPS_OIDC_ALLOWED_DOMAINS` when configured.
  - Redacted DB passwords in `forkops init` output (`${DATABASE_URL}` in `.forkops/mcp-clients.json`), enforced `0700`/`0600` permissions on `.forkops/` and `forkops export`, required `--force` to overwrite existing dirs in `forkops pull`, added `--verify-lock`, fixed `forkops upgrade` 3-way merge baseline tracking (`.forkops/upstream_base.yaml`), removed broken `--draft` flags from all 4 `packages/*/AGENT.md`, and updated `SECURITY.md`, `README.md`, and `docs/self-hosting.md` to match code verbatim.

## [1.2.0] - 2026-12-17

### Added

- **Native Enterprise OIDC SSO (`src/forkops_core/auth/oidc.py`, #15)**
  - Added `OidcAuthScopeProvider` (`FORKOPS_AUTH_MODE=oidc`; default remains `local`) supporting Okta, Google Workspace, Microsoft Entra ID, and Auth0 via cached OIDC Discovery JWKS with rate-limited key-rotation refresh.
  - Strictly enforces asymmetric JWT algorithms (`RS*`, `ES*`, `PS*`, `EdDSA` only), `iss`, `aud`, `exp`, `nbf`, `sub`, `email_verified=true`, optional fail-closed `FORKOPS_OIDC_ALLOWED_DOMAINS`, and group/email role mapping (`FORKOPS_OIDC_OWNER_GROUPS`, `FORKOPS_OIDC_MEMBER_GROUPS`, `FORKOPS_OIDC_ADMIN_EMAILS`, `FORKOPS_OIDC_DEFAULT_ROLE=member|viewer`), automatically activating PostgreSQL Read ABI v1.0 Member Quota Visibility (`v_goals`), Forecast Hierarchy subtree isolation, and `package_members` `row_scope`.
- **Optional Built-in Python OAuth 2.1 DCR Proxy (`src/forkops_core/auth/oauth_proxy.py`, `sql/0002_core_oauth_proxy.sql`, #15)**
  - Added pure-Python OAuth 2.1 Dynamic Client Registration proxy (`FORKOPS_MCP_OAUTH_PROXY=true`) bridging Claude.ai Web, ChatGPT, Claude Code, and Codex to enterprise OIDC IdPs with zero Node.js, Next.js, or Supabase dependencies.
  - Added idempotent vanilla PostgreSQL 16+ migration `sql/0002_core_oauth_proxy.sql` isolated in `forkops_internal` (`REVOKE ALL` from `PUBLIC` and `forkops_package_reader`), storing only SHA-256 hashes of client secrets, PKCE auth requests, single-use auth codes, 5-minute opaque access tokens, and 30-day rotating refresh tokens with automatic full-family revocation on replay detection.
  - Exposed `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource` (`/mcp` + root), `/oauth/register`, `/oauth/authorize` (S256 PKCE + `nonce` + cookie-bound `state`), `/oauth/callback`, `/oauth/token`, and `/oauth/revoke`.
- **AWS Self-Hosting Runbook (`docs/self-hosting.md`, #15)**
  - Added step-by-step AWS ECS/EKS + RDS PostgreSQL 16+ deployment guide covering the AWS RDS Global CA bundle, read-only HubSpot Private App scopes, Okta/Google/Entra/Auth0 OIDC setup, and connecting Claude.ai, ChatGPT, Claude Code, and Codex.

### Hardened & Improved

- **AWS ALB & Reverse-Proxy HTTP Transport (`src/forkops_core/mcp/__main__.py`, `transport.py`, `discovery.py`, #13)**
  - Added `--public-host` (`FORKOPS_PUBLIC_HOST`, comma-separated) and `--resource-url` (`FORKOPS_MCP_RESOURCE_URL`) to `forkops-mcp --transport http` to derive DNS-rebinding `allowed_hosts`/`allowed_origins`, `/.well-known/mcp.json`, and RFC 9728 `/.well-known/oauth-protected-resource`, and disabled uvicorn access logging (`access_log=False`).
- **Non-Root Container & Fail-Closed Bearer Auth (`docker/Dockerfile`, `docker/docker-compose.yml`, `docker/.env.example`, `transport.py`, #13)**
  - Switched `docker/Dockerfile` to non-root user `forkops` (UID `10001`), removed the weak `change-me-before-exposing` fallback from Docker Compose (`${FORKOPS_MCP_BEARER_TOKEN:?...}`), and rejected placeholder and `< 32`-character bearer tokens in `transport.py`.
- **AWS RDS TLS Verification Default (`src/forkops_core/observability/db_tls.py`, #13)**
  - Defaulted `sslmode=verify-full` whenever `FORKOPS_PG_SSLROOTCERT` / `sslrootcert` is configured and `FORKOPS_PG_SSLMODE` is unset.
- **Resilient Sync Worker & ECS/EKS Health Probes (`src/forkops_core/connectors/sync/schedule.py`, #13)**
  - Wrapped polling sync cycles with allowlisted structured JSON error logging and bounded exponential backoff (`10s` → `300s`), plus an optional lightweight `/healthz` + `/readyz` HTTP probe thread (`FORKOPS_WORKER_HEALTH_PORT` / `--health-port`).

## [1.1.6] - 2026-12-17

### Improved

- **Human Forecast Card "One scale" Three-Lane Visualization (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`)**
  - Upgraded the shared `buildBenchCard()` surface across **Person Detail** and **Edit Call** in both **Human Forecast** and **Forecast Call** to a zero-based three-lane linear scale (`Closed won`, `Forecast`, `Model P50`) anchored at `$0` with dynamic `quota × max(12, ceil(10 × upper / quota)) / 10` ceiling expansion (preserving honest unavailable-quota, missing-model, `Won > Forecast`, and zero-domain states).
  - Added the solid emerald `Closed won` bar from `$0`, an understated architectural remaining-to-forecast connector with responsive inline/beside/docked caption positioning (`$X to reach forecast` or excess above forecast), subtle quarter-scale register ticks, right-aligned quota attainment percentages with automatic tenths precision when rounding would obscure meaningful gaps, and inline signed `vs model` comparison.
  - Extended Live Hero Swap & Spotlight Dim choreography to `Closed won` and `Remaining to forecast` while preserving exact `At quota` ties, custom `category_labels`, and narrow/dark responsiveness (`320px`–`1200px`).
  - Added a dedicated full-width **Fine adjustment** slider (`Worst Case → Best Case`) in **Edit Call** synchronized bidirectionally with the overview Forecast scrubber and `$K` inputs so precision adjustments remain effortless while keeping the `Closed won` bar invariant, all strictly within the existing `465,000 B` `forkops-app.js` bundle budget.

## [1.1.5] - 2026-12-16

### Improved

- **Human Forecast Card Two-Lane Visualization (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`)**
  - Replaced the `$0`-anchored single calibrated capsule in **Person Detail** and **Edit Call** with a shared two-lane linear bench (`Forecast` warm stone range band + endpoint bookends + circular ink dot on the top lane; `Model P50` thin horizontal guide + indigo diamond `36px` below; single vertical dashed `Quota` plumb line spanning both lanes with an exclusive top label row centered precisely over its coordinate; right-side comparison bracket displaying signed `Forecast − Model` difference and `vs model` caption).
  - Zoomed the shared linear scale to `min(Worst Case, Model P50, Quota)`–`max(Best Case, Model P50, Quota)` while keeping `Closed Won` out of the positioning domain and prominently visible in the four-item micro-ledger; handles exact quota ties (`At quota` in emerald with knockout ring centered on the plumb line), unavailable Quota/Model values, and collapsed zero-width domains honestly without artificial marker displacement.
  - Updated the card's default middle tier label to `Forecast` with `50/50 call` in the hero eyebrow and `Forecast (50/50)` on the Edit Call input while honoring custom configured `category_labels` and preserving stored data, deal verdicts, and MCP contracts.
  - Wired full interactive parity across Detail and Edit Call: Live Hero Swap + Spotlight Dim with zero vertical chart shift, `Escape` unwind, touch tap-toggle, locked-domain pointer drag scrubbing with grab-offset retention and `pointercancel` rollback, full keyboard slider navigation (`Arrow`, `Alt+Arrow`, `Shift+Arrow`, `PageUp`/`PageDown`, `Home`/`End`), live `$K` input validation, `Match team`, auto-fit typography, dark-theme `.band`/`.guide` contrast tokens, and responsive container breakpoints (`320px`–`1200px`) with zero horizontal overflow.

## [1.1.4] - 2026-12-16

### Improved

- **Team Roll-up Inline Expandable Tree & Pixel-Aligned Columns (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`)**
  - Added inline `▸`/`▾` tree expansion with direct-report count pills on leaders whose direct reports are collapsed in the `Leaders` view (omitting redundant carets on top-level executives whose direct VPs are already visible), preserving expanded state across Detail → Back navigation.
  - Unified horizontal row geometry across `.roll.cols`, leader rows, and expanded `.is-child` rows so `Won`, `Call`, `Model`, and `›` align identically down the right edge at every viewport width.
- **True 1:1 Calibrated Capsule Geometry & Option 3 Interactive Liveliness (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`)**
  - Replaced the stretched `preserveAspectRatio="none"` SVG capsule rail with crisp 1:1 HTML/CSS markers across both **Person Detail** and **Edit Call**, eliminating oval/rhombus squishing at wider inline & fullscreen widths and cleanly tucking overlapping Model diamonds (e.g., `$123K` vs `$124.2K`).
  - Added Option 3 hover/focus choreography on **Person Detail**: subtle Soft Backplate card lift, **Spotlight Dim** with tight semantic double-ring halos on active markers, live **Hero readout crossfade** across `Won`, `Model P50`, `Forecast Range`, `Quota`, `Team Sum`, and `Manager Judgment` / `vs. model`, and pixel-perfect **Soft Backplate mini-tile** ledger highlights with generous inter-column gutters.
  - Completed `html[data-host-theme="dark"]` Soft Backplate & hover ring tokens for explicit dark-mode host parity while keeping `forkops-app.js` strictly under the `465,000 B` zero-dep cap.

## [1.1.3] - 2026-12-16

### Added & Improved

- **Configurable Forecast Category Labels (`packages/human_forecast/`, `packages/forecast_call/`, `src/forkops_core/mcp/forecast_service.py`, `ui/shared/forecast-surface.js`)**
  - Updated default 3-tier forecast call labels to **`Worst Case` · `Most Likely` · `Best Case`** (preserving deal-level `Commit` verdicts aligned with HubSpot `hs_forecast_category`).
  - Added per-program `category_labels` configuration stored in `forecast_programs.config` JSONB (zero SQL schema or Read ABI v1.0 changes) via `manage_forecast(action='configure')` and a 1-click **Forecast labels** preset selector in **Submission schedule** (`Worst Case / Most Likely / Best Case`, `Worst Case / Commit / Best Case`, `Commit / Most Likely / Best Case`, or custom 3-label list).
  - Accepted `worst_case_amount` as an explicit alias for `commit_amount` in `manage_forecast(action='submit')` (rejecting conflicting values) and normalized `primary_call_category='worst_case'`.
- **Monochrome Soft Backplate & Option #2 Calibrated Capsule Experience (`ui/shared/forecast-surface.js`, `ui/design-system/forecast-surface.css`, `ui/shared/dom.js`)**
  - **Home:** Kept the production layout, tick gauge, and command strip intact while upgrading the bottom-left progress rail from dots to a stacked `22px` **Soft Backplate** avatar cluster (up to 6 + `+N` overflow badge, red dot strictly on overdue members, gentle fan-out on hover).
  - **Person Detail:** Carried the person's `40px` Soft Backplate avatar into the header and replaced the plain trio box with the approved **Option #2 · Calibrated Capsule + Focal Hero** card inside a neutral warm-stone Soft Backplate with a strict 4-column micro-ledger (`Won`, `Model`, `Team sum` / `Range`, `Judgment` / `vs. model`).
  - **Submit / Edit Call:** Added the approved **Option #2 · Calibrated Capsule + Live Direct-Drag Scrub** (transparent `<input type="range">` overlaid on the capsule SVG synced at 60fps with snug 3-up underlined `$K` inputs and live judgment readout).
  - **Confirmed, Locked Recap & Schedule:** Added Signature **Soft Backplate Seals** (emerald animated check on `Your call is in.`, graphite lock on `Week X is locked`) with calm Soft Backplate receipt cards, neutral warm-stone Soft Backplate Schedule layer cards with clickable mini avatars, tactile lime Soft Backplate primary CTAs, and quiet monochrome roll-up hover rows — while staying strictly under bundle caps (`forkops-app.js` = `464,699 / 465,000 B`, combined = `563,527 / 565,000 B`).

## [1.1.2] - 2026-12-16

### Improved

- **Layered Dual · Soft Backplate Sculpted Blob Avatars (`ui/design-system/forecast-surface.css`)**
  - Upgraded `.fo-av` / `.fo-av--sm` avatars across Forecast Roll-up, Team Roster, Team Setup, and Goals Drawer (`Org quotas` & `Rep quotas`) to the approved **Layered Dual · Soft Backplate** organic sculpted-blob style: six Mineral Editorial bi-color palettes with deterministic asymmetric sculpted front & back blobs, subtle glass rim & top-left sheen, high-contrast white initials, and smooth counter-shift hover motion (with `prefers-reduced-motion` support and zero JS bundle growth).

## [1.1.1] - 2026-12-15

### Improved

- **Modern AI-Assistant Avatars & Person-Row Typography (`src/forkops_core/goals/drawer.py`, `ui/shared/`, `ui/design-system/`)**
  - Added deterministic frosted tonal squircle avatars (`.fo-av`, 6 editorial light/dark palettes with live submitted/stale/overdue presence dots on Forecast Roll-up rows and compact `22px` variants in the Goals Drawer).
  - Split combined `"Name · Segment"` labels (`splitPersonLabel` / `_split_person_label`) so person names render cleanly in bold dark ink above a distinct muted role/segment subtitle and quiet status/judgment micro-line across Human Forecast, Forecast Call, and Goals Drawer `Org quotas` (eliminating equal-weight mid-phrase wraps and redundant `CRO` suffixes), with subtle vertical tree-depth rails.
- **Team / Roster Discoverability Connected Directly to Goals (`ui/shared/forecast-surface.js`, `ui/shared/goals-drawer.js`, `ui/package-v2-shell.js`)**
  - Promoted **`Team`** right alongside **`Goals`** in the Human Forecast / Forecast Call masthead and roll-up header (`Edit team`) and added a **`Manage team →`** / **`View team →`** link directly inside the Goals Drawer `Org quotas` header (strictly gated off for restricted non-owner Viewers).
  - Upgraded `Your forecast team` with modern avatars and separate **Level**, **Name**, **Segment**, and **Reports to** inputs (rejoining cleanly on save with zero ABI changes), plus a crisp read-only **Team roster** preview on `/demo`.
  - Moved Forecast SVG stamp/icon paths into CSS `d: path(...)` to stay strictly under bundle caps (`forkops-app.js` = `464,931 / 465,000 B`, combined = `563,759 / 565,000 B`).

## [1.1.0] - 2026-12-15

### Added

- **Native Goals Drawer & Canonical Goals Architecture (`sql/`, `src/forkops_core/goals/`, `src/forkops_core/mcp/`, `packages/`, `ui/`)**
  - **Persistence, HubSpot Tombstones & Immutable Restore (#3):** Added additive columns (`goal_versions.plan_snapshot`, `goal_version_rows.is_deleted`, `goal_active.is_deleted`) preserving the exact 10-column Read ABI v1.0 `v_goals` signature with zero new `public.*` tables; added positive-only (`> 0`) validation, metric unit/additivity catalog with `bookings`/`revenue`/`quota` -> `closed_won` alias receipts, revert-vs-tombstone clearing on HubSpot-backed targets (keeping HubSpot strictly read-only), untouched-row slice preservation, multi-month HubSpot quarterly rollups, and immutable full-plan restore (`vN+1`).
  - **Cross-Package Live Goal Resolution & Org Hierarchy (#4):** Switched current/latest `as_of` runs to live effective goals while keeping historical snapshots frozen; enabled team-only pacing (zero rep quotas), positive/negative team buffers, blank-team auto-sum, strict `pipeline_id` isolation across `revenue_pulse`, `ml_forecast`, `human_forecast`, and `forecast_call`, non-double-counting N-layer hierarchy overrides (`hierarchy:<program_slug>`), canonical `workspaces.timezone` across all 4 engines, and workspace-wide Viewer aggregate access.
  - **App-Only Goals Drawer MCP Endpoints & Strict Viewer Redaction (#5):** Added two `visibility=["app"]` MCP tools (`get_goals_drawer` and owner-only `save_goals_slice` for save + restore), keeping the model-visible tool count unchanged at 21 (`tools/list` = `21,429 / 38,000 B`). Enforced server-side `demo_public` derivation from `reader.actor.is_demo`, live `writer.actor` RBAC fail-closed checks, strict server-side Viewer redaction (zero peer quotas, roster, slices, or history), and dashboard `goals_entry_points` metadata.
  - **Unified Native Goals Drawer UI (#6):** Built and mounted a single zero-dependency Goals Drawer (`ui/shared/goals-drawer.js`, `ui/design-system/goals-drawer.css`) across Revenue Pulse, Forward Coverage, ML Forecast, Human Forecast, and Forecast Call within strict bundle caps (`forkops-app.js` = `464,842 / 465,000 B`, combined = `563,670 / 565,000 B`). Supports 700–760px inline single-sheet and 1200px sticky split-pane in light & dark themes, shorthand parsing, live reconciliation & 40-tick gauge, HubSpot owner filtering, Other slices & inline Add target, N-layer hierarchy, Version History & restore, Copy CSV, `ui/message` Claude bulk-edit handoff, context-preserving Save/Restore refresh, strict Viewer sheet, and read-only `/demo` preview.

## [1.0.3] - 2026-12-15

### Changed

- **Focused 4-Package v1 Launch Suite (`packages/`, `src/forkops_core/`, `ui/`)**
  - Focused the official Apache-2.0 launch suite strictly on the 4 core RevOps & Forecasting packages (`revenue_pulse@v1`, `ml_forecast@v1`, `human_forecast@v1`, and `forecast_call@v1`), removing `play_calling`, `mbr_qbr`, and `territory_design` from the repo, PyPI wheel, registry, MCP server/discovery, CLI, and UI suite switcher (noting them as non-interactive *Coming soon* roadmap items).
  - Decoupled `forecast_call@v1` completely into self-contained private helpers (`packages/forecast_call/engine/_history.py`, `_signals.py`, and inline QTD win-rate calculation), preserving exact single-snapshot reconciliation (`$1.46M` at risk, `9` signals, `11` deals on docket, `14` decisions on FairHarbor Demo).
- **UI Bundle Headroom Reclaimed (`~27 KB` under `465 KB` ceiling)**
  - Tree-shook Web-Studio-only `BASE_DATASET_SCHEMAS` out of `forkops-app.js` (`ui/studio/adjacent-looks.js`), delegated `package-v2-inner.js` formatting to the loaded `forkops-viz.js` runtime with import-scoped shims (`ui/build-package-v2.mjs`, saving `3.7 KB` in `INNER_BOOTSTRAP`), and removed retired UI screens — dropping `ui/dist/forkops-app.js` to `437,910 B` (`27,090 B` headroom).

### Fixed

- **Forecast Suite Visual Craft Polish (`ml_forecast`, `human_forecast`, `forecast_call`, `ui/shared/forecast-surface.js`)**
  - Eliminated the `-16px` `size-changed` height under-report across all screens (`.sr-only, #status.sr-only` zeroed geometry + `#package-root`-only `scrollHeight` floor preserving shrink) and guarded programmatic `.focus()` on `navigator.userActivation` (`0` Chrome permissions-policy console violations).
  - Fixed monotonic Home gauge & anchored ML quota tick placement, strict Org Viewer RBAC gating (`diagnostics.can_write` + write-workflow role gates), responsive `860px` desktop / `780px` split-pane column collapse, tabular 1dp column alignment, `ml_forecast` honest `cannot_compute` & upgraded `model_diagnostics` (`Tier`, `Brier`, 3-model comparison, stage calibration, backtest), `human_forecast` inline `Commit / Most Likely / Best Case` strip + `open_pipeline`/`open_deals` + dynamic breadcrumbs, and `forecast_call` Weekly Call Command Center + `call_decisions_ledger` / `trailing_accuracy_panel` + Agenda Priority queue + `Open in HubSpot ↗` (`openLink` forwarding).
- **Revenue Pulse Top-Spacing, Visual Craft & Full Dark-Mode Parity (`revenue_pulse`, `ui/`, `src/forkops_core/mcp/revenue_presentation/`)**
  - Removed the orphaned `[Edit with Claude]` row on single-tab live owner views, deduplicated stacked `Done` buttons in Edit Mode, balanced top chrome spacing (`main` padding + `.sandbox-stage` margin + `demo_public` header streamlining), aligned Story Block grid & `even pace` / `$1.37M pace` clearance, unified native block vertical rhythm, and fixed `.fo-unfurl__inner` horizontal clipping & `Pipeline coverage` KPI focus feedback.
  - Added full dark-mode parity across `revenue_pulse` and outer shell drawers (`tokens.css`, `components.css`, `forkops-app.css`, `theme.js` default-theme cascade preservation).
  - Fixed `$1.25M` Bookings pace Y-axis SVG left overflow via dynamic left margin (`revenue_overview_display.py`), omitted all-null comparison columns (`FY26 Q4`) with honest `"FY26 Q4: no history"` disclosure, rendered unelapsed pacing days as `—` and low-sample `where_we_win` raw table cells as `n<5` / `n<2`, trimmed leading `$0` quarters in `quarterly mix` chart rendering with `"History starts ..."` disclosure, and fixed `kpi_strip` `tone: 'info'` badge fabrication.

## [1.0.2] - 2026-12-14

### Security

- **SQL AST Guard & Per-Query GUC Pinning (`db/sql_query.py`)**
  - Replaced blocklist-only function checks with a strict explicit pure-function allowlist (`ALLOWED_FUNCTIONS`), blocking PostgreSQL SPI executors (`ts_stat`, `ts_rewrite`), catalog/info-leak helpers, and arbitrary unvetted/extension functions.
  - Hardened 3-part identifier validation strictly to canonical `forkops_query.<view>.<column>` references (`CANONICAL_VIEW_COLUMNS`) and re-pinned all `forkops.*` session GUCs via `SET LOCAL` before every query in `execute_queries`.
- **ABI v1.0 View & MCP Scope Isolation (`sql/0001_core_v1.sql`, `mcp/`, `auth/local.py`, `packages/access.py`)**
  - Closed segment/pipeline/blank-scope leaks in `v_forecast_hierarchy`, `v_forecast_submissions`, `v_forecast_notifications`, `v_forecasts`, `v_goals`, and `v_forecast_cycles` (preserving exact 17-view ABI v1.0 column signatures).
  - Routed `inspect_workspace` and `get_goals` through `forkops_query.v_*` with fail-closed `resolve_workspace_scope` (`user_id` or normalized `member_email`, failing closed on missing/revoked/conflicting Viewer grants), gated `query_workspace` behind `"draft"` capability, enforced `rls_scope` + active non-empty `package_members` checks in `get_recorded_run`, and ensured persisted DB `grant_scope` always dominates caller-supplied `row_scope`.

### Fixed

- **Semantic Profile & 7-Package Harness Hardening (`packages/`, `mcp/executor.py`, `ui/`)**
  - Fixed `load_engine_semantic_profile` to query exact `0001_core_v1.sql` columns inside `rls_scope()`, wired `workspace_semantic_profile` exclusions/calibrated `revenue_field`/`default_pipeline_id` and Tier-2 `hubspot_goal_targets` fallback across `revenue_pulse` and all base engines, and enabled SQL `config_hooks` (`deal_filter_query`, `custom_play_queries`, `stage_weights_query`, `pacing.curve.type="sql_query"`) with declared-placeholder parameter binding.
  - Eliminated ML↔Human↔Forecast Call rounding drift to exact `$0.00` parity, preserved honest `cannot_compute` on empty workspaces, rendered intentional `null` table cells as `—`, preserved waterfall end-caps inside `<= 16 KB` narratives, and wired `forecast-surface.js` YAML view routing + L2 stock-view edit override detection.
  - Fixed `capture_snapshot_goals` Tier-2 HubSpot goal capture, dynamic `fiscal_year_start_month` goal normalization, `line_items`/`quotes` sync cursor advancement, unified `NotificationChannelAdapter` (`ResendAdapter` + `SmtpAdapter`), and non-owner `member` rep check-in permissions in `manage_forecast`.
- **Developer CLI, Pool, Telemetry & HubSpot 401 Resilience**
  - Added `forkops pull <pkg> --fork <slug>`, graceful optional-pytest skipping in `forkops test` (unless `--pytest`), `--api-url`-scoped L3 push checks, and surgical `spec_to_dir` updates preserving `.git/`/`tests/`/`engine/`.
  - Added PostgreSQL pool `statement_timeout`/`idle_in_transaction_session_timeout` + TCP keepalives, level-tagged stdout/stderr structured logging, and reactive `force=True` token refresh on HubSpot HTTP 401.

## [1.0.1] - 2026-12-14

### Fixed

- **Single `run_package` Call & Headless JSON Parity**
  - Default `run_package(include_ui=True)` now returns BOTH the interactive SEP-1865 MCP App and a compact governed JSON narrative (`texts=[banner, json]`, strictly `<= 16 KB` across all 7 official packages, including `executive_kpis`, `overview`, `strategy_outlook`, and `analyst_brief` for `revenue_pulse`) plus `"ui/resourceUri"` in `_meta`, eliminating duplicate `run_package` calls in interactive chat.
  - Headless `run_package(include_ui=False)` now emits canonical JSON text (`text=None` → `json.dumps(structured)`) and the MCP App shell renders a calm non-error status notice rather than an error card when `include_ui=False` completes cleanly.
  - Updated `STAGE1_INSTRUCTIONS` and the `run_package` tool description to instruct calling `run_package` once per turn (`render at most one App frame per turn`) while keeping `instructions <= 2,400 chars` and `tools/list <= 38,000 B`.
- **On-Demand Historical Snapshot Reconstruction & Calm `"syncing"` Loading State**
  - Added `Reader.deal_history(cutoff)`, `Reader.deal_created_at_map()`, and `Reader.earliest_history_at(pipeline_id)` (memoized under `cached_reads()`, returning empty cleanly on `DemoMemoryReader`) and persisted `hubspot.history_stage_map` + `hubspot.history_backfill_completed_at` in `SyncEngine`.
  - Wired Step 4 point-in-time reconstruction (`reconstruct_deals_as_of`) and mid-quarter history auto-anchor (`history_anchored`, `history_starts_date`, `history_disclosure`) into `revenue_pulse` Pipeline Movement (and prior-period Coverage books), gated cleanly so partial history never leaks while backfill is pending.
  - Added a dedicated calm `"syncing"` state across `revenue_interactive.py` and the SEP-1865 UI (`dashboard-validate.js`, `dashboard-core.js`, `drilldown.js`, `components.css`) showing a warm-paper loading panel (`"Building pipeline history…"`) instead of a `"can’t compute"` hatched box while background deal history finishes syncing.
- **Cleaner Default `revenue_pulse` Shell**
  - Removed the `WORKFLOWS` strip (`packages/revenue_pulse/workflows/` and `workflow_order`) from default `revenue_pulse`, updated its `Plan Q+1` CTA prompt to inspect `forward_coverage` directly, and regenerated `packages/revenue_pulse/forkops.lock` while preserving full workflow support for packages and forks that declare workflows.

## [1.0.0] - 2026-12-14

Initial Apache-2.0 open-source release of ForkOps Core — an agent-first GTM operational engine and official RevOps package suite built on vanilla PostgreSQL 16+.

### Added

- **Vanilla PostgreSQL 16+ Baseline & Read ABI v1.0 (`sql/0001_core_v1.sql`)**
  - Single idempotent schema baseline exposing 17 `security_barrier = true` views in `forkops_query` (`v_deals`, `v_companies`, `v_pipeline_stages`, `v_deal_stage_history`, `v_deal_line_items`, `v_products`, `v_quotes`, `v_forecasts`, `v_deal_history`, `v_snapshots`, `v_snapshot_deals`, `v_goals`, `v_package_outputs`, `v_forecast_hierarchy`, `v_forecast_cycles`, `v_forecast_submissions`, `v_forecast_notifications`) strictly to the least-privilege `forkops_package_reader` role.
  - Canonical IANA workspace timezone validation, dynamic fiscal calendars, point-in-time immutable `snapshot_deals` v2, unified versioned dimensional goals with `trim_scale()` numeric precision and Member Quota Visibility, `package_runs.row_scope` fail-closed isolation, and recursive forecast hierarchy subtree isolation.
- **7 Official Apache-2.0 RevOps Packages (`packages/`)**
  - Lossless Git package layout (`forkops.yaml`, `forkops.lock`, `config.yaml`, `context.yaml`, `AGENT.md`, `views/`, `workflows/`, `engine/`) with deterministic pure-`Decimal` server-side math, `cannot_compute` honesty, `n >= 5` sample floors, 4-Gate Compile-Verify, and 3-way upgrade previews:
    - `revenue_pulse@v1` — Executive quota pacing, What Moved pipeline bridge, STLQ and dynamic Q+1 forward coverage, sales trends, and win-rate diagnostics, with a clean 3-card default overview layout (`pacing`, `pipeline_movement`, `where_we_win`).
    - `ml_forecast@v1` — Multi-model statistical quarter-end landing forecast (Empirical Bayes stage+slip P10/P50/P90, create-and-close composite, historical pacing run-rate), deal risk scoring, and multi-quarter backtesting.
    - `human_forecast@v1` — Arbitrary N-layer human forecast roll-up, cascading layer deadlines, manager override tracking, WoW call waterfall, Human-vs-Model variance, and longitudinal forecast accuracy.
    - `play_calling@v1` — Dollar-ranked GTM signal detection (stalled commits, serial slippers, Q+1 pipe-gen gaps, rep coaching) and forkable SQL plays.
    - `mbr_qbr@v1` — Governed Monthly/Quarterly Business Review deck with executive scorecard, revenue bridges, funnel dwell, rep dispersion, and Q+1 outlook.
    - `forecast_call@v1` — Weekly Forecast Call composite orchestrator joining Pulse, ML, Human, Play Calling, and MBR/QBR with 3-phase BYO-token workflows.
    - `territory_design@v1` — Open-pipeline territory balance diagnostics, imbalance ratios, and constrained rebalancing scenarios.
- **Unified SEP-1865 MCP App Shell (`ui/`)**
  - Single zero-dependency HTML/SVG shell (`connect-src 'none'`, dual SHA-256 script hash pinning, nested `sandbox="allow-scripts"` iframe, offline OFL fonts) serving full Revenue Pulse and base-engine interactive payloads for every official and forked package, with 197 automated UI tests and static bundle verification (`ui/verify-bundle.mjs`).
- **Universal Lean MCP Server (`forkops-mcp`)**
  - 21 model-visible + 7 app-only tools (`tools/list <= 38 KB`, `instructions <= 2,400 chars`), `stdio` and Streamable HTTP transports, `run_package(include_ui=false)` headless parity, zero-auth FairHarbor `--demo` mode (with accurate freshness & movement range), and public agent discovery endpoints (`/.well-known/mcp.json`, `/.well-known/forkops-packages.json`, `/llms.txt`).
- **Read-Only HubSpot 2026-09 Connector & Sync Worker (`forkops-worker`)**
  - Fail-closed read-only HTTP allowlist, zero personal contact PII ingestion, 429 `Retry-After` rate limiting, atomic cursor commits, deletion mass-wipe guard, property history unnesting, native HubSpot goal target sync, batched PostgreSQL upserts, connection-pooled `httpx.Client` reuse, two-phase streaming progress sync, and automatic most-active pipeline selection (respecting explicit workspace pins).
- **Developer CLI & Single-Tenant Docker Compose (`forkops`)**
  - Complete `forkops` CLI (`init`, `up`, `pull`, `test`, `push`, `export`, `upgrade`, `feedback`), self-hosted Docker Compose stack (`postgres:16-alpine`, `forkops-worker`, `forkops-mcp`), and zero-spyware `FORKOPS_FEEDBACK=off` default with locally PII-scrubbed Show-Before-Send reporting.
- **Conformance & Variance Test Suites (`tests/`)**
  - Automated Suites A–D (Connector, Universal 7-Package, Read ABI v1.0, and Apache-2.0 Boundary Guard), ForkOps 07 §9 golden acceptance suite, and 8-archetype Portal Zoo variance suite.
