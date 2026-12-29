# MOON ANCHOR

MOON ANCHOR is a local-first, declarative content modding framework for
Fate/EXTRA Record and compatible Unreal Engine 4 titles. Mods are JSON
descriptions of changes with optional size- and hash-pinned opaque payload files
for whole-asset replacement or single-entry MCPK container replacement; they are
never code or installers. The framework
validates, builds, and installs them safely, and never executes mod content.

## What's included

- **`moonanchor` package** (Python stdlib only) with a unified CLI
- Manifest validator, importer, and terminal preview
- Record profile adapters for DataTable, `.locres`, and `Script.uep` (MCPK)
- Deterministic build pipeline with staged artifacts and verification,
  including opaque whole-asset raw replacement and strict typed MCPK entry
  replacement from manifest 1.2.0 payloads
- Resolved per-operation diagnostics and no-staging `preflight`
- Versioned adapter/plugin API with explicit atomic entry-point loading,
  metadata-only `plugins list` discovery, and opt-in `--plugins` CLI loading
- Desktop mod manager window (`gui`; opens when `moonanchor.exe` is
  double-clicked) and terminal guided menu (`menu`): install `.moonmod`
  bundles, remove mods, check setup, open the AP Planner, and manage an
  optional local startup splash patch
- Verified updates: automatic (opt-out) application update checks on startup
  with one-click download, SHA-256 verification, and safe restart; in-place mod
  updates from a newer `.moonmod` file or an optional static catalog URL with
  original-file backups preserved and rollback on failure
- Dry-run-first transactional installer with backup and byte-exact restore
- Verified Record patch-pak packaging and installation via optional `repak`
- Portable `.moonmod` bundles and static mod catalogs with offline discovery,
  hosted catalog URLs, explicit opt-in verified downloads, and generated
  static catalog browser pages
- Offline browser AP card planner with bundled demo data

## Status

Latest stable (`v1.14.0`, published 2026-12-28). Current `main` contains post-release Workbench Studio preview packaging changes; these are merged source and are not part of the published `v1.14.0` artifacts. Studio packaging is pending a separately versioned, gated release.
The user-local live Record acceptance checks passed: the
title-flow DataTable patch-pak override and the loose `Script.uep` startup
probe (see [docs/acceptance-record.md](docs/acceptance-record.md)). Valid
`Script.uep` payload/script compatibility remains unverified. Distribution
authorization status is recorded in [SCOPE.md](SCOPE.md). Current priorities
and optional future work are tracked in [ROADMAP.md](ROADMAP.md); the
self-owned Unreal sample lives in
[examples/unreal-sample](examples/unreal-sample).

## Requirements

- Python 3.12 or newer (no third-party packages required)
- Node.js for the AP planner tests/build (optional)
- `repak` for patch-pak packaging and installation (bundled in the Windows
  standalone archive; optional for wheel/source installs)

## Install

### Windows players (no Python required)

Download
[`moonanchor-win64.zip`](https://github.com/Benthic-Systems/MOON-ANCHOR/releases/latest/download/moonanchor-win64.zip)
from the [latest release](https://github.com/Benthic-Systems/MOON-ANCHOR/releases/latest)
(or the versioned `moonanchor-<version>-win64.zip`), verify it against
`SHA256SUMS-windows-exe`, unzip it, and double-click `moonanchor.exe`.

The archive requires supported Windows 10 or 11 x64 and the Microsoft
Visual C++ v14 x64 Redistributable version 14.44.35211.0 or newer. Obtain it
directly from [Microsoft's supported downloads](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
if needed. The archive does not include or install the redistributable.

The archive includes the pinned `repak.exe` tool with its licenses and
`QUICKSTART.txt`. The [project site](https://benthic-systems.github.io/MOON-ANCHOR/)
also links the AP Planner, which runs directly in a browser with no
installation.

Double-clicking `moonanchor.exe` opens the desktop mod manager window
(`moonanchor.exe gui` does the same from a terminal). It shows installed
mods and backups, installs `.moonmod` mod files, removes mods with backup
restore, checks game setup, and opens the AP Planner in your browser only when
you choose it. Every install or removal shows a reviewable plan first and asks
for confirmation; game files change only after you confirm with the game
closed. When a locally built optional splash patch is present, the window also
offers to install or remove the MOON ANCHOR startup splash. The splash patch
is a local-only extra: the framework does not bundle or distribute it, and no
game files are changed automatically. `moonanchor.exe menu` (or
`python -B -m moonanchor menu`) opens the terminal menu with the same
operations.

Choose **Mod Creator...** in the manager window (or run
`moonanchor.exe creator` / `python -B -m moonanchor creator`) to edit
supported parameters in local DataTable, DataAsset, and `.locres` files and
export a `.moonmod` bundle without hand-writing JSON. The creator saves
versioned `.moonproject` files, searches local assets with the Asset Browser,
keeps multi-asset edits together, and supports asset-level undo/redo,
hash-verified relinking, stale edit review, local crash recovery, a project
health summary, and reusable presets. Editing and exporting stay separate from
installation and never change game files. See
[Workbench projects and the Asset Browser](docs/workbench-projects.md) and the
[Mod Creator walkthrough](docs/mod-authors.md#mod-creator-desktop-walkthrough).

Updates can be managed from the **Updates...** button in the window: check for
an application update, toggle the startup check (on by default for the desktop
window; no game files are changed without confirmation), and optionally save a
static mod catalog https URL for mod update checks. To update an installed mod from a
downloaded file, select it and choose **Update selected...**. Application
updates are downloaded from GitHub Releases, checked against
`SHA256SUMS-windows-exe`, extracted safely, and installed on restart with a
detached helper; mod updates keep the original game-file backups so uninstall
still restores the stock files.

From the extracted folder, you can also run individual commands in PowerShell:

```powershell
.\moonanchor.exe --help
.\moonanchor.exe validate path\to\manifest.json
.\moonanchor.exe install path\to\mod
.\moonanchor.exe install path\to\mod --apply
.\moonanchor.exe update-mod path\to\newer.moonmod --apply
.\moonanchor.exe uninstall <mod-id> --apply
.\moonanchor.exe doctor
.\moonanchor.exe self-update --check
```

Review the dry-run plan before passing `--apply`, and close Fate/EXTRA Record
before applying or uninstalling. Backups and install records stay in your
per-user state directory, and uninstall restores the original files.

New to modding? The project site has beginner guides:
[Install mods](https://benthic-systems.github.io/MOON-ANCHOR/guides/install-mods.html)
and
[Make your first mod](https://benthic-systems.github.io/MOON-ANCHOR/guides/make-mods.html).

### Python package (wheel or source)

Release builds produce a stdlib-only wheel that exposes the `moonanchor`
console script. To install a GitHub Release, download the wheel and
`SHA256SUMS`, verify the hash (see [docs/releasing.md](docs/releasing.md)),
and install it into a virtual environment:

```powershell
python -m venv moonanchor-env
.\moonanchor-env\Scripts\python -m pip install .\moonanchor-1.14.0-py3-none-any.whl
.\moonanchor-env\Scripts\moonanchor --version
```

From a source checkout, install the same command with `python -m pip install .`,
or run it directly with `python -B -m moonanchor`. Release gates and the
tagging procedure are documented in [docs/releasing.md](docs/releasing.md).

### Check your setup

Run the read-only doctor before building or installing:

```powershell
python -B -m moonanchor doctor
```

It reports the detected game root and required files, the optional
`Script.uep`, asset catalog and cache access, `repak` and Python
availability, local state, and whether the game is running. It never changes
game files, installs dependencies, cleans the cache, or makes network
requests, and it prints only whether the pak encryption key is configured -
never the key. The summary is one of ready, degraded, not-ready, or
undetermined; the exit status is `1` for not-ready or undetermined and `0`
for ready or degraded.
An identified running game makes readiness not-ready and returns exit status
`1`.

Use `--game-root`, `--state-dir`, and `--repak` to point it at explicit
locations. Detecting an installation does not verify compatibility with the
full game release; support remains limited to the documented demo layout.
The repak probe runs an external program you configure: MOON ANCHOR isolates
it in a private Windows Job Object with kill-on-close (or its own POSIX
process group), bounds each output stream to 4 KiB, passes only an explicit
allowlist of non-secret environment variables, and verifies whole-tree
termination via `JOBOBJECT_BASIC_ACCOUNTING_INFORMATION` (winnt.h field
order: `ActiveProcesses` at offset 40, `TotalTerminatedProcesses` at offset
44; 48 bytes total) and retained native handles plus independent stdout/stderr
pipe-close verification and reader-thread completion. On POSIX the child is
confirmed to lead its own session/process group, the group is signaled only
after verifying group leadership, the root is reaped, and group membership is
inspected independently (Linux /proc stat pgrp; macOS killpg 0) before any
success is reported. An unavailable inspection, surviving member or failed
group signal never proves termination. Containment boundary: descendants that
deliberately call setsid() or setpgid() leave the original process group and
cannot be reached by group termination. It reports an unverified limitation
rather than claiming success if containment or cleanup cannot be established.

<a name="quick-start"></a>

## Getting started

Validate, inspect, and preview the lantern sample:

```powershell
python -B validate.py examples/lantern/manifest.json
python -B importer.py examples/lantern/manifest.json
python -B preview.py examples/lantern/manifest.json
```

The same operations are available through the package CLI:

```powershell
python -B -m moonanchor validate examples/lantern/manifest.json
python -B -m moonanchor inspect examples/lantern/manifest.json
python -B -m moonanchor preview examples/lantern/manifest.json
```

Installed packages provide the same commands as `moonanchor <command>`.

Run the test suite:

```powershell
python -B -m unittest discover -s tests
```

Successful validation reports the format version and the number of content
files checked. The importer prints JSON to standard output. The preview shows
the mod ID, format version, content count, and each title, source path, and
description in manifest order, escaping control characters and non-ASCII text.

For Python callers, `moonanchor.importer.load_mod(manifest)` returns a
`LoadedMod` with a format version, ID, and a tuple of `ContentRecord` values.

## Manifest format

Version `1.0.0` manifests have three fields:

| Field | Requirements |
| --- | --- |
| `format_version` | The string `1.0.0` |
| `id` | A lowercase slug starting with a letter |
| `content` | 1 to 100 relative JSON paths |

Content files contain only nonempty `title` and `description` strings, each up
to 2,000 characters. JSON files are limited to 64 KiB. The validator rejects
unsafe paths, links, reserved Windows names, duplicate keys, and unsupported
versions.

Version `1.1.0` is backward compatible and adds an `operations` array of
declarative `ModOperation` entries. Version `1.2.0` adds a `payloads` array
of 1-32 bounded, hash-pinned opaque source payload declarations (safe
manifest-relative paths, lowercase SHA-256, up to 64 MiB each and 128 MiB
total) used by `raw.replace_asset`, `raw.asset_pack`, and
`mcpk.replace_entry`; build and
preflight verify each payload file before use. Built-in operations are provided:

- `datatable.set_cell` - typed scalar DataTable cell edits
- `datatable.set_text` - FText cell replacement by history fields
- `datatable.set_struct` - native `Vector`/`Rotator`/`Quat`/`LinearColor`/`Color`
  struct cells
- `datatable.set_struct_field` - scalar, FText, native-struct, or array fields
  inside tagged structs by field path
- `datatable.set_array` - scalar, FName/reference, FText, native-struct, or
  tagged-struct array cell replacement (including soft-object and object
  reference elements)
- `datatable.insert_array_element` / `datatable.remove_array_element` /
  `datatable.move_array_element` - array element lifecycle edits
- `datatable.set_map_entry` / `datatable.remove_map_entry` - scalar,
  FName-backed, soft-object, and object-reference `MapProperty` entry edits
  (Bool, Byte, Float, Int, Str, Name, Enum, SoftObject, Object)
- `datatable.add_row` / `datatable.remove_row` / `datatable.rename_row` -
  DataTable row lifecycle operations with prototype cloning
- `dataasset.set_property` - nested property and array-element edits in
  property-based UE4.27 data assets (no DataTable rows) by dot/bracket path,
  with strict type, path, bounds, and conflict validation
- `locres.replace_string` / `locres.add_string` / `locres.remove_string` -
  localized string replacement, insertion, and removal by namespace and key
- `raw.replace_asset` - whole uninterpreted asset bundle replacement from
  manifest 1.2.0 verified payload files (exact bundle file set, no typed
  structural/engine validation, whole-target conflicts)
- `raw.asset_pack` - multi-file opaque asset pack from one manifest 1.2.0
  verified ZIP payload, staged beneath a target prefix (new or replaced files,
  strict archive/path/size bounds, no typed structural/engine validation)
- `mcpk.replace_entry` - replace one opaque stored entry inside the
  `Record/Content/Script.uep` MCPK container by unique
  `(dir_hash, name_hash)` selection with required stored-size and optional
  SHA-256 stale-selection guards, optional `raw_size`, strict container
  bounds, and no script parsing or execution


Operations targeting the same logical cell, struct field, property path,
map entry, row lifecycle location, localization key, or raw asset bundle are
rejected before either is applied; different cells, struct fields, property
paths, map entries, or keys on one target can be edited together, and raw or
MCPK replacement cannot share a target with typed operations. See [docs/mod-authors.md](docs/mod-authors.md)
for the operation reference and conflict rules.

```powershell
python -B -m moonanchor validate examples/datatable-patch/manifest.json
python -B -m moonanchor validate examples/locres-patch/manifest.json
```

## Build, preflight, install, and package

Builds read pristine assets through the Record profile environment:

| Variable | Purpose |
| --- | --- |
| `MOONANCHOR_RECORD_DIR` | Game/profile root |
| `MOONANCHOR_RECORD_CACHE` | Local asset cache |
| `MOONANCHOR_RECORD_CATALOG` | Catalog or metadata snapshot |
| `MOONANCHOR_RECORD_PAK_KEY` | Pak key (optional) |
| `MOONANCHOR_REPAK` | `repak` executable (optional) |

The pipeline verifies each codec's no-op round trip, verifies declared
manifest 1.2.0 payload files against their size and SHA-256 pins, applies
operations to an isolated copy, checks the re-decoded structure, and stages
deterministic output plus `build.json` and `build-report.txt`. The report
lists each operation as `[changed]` or `[unchanged]` with its resolved edit.
For `raw.replace_asset`, the report shows bundle file names and old/new byte
sizes; replacement bytes are preserved verbatim but not structurally validated.
For `raw.asset_pack`, the report shows the staged file count and total bytes.
For `mcpk.replace_entry`, the report shows the entry hashes, affected entry
count (always one), old/new stored sizes, whether `raw_size` changed, and the
archive byte-size change; script or engine compatibility is not claimed.

Use `preflight` to run the same checks and print resolved changes and target
states without writing build or stage artifacts (reading uncached assets may
still populate the configured or default `.cache/record` cache):

```powershell
python -B -m moonanchor preflight path\to\manifest.json
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod
```

By default the Record asset source exposes only catalogued pak assets and never
the loose `Record/Content/Script.uep` file. Pass `--script-archive` to
`build` or `preflight` (or call
`profile.asset_source(include_script_archive=True)`) to explicitly expose
`Record/Content/Script.uep` as a read-only single-file build target when the
loose file exists (ordinary asset workflows do not need it); reads are
bounded regular-file reads that reject links, junctions, and files over 256
MiB. Staged script-archive output is installed as a loose file through the
normal `install <stage> --apply` path with backup and restore; patch-pak
packaging rejects that target because pak override of the loose archive is not
relied on.

Installation and uninstallation are dry-run by default and keep backups and
install records in a state directory outside the game root. Mutating operations
serialize on a lock file in that state directory; read-only planning and
verification use shared locks. Pass `--apply` only after reviewing the plan,
with the game closed.

`--game-root` defaults to `MOONANCHOR_RECORD_DIR` or the automatically
detected Steam installation; `--state-dir` defaults to a per-user directory
scoped to that game root (`MOONANCHOR_STATE_DIR` overrides it); `--repak`
defaults to `MOONANCHOR_REPAK`, the `repak.exe` bundled beside the Windows
standalone executable, or the `repak` on `PATH`:

| Variable | Purpose |
| --- | --- |
| `MOONANCHOR_STATE_DIR` | Override the default per-user install-state directory |
| `MOONANCHOR_SPLASH_PATCH` | Override the optional local splash patch pak used by the player interfaces |
| `MOONANCHOR_RECORD_DIR` | Explicit Record game root (also used by builds) |
| `MOONANCHOR_REPAK` | Override the `repak` executable (including bundled repak) |

```powershell
python -B -m moonanchor gui
python -B -m moonanchor creator
python -B -m moonanchor menu
python -B -m moonanchor install stage\my-mod
python -B -m moonanchor install stage\my-mod --apply
python -B -m moonanchor update-mod dist\my-mod.moonmod --apply
python -B -m moonanchor self-update --check
python -B -m moonanchor list
python -B -m moonanchor status
python -B -m moonanchor verify-install <mod-id>
python -B -m moonanchor uninstall <mod-id> --apply
```

`list` shows installed mods, file sizes, and backup counts/sizes; `status`
(or `status <mod-id>`) verifies installed files and backup blobs. Applying an
install or uninstall refuses to proceed while a visible process is running
from the game root (Windows, Linux, and macOS; unsupported platforms and enumeration failures fail closed).
Pass `--game-root`, `--state-dir`, or `--repak` to override the detected
defaults.

A staged build can be packaged into a verified Record patch pak:

```powershell
python -B -m moonanchor package stage\my-mod --output dist\my-mod.pak
```

Packaging includes only changed staged targets under `Record/`, rejects
`Record/Content/Paks/` replacements and the loose
`Record/Content/Script.uep` target (install staged script-archive output as a
loose file), packs as UE4.27 V11 with a `../../../` mount point, and verifies
version, mount point, entry count, and exact path/SHA-256 set before
publishing. The output must be a new `.pak` path.

A packaged patch pak can also be installed, verified, and uninstalled through
the same transactional installer:

```powershell
python -B -m moonanchor install-pak dist\my-mod.pak --mod-id my-mod
python -B -m moonanchor install-pak dist\my-mod.pak --mod-id my-mod --apply
python -B -m moonanchor verify-install my-mod
python -B -m moonanchor uninstall my-mod --apply
```

`--mod-id` defaults to the `.pak` file stem, stripping a conventional trailing
`_P`. Uninstall removes the patch pak byte-exactly. For a live override check,
run `install-pak --apply` against a user-controlled game install with the game
closed, launch the game, confirm the edited value, then run `uninstall --apply`.

### Mod bundles

Mod authors can package a staged build together with its validated source
manifest and content into a deterministic, checksummed `.moonmod` bundle:

```powershell
python -B -m moonanchor bundle stage\my-mod --manifest path\to\manifest.json --output dist\my-mod.moonmod
```

A bundle is a stored ZIP archive containing `bundle.json`, the verified patch
pak at `payload/<mod-id>.pak`, the source manifest, and its validated content
files. Loading validates archive members, duplicate/extra/missing entries,
paths, sizes, checksums, manifest/content consistency, and supported
profile/pak metadata; members are never extracted to caller paths. Installing
a bundle re-verifies its pak with `repak` before the normal dry-run/apply
installer flow:

```powershell
python -B -m moonanchor install dist\my-mod.moonmod
python -B -m moonanchor install dist\my-mod.moonmod --apply
```

`moonanchor install` accepts either a staged build directory or a bundle file.
Pass `--sha256 <digest>` to pin a downloaded bundle's archive hash. Multiple
mods installed together keep separate patch paks under
`Record/Content/Paks/<mod-id>_P.pak`; overlapping target files are rejected by
the installer conflict checks. Uninstall each mod independently with
`moonanchor uninstall <mod-id> --apply`.

### Static mod catalogs

Build, inspect, verify, and install from deterministic catalog metadata for
`.moonmod` bundles:

```powershell
python -B -m moonanchor catalog build dist\bundles\*.moonmod --output dist\catalog.json
python -B -m moonanchor catalog build dist\bundles\*.moonmod --output dist\catalog.json --metadata dist\catalog-metadata.json
python -B -m moonanchor catalog list dist\catalog.json
python -B -m moonanchor catalog show dist\catalog.json my-mod
python -B -m moonanchor catalog verify dist\catalog.json
python -B -m moonanchor catalog install dist\catalog.json my-mod
python -B -m moonanchor catalog install dist\catalog.json my-mod --apply
python -B -m moonanchor catalog page dist\catalog.json --output dist\index.html

# Hosted catalog (explicit network use)
python -B -m moonanchor catalog list https://example.test/mods/catalog.json
python -B -m moonanchor catalog show https://example.test/mods/catalog.json my-mod
python -B -m moonanchor catalog verify https://example.test/mods/catalog.json --download
python -B -m moonanchor catalog download https://example.test/mods/catalog.json my-mod --output my-mod.moonmod
python -B -m moonanchor catalog install https://example.test/mods/catalog.json my-mod --download
```

Catalog format version 2 adds optional validated display metadata (`name`,
`description`, `author`, `version`, `https://` `homepage`, and unique
`tags`); version 1 catalogs remain readable. Authors supply display metadata
with `--metadata <catalog-metadata.json>`, a strict JSON object keyed by mod
id that must cover every bundled mod. `catalog list` and `show` present
entries and next steps, `catalog install` runs the existing dry-run/`--apply`
installer for a verified local bundle, and `catalog verify --skip-remote`
verifies local entries while reporting skipped `https://` entries.

Catalogs are strict, schema-validated discovery metadata with bundle size and
SHA-256 checks; they do not grant trust, and downloading/installing a bundle
still runs full bundle validation and `repak` verification. The core is
offline by default: remote entries are shown with their URL, size, checksum,
and ready-to-run download/install commands after manual download. Passing an
`https://...json` catalog URL or `--download` is explicit opt-in;
downloads require HTTPS (safe HTTPS-only redirects), enforce the expected size
and SHA-256, validate the full bundle before publishing to a new file, and
never overwrite an existing output. `catalog verify --download` and
`catalog install --download` use temporary downloaded copies; installs
still require `--apply` after reviewing the dry-run plan. `catalog page`
writes a deterministic, script-free static HTML catalog browser for local or
hosted catalogs. See [docs/catalog-hosting.md](docs/catalog-hosting.md) for a
GitHub Pages-compatible static layout.

### Plugins

Installed third-party packages can advertise adapters through the
`moonanchor.plugins` entry point group. List installed entry points without
importing plugin modules or executing plugin code:

```powershell
python -B -m moonanchor plugins list
python -B -m moonanchor plugins list --group moonanchor.plugins --json
```

`build` and `preflight` load installed plugins into the Record registry only
when `--plugins` is passed; loading is explicit, sorted, validated, and atomic
with rollback on failure:

```powershell
python -B -m moonanchor preflight path\to\manifest.json --plugins
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod --plugins
```

An installable reference plugin is packaged in
[`examples/sample-plugin`](examples/sample-plugin) with
`sample = "sample_plugin:register"` under the `moonanchor.plugins` entry point
group. From a checkout with `moonanchor` installed, build, install, and inspect
it end to end:

```powershell
python -m pip install --upgrade build
python -m build examples\sample-plugin --outdir dist\sample-plugin
python -m pip install .\dist\sample-plugin\moonanchor_sample_plugin-0.1.0-py3-none-any.whl
python -B -m moonanchor plugins list
python -B -m moonanchor plugins list --json
```

The plugin API is in community beta; see
[docs/compatibility.md](docs/compatibility.md#plugin-api-stability-and-beta-status)
for the stability contract and [docs/adapter-authors.md](docs/adapter-authors.md)
for packaging, the walkthrough, and entry-point details. The sample plugin
includes a copyable author compatibility test template at
[`examples/sample-plugin/tests/test_plugin_compatibility.py`](examples/sample-plugin/tests/test_plugin_compatibility.py).

### Optional Windows executable

The Python wheel remains the primary runtime. Windows builds can also produce
an optional standalone one-folder executable archive from the same package:

```powershell
python -m pip install "pyinstaller==6.22.3"
python -B tools/build_windows_exe.py --output dist\windows --verify-reproducible
python -B tools/verify_checksums.py dist\windows --require "*.zip"
Get-ChildItem dist\windows\*.zip | ForEach-Object { python -B tools/verify_windows_exe.py $_.FullName }
```

The build runs PyInstaller with a fixed `PYTHONHASHSEED` and
`SOURCE_DATE_EPOCH` and writes sorted ZIP entries with fixed metadata.
`SOURCE_DATE_EPOCH` may be supplied explicitly; otherwise the latest git
commit time is used, falling back to `1980-01-01T00:00:00Z`.
`--verify-reproducible` builds twice and requires byte-identical archive and
checksum output. With the same source tree and pinned PyInstaller/CPython
toolchain, repeated builds are reproducible; rebuilds with different toolchain
binaries may differ.

CI builds, verifies reproducibility, checksum-verifies, and smoke-tests the
archive without relying on a system Python installation. Release artifacts
include `moonanchor-<version>-win64.zip` with `SHA256SUMS-windows-exe`;
`repak` remains an optional external tool.

## AP planner

Open [tools/ap-planner/card-ledger-v2.html](tools/ap-planner/card-ledger-v2.html)
locally in a browser. No server, accounts, network, or external libraries are
needed. Demo card data is bundled in
[tools/ap-planner/card-data.js](tools/ap-planner/card-data.js).

Run the website and planner tests:

```powershell
node tools/website/test-site-build.cjs
node tools/ap-planner/test-card-ledger-v2.cjs
```

Visual regression check (requires local Edge or Chrome; skipped otherwise):

```powershell
node tools/website/visual-regression.cjs
```

See [data/ap-planner/SOURCES.md](data/ap-planner/SOURCES.md) for evidence and
data provenance. Planner improvements are tracked in
[tools/ap-planner/ROADMAP.md](tools/ap-planner/ROADMAP.md), and the project
site (landing page, guides, and Mod Browser) is documented in
[tools/website/SITE.md](tools/website/SITE.md).

### Project site

The project site at <https://benthic-systems.github.io/MOON-ANCHOR/> and the
planner at <https://benthic-systems.github.io/MOON-ANCHOR/AP-PLANNER/> are
published from `main`. To build the same output locally:

```powershell
node tools/website/build-site.cjs
```

This writes the planner to `dist/AP-PLANNER/` (including the bundled
logo/favicon), a self-contained landing page with canonical/Open Graph/Twitter
metadata, a 1200x630 `og-image.png` social card, and a restrictive
Content-Security-Policy at `dist/index.html`, the beginner guides under
`dist/guides/`, and the Mod Browser under `dist/mods/` (`dist/` is
gitignored). Pass `--catalog path\to\catalog.json` (or place
`tools/website/catalog.json`) to render a validated static catalog in the
Mod Browser; without one it shows an intentional empty state. The Mod Browser
only displays discovery metadata and never hosts or downloads bundles. See
[tools/website/SITE.md](tools/website/SITE.md) for the page inventory,
catalog rules, CSP notes, tests, and limitations. The shared brand emblem
(`tools/ap-planner/logo.svg`) uses the warm inverse-Moon-Cell palette:
crimson, amber/gold, and ivory on near-black.

## Repository layout

- [moonanchor](moonanchor) - stdlib-only framework core and CLI
- [validate.py](validate.py), [importer.py](importer.py), [preview.py](preview.py) - compatibility entry points
- [examples/lantern](examples/lantern) - original sample mod
- [examples/unreal-sample](examples/unreal-sample) - self-owned Unreal 4.27 sample project and portable content loader
- [examples/datatable-patch](examples/datatable-patch) - synthetic `1.1.0` DataTable operation example
- [examples/locres-patch](examples/locres-patch) - synthetic `1.1.0` localization operation example
- [docs](docs) - mod-author, adapter-author, and security documentation
- [tests](tests) - automated tests
- [tools/website](tools/website) - static project site (landing page, guides, Mod Browser) and site build/tests
- [tools/ap-planner](tools/ap-planner) - browser AP card ledger, bundled demo data, planner assets, and planner tests
- [data/ap-planner](data/ap-planner) - AP planner sources and extraction status
- [FRAMEWORK.md](FRAMEWORK.md) - architecture and milestones
- [ROADMAP.md](ROADMAP.md) - current status, next milestone, and optional future work
- [ARCHITECTURE.md](ARCHITECTURE.md) - architecture notes and the Unreal sample boundary
- [SCOPE.md](SCOPE.md) - scope and boundaries
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) - contribution and security rules

## Documentation

- [Documentation index](docs/README.md) links to project guides.

- [API.md](API.md) - Python API reference
- [docs/mod-authors.md](docs/mod-authors.md) - operations and conflict rules
- [docs/catalog-hosting.md](docs/catalog-hosting.md) - static catalog hosting and publishing
- [docs/adapter-authors.md](docs/adapter-authors.md) - plugin contracts
- [docs/security.md](docs/security.md) - security rules
- [docs/releasing.md](docs/releasing.md) - release gates and procedure
- [docs/compatibility.md](docs/compatibility.md) - support matrix and compatibility
- [FRAMEWORK.md](FRAMEWORK.md) - layers, adapters, pipeline, milestones
- [ROADMAP.md](ROADMAP.md) - status snapshot, next milestone, and optional future work
- [ARCHITECTURE.md](ARCHITECTURE.md) - architecture notes and the Unreal sample boundary
- [SCOPE.md](SCOPE.md) - milestone and boundaries
- [CHANGELOG.md](CHANGELOG.md) - release notes
- [CONTRIBUTING.md](CONTRIBUTING.md) - development setup and rules
- [SECURITY.md](SECURITY.md) - reporting and security scope

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Keep the core stdlib-only, never
commit keys or extracted game assets, and update docs when scope changes.

## Security

See [SECURITY.md](SECURITY.md). Report vulnerabilities privately via GitHub.

## License

MIT. See [LICENSE](LICENSE).
