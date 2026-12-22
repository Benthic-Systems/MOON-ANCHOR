# Security rules

MOON ANCHOR is local-first and declarative. Its trust boundaries are designed
so inspecting or building a mod never requires running untrusted code or
modifying a game installation.

## Trust boundaries

- Third-party plugin entry points are installed code, not mod content. The
  core never loads `moonanchor.plugins` entry points automatically.
  `discover_plugin_entry_points` / `moonanchor plugins list` only read and
  validate entry point metadata; they never import plugin modules or call
  `EntryPoint.load()`. Loading requires an explicit
  `AdapterRegistry.load_plugin_entry_points` call or the explicit CLI
  `--plugins` flag on `build`/`preflight`. Entry point groups, names, and
  duplicates are validated before any load, each target must be a callable
  `register(registry)`, every adapter still passes `AdapterRegistry`
  `api_version`/identifier/method validation, and any failure rolls back all
  adapters registered by that call. Installing a plugin package is subject to
  normal Python packaging trust (its build backend and installer run as code);
  the framework does not sign, sandbox, or audit third-party plugins, and
  `plugins list` gives metadata-only visibility before any explicit load.
- The loose `Record/Content/Script.uep` file is not exposed as a build target
  by default. Explicit `--script-archive` / `include_script_archive=True`
  opt-in wraps the catalog source in `ScriptArchiveAssetSource`, which
  rejects links/junctions and non-regular files, caps reads at 256 MiB, and
  returns bytes as opaque data. Staged script-archive output uses the generic
  loose-file installer (dry-run by default, backup/restore, game-closed
  apply); Record patch-pak packaging rejects that target rather than relying
  on unverified engine pak-override behavior.
- Typed MCPK edits (`mcpk.replace_entry`, codec `record.mcpk`) are bounded
  to the single-file `Record/Content/Script.uep` target and operate only on
  opaque stored entry bytes from manifest-verified payloads; script payloads
  are never parsed, decompiled, compiled, rendered, or executed. The handler
  enforces 256 MiB archive, 4,096 directory, and 65,536 file-record limits,
  rejects ambiguous duplicate identifiers, unsupported bundle shapes, malformed
  offsets/tables, and over-limit payloads, and requires the selected entry's
  stored size plus optional stored-payload SHA-256 to match before mutation.
  Each entry uses conflict location `mcpk entry <dir_hash>:<name_hash>`;
  edits never merge conflicts, and `record.mcpk` cannot mix with `record.raw`
  or other codecs on one target. No script syntax, `raw_size` semantics,
  engine version, or live in-game compatibility is validated; callers must
  treat the container and its payloads as untrusted.
- Mod manifests and content are untrusted JSON. Parsing bounds file sizes,
  rejects duplicate keys, unsafe paths, links, reserved names, and unsupported
  schema fields.
- Mod operations are data, not programs. Validation, inspection, preview, and
  build interpret known operation handlers only; mod packages never contain
  scripts or executables that the framework runs. Manifest format `1.2.0`
  declares opaque raw-replacement payloads with bounded counts (1-32), safe
  manifest-relative paths, lowercase SHA-256 digests, per-file (64 MiB) and
  total (128 MiB) size caps, and no collision with `content` paths.
  Manifest validation, `inspect`, and preview parse payload metadata only and
  never read payload bytes. Build and preflight resolve payload paths inside
  the manifest directory, reject linked/junction components and manifest
  self-references, open bounded regular files, and require exact size and
  SHA-256 matches before passing a read-only mapping to payload-aware handlers
  (`apply_with_payloads` and `apply_asset_pack`). Payload bytes are opaque
  data: never executed, parsed, or rendered. `raw.replace_asset` requires the exact target bundle
  file set, preserves bytes verbatim, and shares the whole-target conflict
  location; typed/other codec operations on the same target are rejected. Raw
  replacement deliberately skips typed structural and engine-version
  validation, so authors and reviewers must treat replacement bytes as
  untrusted and compatibility is unverified. `raw.asset_pack` additionally
  preflights the ZIP end record before parsing, bounds entries (4,096),
  per-entry (64 MiB), and total (256 MiB) uncompressed bytes, rejects unsafe or
  absolute paths, traversal, links, encryption, duplicate or case-colliding
  names, and unsupported compression, and validates every staged output path;
  it never parses or executes contained assets. `mcpk.replace_entry` similarly
  treats stored script entries as opaque bytes and never parses or executes
  them; it verifies only MCPK container structure, typed bounds, selection
  guards, and payload pins, not script format, compression/encryption, or
  game compatibility. `.moonmod` bundles are untrusted
  archives: end records are preflighted to bound member counts and
  central-directory size before ZIP parsing, metadata schema, archive member
  set, duplicate/extra/missing entries, paths, sizes, checksums,
  manifest/content consistency, and profile/pak metadata are validated,
  manifest 1.2.0 source payloads are verified against both bundle metadata and
  manifest pins, archive members are never extracted to caller-controlled
  paths, and the contained pak is re-verified with `repak` before the normal
  no-overwrite installer payload is created. Static mod catalogs (format versions 1 and 2)
  are also untrusted JSON: parsing bounds file size, rejects duplicate
  keys/unknown fields/unsafe paths, and validates optional display metadata
  (lengths, control characters, https-only homepage, unique tags); terminal
  output sanitizes display text. Verification checks local bundle sizes,
  checksums, and metadata without granting trust or using the network by
  default; remote entries fail verification unless `--skip-remote` is
  explicit or `--download` opts in to fetching them. A catalog argument may
  be a plain `https://...json` URL or `--download` may be passed for
  remote entries; network access is never automatic. Catalog and bundle
  downloads require HTTPS (default TLS verification, HTTPS-only redirects, no
  credentials or fragments, URL length and control-character limits), cap
  catalog JSON at 4 MiB and bundle downloads at the catalog entry's positive
  expected size (at most 256 MiB), reject unsupported Content-Encoding, check
  Content-Length, enforce exact size and SHA-256, validate the full bundle
  structure and metadata against the entry before publishing, and never
  overwrite existing files. `catalog install` verifies the selected local
  entry or downloads a remote entry to a temporary directory when
  `--download` is explicit, then reuses the pinned bundle installer;
  `install <bundle> --sha256` and `catalog install` pin expected bundle
  archive hashes before installation. Generated catalog pages
  (`catalog page`) are treated as static untrusted HTML output: rendering
  deterministically escapes every catalog field (display metadata, URLs,
  ids, checksums), emits no scripts, tracking, external resources, or local
  filesystem paths, adds a restrictive Content-Security-Policy meta tag, and
  writes only to a new caller-selected path without following links or
  overwriting existing files. Generating a page from an `https://` catalog URL
  reads only the bounded catalog JSON and never downloads bundles.
- Map operations interpret self-contained scalar key/value bodies
  (`Bool`, `Byte`, `Float`, `Int`, `Str`), FName-backed types
  (`Name`, `Enum`, `SoftObject`), and package-local `ObjectProperty` indices
  with import/export-table range checks. FName and soft-object references
  resolve only in the package's existing name map; the codec never adds names.
  Untouched map entry wire bytes stay verbatim, cross-package copies reject
  package-local object references, missing destination names fail closed, and
  FText/struct/array/complex map types remain opaque and rejected; unedited
  opaque bytes are preserved verbatim.
- Property-based data asset edits (`dataasset.set_property`) parse only
  single-export UE4.27 tagged property lists and reject custom/trailing export
  layouts. Paths are bounded to 64 dot/bracket steps with canonical field and
  nonnegative index validation; missing or ambiguous properties, out-of-range
  array indexes, wrong property types, map/nested-array bodies, out-of-range
  package-local object references, unknown FName references, and non-finite
  or non-float32 values fail closed. Untouched property wire bytes are
  preserved, the codec never adds name-table entries, and the handler shares
  no codec or conflict location with DataTable or raw operations.
- Game assets and external tools are untrusted inputs. Adapters validate
  paths, check regular files, bound collection/string sizes, reject unsafe
  links or escapes, and verify hashes before trusting decoded data or packaged
  snapshots.
- The game installation is write-protected unless the user explicitly asks
  for an apply step after a dry-run plan.

## Prohibited repository content

Never commit:

- encryption, decryption, or signing keys;
- extracted game assets or decompiled game scripts;
- private installation paths, catalogs, or user-specific configuration;
- build caches, installed state directories, or packaged game-derived paks.

Keep local caches and build artifacts in gitignored paths outside the game
install. Automated tests use synthetic fixtures and stand-in directories only.

## Installation safety

`install`, `install-pak`, `catalog install`, and `uninstall` are dry-run
by default. `install` accepts a staged build directory or a validated
`.moonmod` bundle; bundle loading verifies archive structure, hashes, and
manifest/content consistency, and bundle installation re-verifies the
contained pak with `repak`. `catalog install` reuses that flow for a
verified local catalog entry or an explicitly downloaded remote entry; it
never downloads unless `--download` is passed. Mutating
operations require `--apply`, serialize through a state-directory lock, create
records without overwriting, snapshot immutable inputs, verify hashes, roll
back on failure, and keep backup blobs in a state directory outside the game
root. State defaults to a per-user directory scoped to the detected game root
and outside it (`MOONANCHOR_STATE_DIR` overrides it), `--game-root`
auto-detects the Record root from `MOONANCHOR_RECORD_DIR` or Steam library
metadata, and `repak` is resolved from `--repak`, `MOONANCHOR_REPAK`,
the bundled executable beside the Windows standalone `moonanchor.exe`, or
`PATH`. Applying changes refuses while a visible process runs from the game
root (Windows Toolhelp32; Linux `/proc` including Wine/Proton cmdline/maps;
macOS `libproc` executable paths via `ctypes`; unsupported platforms and
enumeration failures fail closed). Patch paks are
installed only as a new `Record/Content/Paks/<mod-id>_P.pak` and never replace
existing files. `list` is read-only and summarizes validated install records;
`status` additionally verifies installed files and backup blobs.

The optional Windows standalone executable is built in CI from the same
stdlib-only package with a pinned PyInstaller build dependency; it is not a
separate runtime or code path. The build seeds PyInstaller's
`PYTHONHASHSEED` and `SOURCE_DATE_EPOCH` and uses deterministic ZIP metadata,
and CI checks that repeated same-toolchain builds are byte-identical. Release
archives also bundle `repak` v0.2.3: the build fetches the upstream release zip
with `tools/fetch_repak.py`, verifies its pinned size and SHA-256 before
extracting only `repak.exe`, the Apache/MIT licenses, and readme, and smoke
tests require it. Verify the published archive's SHA-256 before running it;
explicit `--repak` or `MOONANCHOR_REPAK` still overrides the bundled tool, and
source/wheel installs keep `repak` external.

Live checks against a real game install are explicit user-local opt-in steps:
show the exact change, obtain approval, close the game before applying, verify
the change in game, then uninstall and confirm restoration.

## Robustness checks

Deterministic mutation/fuzz tests exercise DataTable, LocRes, MCPK, manifest
containers, and `.moonmod` archive loading; malformed inputs must fail with the
documented domain errors rather than unexpected exceptions. Installer tests
cover per-game-root state isolation, symlink/link/overlap/collision rejection,
state-lock serialization, no-overwrite publication, verification, rollback,
and byte-exact uninstall. CI runs the Python suite and wheel build/install
verification on Linux, Windows, and macOS with Python 3.12 and 3.14.

## Reporting

Report suspected vulnerabilities privately as described in
[SECURITY.md](../SECURITY.md). Do not include personal keys, extracted assets,
or private game files in public reports.
