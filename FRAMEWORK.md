# MOON ANCHOR framework architecture

MOON ANCHOR is intended to become a community-facing modding framework for
Fate/EXTRA Record and compatible Unreal Engine 4 titles. The framework is
local-first, declarative, and split into small layers so mod authors can use it
without owning private reverse-engineering tooling.

## Principles

- **Framework first.** Build stable core contracts, validation, and a
  deterministic build pipeline before relying on a single game-specific path.
- **Declarative mods.** A mod package contains text/JSON descriptions of
  changes, never executable installers. Opaque raw whole-asset replacement uses
  explicitly declared, size- and SHA-256-pinned payload data files in manifest
  format `1.2.0`; validation and inspection parse declarations only, and
  payload bytes are never executed.
- **Stdlib-only core.** The `moonanchor` package uses only the Python standard
  library. Optional adapters may invoke external tools, but the core stays
  portable and easy to install.
- **No private game data in the repository.** Encryption keys, extracted game
  assets, decompiled scripts, and build caches stay in gitignored local paths or
  environment variables. Tests use synthetic fixtures only.
- **Read-only by default.** Game files are only written by an explicit build or
  install step, with dry-run output, backups, and an uninstall record.

## Layers

### 1. Core package (`moonanchor/`)

Owns the public data model and format rules:

- manifest loading/validation with strict JSON parsing, size limits, safe
  relative paths, duplicate-key rejection, and link rejection;
- immutable imported models (`LoadedMod`, `ContentRecord`);
- terminal-safe preview rendering;
- unified CLI via `python -m moonanchor validate|inspect|preview` and the
  installed `moonanchor` console script;
- compatibility entry points `validate.py`, `importer.py`, and `preview.py`.

The current manifest format is `1.0.0` (ordered title/description content).
Format `1.1.0` is explicit and backward compatible: it adds a required
`operations` array of declarative `ModOperation` entries. Format `1.2.0`
adds a required `payloads` array (1-32 entries with safe manifest-relative
`path`, lowercase SHA-256, and `size` pins; at most 64 MiB per file and
128 MiB total) for opaque raw replacement payloads; declarations are validated
without reading bytes, while build/preflight verify each payload file's bounded
regular-file read, exact size, and SHA-256. Validation checks operation
identifiers, safe target paths, strict JSON params, and schema limits without
executing mod content. The unified CLI also provides
`python -m moonanchor preflight <manifest>` to verify operations in memory and
print resolved changes without staging artifacts.

### Workbench authoring layer

The desktop authoring stack stays separate from installation:
`moonanchor.creator` decodes local assets and produces declarative edits;
`moonanchor.discovery` classifies and searches assets from an existing
`AssetCatalog`/`AssetSource` (or a local folder catalog); and
`moonanchor.workbench` stores those assets and edits in a versioned,
hash-pinned local project with undo/redo and presets. Opening a project
re-binds edits to current fields and reports missing, changed, stale,
orphaned, or invalid edits instead of dropping them. Export reuses the same
manifest validation, preflight, build, stage, and bundle pipeline, so
authoring never writes to a game installation.

### 2. Game profiles and asset adapters

Game-specific behavior is isolated behind adapters:

- **Profile:** locates an installed game, records supported executable/build
  versions, and obtains secrets from local configuration (for example an
  environment variable). Keys are never hardcoded or committed.
- **Asset catalog:** maps virtual archive paths to metadata (offset, size,
  compression, encryption, hash). Reads vanilla assets into a gitignored local
  cache; does not alter the installation.
- **Codec:** decodes and re-encodes an asset family. Initial targets are UE4
  `DataTable` (`uasset` + `uexp`), `locres` localization tables, and the
  `Script.uep` Python module archive. Every codec must prove a lossless no-op
  round trip before edits are trusted.
- **Raw fallback:** handles opaque files without interpreting them;
  `RawAssetCodec` (`record.raw`) preserves an entire bundle file set and every
  byte verbatim without parsing UE asset structure, names, or versions.

Adapters are optional and communicate through versioned Python protocols so
the community can contribute new game profiles without changing core code.

The initial Record adapter package lives in `moonanchor/adapters/record/`:

- `RecordProfile` locates the demo installation, reads the pak key only from a
  caller or environment variable, and rejects cache paths inside the install;
- `AssetCatalog` reads private `repak list` path listings or JSON metadata
  snapshots, and `CatalogAssetSource` fills `AssetCache` on demand;
- `AssetCache` (core, stdlib-only) stores bundles by SHA-256 with an atomic
  index and integrity verification;
- `LocResCodec` covers `.locres` versions 2 and 3, and `McpkCodec` covers the
  `Script.uep` MCPK container while preserving opaque stored payloads;
- `DataTableCodec` decodes and re-encodes UE4.27 DataTable `.uasset` +
  `.uexp` bundles, preserving wire details for byte-exact no-op round trips and
  reserializing edited values with updated export sizes/offsets; map bodies
  stay opaque in the codec model, with scalar, FName-backed, soft-object, and
  object-reference maps editable through their dedicated handlers;
- `DataAssetCodec` (`record.dataasset`) decodes and re-encodes UE4.27
  single-export property-based data assets (`.uasset` + `.uexp` packages
  without DataTable rows), preserving tagged property wire bytes; and
  `DataAssetSetPropertyHandler` (`dataasset.set_property`) edits nested
  tagged-struct fields and existing array elements by a dot/bracket path,
  validating types, paths, index bounds, FName/object ranges, and per-path
  conflicts without adding name-table entries;
- `DataTableSetCellHandler` (`datatable.set_cell`) applies typed scalar cell
  edits (`Int`, `Float`, `Bool`, `Str`, `Name`, `Enum`, and `Byte` properties)
  immutably while preserving wire metadata for untouched fields;
- `DataTableSetTextHandler` (`datatable.set_text`) replaces one decoded FText
  cell using declarative `none`, `base`, `string_table`, or `raw` history
  fields with optional unsigned 32-bit flags, preserving existing flags by
  default;
- `DataTableSetStructHandler` (`datatable.set_struct`) replaces native
  `Vector`, `Rotator`, `Quat`, `LinearColor`, and `Color` struct cells from
  typed JSON objects, canonicalizing float components to float32;
- `DataTableSetStructFieldHandler` (`datatable.set_struct_field`) edits one
  scalar, FText, native-struct, or array field inside a tagged
  `DataTableStruct` by a field-name path, traversing nested tagged structs
  without adding or removing fields and rejecting missing or ambiguous fields;
- `DataTableSetArrayHandler` (`datatable.set_array`) replaces one
  `ArrayProperty` cell from a JSON list, resizing it and supporting scalar,
  FName/soft-object/object-reference, FText (preserving element flags by
  index), native-struct, and tagged-struct elements (with recursive
  tagged-struct object schemas); `SoftObjectProperty` elements use
  `asset_path`/`sub_path` objects and `ObjectProperty` elements use validated
  package-local object indices;
- `DataTableSetMapEntryHandler` (`datatable.set_map_entry`) sets or appends
  one entry in a supported `MapProperty` (`Bool`, `Byte`, `Float`, `Int`,
  `Str`, FName-backed `Name`/`Enum`/`SoftObject`, or package-local
  `ObjectProperty` keys/values), preserving entry order and untouched entry
  wire bytes, while `DataTableRemoveMapEntryHandler`
  (`datatable.remove_map_entry`) removes one existing entry; FName/soft-object
  references resolve only existing package names and translate across packages
  where allowed, object-reference indices are range-checked and package-local,
  complex maps remain opaque, and malformed or duplicate-key map bodies are
  rejected;
- `DataTableAddRowHandler` (`datatable.add_row`) appends a new row cloned from
  an existing prototype row, preserving copied properties and wire metadata;
  `DataTableRemoveRowHandler` (`datatable.remove_row`) removes one existing
  row while preserving the order and wire metadata of remaining rows;
  `DataTableRenameRowHandler` (`datatable.rename_row`) renames a row in place
  while preserving its position, properties, and property wire metadata
  (renaming to the current name is a no-op); new names must resolve in the
  package FName map during encoding, and duplicate destinations, missing
  rows/prototypes, and malformed names are rejected;
- `LocResReplaceStringHandler` (`locres.replace_string`) replaces one
  localized string by namespace and key in a decoded `LocResFile`, preserving
  untouched entries and rejecting missing or ambiguous entries;
- `LocResAddStringHandler` (`locres.add_string`) appends one localized entry
  and string-table row, reusing or creating the namespace, rejecting duplicate
  keys, hashing namespaces/keys with version 2 CRC32 or version 3 folded
  CityHash64 UTF-16, and computing or overriding the source-string hash;
- `LocResRemoveStringHandler` (`locres.remove_string`) removes one entry while
  keeping unrelated string indices/encodings stable and decrementing a
  consistent `ref_count`;
- `RawReplaceAssetHandler` (`raw.replace_asset`) replaces a whole
  uninterpreted asset bundle from manifest 1.2.0 verified payload files using
  the `record.raw` codec: `files` maps every target bundle file path to a
  declared payload path, partial/extra/renamed file sets are rejected, identical
  bytes are a no-op, and `describe_change` reports file names and old/new total
  bytes. Raw bytes deliberately bypass typed structural/engine-version
  validation while keeping file-set, payload pin, conflict, and byte-exact
  round-trip checks; the handler uses the whole-target `raw asset bundle`
  conflict location and cannot share a target with typed/other codec edits;
- `RawAssetPackHandler` (`raw.asset_pack`) installs multiple opaque asset
  files from one manifest 1.2.0 ZIP payload beneath a target prefix using the
  `record.raw` codec: archive entries are safe relative paths staged at
  `<target>/<entry>`, so packs can add new asset packages or replace existing
  files without the target existing in the source. Strict ZIP validation
  rejects traversal, absolute paths, links, encryption, duplicate or
  case-colliding names, and unsupported compression, and enforces end-record,
  entry-count, per-file (64 MiB), and total (256 MiB) bounds; payload bytes are
  never parsed or executed. It uses the `asset pack` conflict location, cannot
  mix with single-target operations on the same target, and reports staged
  file count and total bytes;
- `McpkReplaceEntryHandler` (`mcpk.replace_entry`) replaces one opaque
  stored entry in the single-file `Record/Content/Script.uep` MCPK container
  using the `record.mcpk` codec from a manifest 1.2.0 verified payload:
  unique `(dir_hash, name_hash)` selection plus required
  `expected_stored_size` and optional `expected_sha256` stale guards,
  optional `raw_size` update, 256 MiB / 4,096-directory / 65,536-file typed
  bounds, duplicate-identifier rejection, deterministic offset recomputation
  on payload size changes, untouched-entry preservation, per-entry conflict
  location `mcpk entry <dir_hash>:<name_hash>`, and diagnostics reporting
  hashes/stored sizes/`raw_size` state/archive delta without claiming script
  or engine compatibility; payload bytes are never parsed or executed;
- `ScriptArchiveAssetSource` and
  `RecordProfile.asset_source(include_script_archive=True)` plus CLI
  `--script-archive` explicitly expose the loose `Record/Content/Script.uep`
  target when it is present (ordinary asset workflows do not require it) with
  bounded, link-rejecting regular-file reads; staged output uses
  the generic loose-file installer with backup/restore while patch-pak
  packaging rejects that target;
- `OperationPayloadHandler` is an optional handler capability whose
  `apply_with_payloads(value, operation, payloads)` receives a read-only mapping
  of verified manifest payload paths to bytes; build/preflight call it instead
  of `apply()` when present, and handlers without it remain valid;
- `OperationAssetPackHandler` is an optional handler capability whose
  `apply_asset_pack(operation, payloads)` receives the same read-only mapping
  of verified manifest payload paths to bytes and returns a non-empty mapping
  of safe target-relative paths to output bytes; build/preflight stage each
  file beneath the operation target and validate returned paths, byte values,
  case collisions, and global staged path collisions, while handlers without
  it remain valid;
- `OperationConflictHandler` is an optional handler capability whose
  `conflict_key()` identifies the logical edit location (for example one cell,
  map key, or row) so the build pipeline rejects conflicting operations on one
  target with both operation indexes before applying either; handlers with
  hierarchical locations may also implement `conflict_path()` for indexed
  parent/child overlap checks or `conflicts_with()` for order-independent
  pairwise rules across handlers sharing a codec;
- `OperationDiagnosticHandler` is an optional handler capability whose
  `describe_change(operation, before, after)` returns a short resolved edit
  description (for example old and new values) that build and preflight
  reports render terminal-escaped, while handlers without it still report
  `[changed]`/`[unchanged]`;
- `ModBundle`, `build_mod_bundle`, `load_mod_bundle`, and `verify_mod_bundle`
  implement portable `.moonmod` bundles: a deterministic stored ZIP with strict
  metadata/checksums, a verified Record patch pak payload, and validated
  declarative source manifest/content provenance (including manifest 1.2.0
  source payloads under `source/payloads/...` verified against bundle
  metadata and manifest pins). Loading rejects duplicate, extra, or missing
  archive members, unsafe paths, unsupported profile/pak metadata, oversized
  entries (160-member cap, 64 MiB per payload / 128 MiB total), hash
  mismatches, and manifest/content inconsistencies without extracting archive
  members; installing re-verifies the contained pak with `repak` before
  creating the normal no-overwrite installer payload;
- `RepakCli` wraps the optional external `repak` binary without using a shell
  and redacts keys from errors; it can list, read, verify (`hash-list`), and
  pack directories with single-worker ordering;
- `build_patch_pak` packages changed staged targets under `Record/` into a
  new `.pak` output (existing files and non-`.pak` paths are rejected) using a
  UE4.27 V11 pak with a `../../../` mount point, rejecting pak-folder
  replacements, unchanged base assets, and legacy stages without changed
  metadata; it checks `repak info` mount point/version/entry count and exact
  staged path/SHA-256 hashes before atomically publishing the output without
  overwriting existing or concurrently created files (Windows no-overwrite
  rename, POSIX hard-link publication);
- `verify_patch_pak` re-verifies an existing patch pak, and
  `patch_pak_install_path`/`patch_pak_install_payload` place it at
  `Record/Content/Paks/<mod_id>_P.pak` (UE4.27 patch priority) through a
  no-overwrite `InstallPayload` that rejects existing destinations and records
  the installed pak for `verify-install` and byte-exact `uninstall`.

### 3. Mod operations and build pipeline

Mod authors describe typed operations against stable targets, for example a
DataTable cell update or a localized string replacement. The core build module
(`moonanchor/build.py`) implements the pipeline:

1. validate the manifest and operation schema (`1.1.0`);
2. resolve targets, handlers (`handler.codec_id`), and duplicate/conflict
   checks;
3. load pristine vanilla assets from the configured read-only asset source/cache
   and verify any manifest 1.2.0 payload files (regular bounded reads, exact
   declared size and SHA-256);
4. apply operations to an isolated decoded model (passing read-only verified
   payloads to handlers with `apply_with_payloads()`) and record resolved
   per-operation diagnostics (optional `describe_change()` descriptions plus
   changed/unchanged state);
5. verify no-op codec round trips and structural decode equality after encode;
6. stage deterministic output files, `build.json`, and a human-readable
   `build-report.txt` containing the resolved changes.

`preflight_mod` (CLI `python -m moonanchor preflight <manifest>`) runs the same
validation, conflict, asset, codec, edit, encode, and structural checks in
memory and returns `PreflightResult` with per-operation diagnostics and target
states without writing build or stage artifacts (asset sources may use their
normal local cache, including the default `.cache/record` cache).

Staged builds are loaded and re-verified by SHA-256 before installation, so
tampered artifacts or metadata are rejected. Staged build format version 2
records each target's changed state; version 1 stages remain readable and
treat all files as changed, but packaging rejects them because the actual
changed state is unknown.

### 4. Packaging and installation

A build produces staged installable files appropriate to the profile. The
installer (`moonanchor/install.py`) is a separate step:

- dry-run by default in the CLI; `--apply` is required to write files;
- keeps install records bound to the canonical game root, and original backup
  blobs in a state directory outside the game root;
- rejects linked/junction or escaping destination and staging paths, and
  case-insensitive overlapping installed mod paths;
- serializes mutating install/uninstall operations across threads and
  processes with a lock file in the state directory, uses shared locks for
  read-only planning/verification, creates install records without overwriting,
  and snapshots immutable pak data for verification; new-file publication uses
  an atomic no-overwrite rename on Windows and atomic hard-link publication on
  POSIX, falling back to exclusive create/write where hard links are
  unsupported (no-overwrite, but not crash-atomic, so interrupted writes may
  leave a partial file or record to remove before retrying);
- backs up originals and replaces files transactionally with rollback on
  failure;
- writes an install record listing every changed file, its hash, and backup
  metadata;
- supports verified dry-run/apply uninstall that restores originals byte for
  byte and removes files/directories created by the install;
- refuses to overwrite installed files modified since installation;
- never bundles base game assets inside a distributed mod package.

Record-specific patch-pak packaging is available through the Record adapter:
`python -m moonanchor package <stage> --output <mod.pak>` uses the configured
`repak` executable to create and verify a patch pak containing only changed
staged targets. `python -m moonanchor bundle <stage> --manifest <manifest> --output <mod.moonmod>`
packages the verified patch pak with the validated source manifest/content and
checksums into a portable `.moonmod` bundle; `python -m moonanchor install <mod.moonmod>`
or a staged build directory runs the same dry-run/apply, backup, verify-install,
and uninstall workflow. `python -m moonanchor install-pak <mod.pak> [--mod-id <id>]`
re-verifies that pak through `repak` and installs it transactionally at
`Record/Content/Paks/<mod_id>_P.pak` (patch priority) through the same
dry-run/apply, backup, verify-install, and uninstall record workflow. Existing
destination files are never overwritten, and uninstall removes the pak and any
directories created by the install. The CLI auto-detects the Record game root
from `MOONANCHOR_RECORD_DIR` or Steam library metadata, defaults install state
to a per-user directory scoped to the detected game root and outside it
(`MOONANCHOR_STATE_DIR` override), resolves `repak` from `--repak`,
`MOONANCHOR_REPAK`, or `PATH`, lists and verifies installed mods and backups
with `list`/`status`, and refuses `--apply` while a visible process runs from
the game root (including Linux Wine/Proton cmdline/maps; macOS uses libproc
executable paths through ctypes; unsupported platforms and enumeration failures
fail closed). For an explicit live check, a user can run `install-pak --apply` against their own
game install with the game closed, launch the game to confirm the edited value
appears, then run `uninstall --apply`; automated tests use synthetic packages
and stand-in roots and never modify an installed game.

`python -m moonanchor doctor` (or `moonanchor doctor`) prints a grouped,
read-only diagnostic report for the detected installation, or for
`--game-root`: executable/main-pak presence, optional `Script.uep`
availability, profile initialization, catalog usability, cache integrity
(existence, size, and SHA-256 of every referenced blob), `repak` and Python
availability, verified install and backup state, and running-game status.
Each check is `ok`, `warn`, `unavailable`, `failed`, `skipped`, or
`unknown` and carries an impact (`required`, `optional`, or `info`) that
feeds an explicit readiness model: ready, degraded, not-ready, or
undetermined. Unknown, unavailable, and skipped results are never treated as
success. It never writes to the installation or cache, never installs
dependencies or cleans up files, performs no network requests, and reports
only whether the pak encryption key is configured (never its value). Its
`repak --version` probe uses a short timeout, no encryption key, and a
sanitized environment. A detected installation is not a full-release
compatibility claim, and the external repak executable itself remains
user-supplied code whose behavior MOON ANCHOR cannot guarantee.

### 5. Community surface

- stable imports from `moonanchor` plus documented CLI commands;
- plugin entry points for profiles/codecs with an explicit API version:
  installed packages register through the `moonanchor.plugins` entry point
  group and `AdapterRegistry.load_plugin_entry_points` loads `register(registry)`
  callables explicitly, in sorted name order, with atomic rollback on failure;
  `discover_plugin_entry_points` and CLI `plugins list` expose validated
  metadata without importing plugin code, and CLI `build`/`preflight` accept
  explicit `--plugins` opt-in loading with the same rollback semantics;
  optional capabilities such as `conflict_key` and `describe_change` are
  additive within `API_VERSION = 1`, while breaking protocol changes require a
  version bump;
- a runnable synthetic third-party plugin example
  ([examples/sample-plugin](examples/sample-plugin)), a copyable author
  compatibility test template, and compatibility tests covering public
  protocols and API contract signatures, registration failures, every optional
  capability combination, installed entry point metadata, and an end-to-end
  CLI `build --plugins` run;
- synthetic fixture harness and unit tests runnable without the game;
- opt-in integration tests enabled by a local environment variable pointing at
  the user's own game install;
- contributor docs for mod authors ([docs/mod-authors.md](docs/mod-authors.md)),
  adapter authors ([docs/adapter-authors.md](docs/adapter-authors.md)),
  security rules ([docs/security.md](docs/security.md)), and release process
  ([docs/releasing.md](docs/releasing.md)).

### 6. Release and distribution foundation

`pyproject.toml` builds a stdlib-only wheel/sdist and exposes the `moonanchor`
console script; the package version is read dynamically from
`moonanchor.__version__`. `.github/workflows/release.yml` runs on `v*` tags,
verifies the tag matches the package version, runs the Python and AP planner
test suites, builds distributions, installs the wheel into a fresh virtual
environment with `tools/verify_wheel.py` to verify the CLI, extracts release
notes from `CHANGELOG.md` with `tools/release_notes.py`, and writes
`SHA256SUMS` for workflow artifacts. A separate least-privilege publish job
creates the GitHub Release only when the repository variable
`RELEASE_AUTHORIZED` is `true` and the protected `release` environment
approves it; tag pushes otherwise just build and upload artifacts. Workflow
actions are pinned to commit SHAs on Node 24-supporting majors. The PR test
workflow builds and verifies wheels and sdists on Linux, Windows, and macOS.
`docs/releasing.md`
documents the gates and procedure; PyPI publishing is optional and
disabled by default. Public
tagging remains gated by `RELEASE_AUTHORIZED=true` and the protected
`release` environment; distribution authorization and the live Record
acceptance check are recorded for `v1.0.0` in `SCOPE.md` and
`docs/acceptance-record.md`, with `v1.1.0`, `v1.2.0`, `v1.3.0`, `v1.4.0`,
`v1.5.0`, `v1.6.0`, `v1.7.0`, `v1.8.0`, `v1.9.0`, `v1.10.0`, `v1.11.0`,
`v1.12.0`, and `v1.13.0` shipped as compatible minor releases under the same
scope and record, and `v1.4.1`, `v1.7.1`, and `v1.12.1` as compatible patch
releases.

## Milestones

0. **Core package extraction** (done): movable `moonanchor` package, unified
   CLI, compatibility wrappers, existing tests preserved.
1. **Contracts and fixture harness** (done): `contracts.py` defines
   `API_VERSION`, `AssetBundle`, `AssetInfo`, `ModOperation`, and runtime
   protocols for profiles, asset sources, codecs, and operation handlers;
   `registry.py` enforces versioned registration; `conformance.py` provides
   no-op round-trip checks and `MemoryAssetSource` for synthetic fixtures.
2. **Record profile adapters** (done): private catalog reader, gitignored
   asset cache, and locres/script-archive/DataTable codecs with no-op
   round-trip verification are in place.
3. **First vertical slice** (done for the synthetic acceptance, packaging, and
   installation path; in-game visual override remains an explicit user-local
   opt-in check): one declarative DataTable cell patch is built and staged
   through the pipeline, can be packaged into a verified Record patch pak
   containing only changed targets, is installed with dry-run/backup/verify,
   then uninstalled byte-exactly with restore verified. The complete synthetic
   round trip, including safe `Record/Content/Paks/<mod_id>_P.pak` placement and
   no-overwrite behavior, is covered by automated tests. The slice is an
   acceptance test for the architecture, not the architecture itself.
4. **Community beta (done for repository scope; the explicit user-local
   in-game visual check remains an opt-in acceptance step):** added
   `locres.replace_string`/`add_string`/`remove_string`, tagged DataTable
   FText/native-struct/struct-field operations, collection operations for
   arrays and self-contained scalar maps, optional handler conflict-location
   and resolved-change diagnostics, a no-staging `preflight` check,
   mod-author/adapter-author/security guides, and a runnable third-party
   plugin compatibility suite with expanded public API coverage. All
   operations are covered by synthetic round-trip, validation, conflict,
   report, preflight, and build tests; in-game load/override confirmation
   remains user-local because automated tests never touch an installed game.
5. **DataTable row lifecycle operations** (done for repository scope): added
   `datatable.add_row`, `datatable.remove_row`, and `datatable.rename_row`
   with prototype-based cloning, explicit name/schema validation, row-level
   conflict keys, resolved change descriptions, wire preservation for
   untouched rows, zero-row table encoding, no-op same-name rename identity,
   and synthetic round-trip, validation, registry, conflict, build, and
   preflight coverage.
6. **Release foundations** (done for repository scope; public tagging remains
   gated): added the installable `moonanchor` console script, dynamic
   single-source package version, stdlib-only sdist/wheel build, tag-driven
   release workflow with test/version/wheel verification, changelog-derived
   release notes, `SHA256SUMS`, gated GitHub Release publishing
   (`RELEASE_AUTHORIZED` + protected `release` environment), SHA-pinned Node 24
   actions, `docs/releasing.md`, and release-foundation tests.
7. **Player-grade install flow** (done for repository scope): added Record
   game-root discovery from `MOONANCHOR_RECORD_DIR` or Steam libraries with
   explicit `--game-root` override, per-user default state directories scoped
   per game root and outside it (`MOONANCHOR_STATE_DIR` override), `repak`
   discovery from flag/environment/PATH with actionable errors, `list`/`status`
   commands for installed mods and backups, running-game detection before
   `--apply` (Windows Toolhelp32; Linux `/proc` including Wine/Proton
   cmdline/maps; macOS `libproc` executable paths; fail-closed on unavailable
   enumeration), clearer dry-run output, and synthetic stand-in-root tests.
8. **Portable mod bundles and author publishing** (done for repository scope):
   added deterministic `.moonmod` bundle reading/writing/verification with
   strict archive member, path, size, checksum, manifest/content consistency,
   and supported profile/pak validation; author `bundle` CLI and player
   `install <bundle>` flow reusing the verified patch-pak installer; documented
   multi-mod behavior. Static catalog generation/verification was added in
   Milestone 11; hosted catalog URLs and explicit downloads were added in
   Milestone 16; generated static catalog browser pages in Milestone 17.
9. **Hardening and 1.0 readiness** (done): added deterministic mutation/fuzz
   robustness
   tests for DataTable/LocRes/MCPK codecs, manifest containers, and `.moonmod`
   archives plus public-API stability checks; expanded CI to Linux, Windows, and
   macOS on Python 3.12 and 3.14 with wheel/sdist package verification;
   published `docs/compatibility.md` (support matrix, formats, operation
   coverage, API stability, known limitations) and documented the release
   candidate/1.0 gate in `docs/releasing.md`.
10. **Release-candidate rehearsal** (done; publication remains gated by
    `RELEASE_AUTHORIZED` and the protected `release` environment): added a
    non-publishing `workflow_dispatch` release
    rehearsal that derives the version/tag from the package and verifies tag
    pushes separately, sdist build/install verification, `SHA256SUMS`
    verification with required artifact types, and a live Record acceptance
    runbook/evidence template in `docs/acceptance-record.md`.

11. **Static mod catalog** (done for repository scope; hosted catalogs,
    downloads, and catalog pages added in Milestones 16-17): added
    deterministic static catalog JSON
    format version 1,
    `catalog build` / `catalog verify` CLI commands, strict schema/size/path
    validation, local bundle checksum and metadata verification, catalog
    exports, and optional `install <bundle> --sha256` pinning.
12. **macOS running-game guard** (done for repository scope): added a
    stdlib-only macOS process provider using `libproc` (`proc_listallpids` and
    `proc_pidpath`) via `ctypes`, with fail-closed loading/enumeration errors,
    synthetic provider tests, native child-process scan coverage, and macOS CI
    test/package matrix coverage.
13. **Optional Windows standalone wrapper** (done for repository scope):
    added a Windows-only PyInstaller one-folder build script, deterministic
    per-build zip assembly, checksum output, smoke verifier without system
    Python, pinned CI job in tests and release workflows, and gated release
    asset handling. The wheel remains the primary runtime.
14. **Content operation expansion** (done for repository scope): added
    `datatable.insert_array_element`, `datatable.remove_array_element`, and
    `datatable.move_array_element` lifecycle handlers with shared cell-level
    conflict locations, diagnostics, codec round-trip and build/preflight
    coverage, plus `ByteProperty` scalar map keys/values; documented semantics
    and deferred high-risk operations in
    `docs/operation-expansion-design.md`.
15. **Offline catalog UX** (done): added catalog format version 2 with
    optional strict display metadata via `--metadata` (version 1 remains
    readable), `catalog list`/`show`/`install` CLI commands,
    `catalog verify --skip-remote`, offline manual-download guidance for
    remote entries, and a GitHub Pages-compatible hosting guide.
16. **Hosted catalogs and downloads** (done): `catalog list`/`show`/
    `verify`/`install` accept `https://...json` catalog URLs with relative
    bundle URL resolution; `catalog download`, `catalog verify --download`,
    and `catalog install --download` provide explicit opt-in verified HTTPS
    downloads with safe redirects, bounded size, size/SHA-256 checks, full
    bundle metadata validation, and no-overwrite output; offline defaults are
    unchanged.
17. **Generated catalog browser page** (done): `catalog page` renders local
    or hosted catalog JSON to deterministic, script-free static HTML with
    inline styles, a restrictive CSP meta tag, HTML-escaped metadata and
    checksums, resolved bundle links, ready-to-run commands, no external
    resources or local paths, and no-overwrite output.
18. **Plugin entry-point discovery** (done): added
    `PLUGIN_ENTRY_POINT_GROUP` (`moonanchor.plugins`) and
    `AdapterRegistry.load_plugin_entry_points` with `importlib.metadata`
    discovery, sorted loading, group/name/duplicate/callable validation,
    explicit opt-in execution, atomic rollback on discovery/load/registration
    failure, and `register(registry)` in the example plugin.
19. **Plugin discovery and CLI opt-in loading** (done): added exported
    `PluginEntryPoint` and `discover_plugin_entry_points` metadata-only
    discovery (validated, sorted, never importing plugin modules), CLI
    `plugins list [--group] [--json]`, and explicit `--plugins` loading for
    CLI `build`/`preflight` with atomic rollback on failure.
20. **Plugin author beta polish** (done): added installable
    `examples/sample-plugin/pyproject.toml` packaging with a
    `moonanchor.plugins` entry point, end-to-end build/install/list/load
    walkthrough docs, plugin API stability and community beta statements,
    packaging metadata tests, and example-plugin CI builds.
21. **Reference-bearing collections** (done): extended array operations to
    `SoftObjectProperty` and package-local `ObjectProperty` elements, and map
    operations to FName-backed (`NameProperty`, `EnumProperty`,
    `SoftObjectProperty`) and `ObjectProperty` keys/values with existing-name
    resolution, import/export range checks, untouched-entry wire preservation,
    cross-package FName/soft-object translation (and rejection of package-local
    object references), synthetic validation/conflict/build tests, and
    design/authoring/compatibility/security documentation.
22. **Opaque/raw asset replacement** (done): added manifest format 1.2.0 with
    bounded, hash-pinned `payloads` declarations, the optional
    `OperationPayloadHandler.apply_with_payloads` capability, the opaque
    `RawAssetCodec` (`record.raw`) and `RawReplaceAssetHandler`
    (`raw.replace_asset`) with exact whole-bundle file-set replacement and
    whole-target conflicts, bundle source payload provenance and catalog
    compatibility, synthetic manifest/codec/handler/build/preflight/bundle
    tests, and design/authoring/compatibility/security/API documentation.
23. **MCPK/Script.uep editing decision and typed entry replacement** (done):
    recorded the trust/compatibility decision and project-owner approval of
    Option B, added the explicit loose `Script.uep` opt-in source/route and
    patch-pak rejection, implemented `McpkReplaceEntryHandler`
    (`mcpk.replace_entry`) with required stored-size and optional SHA-256
    stale guards, 256 MiB/4,096-directory/65,536-file bounds, duplicate
    rejection, opaque payload verification, entry-level conflicts, and
    diagnostics, plus synthetic route/handler/build/preflight/mutation tests
    and docs; a 2026-12-20 user-local live probe confirmed the demo reads the
    loose `Script.uep` at startup and that stock restore works, while valid
    payload/script compatibility remains unverified (see
    `docs/acceptance-record.md`).
24. **Plugin author compatibility kit** (done): added the copyable
    `examples/sample-plugin/tests/test_plugin_compatibility.py` template,
    public plugin API export/signature/field contract tests, an end-to-end CLI
    `build --plugins` test against installed sample plugin distribution
    metadata, and the plugin `1.x` deprecation policy across `API.md`,
    compatibility/author docs, and the sample plugin README.
25. **Reproducible Windows executable builds** (done): seeded PyInstaller
    with fixed `PYTHONHASHSEED` and `SOURCE_DATE_EPOCH` (explicit override,
    latest git commit time, or fixed 1980 fallback), added
    `--verify-reproducible` two-build byte comparison enforced in test and
    release workflows, kept sorted fixed-metadata ZIP output, added unit
    coverage for epoch resolution/environment/mismatch cleanup, and documented
    same-toolchain reproducibility and cross-toolchain limits.
26. **Player interfaces** (done): added a desktop mod manager window
    (`moonanchor gui`, opened by the frozen Windows executable with no
    arguments) and the terminal `moonanchor menu` (kept as a fallback), with
    explicit confirmations, reviewable dry-run plans, backup/restore, setup
    checks, explicit AP Planner launch, and an optional local-only splash patch
    install/remove action when a local patch is present; no splash assets are
    bundled.
27. **Verified updates** (done): added https-only GitHub Release checks,
    startup automatic check with an opt-out setting, one-click application
    update staging/verification and a detached Windows swap helper with
    rollback, and backup-preserving in-place mod updates from a selected
    `.moonmod` bundle or an optional static catalog URL.
28. **Mod Creator and data asset properties** (done): added
    `dataasset.set_property` nested property/array edits for property-based
    UE4.27 data assets with order-independent conflict hooks, and the desktop
    Mod Creator (`moonanchor creator`) for editing supported DataTable and
    DataAsset parameters and exporting `.moonmod` bundles with explicit edit
    confirmations and no game-file changes.

## Roadmap to public download and install

### Decision gates (complete through `v1.13.0`)

The proposed `v1.14.0` adds Doctor diagnostics and Workbench project management. Release approval remains pending.

1. **Distribution authorization:** resolved for `v1.0.0` on 2026-12-19 and
   recorded in `SCOPE.md`; the live Record acceptance checks passed
   (`docs/acceptance-record.md`). Publishing stays gated by
   `RELEASE_AUTHORIZED=true` and the protected `release` environment.
2. **End-user runtime:** the stdlib-only Python wheel via `pip`/`pipx` remains
   the primary runtime (Python 3.12+); the optional standalone Windows
   executable archive with reproducible same-toolchain builds is built and
   reproducibility-checked in CI from the same package.
3. **`repak` strategy:** flag/environment/PATH discovery with actionable
   errors; the Windows standalone archive bundles pinned `repak`, while
   wheel/source installs keep `repak` optional and the core stdlib-only.
4. **Mod delivery format:** chosen for the repository scope as deterministic
   `.moonmod` bundles containing a prebuilt verified patch pak, strict
   metadata/checksums, validated source manifest/content provenance, and
   supported profile/pak metadata; declarative manifests stay the authoring
   source. Static catalog generation, v2 display metadata, hosted catalog
   URLs, explicit opt-in verified downloads, discovery/install UX, generated
   static catalog browser pages, and a GitHub Pages-compatible hosting guide
   are implemented.
5. **1.0 scope:** supported runtime/format matrix is published in
   `docs/compatibility.md`; multi-mod behavior is documented (separate patch
   paks, installer overlap detection), while higher-risk operations remain
   explicit future decisions.

### Completed milestones

- **Live Record acceptance checks** (2026-12-19 and 2026-12-20): installed the
  prepared single-cell title-flow patch, confirmed the visible result in-game,
  and uninstalled with verified restoration; separately verified loose
  `Script.uep` is read at startup while synthetic entry replacement prevents
  startup, then restored stock (`docs/acceptance-record.md`). Automated tests
  use synthetic fixtures and never modify an installed game.
- **Public releases through `v1.13.0`:** `v1.0.0`, compatible minor releases
  `v1.1.0`-`v1.13.0`, and patch releases followed the release-candidate gate
  in `docs/releasing.md` with CI/compatibility docs current, checksummed
  GitHub Release artifacts, and gated publishing. Catalog UX, hosted catalog
  URLs, explicit opt-in verified downloads, generated static catalog browser
  pages, and static hosting guidance are complete.
- **Documentation and public API reconciliation:** mod-author, adapter-author,
  security, compatibility, and release guides kept aligned with released
  behavior; the earlier documentation audit (PR #35) is complete.
- **Optional content track:** array element lifecycle operations, Byte map
  scalars, FName/soft-object/object-reference maps, soft-object/object-
  reference arrays, opaque/raw whole-asset replacement (manifest 1.2.0 pinned
  payloads), and the approved container-level MCPK entry replacement
  (`mcpk.replace_entry`) with its explicit opt-in loose-file route are
  implemented and documented in `docs/operation-expansion-design.md` and
  `docs/mcpk-script-editing-decision.md`. Script/bytecode-level editing is
  rejected, and valid `Script.uep` payload compatibility remains unverified
  after the 2026-12-20 probe (see `docs/acceptance-record.md`).
- **Player interfaces, reproducible Windows builds, and local-only splash:**
  `v1.8.0` added reproducible same-toolchain standalone builds, `v1.9.0`
  added the pinned bundled `repak` and stable archive alias, `v1.10.0`
  added `moonanchor menu` with optional local-only splash management (no
  splash assets bundled), `v1.11.0` added the desktop mod manager window
  (`moonanchor gui`, the default no-argument standalone launch) while
  keeping the terminal menu, and `v1.12.0` added verified application
  self-updates and backup-preserving in-place mod updates. The self-owned Unreal sample is available in `examples/unreal-sample`.

Current priorities, the full-release validation milestone, and optional future
work are tracked in [ROADMAP.md](ROADMAP.md).

## Non-goals for now

- loading mods at runtime inside the game executable;
- distributing encryption keys, extracted game content, or decompiled scripts;
- executing arbitrary scripts shipped in a mod package;
- supporting a game build or engine version without a profile and tests.
