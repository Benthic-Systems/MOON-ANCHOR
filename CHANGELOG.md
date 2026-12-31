# Changelog

All notable changes to MOON ANCHOR are documented here.

## [Unreleased]

### Added
- Workbench Studio preview runtime packaging and pinned integrity checks on `main` after `v1.14.0`. This post-release source change is not included in the published artifacts. CI executable smoke checks and installed-wheel synthetic acceptance passed; interactive synthetic acceptance of the exact Windows executable also passed (non-publishing Release rehearsal at `27aca70`).

## [1.14.0] - 2026-12-28

### Windows packaging
- The Windows archive requires the official Microsoft Visual C++ v14 x64
  Redistributable and supported Windows 10 or 11 x64. Obtain the runtime
  directly from Microsoft. The archive no longer bundles Microsoft runtime
  DLLs. See QUICKSTART.txt for the prerequisite link. The release CI and
  executable smoke checks passed; fresh-machine validation of the VC++
  prerequisite and upgrade testing remained outstanding at publication.

### Added
- `moonanchor doctor`: a grouped, read-only diagnostic command for the
  detected Record installation with an explicit readiness model (ready,
  degraded, not-ready, undetermined). It reports required layout files,
  optional `Script.uep` availability, profile and catalog usability, cache
  integrity (existence, size and SHA-256 of every referenced blob), `repak`
  and Python availability, verified local install and backup state, and
  running-game status. `repak --version` runs with a short timeout, no
  encryption key, and a sanitized environment; raw tool output is never
  shown. It never modifies the installation or cache, installs dependencies,
  cleans up files, performs network requests, or prints the pak encryption
  key.
- `AssetCache.verify()`: a read-only cache integrity scan reporting valid,
  missing, corrupt, or inaccessible blobs with deduplicated physical bytes;
  it never repairs, deletes, or rewrites anything.
- `scan_running_game_processes()` and `ProcessScan`: report whether process
  enumeration was complete while preserving partial matches; the Windows
  provider marks inaccessible process images and truncated process lists as
  incomplete.
- Self-owned Unreal 4.27 sample project (`examples/unreal-sample`) with a
  portable C++17 manifest/content validation core shared by the Unreal loader
  and synthetic tests, a declarative JSON content import into fixed Unreal
  structures, a Slate text display owned by the local player controller with
  composite-font fallback, shaped bidirectional text, isolate-aware paragraph
  direction, line-end whitespace handling, measured-width wrapping, viewport
  clipping, scrolling, load error text, and build/import/validation
  documentation.
- Modding Workbench Milestone 2: versioned `.moonproject` projects
  (`moonanchor.workbench`) with local asset references, per-file SHA-256 pins,
  operation provenance, presets, and undo/redo; a searchable Asset Browser
  (`moonanchor.discovery`) over existing `AssetCatalog`/`AssetSource`
  infrastructure, local asset folders, and the configured Record profile;
  multi-asset Mod Creator integration with missing/changed/stale edit
  reporting; `.locres` localization editing; conflict surfacing before
  export; and `project validate|assets|export` CLI commands.
- Workbench Project Management V2: asset add/remove/replace history with
  bounded undo/redo that preserves edits, references, hashes, and provenance;
  hash-verified asset relinking that never overwrites local files or accepts
  changed content without explicit confirmation; a stale/orphaned/invalid edit
  review window with reapply and remove actions; atomic local crash-recovery
  snapshots (references and edit metadata only) with recovery or dismissal on
  reopen; and a linked project health summary. Adds `project health` to the
  CLI and extends Workbench documentation and tests.

### Changed
- Record profile: the loose `Record/Content/Script.uep` archive is now
  optional for ordinary asset workflows, and its availability is checked
  against the current filesystem state instead of being snapshotted when the
  profile is constructed. The executable and main pak remain required for
  detection, `asset_source(include_script_archive=True)` reports a clear
  error when the loose file is missing, and installation fingerprinting
  includes the script archive only when present (fingerprints for existing
  installs that have the file are unchanged). Detecting an installation still
  does not establish full game compatibility, and script/bytecode editing
  remains unsupported.

## [1.13.0] - 2026-12-21

### Added
- Mod Creator desktop GUI (`moonanchor creator`; also **Mod Creator...** in
  the manager window): edits supported DataTable and DataAsset parameters in
  local files and exports a `.moonmod` bundle without hand-writing JSON, with
  explicit confirmation before in-app updates or closing with pending edits.
  Editing and exporting never install or change game files.
- `dataasset.set_property` editable DataAsset properties: nested property and
  array-element edits in property-based UE4.27 data assets by dot/bracket
  path, with strict type, path, bounds, and conflict validation.
- `raw.asset_pack` declarative operation and `OperationAssetPackHandler`
  optional adapter capability: installs an opaque, manifest 1.2.0 ZIP payload
  beneath one virtual target prefix, supporting new and replaced asset files
  in a single build, patch pak, or `.moonmod` bundle. Includes strict archive
  validation and size/entry bounds.
- Optional PyPI Trusted Publishing: the Release workflow gains a
  `pypi-publish` job that runs after the GitHub Release and is gated by the
  `PYPI_AUTHORIZED` repository variable and the protected `pypi` GitHub
  environment. It verifies the release checksums and uploads only the matching
  wheel and sdist; publishing stays disabled by default. Includes
  `tools/select_pypi_artifacts.py` (which also requires both selected files
  to be covered by `SHA256SUMS`), release-gate and artifact-selection tests,
  and manual setup/rehearsal documentation in `docs/releasing.md`.

### Changed
- Plugin author tooling and documentation: the copyable compatibility template
  now pins the adapter API version it supports, canaries mismatched-version
  rejection, verifies installed entry point registration when available
  (failing when the installed distribution declares no entry point for the
  plugin module, and loading it in a clean interpreter so the source checkout
  cannot mask a wheel that omits the module, with results exchanged through a
  temporary JSON file and diagnostic output decoded leniently so plugin output
  cannot corrupt or crash the check), and no longer assumes a fixed repository
  depth for `sys.path`; the adapter author
  guide adds a minimal working plugin, loading troubleshooting, and notes that
  `plugins list` is metadata-only and plugin profiles are not used by the CLI.
- Split the static project site from the AP Planner sources: `tools/website/`
  now owns the landing page, guides, Mod Browser, site build, visual regression,
  and `SITE.md`; `tools/ap-planner/` keeps the planner page, card data, icons,
  planner tests, shared font/brand assets, and roadmap. Published URLs are
  unchanged.

### Fixed
- Data asset conflict checks are order-independent and linear, consult
  conflict hooks between pathful handlers and in both directions for
  same-handler operations, and resolve the DataAsset review findings.
- Catalog display-name and URL validation follows Python Unicode semantics
  (for example Turkish dotless-i display names), bounds relative bundle URLs,
  and keeps the generator and verifier aligned.
- `AdapterRegistry` now rejects non-integer adapter `api_version` values:
  booleans (`True`) and floats (`1.0`) were previously accepted as API
  version 1, while strings and `None` were already rejected.
- Plugin discovery and explicit loading now reject entry points reported for a
  different entry point group instead of trusting the metadata backend's
  filtering.

## [1.12.1] - 2026-12-20

### Added
- Beginner website guides: "Install mods for Fate/EXTRA Record" (download,
  checksum, desktop manager walkthrough, install/update/remove, Updates
  dialog, troubleshooting, word list) and "Make your first mod" (tools,
  locres/DataTable/raw examples, manifest, validate/preflight, build/package/
  bundle, test, share/update), with screenshots, landing-page links, and site
  build checks.

### Fixed
- Plan, report, and Updates dialogs reserve their action rows before
  expandable content so buttons keep their full height and labels.

### Changed
- Version bumped to `1.12.1`; API, README, SCOPE, FRAMEWORK, roadmap,
  compatibility matrix, and landing page version references aligned with the
  `1.12.1` patch release within the `v1.0.0` distribution scope and
  authorization record.

## [1.12.0] - 2026-12-20

### Added
- Automatic and manual application updates: the desktop manager can check
  GitHub Releases on startup (configurable in the Updates dialog), show the new
  version with release notes, download the Windows archive, verify
  `SHA256SUMS-windows-exe` and SHA-256, stage it safely, and swap/relaunch via
  a detached helper with rollback on failure. Adds `moonanchor self-update
  [--check|--apply]`, `moonanchor.updater`, and settings persisted in
  `settings.json`.
- Mod updates: installed mods can be updated in place from a newer
  `.moonmod` bundle ("Update selected..." in the desktop manager or
  `moonanchor update-mod <bundle> [--apply]`) or from an optional static
  catalog URL. Updates preserve original game-file backups, remove stale files,
  restore removed stock files, report exact plan changes, and roll back on
  failure.
- Desktop Updates dialog for application update checks, the automatic-check
  setting, optional mod catalog URL, and one-click verified mod updates.

### Changed
- Website landing page Get Started step 03 now describes opening the desktop
  mod manager window.
- Version bumped to `1.12.0`; API, README, SCOPE, FRAMEWORK, roadmap,
  compatibility matrix, and landing page version references aligned with the
  stable `1.12.0` minor release within the `v1.0.0` distribution scope and
  authorization record.

## [1.11.0] - 2026-12-20

### Added
- Desktop mod manager window (`moonanchor gui`; also opened when the
  standalone Windows executable is launched with no arguments, with the
  terminal `menu` kept as a fallback): shows installed mods and backups,
  installs `.moonmod` files or the optional local-only startup splash after
  a reviewed plan dialog and explicit confirmation, removes mods with backup
  restore, checks setup, and opens the AP Planner only on request. The
  standalone build now bundles Tk and the MOON ANCHOR emblem assets (no game
  or splash assets); the terminal menu remains available via
  `moonanchor menu`.
- Public roadmap `ROADMAP.md` covering the shipped `v1.10.0` status, the next
  Fate/EXTRA Record full-release validation milestone, optional future work,
  and out-of-scope items; aligned README, FRAMEWORK, SCOPE, compatibility,
  documentation index, and contributing references.

### Changed
- Version bumped to `1.11.0`; API, README, SCOPE, FRAMEWORK, roadmap,
  compatibility matrix, and landing page version references aligned with the
  stable `1.11.0` minor release within the `v1.0.0` distribution scope and
  authorization record.

## [1.10.0] - 2026-12-20

### Added
- Guided interactive player menu (`moonanchor menu`; also opened when the
  standalone Windows executable is launched with no arguments): install
  `.moonmod` files with a dry-run plan and confirmation, list or remove
  installed mods with backup restore, check game setup, and open the AP
  Planner only on explicit request. Offers install/remove for the optional
  `live-moon-anchor-splash` startup splash when a local splash patch is
  present (`MOONANCHOR_SPLASH_PATCH` overrides the default local path); splash
  assets stay local-only and are never bundled or distributed.
- Recorded the 2026-12-20 user-local live `Script.uep` loose-file probe in
  `docs/acceptance-record.md`: replacing 100 opaque MCPK entries via
  `mcpk.replace_entry` hung the demo before the title screen, and stock
  restoration launched normally; valid payload/script compatibility remains
  unverified.
- Website player downloads: landing-page hero "Download for Windows" button
  (direct stable `moonanchor-win64.zip` asset link), "Open AP Planner" action,
  and a three-step Get Started section covering download, checksum
  verification, bundled repak, guided-menu review, and restore; README links
  the direct download.

### Changed
- Version bumped to `1.10.0`; API, README, SCOPE, FRAMEWORK, compatibility
  matrix, and landing page version references aligned with the stable
  `1.10.0` minor release within the `v1.0.0` distribution scope and
  authorization record.

## [1.9.0] - 2026-12-20

### Added
- Player distribution for Windows: `tools/fetch_repak.py` fetches the pinned
  `repak` v0.2.3 release (exact size and SHA-256 verified, expected executable,
  license, and readme members only), and
  `tools/build_windows_exe.py --repak-dir` bundles `repak.exe`, its licenses,
  and `QUICKSTART.txt` in the standalone archive. Frozen executables
  automatically discover the sibling `repak`, and release publishes a stable
  `moonanchor-win64.zip` alias whose `SHA256SUMS-windows-exe` covers both zip
  names.
- MOON ANCHOR brand emblem (`tools/ap-planner/logo.svg`): an isometric
  hexagon chamber inspired by the requested reference, rendered in the warm
  inverse-Moon-Cell palette (crimson `#ff4d5e`, amber `#e8c27a`, ivory
  `#efeae0` on near-black). Used as the site favicon, navigation mark, landing
  hero mark, and planner header mark, plus a 1200x630 `og-image.png` social
  card wired into Open Graph/Twitter metadata.
- Static site polish: bundled favicon for the landing page and planner,
  canonical/Open Graph/Twitter metadata, a restrictive Content-Security-Policy
  that blocks external resources on the landing page, a skip link, a navigation
  brand mark, and footer Documentation/Releases links.
- Node site-build tests (now `tools/website/test-site-build.cjs`) covering
  landing-page metadata/self-containment, favicon bundling, and deterministic
  site output; wired into the Tests, Release, and Pages workflows.
- Repository hygiene tests (`tests/test_repository_hygiene.py`) validating
  relative Markdown links, pinned GitHub Actions SHAs, Dependabot config, and
  homepage/history version references.
- `.github/dependabot.yml` for grouped monthly updates of pinned GitHub
  Actions.

### Changed
- GitHub Pages workflow actions are pinned to full commit SHAs, matching the
  other workflows.
- README, documentation index, contributing guide, release guide, and PR
  template mention the site tests and additional documentation links.
- Release workflow checksum verification and executable smoke test now run as
  separate steps so a checksum failure cannot be masked by the final smoke
  test.
- Version bumped to `1.9.0`; API, README, SCOPE, FRAMEWORK, compatibility
  matrix, and landing page version references aligned with the stable
  `1.9.0` minor release within the `v1.0.0` distribution scope and
  authorization record.

### Fixed
- `tools/build_windows_exe.py` reproducible-build verification now removes
  the first build output when the second build fails or raises, and reports the
  specific differing artifact (archive name, archive SHA-256, or checksum file)
  instead of printing equal archive digests for checksum-only mismatches.
- Fixed ZIP symlink detection in `tools/verify_windows_exe.py` and
  `tools/fetch_repak.py` to read the Unix mode bits from the high 16 bits of
  `external_attr`, adding a symlink regression test.
- Hardened player-distribution tooling: partial repak write cleanup, rejection
  of empty repak bundle files, `QUICKSTART.txt` required by the repak smoke
  test, HTTPS/HTTP-exception handling in repak fetch, and in-job checksum
  verification before release publishing.
- Added regression tests for environment override, checksum-only and
  archive-name mismatches, second-build failure cleanup, workflow
  `--verify-reproducible` wiring, `.github` Markdown link coverage, stricter
  landing self-containment checks, and 1200x630 social-card dimensions.

## [1.8.0] - 2026-12-19

### Added
- Reproducible same-toolchain Windows standalone executable builds:
  `tools/build_windows_exe.py` runs PyInstaller with fixed
  `PYTHONHASHSEED` and `SOURCE_DATE_EPOCH` (explicit environment override,
  otherwise latest git commit time, falling back to `1980-01-01T00:00:00Z`),
  validates the epoch value, and adds `--verify-reproducible` to build twice
  and require byte-identical archive and checksum output (cleaning up the
  first output on mismatch). Test and release workflows run the verification.
- Unit tests for source-date-epoch resolution/validation, the seeded PyInstaller
  environment, and reproducible-build comparison/mismatch cleanup.

### Changed
- README, compatibility, releasing, security, scope, and framework
  documentation now distinguish same-toolchain reproducible Windows
  executable builds (verified in CI) from cross-toolchain rebuilds that may
  differ because bootloader and CPython binaries are toolchain inputs.
- Version bumped to `1.8.0`; README, API, scope, framework,
  compatibility, and landing page version references aligned with the stable
  `1.8.0` minor release. `1.8.0` is a compatible minor release within the
  `v1.0.0` distribution scope and authorization record.

## [1.7.1] - 2026-12-19

### Added
- Plugin author compatibility test template at
  `examples/sample-plugin/tests/test_plugin_compatibility.py` using only
  documented public `moonanchor` imports: `register(registry)` entry-point
  coverage, adapter `api_version` and runtime protocol checks, optional
  capability detection, codec round-trip conformance, and a synthetic
  preflight/build. The repository suite runs the template on every CI matrix
  entry and adds public plugin API export/signature/field contract tests plus
  an end-to-end CLI `build --plugins` run against installed plugin
  distribution metadata (and verifies `build` without `--plugins` rejects the
  plugin operation).

### Changed
- Documented the plugin `1.x` deprecation and compatibility policy in
  `API.md`, `docs/compatibility.md`, and `docs/adapter-authors.md`:
  plugin-facing changes stay additive or fix incorrect behavior, optional
  capabilities never become required within `API_VERSION = 1`, deprecated API
  or behavior is announced in `CHANGELOG.md` and author guides, stays
  functional for at least one subsequent minor release, and is removed only
  with a new `API_VERSION` and documented migration.
- Version bumped to `1.7.1`; README, API, scope, framework,
  compatibility, and landing page version references aligned with the stable
  `1.7.1` patch release. `1.7.1` is a compatible patch release within the
  `v1.0.0` distribution scope and authorization record.

## [1.7.0] - 2026-12-19

### Added
- Typed `mcpk.replace_entry` operation (codec `record.mcpk`) for
  container-level opaque entry replacement in the single-file
  `Record/Content/Script.uep` bundle: requires unsigned 32-bit `dir_hash`,
  `name_hash`, manifest-declared `payload`, and `expected_stored_size`;
  supports optional lowercase SHA-256 `expected_sha256` stale guard and
  optional `raw_size`; rejects duplicate identifiers, unsupported shapes,
  invalid schemas, over-limit payloads, and malformed containers; enforces
  256 MiB archive, 4,096 directory, and 65,536 file-record bounds
  (`MAX_MCPK_ARCHIVE_BYTES`, `MAX_MCPK_DIRECTORIES`, `MAX_MCPK_FILES`);
  preserves untouched payload bytes and deterministic layout; reports entry
  hashes/sizes/raw_size state/archive delta; conflicts per
  `mcpk entry <dir_hash>:<name_hash>` and across codecs; never parses or
  executes script payloads. Exports `McpkReplaceEntryHandler` and
  `McpkOperationError`.
- Synthetic tests covering MCPK handler schema/protocols, payload guards,
  stale selection, duplicate identifiers, bounds, malformed archives and
  bundle shapes, layout-preserving same-size/resize/no-op edits, build and
  preflight diagnostics, staging, conflict/codec-mixing failures, payload
  integrity, and manifest mutations.
- Explicit Script.uep target opt-in:
  `RecordProfile.asset_source(include_script_archive=True)`,
  `ScriptArchiveAssetSource`, `ScriptArchiveError`,
  `SCRIPT_ARCHIVE_TARGET`, `MAX_SCRIPT_ARCHIVE_BYTES`, and the
  `--script-archive` flag on `build`/`preflight` expose the loose
  `Record/Content/Script.uep` file as a read-only single-file build target
  with bounded (256 MiB), link/junction-rejecting regular-file reads; default
  sources still exclude it.
- Synthetic route tests covering opt-in source behavior, build/preflight/stage
  of a Script.uep target, loose-file staged install with backup and uninstall
  restore, CLI flag wiring, and patch-pak rejection.

### Changed
- `McpkCodec` now requires the single bundle member to be named
  `Script.uep`, matching the typed target contract; duplicate-identifier
  container round-trip acceptance remains unchanged.
- Record patch-pak packaging now rejects the loose
  `Record/Content/Script.uep` target; staged script-archive changes use the
  generic loose-file installer path instead of relying on unverified patch-pak
  override behavior.
- Version bumped to `1.7.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.7.0` minor
  release. `1.7.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

## [1.6.0] - 2026-12-19

### Added
- Manifest format `1.2.0` with bounded, size- and SHA-256-pinned `payloads`
  declarations for opaque payload files (1-32 entries, safe manifest-relative
  paths confined to the manifest directory, at most 64 MiB each and 128 MiB
  total); manifest validation/inspect/preview parse metadata only while build
  and preflight verify each payload's bounded regular-file read, exact size,
  and digest.
- Optional additive `OperationPayloadHandler` capability
  (`apply_with_payloads(value, operation, payloads)`) receiving a read-only
  mapping of verified payload paths to bytes; handlers without it remain
  unchanged.
- `raw.replace_asset` operation and opaque `record.raw` codec
  (`RawAssetCodec`, `RawReplaceAssetHandler`, `RawAssetError`,
  `RawAssetOperationError`) replacing a whole uninterpreted asset bundle from
  manifest payloads: exact bundle file-set matching, immutable verbatim bytes,
  identical-byte no-op, whole-target `raw asset bundle` conflict key,
  conflicting-codec rejection against typed operations on the same target,
  deterministic size-change descriptions, and no typed structural or
  engine-version validation (documented explicitly).
- `.moonmod` bundle support for manifest 1.2.0 source payloads
  (`source/payloads/...`, `ModBundle.source_payloads`) verified against both
  bundle metadata and manifest pins; payload-free bundle shapes remain readable
  and static catalog verification accepts 1.2.0 bundles.
- Design, mod-author, adapter-author, compatibility, security, API, README,
  framework, and scope documentation for opaque/raw asset replacement; new
  `tests/test_record_raw_replacement.py` plus existing bundle test updates.

### Changed
- Raised the `.moonmod` archive member limit from 128 to 160 to accommodate
  up to 100 content files and 32 source payload files alongside required
  members.
- Version bumped to `1.6.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.6.0` minor
  release. `1.6.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

## [1.5.0] - 2026-12-19

### Added
- FName-backed, soft-object, and package-local object-reference map entries
  (`NameProperty`, `EnumProperty`, `SoftObjectProperty`, `ObjectProperty`)
  for `datatable.set_map_entry` and `datatable.remove_map_entry`, with
  existing-name resolution, canonical `Name_N` suffix support, object-index
  import/export range checks, untouched-entry wire preservation, and
  duplicate/malformed body rejection.
- `SoftObjectProperty` and `ObjectProperty` array elements for
  `datatable.set_array`, `datatable.insert_array_element`,
  `datatable.remove_array_element`, and `datatable.move_array_element`,
  with validated soft-object objects and package-local object indices.
- Cross-package translation of FName/soft-object map and array references
  using the destination package name map (missing names rejected);
  self-contained scalar map bodies including `ByteProperty` copy verbatim,
  while package-local object-reference maps and arrays are rejected.
- Design, authoring, compatibility, and security documentation for the new
  map and array reference rules, plus synthetic round-trip, validation,
  conflict, build/preflight, and cross-package tests.

### Changed
- Version bumped to `1.5.0`; README, API, scope, framework,
  compatibility, and landing page version references aligned with the stable
  `1.5.0` minor release. `1.5.0` is a compatible minor release
  within the `v1.0.0` distribution scope and authorization record.

## [1.4.1] - 2026-12-19

### Added
- Installable reference plugin: `examples/sample-plugin/pyproject.toml` builds
  the `moonanchor-sample-plugin` 0.1.0 wheel with the
  `sample = "sample_plugin:register"` entry point in the `moonanchor.plugins`
  group, and the example and adapter-author docs include an end-to-end build,
  install, `plugins list`, and explicit `--plugins` walkthrough.

### Changed
- Documentation adds a plugin API stability and community beta statement in
  `docs/compatibility.md` (stable contracts, additive 1.x policy, what is not
  yet provided) and notes packaging trust boundaries in `docs/security.md`.
- Tests cover the example plugin's `pyproject.toml` metadata and simulate an
  installed distribution from it for metadata-only listing, no-import
  discovery, and explicit entry-point loading; CI package builds now also
  build the example plugin.
- Version bumped to `1.4.1`; README, API, scope, framework,
  compatibility, and landing page version references aligned with the stable
  `1.4.1` patch release. `1.4.1` is a compatible patch release within
  the `v1.0.0` distribution scope and authorization record.

## [1.4.0] - 2026-12-19

### Added
- Plugin discovery metadata API: exported `PluginEntryPoint` and
  `discover_plugin_entry_points(group=PLUGIN_ENTRY_POINT_GROUP)` discover,
  validate (group/name/duplicate/value metadata), and return installed entry
  points sorted by name without importing plugin modules or executing plugin
  code. `moonanchor plugins list [--group <group>] [--json]` prints the same
  metadata from the CLI.
- Explicit CLI plugin opt-in: `build` and `preflight` accept `--plugins` to
  load installed `moonanchor.plugins` entry points into the Record registry
  before running; without the flag the CLI never loads plugin code, and
  discovery/load/registration failures abort with atomic rollback.

### Changed
- Version bumped to `1.4.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.4.0`
  release. `1.4.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

## [1.3.0] - 2026-12-19

### Added
- Generated static catalog browser pages: `catalog page <catalog>
  --output <page.html> [--title <title>]` and public
  `render_catalog_page(catalog, *, title=None)` /
  `write_catalog_page(catalog, output_path, *, title=None)` helpers write a
  deterministic, self-contained, script-free HTML page with inline CSS, a
  restrictive CSP meta tag, HTML-escaped catalog metadata, resolved bundle
  links, checksums, and ready-to-run commands. Local or hosted `https://`
  catalog JSON is supported; generating a page never downloads bundles,
  includes no external resources or local filesystem paths, and never
  overwrites existing output.
- Plugin entry-point loading: `PLUGIN_ENTRY_POINT_GROUP`
  (`moonanchor.plugins`) and `AdapterRegistry.load_plugin_entry_points(group=...)`
  discover installed entry points through `importlib.metadata`, validate
  groups/names/duplicates, call each `register(registry)` callable in sorted
  name order, and roll back all registrations from that call if discovery,
  loading, or registration fails. Loading is explicit opt-in and never
  automatic; the example plugin now exposes `register(registry)`.

### Changed
- Version bumped to `1.3.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.3.0`
  release. `1.3.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

## [1.2.0] - 2026-12-19

### Added
- Hosted catalogs: `catalog list`, `show`, `verify`,
  `download`, and `install` accept plain `https://...json`
  catalog URLs in addition to local files; relative entry paths in a hosted
  catalog resolve against the catalog URL.
- Explicit opt-in verified downloads: `catalog download <catalog> <mod-id>
  --output <file>`, `catalog verify --download`, and
  `catalog install --download` fetch `https://` bundles with
  bounded size, size/SHA-256 checks, safe https-only redirects, full bundle
  validation, and no-overwrite output.
- Public catalog helpers `load_mod_catalog_url(url)`,
  `resolve_catalog_bundle_url(catalog, entry)`, and
  `download_catalog_bundle(catalog, mod_id, output_path)`;
  `ModCatalog` records `source_url`, `location`, and
  `is_remote`, and `verify_mod_catalog(...)` accepts
  `download=False`.

### Changed
- `catalog show` resolves hosted bundle download URLs and prints
  `catalog download` / `catalog install --download` commands;
  remote entries still require explicit opt-in and remain refused by default.
- Version bumped to `1.2.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.2.0`
  release. `1.2.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

## [1.1.0] - 2026-12-19

### Added
- Catalog format version 2 with optional validated display metadata (`name`,
  `description`, `author`, `version`, `https://` `homepage`, unique
  `tags`) and strict `catalog build --metadata <file.json>` sidecar input;
  version 1 catalogs remain readable.
- `catalog list` (with `--json`), `catalog show`, and `catalog install`
  CLI commands for offline catalog discovery and verified local bundle
  installation, plus `catalog verify --skip-remote` and public catalog
  metadata/entry verification helpers.
- Offline guidance for remote `https://` catalog entries (URL, expected
  size/SHA-256, and pinned `install <file> --sha256 <digest>` command) and a
  GitHub Pages-compatible hosting guide in `docs/catalog-hosting.md`.

### Changed
- Version bumped to `1.1.0`; README, API, scope, framework, compatibility,
  and landing page version references aligned with the stable `1.1.0`
  release. `1.1.0` is a compatible minor release within the `v1.0.0`
  distribution scope and authorization record.

### Fixed
- Restored the malformed README catalog build command example.

## [1.0.0] - 2026-12-19

### Added
- Recorded the completed user-local live Record acceptance check for the
  title-flow `DT_TitleLogoData` override in `docs/acceptance-record.md`; an
  earlier `DT_BattleDefine.DrawNumber` probe was uninstalled cleanly and was
  not visible in the scripted prologue hand.
- Recorded distribution authorization confirmation for `v1.0.0` in
  `SCOPE.md` and aligned the compatibility, framework, releasing, README, and
  API docs with the stable `1.0.0` release.

### Changed
- Version bumped to `1.0.0`; package metadata now declares stable
  development status and releases follow semantic versioning from `1.0.0`.
- Stabilized the native process-scan child test across macOS path
  canonicalization and added failure diagnostics.

## [0.20.0] - 2026-12-19

### Added
- DataTable array element lifecycle operations:
  `datatable.insert_array_element`, `datatable.remove_array_element`, and
  `datatable.move_array_element` with shared cell-level conflict locations,
  resolved change descriptions, immutable behavior, no-op move handling, and
  full codec round-trip/build/preflight tests.
- `ByteProperty` support for self-contained scalar MapProperty keys and values
  in `datatable.set_map_entry` / `datatable.remove_map_entry`.
- `docs/operation-expansion-design.md` documenting array lifecycle semantics,
  conflict granularity, Byte map scalars, and explicitly deferred higher-risk
  operations.

### Changed
- Registered and exported the new array lifecycle handlers in the Record
  adapter.
- Version bumped to `0.20.0`; README, API, SCOPE, FRAMEWORK, compatibility,
  and mod-author docs updated for the expanded operation set.

## [0.19.0] - 2026-12-19

### Added
- Optional standalone Windows executable archive built from the same
  stdlib-only package with pinned PyInstaller: `tools/windows_exe_entry.py`,
  deterministic `tools/build_windows_exe.py`, and
  `tools/verify_windows_exe.py` checksum/CLI smoke verification without a
  system Python installation.
- Windows executable CI job in the test and release workflows; gated release
  publishing includes `moonanchor-<version>-win64.zip` and
  `SHA256SUMS-windows-exe`.

### Changed
- Version bumped to `0.19.0`; README, SCOPE, FRAMEWORK, compatibility,
  releasing, and security docs updated for the optional Windows wrapper.

## [0.18.0] - 2026-12-19

### Added
- macOS running-game guard provider using `libproc` (`proc_listallpids` and
  `proc_pidpath`) through `ctypes`, failing closed when libproc cannot be
  loaded or enumeration fails.
- Synthetic macOS process-provider tests covering PID filtering, growing PID
  buffers, absolute path filtering, game-root matching, and fail-closed errors.

### Changed
- CI Python and package matrices now include `macos-latest` in addition to
  Ubuntu and Windows, and the package matrix verifies sdists as well as wheels.
- Version bumped to `0.18.0`; README, API, SCOPE, FRAMEWORK, compatibility,
  security, and releasing docs updated for macOS apply support.

## [0.17.0] - 2026-12-19

### Added
- Deterministic static mod catalogs for `.moonmod` bundles with strict JSON
  schema, size, duplicate, path, checksum, and metadata validation; catalog
  APIs `build_mod_catalog`, `load_mod_catalog`, `verify_mod_catalog`,
  `ModCatalog`, `ModCatalogEntry`, `ModCatalogError`, and
  `MOD_CATALOG_FORMAT_VERSION`.
- CLI `catalog build <bundles...> --output <catalog.json>` and
  `catalog verify <catalog.json> [--bundle-dir <dir>]`, plus optional
  `install <bundle> --sha256 <digest>` pinning.
- Catalog format, trust-model, compatibility, and mod-author documentation.

### Changed
- Version bumped to `0.17.0`; README, API, SCOPE, and FRAMEWORK updated with
  static catalog support.

## [0.16.0] - 2026-12-19

### Added
- Non-publishing `workflow_dispatch` release rehearsal: the release workflow
  derives the version and expected tag from `moonanchor.__version__`, verifies
  the tag only on tag pushes, and keeps the `publish` job limited to tag pushes
  with `RELEASE_AUTHORIZED=true`.
- `tools/verify_sdist.py` to build and install the sdist in a fresh virtual
  environment and verify the installed CLI, and `tools/verify_checksums.py` to
  validate `SHA256SUMS` entries and required artifact types.
- `docs/acceptance-record.md` live Record acceptance runbook and evidence
  template for the user-local in-game override check.

### Changed
- Release assets use the package-derived tag for release-note extraction, and
  the workflow verifies the sdist and checksums before uploading artifacts.
- Version bumped to `0.16.0`; README, API, SCOPE, and FRAMEWORK updated with
  release-candidate rehearsal readiness.

## [0.15.0] - 2026-12-19

### Added
- Deterministic robustness/fuzz tests (`tests/test_robustness.py`) covering
  mutated and random DataTable/LocRes/MCPK inputs (with baseline decode
  assertions), mutated/random `.moonmod` archives, manifest schema/size/depth
  and byte-mutation fuzzing, and public API/export stability checks.
- `docs/compatibility.md` documenting the runtime support matrix, Record
  format compatibility, enforced `.moonmod` limits (including preflight
  member/central-directory bounds), operation coverage, API/format stability
  policy, and known limitations.
- API stability policy in `API.md` and the release-candidate/1.0 gate in
  `docs/releasing.md`; security docs now describe the robustness checks.
- CI test and wheel package matrices now run on Linux and Windows with Python
  3.12 and 3.14.

### Changed
- Manifest JSON parsing converts excessive nesting recursion into `ValueError`
  for consistent validation errors.
- Normalized temporary test roots in installer/profile tests so the full suite
  passes on Windows runners with 8.3 short temp paths.
- Version bumped to `0.15.0`; README, API, SCOPE, and FRAMEWORK updated with
  Milestone 9 (hardening and 1.0 readiness) complete for repository scope.
  Final release-candidate/1.0 publishing remains gated on the user-local live
  Record check and distribution authorization.

## [0.14.0] - 2026-12-19

### Added
- Portable `.moonmod` mod bundles: deterministic stored ZIP archives with
  strict `bundle.json` metadata/checksums, verified Record patch-pak payload,
  validated source manifest/content provenance, duplicate/extra/missing member
  rejection, bounded sizes, path checks, hash validation, and supported
  profile/pak metadata checks. Archive members are never extracted to caller
  paths.
- Bundle APIs exported from `moonanchor.adapters.record`:
  `build_mod_bundle`, `load_mod_bundle`, `verify_mod_bundle`, `ModBundle`,
  `BundleSourceFile`, `BundleError`, `BUNDLE_FORMAT_VERSION`,
  `BUNDLE_PROFILE`, and `BUNDLE_SUFFIX`.
- Author `moonanchor bundle <stage> --manifest <manifest> --output <bundle>`
  command and player `moonanchor install <bundle>` flow; `install` now accepts
  a staged build directory or a `.moonmod` file and re-verifies the bundle pak
  with `repak` before the normal dry-run/apply installer flow.
- `tests/test_record_bundle.py` covering deterministic bundle builds,
  load/verify round trips, format 1.0.0/1.1.0 manifests, tampered payloads,
  hashes, members, metadata, incompatible versions/profiles, malformed
  archives, exports, and CLI bundle/install/list/status/uninstall flows.

### Changed
- Bundle loading preflights EOCD/ZIP64 end records to reject excessive
  archive member counts and central-directory sizes before `ZipFile` parses
  them.
- Version bumped to `0.14.0`; README, API, SCOPE, FRAMEWORK, mod-author
  guide, and security guide updated for portable bundles and multi-mod
  behavior.

## [0.13.0] - 2026-12-19

### Added
- `list` and `status` CLI commands plus `Installer.list_installs()` to show
  installed mods, backup counts/sizes, and verify installed files and backup
  blobs read-only.
- Record game-root discovery from `MOONANCHOR_RECORD_DIR` or Steam library
  metadata (`discover_record_game_root` / `find_record_game_roots`), with
  explicit `--game-root` override and clear errors for missing or ambiguous
  installations.
- Per-game-root default install-state directory outside the game root via
  `default_state_dir(game_root, ...)` (`MOONANCHOR_STATE_DIR` overrides it
  verbatim) when `--state-dir` is omitted; Windows, macOS, and Linux defaults
  are scoped by a digest of the normalized root so separate installs never
  collide.
- `repak` discovery from `--repak`, `MOONANCHOR_REPAK`, or `PATH`
  (`find_repak_executable`) with actionable errors for `install-pak` and
  `package`.
- Running-game detection (`find_running_game_processes`,
  `ensure_game_not_running`, `ProcessCheckError`, `RunningProcess`) using
  Windows Toolhelp32 or Linux `/proc` (including Wine/Proton cmdline/maps
  references); unsupported platforms and process-enumeration failures fail
  closed with a clear error. Applying installs and uninstalls refuses while a
  visible process runs from the game root. Dry runs remain available and now
  include the state directory and close-game guidance.
- `tests/test_install_ux.py` covering default state paths, install listing,
  Steam/env discovery, `repak` discovery, process matching, and CLI
  auto-location/list/status/guard flows.

### Changed
- CLI `--game-root` and `--state-dir` are optional for `install`, `uninstall`,
  `verify-install`, `install-pak`, `list`, and `status`; explicit flags still
  override auto-detection/defaults.
- Version bumped to `0.13.0`; README, API, SCOPE, FRAMEWORK, and security docs
  updated for the player-grade install flow.

## [0.12.0] - 2026-12-19

### Added
- Installable `moonanchor` console script declared in `pyproject.toml`,
  alongside `python -m moonanchor`.
- Tag-driven release workflow (`.github/workflows/release.yml`): a `vX.Y.Z`
  tag must match `moonanchor.__version__`, runs the Python and AP planner test
  suites, builds a stdlib-only sdist/wheel, verifies the installed wheel CLI,
  derives release notes from `CHANGELOG.md` with `tools/release_notes.py`,
  writes `SHA256SUMS`, and uploads workflow artifacts. Publishing a GitHub
  Release is disabled by default and requires the repository variable
  `RELEASE_AUTHORIZED=true` plus approval through the protected `release`
  environment.
- `tools/verify_wheel.py` installs a built wheel into a fresh temporary
  virtual environment, checks the installed module path/version and console
  script, and validates a sample; the PR test workflow also builds and
  verifies wheels on Linux and Windows.
- GitHub Actions in the release and test workflows are pinned to commit SHAs
  on Node 24-supporting action majors, and planner CI runs on Node 24.
- `docs/releasing.md` documents the release gates, the disabled-by-default
  publish gate, version/tag procedure, self-contained validation for release
  downloads, and artifact verification.
- Release-foundation tests covering package entry point and dynamic version
  metadata, CLI entry invocation, version consistency across docs and
  changelog, release-note extraction, installed-wheel verification script
  errors, and workflow action-pinning, publish-gating, and guide invariants.
- Public download/install roadmap and decision gates in `FRAMEWORK.md`.

### Changed
- Package version is single-sourced from `moonanchor.__version__` through
  setuptools `dynamic = ["version"]`; version bumped to `0.12.0`.
- Package metadata uses the SPDX `MIT` license expression and `license-files`
  (setuptools 77+), and local setuptools `build/` / `*.egg-info/` outputs are
  ignored by git.

## [0.11.0] - 2026-12-19

### Added
- `datatable.add_row` appends a new DataTable row cloned from an existing
  prototype row, copying all decoded properties and wire metadata; existing
  rows stay untouched, and later cell operations can customize the new row by
  name.
- `datatable.remove_row` removes one existing row while preserving the order,
  values, and original wire metadata of remaining rows; removing the last row
  produces a valid zero-row table.
- `datatable.rename_row` renames one existing row in place while preserving
  its position, properties, and property wire metadata. Renaming to the same
  name is a no-op returning the original model and bytes; destination
  collisions and missing rows are rejected.
- All three row lifecycle handlers are registered and exported, implement
  `conflict_key` and `describe_change` under `API_VERSION = 1`, reject NUL and
  surrogate names, validate new row names against the package FName map during
  encoding (including existing `Name_N` suffixes), and are covered by
  round-trip, wire-preservation, validation, conflict, build, and preflight
  tests.

### Fixed
- DataTable FName resolution now accepts only canonical ASCII `Base_N`
  suffixes whose signed 32-bit instance number is in range, so Unicode digits,
  leading-zero forms, and oversized suffixes fail as `DataTableError` /
  `BuildError` instead of aliasing another name or leaking conversion/struct
  errors.

## [0.10.0] - 2026-12-19

### Added
- `datatable.set_array` replaces one `ArrayProperty` DataTable cell from a
  JSON list, resizing it when needed. Supported elements are scalar arrays
  (`Int`, `Float`, `Bool`, `Byte`, `Enum`, `Name`, `Str`), FText arrays
  (reusing the `datatable.set_text` value schema and preserving existing
  element flags by index when omitted), native struct arrays (reusing the
  `datatable.set_struct` schema), and tagged struct arrays (JSON objects
  keyed by every field name, including recursively nested tagged structs).
- `datatable.set_struct_field` can now replace array-valued fields inside a
  tagged struct using the same array value schema.
- `datatable.set_map_entry` sets or appends one entry in a `MapProperty`
  cell whose key and value types are self-contained scalars (`Bool`, `Float`,
  `Int`, or `Str`), preserving existing entry order; no-op updates return
  the original model. `datatable.remove_map_entry` removes one existing key.
  Maps containing FName/object references, structs, arrays, or other complex
  types remain opaque and are rejected with a clear error; malformed,
  non-finite, or duplicate-key map bodies are rejected.
- `locres.add_string` appends one entry and string-table row to a version 2
  or 3 `.locres` file, reusing or creating the namespace and rejecting
  duplicate keys. Namespace and key hashes use CRC32 (version 2) or folded
  CityHash64 UTF-16 (version 3); `source` computes the stored source hash
  with CRC32 and `source_hash` provides an explicit unsigned 32-bit override.
- `locres.remove_string` removes one entry while keeping unrelated indices,
  encodings, and the orphaned string-table row stable, decrementing
  `ref_count` only when it matched the number of referencing entries.
- All new handlers are registered and exported, implement `conflict_key`
  and `describe_change`, reject ambiguous or malformed targets, preserve
  unedited wire data, and are covered by round-trip, validation, conflict,
  report, build, and preflight tests.

## [0.9.0] - 2026-12-19

### Added
- DataTable structured operations:
  - `datatable.set_text` replaces a decoded FText cell using explicit
    declarative `none`, `base`, `string_table`, or `raw` history fields, with
    optional unsigned 32-bit `flags` preserving existing flags by default.
  - `datatable.set_struct` replaces native `Vector`, `Rotator`, `Quat`,
    `LinearColor`, and `Color` struct cells using typed JSON objects;
    float components are canonicalized to float32 and `Color` takes an
    unsigned 32-bit `argb` value.
  - `datatable.set_struct_field` edits one scalar, FText, or native-struct
    field identified by a non-empty `path` inside a tagged `DataTableStruct`,
    traversing nested tagged structs at array index 0 without adding,
    removing, or reordering fields.
  - All three handlers are registered in `record_registry()`, exported from
    `moonanchor.adapters.record`, support conflict keys and resolved
    old-to-new change descriptions, preserve unedited wire data, and reject
    missing, ambiguous, or unsupported targets before encoding.
- Runnable third-party plugin example at `examples/sample-plugin/` using only
  the public `moonanchor` API (profile, codec, operation handler, optional
  conflict and diagnostic hooks, conformance check, and preflight/build demo).
- Plugin compatibility test suite covering the public runtime protocols,
  adapter registration behavior, optional capability combinations, conflict
  and diagnostic fallbacks, and end-to-end build/preflight with a third-party
  plugin.
- Documentation for the new DataTable operations and a plugin compatibility
  checklist in the adapter author guide.

## [0.8.0] - 2026-12-19

### Added
- Optional `OperationDiagnosticHandler` plugin protocol with
  `describe_change(operation, before, after)`. Built-in `datatable.set_cell`
  and `locres.replace_string` handlers describe resolved cell or localization
  changes with old and new values; handlers without the hook remain valid.
- Build reports now mark each operation `[changed]` or `[unchanged]`, include
  terminal-escaped resolved change descriptions, and are exposed as
  `BuildResult.diagnostics` (`OperationDiagnostic` records).
- No-staging preflight pipeline: `preflight_mod()` returns `PreflightResult`
  with per-operation diagnostics and target states, and CLI
  `python -m moonanchor preflight <manifest>` runs the same manifest,
  conflict, asset-source, codec, edit, encode, and structural checks before
  staging or packaging. It writes no build or stage artifacts, but reading
  uncached assets may still populate the configured or default
  `.cache/record` local cache.
- Invalid `describe_change()` hooks (non-callable, raising, empty, or
  non-string results) fail as `BuildError` with operation and target context.
- Apply failures now include the 1-based operation index alongside the
  operation identifier and target.

## [0.7.0] - 2026-12-19

### Added
- `locres.replace_string` operation handler for editing one localized string
  by optional namespace and key in decoded UE4 `.locres` files; shared string
  table indices are cloned so only the selected entry changes (repointing the
  entry and maintaining the original `ref_count` when consistent), missing or
  ambiguous entries are rejected, unrelated entries keep their indices and
  text, and no-op replacements stay unchanged.
- Optional `OperationConflictHandler` plugin protocol and `conflict_key`
  diagnostics. Built-in DataTable and locres handlers report their logical cell
  or key, and the build pipeline rejects conflicting operations on the same
  target before applying either, reporting both operation indexes. Handlers
  without `conflict_key` remain compatible with `API_VERSION = 1`.
- Synthetic `examples/locres-patch` manifest example.
- Mod-author, adapter-author, and security guides under `docs/`, linked from
  the README, FRAMEWORK, and CONTRIBUTING docs.

## [0.6.0] - 2026-12-19

### Added
- `Installer` support for prebuilt `InstallPayload`/`InstallPayloadFile`
  artifacts, no-overwrite creation for new destinations and install records
  (Windows rename and POSIX hard-link publication, with an exclusive
  create/write fallback on POSIX without hard links that is no-overwrite but
  not crash-atomic), and an `allow_replace=False` mode that refuses existing or
  concurrently created files. Installer files require immutable `bytes`,
  mutating install/uninstall operations serialize on a region-locked
  state-directory lock with regular-file and path-identity checks, concurrent
  directory creation is handled without losing shared-directory cleanup,
  read-only planning/verification use a read-only/shared lock (including
  Windows shared byte-range locks) and retry if a lock appears (thread lock
  waits also honor the lock timeout), unlocked read paths reject linked state
  directories, state-lock opens reject non-regular files without blocking on
  FIFOs, apply preflights payloads before creating state scaffolding, source
  record types match their StagedBuild/InstallPayload contract, install records
  and backup blobs are read from checked regular
  files with strict size bounds, extended-length
  path prefixes are normalized for roots and records, and Windows
  extended-length paths are normalized during containment checks across
  installer, patch-pak, and profile paths; resolution failures such as symlink
  loops become installer/patch-pak errors.
- Centralized mod-ID validation rejects reserved Windows device names across
  manifests, staged builds, patch paks, and the installer while legacy
  records (including reserved IDs and extended-prefix roots) remain loadable,
  verifiable, and uninstallable; `plan_install` rejects casefolded
  file/directory prefix collisions, display-name case conflicts within new or
  installed directories and against existing on-disk files and directories, and
  canonicalizes existing paths so Windows short-name aliases cannot bypass
  ownership checks. Extended-path normalization only strips drive/UNC forms,
  preserving absolute volume-GUID paths.
- Installer planning rejects destinations beneath existing non-directory
  parents and casefolded file/directory prefix collisions; failed installs
  prune stored backup blobs only after a successful rollback, and rollback
  helpers contain per-path failures so they cannot mask the original error or
  stop restoring remaining files. Uninstall re-validates installed file hashes
  after the locked plan and immediately before each restore/remove, and
  install-record size/file-count limits are enforced during planning and the
  authoritative record is re-validated before publishing (rolling back on
  concurrent filesystem changes).
- Fixed `moonanchor.adapters.record.__all__` to export module attribute names
  correctly for wildcard imports and added export/wildcard regression tests.
- Record patch-pak installation: `verify_patch_pak` re-checks an immutable
  snapshot of an existing pak through `repak info`/`hash-list` and rejects
  source changes during or after verification, accepts input paks beneath
  symlinked ancestors while safely opening only a regular final file;
  `patch_pak_install_path` places it at `Record/Content/Paks/<mod-id>_P.pak`
  for UE4.27 patch priority; pak entries reject the Paks directory itself,
  its ancestors, and file/directory prefix collisions;
  `patch_pak_install_payload` accepts only
  verified patch paks from `verify_patch_pak`/`build_patch_pak` and produces a
  no-overwrite installer payload; `verify_patch_pak` and `build_patch_pak`
  validate returned `hash_list` mappings and re-check their immutable packed
  snapshots before publishing/returning; output publication uses atomic
  no-overwrite rename/link with an exclusive create/write fallback on POSIX
  without hard links (preserving snapshot mode), and pak reads reject
  non-regular paths without blocking on FIFOs; `stage_build` validates
  `result.mod_id` before creating a stage directory; and manifest content
  containment normalizes Windows extended-length paths.
- CLI command `install-pak` with dry-run/apply, `--mod-id` (defaulting to the
  file stem with a conventional trailing `_P` stripped), `--repak` or
  `MOONANCHOR_REPAK`, and integration with `verify-install` and `uninstall`.

### Changed
- Installer validation checks all file records before sorting, so malformed
  payloads fail as install errors instead of attribute errors.

## [0.5.0] - 2026-12-19

### Added
- Record patch-pak packaging (`build_patch_pak`/`PatchPak`) with `repak`
  V11/`../../../` packing, changed-target filtering, metadata and exact
  `hash-list` verification, new `.pak`-only output paths, and atomic
  no-overwrite publication (Windows rename, POSIX hard link).
- `RepakCli.pack_directory`, `RepakCli.pak_info`, and `RepakCli.hash_list`,
  with single-worker packing for stable archive content ordering.
- CLI command `package` to build a verified Record patch pak from a staged
  build.
- Staged build metadata version 2 records changed targets; version 1 stages
  remain loadable with all files treated as changed but cannot be packaged
  until restaged.

## [0.4.0] - 2026-12-19

### Added
- Manifest format `1.1.0` with declarative `operations` validated without
  executing mod content.
- `DataTableSetCellHandler` (`datatable.set_cell`) for typed scalar DataTable
  cell edits.
- Deterministic `build.py` pipeline with no-op/structural codec verification
  and staged `build.json` + report artifacts.
- `Installer` with dry-run planning, backup blobs, transactional replacement,
  install verification, and byte-exact uninstall/restore.
- CLI commands `build`, `install`, `uninstall`, and `verify-install`;
  install/uninstall are dry-run unless `--apply` is passed.
- Synthetic vertical-slice acceptance tests covering build, staging,
  installation, verification, rollback, and restore.

## [0.3.0] - 2026-12-19

### Added
- UE4.27 DataTable `.uasset`/`.uexp` codec with byte-exact no-op round trips,
  cross-package provenance checks, and preserve-empty FText handling.

## [0.2.0] - 2026-12-18

### Added
- `moonanchor` framework core package: manifest validation, importer, preview,
  versioned adapter contracts, `AdapterRegistry`, memory asset source, and
  codec round-trip conformance checks.
- Unified CLI: `python -m moonanchor validate|inspect|preview`.
- AP planner: rule-limit enforcement, data-driven filters, CSP, cache-busted
  static build.
- GitHub Pages deployment workflow.

### Changed
- Compatibility shims (`validate.py`, `importer.py`, `preview.py`) now delegate
  to the `moonanchor` package.

## [0.1.0] - 2026-12-18

### Added
- Initial content manifest scaffold, standalone validator/importer/preview.
- Original lantern example.