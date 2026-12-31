# Compatibility and support matrix

MOON ANCHOR is a stdlib-only Python framework. Compatibility is intentionally
explicit: only profiles, codecs, formats, and operation families covered by
synthetic fixtures and tests are supported.

## Runtime matrix

| Area | Supported | Notes |
| --- | --- | --- |
| Python | 3.12+ | Core has no third-party runtime dependencies; CI tests Python 3.12 and 3.14 on Linux, Windows, and macOS, including wheel and sdist build/install verification |
| Windows | Yes | Primary desktop target; default state under `%LOCALAPPDATA%\MOON ANCHOR\roots\<digest>`; running-game guard uses Toolhelp32/QueryFullProcessImageNameW |
| Windows executable wrapper | Optional | CI-built one-folder PyInstaller zip from the same stdlib-only package (Python 3.12, pinned PyInstaller); reproducible same-toolchain builds with seeded hash/epoch and deterministic ZIP metadata; bundles pinned `repak` v0.2.3 and licenses plus `QUICKSTART.txt`; smoke-tested without system Python |
| Linux | Yes | Default state under `$XDG_STATE_HOME/moonanchor/roots/<digest>` (or `~/.local/state/...`); running-game guard uses `/proc` plus Wine/Proton cmdline/maps scanning |
| macOS | Yes | Default state under `~/Library/Application Support/MOON ANCHOR/roots/<digest>`; running-game guard uses `libproc` (`proc_listallpids`/`proc_pidpath`) via `ctypes` and fails closed if libproc is unavailable |
| Node.js | 24 (optional) | Only for the browser AP planner build/tests |
| `repak` | Bundled on Windows; optional external binary elsewhere | Required for patch-pak packaging, `bundle`, `install-pak`, and bundle installation; bundled in the Windows standalone archive and discovered beside the executable, otherwise resolved from `--repak`, `MOONANCHOR_REPAK`, or `PATH` |

## Workbench Studio preview

The merged `main` source packages the read-only synthetic Spine preview and its pinned TWICE runtime in wheel, source distribution, and Windows executable builds. Installed-wheel native Windows acceptance passed with synthetic fixtures, playback, PNG export, and clean shutdown. Interactive synthetic acceptance of the exact Windows executable also passed on the tested Windows host (native picker, default browser, playback, PNG export and clean exit). These post-`v1.14.0` source changes are not part of the published `v1.14.0` artifacts. Preview validation does not establish compatibility with game-derived assets or full-game support.

## Record profile and formats

- **Install layout:** `Record/Binaries/Win64/Record-Win64-Shipping.exe` and
  `Record/Content/Paks/Record-WindowsNoEditor.pak` are required for
  auto-detection/profile use. The loose `Record/Content/Script.uep` archive is
  optional: only the explicit script-archive route needs it, and its presence
  does not imply script or bytecode editing support (only opaque
  container-level `mcpk.replace_entry` replacement is supported). Detecting an
  installation does not establish compatibility with the full game; support
  remains limited to the documented demo layout.
- **Asset catalog:** `repak list` output or a strict JSON catalog snapshot;
  asset caches stay outside the game installation.
- **DataTable:** UE4.27 versioned cooked `.uasset` + `.uexp` packages with one
  DataTable export. Unsupported engine versions, unversioned properties,
  compressed packages, or unsupported property/struct shapes are rejected while
  untouched opaque wire data is preserved verbatim.
- **Data asset:** UE4.27 cooked `.uasset` + `.uexp` packages with one
  non-DataTable export using plain tagged property serialization and no
  trailing export bytes (`record.dataasset`). Packages with custom native
  serialization, multiple exports, compression, unversioned properties, or
  DataTable row maps are rejected by this codec.
- **LocRes:** versions 2 and 3.
- **MCPK / `Script.uep`:** container round-trip and opaque payload
  preservation plus typed `mcpk.replace_entry` replacement of one existing
  entry's opaque stored bytes from manifest 1.2.0 verified payloads (see
  [mcpk-script-editing-decision.md](mcpk-script-editing-decision.md)).
  Selection uses unique `(dir_hash, name_hash)` plus required
  `expected_stored_size` and optional `expected_sha256`; optional
  `raw_size` updates metadata; typed edits enforce at most 256 MiB per
  archive, 4,096 directories, and 65,536 file records and reject ambiguous
  duplicate identifiers. Script/bytecode parsing, compilation, and execution
  are not supported, and payload compatibility is unverified. Explicit
  `RecordProfile.asset_source(include_script_archive=True)` or CLI
  `--script-archive` exposes loose `Record/Content/Script.uep` as a
  read-only build target; staged output installs as a loose file with
  backup/restore, and patch paks reject that target. A 2026-12-20 user-local
  live probe confirmed the demo reads the loose file at startup (synthetic
  entry replacement prevented startup; stock restore launched normally),
  while valid payload/script compatibility remains unverified (see
  [acceptance-record.md](acceptance-record.md)).
- **Patch pak:** UE4.27 pak V11 with `../../../` mount point; patch paks are
  installed only as a new `Record/Content/Paks/<mod-id>_P.pak`.
- **Manifests:** formats `1.0.0`, `1.1.0`, and `1.2.0` (`1.2.0` adds
  bounded, hash-pinned `payloads` declarations for opaque raw asset
  replacement; 1-32 payloads, at most 64 MiB each and 128 MiB total, safe
  relative paths confined to the manifest directory).
- **Staged builds:** stage format version 2 (version 1 legacy stages remain
  readable but are rejected by packaging because changed state is unknown).
- **Install records:** state format version 1, always bound to the canonical
  game root.
- **Mod bundles:** `.moonmod` bundle format version 1, profile `record.pc`,
  containing a verified V11 patch pak and validated source provenance.
  Enforced limits (writer and loader): archive at most 256 MiB, pak payload
  at most 128 MiB, `bundle.json` at most 4 MiB, source manifest/content JSON
  at most 64 KiB each, 1-100 source content files, 1-32 manifest 1.2.0 source
  payload files (at most 64 MiB each and 128 MiB total), at most 160 archive
  members, and at most 1 MiB central directory (checked before ZIP parsing).
  Manifest 1.2.0 bundles store source payloads under
  `source/payloads/<path>` and verify them against both bundle metadata and
  manifest pins; payload-free bundle shapes remain readable.
- **Mod catalogs:** static catalog JSON format versions 1 and 2 for profile
  `record.pc`; version 2 adds optional validated `display` metadata (`name`,
  `description`, `author`, `version`, `https://` `homepage`, unique
  `tags`). Deterministic sorted entries, at most 4 MiB / 1000 entries, strict
  schema/duplicate/path validation, and local bundle verification of size,
  checksum, and metadata. Catalogs may be local files or plain
  `https://...json` URLs; relative entry paths in a hosted catalog resolve
  against the catalog URL. Remote bundle downloads are explicit opt-in via
  `catalog download`, `catalog verify --download`, or
  `catalog install --download`; offline defaults remain. `catalog page` writes
  a deterministic, script-free static HTML browser page for local or hosted
  catalogs. Bundles in catalogs must match the verified `.moonmod` format
  above.

## Operation support

See [docs/mod-authors.md](mod-authors.md) for the complete operation contracts,
schemas, and conflict rules. In summary:

- DataTable scalar cells (`Int`, `Float`, `Bool`, `Str`, `Name`, `Enum`,
  `Byte`), FText histories (`none`, `base`, `string_table`, `raw`), native
  structs (`Vector`, `Rotator`, `Quat`, `LinearColor`, `Color`), tagged struct
  field paths, arrays of supported scalar/FText/reference/native/tagged-struct
  elements with replace/insert/remove/move (including `SoftObjectProperty`
  and `ObjectProperty` elements), scalar/FName-backed/soft-object/
  object-reference map entries (`Bool`, `Byte`, `Float`, `Int`, `Str`,
  `Name`, `Enum`, `SoftObject`, `Object`), and row add/remove/rename.
  Package-local object references are range-checked against import/export
  tables; FName and soft-object references resolve only existing package names
  and translate across packages where the element type allows it.
- Property-based data assets: `dataasset.set_property` (codec
  `record.dataasset`) edits nested scalar, FText, native/tagged struct, array,
  soft-object, and object-reference targets by dot/bracket path, including
  existing array elements such as
  `InFieldUse.InFieldEffects[0].NumericValues[0]`. It validates property paths,
  types, index bounds, package-local FName/object references, and per-path
  conflicts; `MapProperty` bodies, nested arrays, and native struct field
  traversal remain unsupported and rejected.
- LocRes `replace_string`, `add_string`, and `remove_string`.
- Raw/opaque asset replacement: `raw.replace_asset` (codec `record.raw`)
  replaces a whole uninterpreted asset bundle from manifest 1.2.0 hash-pinned
  payload files. It requires the exact bundle file set, preserves bytes
  verbatim, conflicts with all other edits on the same target, performs no
  cross-package translation or typed/engine-version validation, and reports
  bundle size changes. Payload files are verified for size and SHA-256 before
  use; manifest `inspect`/`preview` never read payload bytes.
- Multi-file opaque asset packs: `raw.asset_pack` (codec `record.raw`)
  installs a ZIP payload of asset files beneath one target prefix from a
  manifest 1.2.0 hash-pinned payload. Entries must be safe relative paths;
  traversal, absolute paths, links, encryption, duplicate or case-colliding
  names, unsupported compression, and end-record/entry-count/per-file/total
  size bounds are enforced. It can add new asset packages or replace existing
  files, shares the normal staged path collision checks, cannot mix with
  single-target operations on the exact same target, and makes no typed or
  engine-version compatibility claim.
- MCPK container entry replacement: `mcpk.replace_entry` (codec
  `record.mcpk`) replaces one opaque stored entry in the single-file
  `Record/Content/Script.uep` bundle from a manifest 1.2.0 hash-pinned
  payload. It selects a unique `(dir_hash, name_hash)` entry guarded by
  `expected_stored_size` and optional `expected_sha256`, optionally updates
  `raw_size`, preserves untouched payload bytes, rejects duplicate
  identifiers and unsupported shapes, enforces archive/directory/file bounds,
  conflicts with other edits to the same entry and with other codecs on the
  same target, and performs no script parsing, execution, structural, or
  engine-version validation.
- Complex maps (FText, structs, arrays, other opaque shapes), unsupported
  array inner types (maps, nested arrays), and MCPK script/bytecode-level
  editing remain unsupported; unedited opaque bytes are preserved.
  Object-reference arrays and maps are package-local and rejected for
  cross-package copies. See
  [operation-expansion-design.md](operation-expansion-design.md).

## API and format stability

- Adapter contracts use `API_VERSION = 1`; plugins must declare
  `api_version = API_VERSION`. Installed plugins can register through the
  `moonanchor.plugins` entry point group with
  `AdapterRegistry.load_plugin_entry_points`; loading is explicit, sorted,
  validated, and atomic with rollback on failure.
  `discover_plugin_entry_points` and `moonanchor plugins list` expose the same
  validated metadata without loading plugin code, and CLI `build`/`preflight`
  only load plugins when `--plugins` is passed.
- Additive optional capabilities (for example `conflict_key`,
  `conflict_path`, `conflicts_with`, `describe_change`,
  `apply_with_payloads` via `OperationPayloadHandler`, and
  `apply_asset_pack` via `OperationAssetPackHandler`) stay within
  `API_VERSION = 1`; breaking protocol
  changes require a version bump and compatibility tests.
- Public package exports are `moonanchor.__all__`; Record adapter exports are
  `moonanchor.adapters.record.__all__` (see [API.md](../API.md)). Compatibility
  and robustness tests verify that these documented exports resolve and that
  the plugin protocols remain compatible under `API_VERSION = 1`.
- Package releases follow semantic versioning from `1.0.0`. The release
  gates in [docs/releasing.md](releasing.md), including the user-local live
  Record acceptance check and distribution authorization, were completed for
  `1.0.0`. `1.1.0`, `1.2.0`, `1.3.0`, `1.4.0`, `1.5.0`, `1.6.0`,
  `1.7.0`, `1.8.0`, `1.9.0`, `1.10.0`, `1.11.0`, `1.12.0`, and `1.13.0` are
  compatible minor releases
  within
  the same scope and authorization record (`1.5.0` adds FName/soft-object/
  object-reference map and array operations; `1.6.0` adds manifest 1.2.0
  opaque raw whole-asset replacement with hash-pinned payloads; `1.7.0` adds
  the opt-in loose `Script.uep` route and typed `mcpk.replace_entry`
  container-level opaque entry replacement; `1.8.0` adds reproducible
  same-toolchain Windows standalone executable builds with CI verification;
  `1.9.0` adds player distribution with a pinned bundled `repak` in the
  Windows standalone archive and a stable `moonanchor-win64.zip` release
  alias; `1.10.0` adds the guided interactive player menu and optional
  local-only startup splash management; `1.11.0` adds the desktop mod manager
  window and keeps the terminal menu; `1.12.0` adds verified application
  self-updates and backup-preserving in-place mod updates; `1.13.0` adds the
  Mod Creator desktop GUI and editable data asset properties); `1.4.1` and
  `1.7.1` are compatible patch releases with sample plugin
  packaging/documentation and the plugin author compatibility template and
  `1.x` deprecation policy respectively; `1.12.1` is a compatible patch
  release with the dialog button layout fix and beginner website guides.

Package `1.14.0` (release tag `v1.14.0`) was published on 2026-12-28. It includes read-only Doctor diagnostics, Workbench Milestone 2 and Project Management V2, and optional loose script archive detection. The post-release Workbench Studio preview packaging changes on `main` are not part of the published `v1.14.0` artifacts.

### Plugin API stability and beta status

The third-party plugin API is in **community beta**: usable against the
documented contracts, but without a plugin index, signing, sandboxing, or
compatibility guarantees beyond `API_VERSION = 1`.

Stable under `API_VERSION = 1` for the `1.x` series:

- Required adapter attributes and methods, `api_version = API_VERSION` checks
  (the value must be an integer; booleans and floats are rejected), identifier
  validation, duplicate rejection, and registration in `AdapterRegistry` for
  profiles, codecs, and operation handlers.
- The `moonanchor.plugins` entry point group (exposed as
  `PLUGIN_ENTRY_POINT_GROUP`), the `register(registry)` target signature,
  explicit sorted loading through `AdapterRegistry.load_plugin_entry_points`
  or CLI `--plugins`, and atomic rollback when discovery, loading, or
  registration fails.
- Metadata-only discovery through `discover_plugin_entry_points` and
  `moonanchor plugins list [--group <group>] [--json]`, including the
  `PluginEntryPoint` fields (`name`, `group`, `value`,
  `distribution_name`, `distribution_version`) and the JSON top-level keys.
- Documented public exports in `moonanchor.__all__`; additive optional
  capabilities such as `conflict_key`, `conflict_path`, `conflicts_with`,
  `describe_change`, and `apply_with_payloads` remain optional.

Within `1.x`, plugin-facing changes are additive or fix incorrect behavior;
breaking changes to these contracts require a new `API_VERSION` and a
documented migration. Deprecated plugin-facing API or behavior is announced
in `CHANGELOG.md` and the author guides, remains supported for at least one
subsequent minor release, and is removed only with a new `API_VERSION` and
migration guidance; optional capabilities never become required within
`API_VERSION = 1`. Plugin packages should declare a bounded dependency
such as `moonanchor>=1.4.0,<2` and run their compatibility tests against each
minor release using the copyable
[`examples/sample-plugin/tests/test_plugin_compatibility.py`](../examples/sample-plugin/tests/test_plugin_compatibility.py)
template. The template pins the adapter API version it was written against,
canaries the registry's rejection of mismatched versions, and verifies
installed entry point registration when the plugin distribution is installed.
The repository compatibility suite covers public protocols and exports,
registration and metadata validation, atomic rollback, every optional
capability combination, installed distribution metadata, and an end-to-end CLI
`build --plugins` run against installed plugin metadata. Not yet provided: a
plugin index or marketplace, automatic loading without opt-in, code signing or
verification, process sandboxing, or PyPI publishing; the installable sample
plugin in `examples/sample-plugin` is a reference package, not a published
distribution.

## Known limitations

- The Fate/EXTRA Record full release (scheduled for 2027-01-28) is not yet
  validated; support covers the documented demo layout only until
  full-release validation completes (see [ROADMAP.md](../ROADMAP.md)).
- Live in-game load/override confirmation for the Record demo remains a
  user-local opt-in acceptance step and is not automated; the `1.0.0`
  title-flow DataTable override check and the 2026-12-20 loose `Script.uep`
  probe are recorded in [docs/acceptance-record.md](acceptance-record.md).
- Public release publishing remains gated by the repository variable
  `RELEASE_AUTHORIZED=true` and the protected `release` environment; the
  `1.0.0` authorization status is recorded in [SCOPE.md](../SCOPE.md).
- Running-game detection is best-effort for processes the user can inspect
  and fails closed on unsupported platforms or enumeration failures.
- `raw.replace_asset` treats replacement bytes as opaque: the framework
  verifies declared payload size/SHA-256 pins, exact bundle file-set matching,
  and byte-exact round trips, but does not validate UE asset structure, import/
  export tables, engine version, or cross-package compatibility. Authors are
  responsible for supplying bytes that match the target game build.
- `raw.asset_pack` treats pack contents as opaque: the framework verifies the
  payload pin, ZIP structure, entry bounds, and safe staged paths, but does not
  validate UE asset structure, package contents, engine version, or in-game
  compatibility. Authors are responsible for supplying assets that match the
  target game build.
- `mcpk.replace_entry` treats stored MCPK payloads as opaque: the framework
  verifies container structure, typed bounds, unique selection, optional
  stored-size/SHA-256 stale guards, and payload pins, preserves untouched
  entries, and never parses or executes script payloads, but does not validate
  compression, encryption, script syntax, bytecode, `raw_size` semantics, or
  engine/script compatibility. A user-local live probe confirmed loose
  `Script.uep` is read at startup and that synthetic entry replacement can
  prevent startup; valid payload/script compatibility remains unverified (see
  [acceptance-record.md](acceptance-record.md)).
- Catalog UX is implemented (`catalog list`/`show`/`page`/`download`/
  `install`, `catalog verify --skip-remote` or `--download`, hosted `https://`
  catalog URLs, v2 display metadata, explicit opt-in verified downloads, and
  generated script-free static catalog browser pages), with a GitHub
  Pages-compatible layout documented in
  [docs/catalog-hosting.md](catalog-hosting.md). Remote fetches are never
  automatic (they require an `https://` catalog URL or `--download`), use
  stdlib HTTPS/TLS verification, and write downloads only to caller-selected
  paths without overwriting. The generated page loads no remote resources
  and contains no executable content.
- The optional Windows executable wrapper is a CI-built archive only; the
  Python package wheel is the primary supported runtime. `build_windows_exe.py`
  runs PyInstaller with a fixed `PYTHONHASHSEED` and `SOURCE_DATE_EPOCH` and
  writes sorted, fixed-metadata ZIP entries, so repeated builds from the same
  source tree with the same pinned PyInstaller and CPython toolchain are
  byte-identical (`--verify-reproducible` enforces this in CI). Rebuilds with
  different bootloader/CPython binaries or toolchains may still differ.
