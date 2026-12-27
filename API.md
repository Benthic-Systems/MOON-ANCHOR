# MOON ANCHOR Python API

Public, supported imports come from the `moonanchor` package. The package is
stdlib-only and never executes mod content.

```python
import moonanchor
from moonanchor import LoadedMod, ContentRecord
```

## Version

- `moonanchor.__version__` - package version string (currently `1.14.0`,
  the proposed release candidate).
- `moonanchor.API_VERSION` - adapter contract version (currently `1`).

## Stability policy

- `API_VERSION = 1` is the adapter contract version; plugins and handlers must
  declare `api_version = API_VERSION` as an integer (booleans and floats are
  rejected).
- Additive optional capabilities (such as `conflict_key`,
  `conflict_path`, `conflicts_with`, `describe_change`,
  `OperationPayloadHandler.apply_with_payloads`, and
  `OperationAssetPackHandler.apply_asset_pack`) stay within
  `API_VERSION = 1`; breaking protocol changes require a version bump and
  compatibility tests.
- Plugin-facing changes within `API_VERSION = 1` and the `1.x` series are
  additive or fix incorrect behavior. Deprecated public API, plugin contracts,
  or behavior are announced in `CHANGELOG.md` and the relevant author guide,
  continue to work for at least one subsequent minor release, and are removed
  only with a new `API_VERSION`/major version and documented migration.
  Optional capabilities never become required within `API_VERSION = 1`.
- Public package exports are `moonanchor.__all__`; Record adapter exports are
  `moonanchor.adapters.record.__all__`. Compatibility and robustness tests check
  that these exports resolve and lock the documented plugin entry-point API
  signatures and metadata fields.
- Package releases follow semantic versioning from `1.0.0`. Breaking
  changes to public package exports or the adapter contract require a major
  version bump; additive compatible capabilities may ship in minor releases.
  The release gates in `docs/releasing.md` and the support matrix in
  `docs/compatibility.md` apply to every release.

## Core data model

- `ContentRecord` - `source`, `title`, `description`.
- `PayloadRecord` - one manifest 1.2.0 payload declaration: `path`,
  `sha256`, `size` (metadata only; payload bytes are read and verified by
  `build_mod`/`preflight_mod`).
- `LoadedMod` - `format_version`, `id`, `content`, `operations`, and
  `payloads` (tuple of `PayloadRecord`).

## Manifests

- `read_validated_manifest(manifest)` - read and validate a manifest path
  (formats `1.0.0`, `1.1.0`, and `1.2.0`; 1.2.0 adds declared payloads).
- `validate(manifest)` - return `(format_version, content_count)`.

## Import and preview

- `load_mod(manifest)` - return a `LoadedMod`.
- `render_preview(mod)` - terminal-safe preview text.

## Build, preflight, and staging

- `build_mod(manifest, source, registry)` - run the build pipeline.
- `preflight_mod(manifest, source, registry)` - run checks without
  staging; return a `PreflightResult`.
- `stage_build(result, stage_dir)` - write staged artifacts.
- `load_staged_build(stage_dir)` - load and verify a staged build.
- `BuildResult`, `BuildOutput`, `BuildFile`, `OperationDiagnostic`,
  `PreflightResult`, `PreflightTarget`, `StagedBuild`, `StagedFile`,
  `BuildError`.

## Installation

- `Installer(game_root, state_dir)` - plan/apply/verify/list/uninstall/update.
- `Installer.list_installs()` - validated install records for the game root,
  sorted by mod id.
- `InstallPayload`, `InstallPayloadFile`.
- `InstallPlan`, `InstallPlannedFile`.
- `UninstallPlan`, `UninstallPlannedFile`.
- `UpdatePlan`, `UpdatePlannedFile`.
- `InstallRecord`, `InstallRecordFile`.
- `InstallError`.
- `default_state_dir(game_root, env=None, *, platform=None, home=None)` -
  default per-game-root state directory outside the game root, scoped by a
  stable digest of the normalized root (`STATE_DIR_ENV` is
  `MOONANCHOR_STATE_DIR` and overrides verbatim).
- `find_running_game_processes(game_root, *, processes=None)` -
  `RunningProcess` entries whose executable/mappings are below the game root
  (Windows Toolhelp32, Linux `/proc` including Wine/Proton cmdline/maps,
  macOS `libproc` via `ctypes`; unsupported platforms and enumeration failures
  fail closed). This keeps its best-effort tuple contract for existing
  callers.
- `scan_running_game_processes(game_root, *, processes=None)` -
  `ProcessScan` with `matches` (partial matches are preserved), `complete`,
  and `reason`. All three platform providers share one contract: complete
  enumeration and natural process termination stay complete; inaccessible
  process images, unexpected inspection failures, and truncated process lists
  raise `ProcessScanIncomplete` after yielding what could be inspected, so
  `complete` is False with partial matches retained. Unavailable enumeration
  raises `ProcessCheckError`.
- `ensure_game_not_running(game_root, *, processes=None)` -
  `ProcessCheckError` when a visible game process is running **or** when the
  process scan is incomplete/unavailable (even with zero matches). Installation
  guards in the CLI, GUI, and launcher all use this completeness-aware API.
  Production guards always call the configured platform provider; no
  environment variable can substitute a successful empty process scan.
  Tests inject an explicit provider via `processes`.
  On Windows, access-denied System and CSRSS entries can be excluded only
  when a complete, link-free inventory of the selected root contains no
  matching filename. Other inaccessible images or an incomplete inventory
  remain unverified. Directory inspection is bounded by entry count, depth,
  and elapsed time between filesystem operations.
- `RunningProcess`, `ProcessCheckError`, `ProcessScanIncomplete`, `ProcessScan`.

Platform exit classification:

- Windows: WinError.h constants are `ERROR_ACCESS_DENIED` (5),
  `ERROR_INVALID_HANDLE` (6), `ERROR_NO_MORE_FILES` (18),
  `ERROR_BAD_REM_ADAP` (60), `ERROR_NETWORK_ACCESS_DENIED` (65),
  `ERROR_INVALID_PARAMETER` (87), `ERROR_INSUFFICIENT_BUFFER` (122),
  `ERROR_PROC_NOT_FOUND` (127, a DLL-procedure code, not 60), and
  `STILL_ACTIVE` (259). Only `ERROR_INVALID_PARAMETER` (87) from
  `OpenProcess` is an exit candidate, and only when corroborated by a
  repeated `OpenProcess` failure and a **complete** fresh Toolhelp32
  snapshot lacking the PID; a failed or partially enumerated corroborating
  snapshot marks the scan incomplete. A query failure on a held handle counts
  as natural exit only when `GetExitCodeProcess` reports a non-`STILL_ACTIVE`
  exit code. `ERROR_INVALID_HANDLE` (6), `ERROR_BAD_REM_ADAP` (60),
  `ERROR_NETWORK_ACCESS_DENIED` (65), `ERROR_PROC_NOT_FOUND` (127), and
  other errors never prove termination.
- macOS: `libproc` is loaded with `ctypes` errno support; `ESRCH` is natural
  exit, `EPERM`/`EACCES` are inaccessible, and other errno/type failures are
  unexpected. Native return values and buffers are initialized before calls.
- Linux: `/proc/<pid>/maps` is read to EOF within an 8 MiB bound and
  extraction is bounded at 4096 unique paths; exceeding either limit raises
  `ProcessScanIncomplete` (never silently truncates) while preserving
  partial matches. A missing proc file is natural exit only when
  `/proc/<pid>/stat` shows the process has disappeared; otherwise the scan
  is incomplete. Inaccessible `exe`/`cmdline`/`maps` files and unexpected
  read errors also fail closed.
  A missing executable is excluded as a kernel thread only when the matching
  PID's proc stat record explicitly carries the kernel-thread flag.

## Updates

`moonanchor.updater` provides the https-only verified application updater used
by `moonanchor self-update` and the desktop window:

- `check_for_update(current_version=__version__, opener=None)` - read the
  latest GitHub Release metadata and report whether a newer stable version is
  available.
- `stage_update(check, staging_parent, opener=None, progress=None)` - download
  the release archive and `SHA256SUMS-windows-exe`, verify size and SHA-256,
  and safely extract under a bounded staging folder.
- `launch_update_helper(staged, *, target_dir, old_pid, relaunch=True)` and
  `apply_staged_update(source_dir, target_dir, *, relaunch=False)` - start the
  detached helper and atomically replace an installed Windows standalone
  folder with rollback on failure.
- `AppSettings`, `load_settings`, `save_settings`, `default_settings_path` -
  small JSON settings for automatic update checks and an optional static mod
  catalog URL.

## Assets and adapters

- `AssetBundle`, `AssetInfo`, `AssetSource`.
- `AssetCache`, `CacheError` - the local SHA-256 blob cache.
  `AssetCache.verify()` is a read-only integrity scan returning
  `CacheVerification` (`asset_count`, `references`, `blobs`, `complete`,
  `detail`, `physical_bytes`, `state_counts()`); each `CacheBlobReport`
  is `valid`, `missing`, `corrupt`, or `inaccessible` (constants
  `BLOB_VALID`, `BLOB_MISSING`, `BLOB_CORRUPT`, `BLOB_INACCESSIBLE`).
  Duplicate references are counted once for physical storage, and nothing is
  repaired, deleted, or rewritten.
- `Codec`, `GameProfile`, `ModOperation`.
- `OperationConflictHandler`, `OperationDiagnosticHandler`,
  `OperationHandler`, `OperationPayloadHandler` (optional
  `apply_with_payloads(value, operation, payloads)` capability; build and
  preflight pass a read-only mapping of verified manifest payload paths to
  bytes), and `OperationAssetPackHandler` (optional
  `apply_asset_pack(operation, payloads)` capability returning a non-empty
  mapping of safe target-relative paths to output bytes for multi-file opaque
  asset packs; targets do not need to exist in the asset source).
- `AdapterRegistry`.
- `PLUGIN_ENTRY_POINT_GROUP` - entry point group name for installed plugins
  (currently `moonanchor.plugins`).
- `PluginEntryPoint` - immutable metadata (`name`, `group`, `value`,
  `distribution_name`, `distribution_version`) for one installed plugin entry
  point; `to_dict()` returns a plain JSON-compatible mapping.
- `discover_plugin_entry_points(group=PLUGIN_ENTRY_POINT_GROUP)` - discover and
  validate installed entry point metadata without importing plugin modules or
  executing plugin code. Returns a tuple of `PluginEntryPoint` sorted by name;
  raises `ContractError` on discovery failures, invalid groups/names,
  duplicate names, entry points reported for another group, or malformed
  value metadata.
- `AdapterRegistry.load_plugin_entry_points(group=PLUGIN_ENTRY_POINT_GROUP)` -
  discover installed entry points in *group* through
  `importlib.metadata.entry_points`, sort them by name, and call each loaded
  callable as `register(registry)` to register adapters. Fails with
  `ContractError` on discovery errors, invalid entry point groups/names,
  duplicate names, entry points reported for another group, non-callable
  targets, or registration errors; any failure
  rolls back all adapters registered by that call. Returns the loaded entry
  point names in load order. Calling this method explicitly executes installed
  third-party plugin code; the core never loads entry points automatically.
- `ConformanceError`, `MemoryAssetSource`, `check_codec_roundtrip`.
- `ContractError`.

The copyable plugin compatibility test template at
`examples/sample-plugin/tests/test_plugin_compatibility.py` demonstrates
protocol, registration, codec round-trip, and synthetic build/preflight checks
against these public imports.

Record adapter helpers (`moonanchor.adapters.record`) include
`discover_record_game_root(...)` / `find_record_game_roots(...)` for Steam and
`MOONANCHOR_RECORD_DIR` discovery, and `find_repak_executable(...)` for
explicit, `MOONANCHOR_REPAK`, or `PATH` `repak` lookup.

Script archive route helpers (all in `moonanchor.adapters.record`) are
`ScriptArchiveAssetSource(base, script_path, *, max_bytes=MAX_SCRIPT_ARCHIVE_BYTES)`,
`ScriptArchiveError`, `SCRIPT_ARCHIVE_TARGET`, and
`MAX_SCRIPT_ARCHIVE_BYTES`. `RecordProfile.asset_source(*,
include_script_archive=False)` returns the normal catalog source unless
`include_script_archive=True`, which wraps it to expose the loose
`Record/Content/Script.uep` file as a bounded, link-safe, read-only
single-file build target. Staged script-archive output uses the normal
loose-file installer backup/restore path; patch-pak packaging rejects that
target.

`RecordProfile.script_archive_path` is a read-only property with return
type `Path | None`: the loose path only while a regular file within
`MAX_SCRIPT_ARCHIVE_BYTES` exists there without any link or junction
ancestor, otherwise `None`. Assigning to it is
not supported, and availability is evaluated against the current filesystem
state on every access rather than snapshotted when the profile is constructed.
`RecordProfile.has_script_archive` reflects that same current availability.
`include_script_archive=True` validates the archive at request time and raises
`ProfileError` while it is unavailable. Installation detection (the executable
and main pak) and script archive availability are separate states: a detected
installation does not by itself provide a script archive, and script archive
availability does not imply script or bytecode editing support.

Record data asset exports (all in `moonanchor.adapters.record`) are
`DataAsset`, `DataAssetCodec` (codec `record.dataasset`), `DataAssetError`,
and `DataAssetSetPropertyHandler` (operation `dataasset.set_property`;
dot/bracket `path`, `value`, optional root `array_index`). The codec decodes
single-export UE4.27 property-based data asset bundles (not DataTable
packages), preserves wire bytes on unchanged values, and rejects custom or
trailing export layouts. The handler edits nested tagged-struct fields and
existing array elements immutably, enforcing type, path, index, FName/object
range, and conflict-location validation; schema and value errors use
`DataTableOperationError` helpers.

Record raw replacement exports (all in `moonanchor.adapters.record`) are
`RawAssetCodec` (codec `record.raw`), `RawReplaceAssetHandler` (operation
`raw.replace_asset`; manifest 1.2.0 `files` mapping), `RawAssetPackHandler`
(operation `raw.asset_pack`; one manifest 1.2.0 ZIP payload staged beneath a
target prefix, adding or replacing multiple asset files), `RawAssetError`,
`RawAssetOperationError`, `RawAssetPackError`, and the asset pack bounds
`MAX_ASSET_PACK_FILES` (4,096), `MAX_ASSET_PACK_FILE_BYTES` (64 MiB), and
`MAX_ASSET_PACK_TOTAL_BYTES` (256 MiB). `RawReplaceAssetHandler` implements
the optional `OperationPayloadHandler` capability and replaces whole
uninterpreted bundles only from manifest-declared, size/SHA-256-verified
payloads. `RawAssetPackHandler` implements the optional
`OperationAssetPackHandler` capability and never parses engine assets or
executes payload bytes.

Record MCPK entry replacement exports (all in `moonanchor.adapters.record`)
are `McpkCodec` (codec `record.mcpk`), `McpkArchive`, `McpkDirectory`,
`McpkFile`, `McpkError`, `McpkReplaceEntryHandler` (operation
`mcpk.replace_entry`), `McpkOperationError`, `MAX_MCPK_ARCHIVE_BYTES`
(256 MiB), `MAX_MCPK_DIRECTORIES` (4,096), and `MAX_MCPK_FILES`
(65,536). `McpkReplaceEntryHandler` implements the optional
`OperationPayloadHandler`, `OperationConflictHandler`, and
`OperationDiagnosticHandler` capabilities. It replaces one opaque stored
entry in the single-file `Record/Content/Script.uep` bundle selected by
unique `(dir_hash, name_hash)` plus required `expected_stored_size` and
optional `expected_sha256` guards, with optional `raw_size`; payloads are
manifest 1.2.0 declared, size/SHA-256 verified, and never parsed or executed.
Typed edits enforce archive/directory/file bounds and reject ambiguous
duplicate identifiers; `McpkCodec` itself remains round-trip compatible with
duplicate-identifier containers.

Mod bundles (`moonanchor.adapters.record`) include
`build_mod_bundle(staged, manifest_path, output_path, repak)`,
`load_mod_bundle(path)`, `verify_mod_bundle(bundle, repak)`, `ModBundle`,
`BundleSourceFile`, `BundleError`, `BUNDLE_FORMAT_VERSION`, `BUNDLE_PROFILE`,
and `BUNDLE_SUFFIX` (`.moonmod`). Manifest 1.2.0 bundles also expose
`ModBundle.source_payloads` (verified `source/payloads/...` provenance) and
accept manifest payload files at most 64 MiB each / 128 MiB total; archive
member cap is 160. Static catalogs (format version 2; version
1 remains readable) are built, inspected, and verified with
`build_mod_catalog(bundle_paths, output_path, metadata=None)`,
`load_mod_catalog(path)`, `load_mod_catalog_url(url)`,
`load_catalog_metadata(path)`,
`verify_mod_catalog(catalog, bundle_dir=None, *, skip_remote=False, download=False)`,
`verify_mod_catalog_entry(catalog, mod_id, bundle_dir=None)`,
`resolve_catalog_bundle_path(catalog, entry, bundle_dir=None)`,
`resolve_catalog_bundle_url(catalog, entry)`,
`download_catalog_bundle(catalog, mod_id, output_path)`,
`render_catalog_page(catalog, *, title=None)`,
`write_catalog_page(catalog, output_path, *, title=None)`,
`ModCatalog`, `ModCatalogDisplay`, `ModCatalogEntry`, `ModCatalogError`, and
`MOD_CATALOG_FORMAT_VERSION` (all in `moonanchor.adapters.record`).
Optional display metadata is supplied as a `{mod_id: ModCatalogDisplay}`
mapping or loaded from strict sidecar JSON keyed by mod id. `load_mod_catalog_url`
fetches a bounded `https://...json` catalog and stores its `source_url` (also
exposed as `location` and `is_remote` on `ModCatalog`); relative entry paths in
a hosted catalog resolve against that URL through `resolve_catalog_bundle_url`.
`download_catalog_bundle` explicitly fetches a remote entry to a new
`.moonmod` path using HTTPS-only redirects, expected size/SHA-256 checks, and
full bundle metadata validation without overwriting existing files; network
access is never automatic and the package remains stdlib-only.
`render_catalog_page` returns deterministic, script-free static HTML with
inline styles, a restrictive Content-Security-Policy meta tag, HTML-escaped
catalog metadata, no external resources, and no local filesystem paths;
`write_catalog_page` writes it to a new path without overwriting and rejects
existing outputs, missing parent directories, and link components.

## Mod Creator authoring session

`moonanchor.creator` is the stdlib-only, display-independent backend for
the desktop Mod Creator: `ModCreatorSession`, `ModMetadata`,
`CreatorAssetInfo`, `CreatorField`, `CreatorExportResult`,
`CreatorError`, `derive_target_path`, `format_field_value`, and
`field_input_text`. A session loads local `.uasset` + `.uexp` or
`.locres` files with the existing DataTable, DataAsset, and LocRes codecs,
exposes editable scalar fields and unsupported-field reasons, generates
format 1.1.0 manifests and
`content/notes.json`, runs `validate` + `preflight_mod`, and exports
`.moonmod` bundles through `build_mod`, `stage_build`, and
`build_mod_bundle` without installing anything or writing game files.
The desktop entry points in `moonanchor.gui` are `ModCreatorWindow`,
`AssetBrowserWindow`, and `run_creator` (also available as
`moonanchor creator` or the manager window's **Mod Creator...** button).

## Workbench projects and asset discovery

`moonanchor.workbench` provides the versioned local project layer:
`WorkbenchProject`, `ProjectAsset`, `ProjectEdit`, `ProjectPreset`,
`ProjectError`, `PROJECT_FORMAT_VERSION`, `PROJECT_SUFFIX`, and the
`edit_key`/`field_edit_key` identity helpers. A project wraps a
`ModCreatorSession` and serializes metadata, the selected profile, local
asset references with per-file SHA-256 pins, edits with operation
provenance, presets, and a bounded undo/redo history. Opening a project
reloads and hash-checks its assets, re-binds saved edits to current fields,
and marks missing, changed, stale, orphaned, or invalid edits instead of
discarding them. `save()` writes strict UTF-8 JSON atomically; `preflight()`
and `export_bundle()` reuse the creator's validation and packaging path.

`moonanchor.discovery` provides the searchable Asset Browser backend:
`AssetBrowser`, `BrowserAsset`, `OpenedAsset`, `DirectoryAssetSource`,
`catalog_from_directory`, and `BrowserError`. It classifies catalog paths by
supported editing capability, filters by name/path, asset type, capability,
and support, and opens supported bundles through the same codecs as the
creator. Extracted game content stays in the caller's local folder or
`AssetCache`; project files store only references and hashes.

## Diagnostics

`moonanchor.doctor` backs the `moonanchor doctor` command:
`run_doctor(*, game_root=None, state_dir=None, cache_root=None,
repak_path=None, env=None, platform=None, steam_roots=None,
processes=None)` runs every read-only check and returns a `DoctorReport`
with `root`, `checks`, `checks_for(category)`, `readiness`,
`readiness_text()`, and `render()`. Each `DiagnosticCheck` has a
`category`, `name`, `status` (`ok`, `warn`, `unavailable`, `failed`,
`skipped`, or `unknown`), `detail`, and `impact` (`required`,
`optional`, or `info`). Readiness is `ready` when every required and
optional check is `ok`, `degraded` when a required check warns or an
optional check is not `ok`, `not-ready` when a required check failed or is
unavailable, and `undetermined` when a required check is unknown or skipped
(or no required check ran). Informational checks, including full-release
compatibility (`unknown`), never change readiness. The keyword arguments
are injectable for tests. The command never writes to the installation or
cache, installs dependencies, cleans up files, performs network requests, or
prints the pak encryption key. Its only subprocess is a bounded
`repak --version` probe run without an encryption key and with sensitive
environment variables removed; raw tool output is never included in the
report.

## CLI

Run via the installed `moonanchor` console script or `python -m moonanchor
<command>`:

- `validate <manifest>`
- `inspect <manifest>`
- `preview <manifest>`
- `preflight <manifest> [--plugins] [--script-archive]`
- `build <manifest> --stage <dir> [--plugins] [--script-archive]`
- `install <build-or-bundle> [--repak <exe>] [--sha256 <bundle-sha256>] [--game-root <dir>] [--state-dir <dir>] [--apply]`
- `uninstall <mod-id> [--game-root <dir>] [--state-dir <dir>] [--apply]`
- `verify-install <mod-id> [--game-root <dir>] [--state-dir <dir>]`
- `list [--game-root <dir>] [--state-dir <dir>]`
- `status [<mod-id>] [--game-root <dir>] [--state-dir <dir>]`
- `install-pak <pak> [--mod-id <id>] [--game-root <dir>] [--state-dir <dir>] [--repak <exe>] [--apply]`
- `package <build> --output <pak> [--repak <exe>]`
- `bundle <build> --manifest <manifest> --output <bundle> [--repak <exe>]`
- `catalog build <bundles...> --output <catalog.json> [--metadata <metadata.json>]`
- `catalog verify <catalog.json-or-https-url> [--bundle-dir <dir>] [--skip-remote | --download]`
- `catalog list <catalog.json-or-https-url> [--json]`
- `catalog show <catalog.json-or-https-url> <mod-id>`
- `catalog page <catalog.json-or-https-url> --output <page.html> [--title <title>]`
- `catalog download <catalog.json-or-https-url> <mod-id> --output <file.moonmod>`
- `catalog install <catalog.json-or-https-url> <mod-id> [--download] [--repak <exe>] [--game-root <dir>] [--state-dir <dir>] [--apply]`
- `plugins list [--group <group>] [--json]`
- `creator [--repak <exe>]`
- `doctor [--game-root <dir>] [--state-dir <dir>] [--repak <exe>]`
- `project validate <project>`
- `project assets <project>`
- `project export <project> --output <bundle> [--repak <exe>] [--overwrite]`

`--game-root`, `--state-dir`, and `--repak` fall back to automatic
detection, per-user defaults, and `PATH` discovery respectively. Applying
install/uninstall changes refuses when a visible process runs from the game
root. `plugins list` prints discovered entry point metadata (sorted by name)
without importing plugin modules or executing plugin code. The explicit
`--plugins` flag on `build`/`preflight` loads installed
`moonanchor.plugins` entry points into the Record registry before running;
without it the CLI never loads plugin code, and any load/registration failure
aborts with atomic rollback. The explicit `--script-archive` flag on
`build`/`preflight` exposes the loose `Record/Content/Script.uep` file as
a read-only build target.

See `FRAMEWORK.md` for architecture and adapter details. See `docs/` for
mod-author, adapter-author, and security documentation.
