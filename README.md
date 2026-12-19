# MOON ANCHOR

MOON ANCHOR is a content modding project intended for Fate/EXTRA Record. Its self-owned sample includes a JSON manifest format, an original lantern example, a local Python validator, a data-only importer, and a terminal preview.

## Project status

MOON ANCHOR is now a local-first framework core (`moonanchor`, v0.10.0): a stdlib-only manifest validator/importer/preview, versioned adapter contracts (`API_VERSION`), an in-process `AdapterRegistry`, codec round-trip conformance checks, a deterministic declarative build pipeline with typed DataTable and localization operations, resolved per-operation diagnostics, no-staging preflight checks, verified Record patch-pak packaging and installation through optional `repak`, and a dry-run-first transactional installer with verified uninstall/restore. The AP planner is a static, offline browser tool with bundled demo card data, rule-limit enforcement, data-driven filters, and a CSP-protected build. In-game load/override confirmation remains an explicit user-local opt-in check, and an Unreal sample project remains future work. The scaffold does not load mods into a game itself or execute mod code. Fate/EXTRA Record compatibility remains unverified; integration requires a supported route or written permission and safe, authorized validation.

## Getting started

Use Python 3.12 or newer. No third-party packages are required.

From the repository root, validate the example.

```powershell
python -B validate.py examples/lantern/manifest.json
```

Read the example as structured JSON.

```powershell
python -B importer.py examples/lantern/manifest.json
```

Preview the example in the terminal.

```powershell
python -B preview.py examples/lantern/manifest.json
```

The same operations are available through the package CLI.

```powershell
python -B -m moonanchor validate examples/lantern/manifest.json
python -B -m moonanchor inspect examples/lantern/manifest.json
python -B -m moonanchor preview examples/lantern/manifest.json
```

Run the test suite.

```powershell
python -B -m unittest discover -s tests
```

Successful validation reports the format version and number of content files checked. The importer writes JSON to standard output on success. The preview shows the mod ID, format version, content count, and each title, source path, and description in manifest order. It escapes control characters and non-ASCII text for terminal display. Invalid input produces an error and a nonzero exit code.

For Python callers, `importer.load_mod(manifest)` returns a `LoadedMod` with a format version, ID, and a tuple of `ContentRecord` values. Each record contains its source path, title, and description.

## Manifest format

The sample manifest has three fields.

| Field | Requirements |
| --- | --- |
| `format_version` | The string `1.0.0` |
| `id` | A lowercase slug starting with a letter |
| `content` | 1 to 100 relative JSON paths |

Content files contain only nonempty `title` and `description` strings, each up to 2,000 characters. JSON files are limited to 64 KiB. The validator rejects unsafe paths, links, reserved Windows names, duplicate keys, and unsupported versions.

## Build and install pipeline

Manifest format `1.1.0` adds declarative operations. The example
`examples/datatable-patch/manifest.json` describes one typed DataTable cell
edit, and `examples/locres-patch/manifest.json` describes one localized string
replacement:

```powershell
python -B -m moonanchor validate examples/datatable-patch/manifest.json
python -B -m moonanchor inspect examples/datatable-patch/manifest.json
python -B -m moonanchor validate examples/locres-patch/manifest.json
```

The built-in operations are `datatable.set_cell` (typed scalar DataTable cell
edits), `datatable.set_text` (FText cell replacement by history fields),
`datatable.set_struct` (native `Vector`/`Rotator`/`Quat`/`LinearColor`/`Color`
struct cells), `datatable.set_struct_field` (scalar, FText, native-struct, or
array fields inside tagged structs by field path), `datatable.set_array`
(scalar, FText, native-struct, or tagged-struct array cell replacement),
`datatable.set_map_entry` / `datatable.remove_map_entry` (self-contained
scalar key/value `MapProperty` entry edits), and `locres.replace_string` /
`locres.add_string` / `locres.remove_string` (localized string replacement,
insertion, and removal by namespace and key). Operations that target the same
logical cell, struct field, map entry, or localization key are rejected
before either is applied; different cells, struct fields, map entries, or
keys on one target can be edited together. See
[docs/mod-authors.md](docs/mod-authors.md) for the operation reference and
conflict rules.

Builds read pristine assets through the Record profile environment
(`MOONANCHOR_RECORD_DIR`, `MOONANCHOR_RECORD_CACHE`,
`MOONANCHOR_RECORD_CATALOG`, and optional `MOONANCHOR_REPAK` /
`MOONANCHOR_RECORD_PAK_KEY`). The pipeline verifies each codec's no-op round
trip, applies operations to an isolated copy, checks the re-decoded structure,
and stages deterministic output plus `build.json` and `build-report.txt`. The
build report lists each operation as `[changed]` or `[unchanged]` with its
resolved edit, such as a DataTable row/property old and new value or a locres
namespace/key old and new string.

Use `preflight` to run the same checks and print the resolved changes and
target states without writing build or stage artifacts (reading uncached
assets may still populate the configured or default `.cache/record` local
cache):

```powershell
python -B -m moonanchor preflight path\to\manifest.json
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod
```

Installation and uninstallation are dry-run by default and keep backups and
install records in a state directory outside the game root. Mutating install
and uninstall operations serialize on a lock file in that state directory,
while read-only planning and verification use shared locks and reject linked
state directories; install records are created without overwriting. New-file
publication uses an atomic no-overwrite rename on Windows and atomic hard-link
publication on POSIX, falling back to exclusive create/write on POSIX
filesystems without hard-link support. The fallback is no-overwrite but not
crash-atomic, so an interrupted write can leave a partial game file or install
record that must be removed before retrying. Pass `--apply` only after
reviewing the plan:

```powershell
python -B -m moonanchor install stage\my-mod --game-root <game-dir> --state-dir .cache\installs
python -B -m moonanchor install stage\my-mod --game-root <game-dir> --state-dir .cache\installs --apply
python -B -m moonanchor verify-install <mod-id> --game-root <game-dir> --state-dir .cache\installs
python -B -m moonanchor uninstall <mod-id> --game-root <game-dir> --state-dir .cache\installs --apply
```

A staged build can also be packaged into a verified Record patch pak with the
optional `repak` backend (pass `--repak` or set `MOONANCHOR_REPAK`):

```powershell
python -B -m moonanchor package stage\my-mod --output dist\my-mod.pak --repak <path-to-repak>
```

Packaging includes only changed staged targets under `Record/`, rejects
`Record/Content/Paks/` replacements, packs as UE4.27 V11 with a `../../../`
mount point and no encryption key, verifies the pak's reported version, mount
point, entry count, and exact path/SHA-256 set through `repak info` and
`repak hash-list`, and publishes the output without overwriting only after
verification (atomic hard-link publication on POSIX, with an exclusive
create/write fallback on filesystems without hard links that is no-overwrite
but not crash-atomic). The output must be a new `.pak` path; existing files,
concurrently created outputs, and non-`.pak` paths are rejected. Staged build
metadata records which targets changed; version 1 stages still load but are
rejected for packaging until rebuilt and restaged because their changed state
is unknown.

A packaged patch pak can be installed, verified, and uninstalled through the
same transactional installer. The pak is re-verified through `repak info` and
`repak hash-list` before placement, and is installed as
`Record/Content/Paks/<mod-id>_P.pak` so UE4.27 treats it as a patch pak with
priority over the base game pak. Installation is dry-run by default and never
replaces an existing destination file:

```powershell
python -B -m moonanchor install-pak dist\my-mod.pak --mod-id my-mod --game-root <game-dir> --state-dir .cache\installs --repak <path-to-repak>
python -B -m moonanchor install-pak dist\my-mod.pak --mod-id my-mod --game-root <game-dir> --state-dir .cache\installs --repak <path-to-repak> --apply
python -B -m moonanchor verify-install my-mod --game-root <game-dir> --state-dir .cache\installs
python -B -m moonanchor uninstall my-mod --game-root <game-dir> --state-dir .cache\installs --apply
```

`--mod-id` defaults to the `.pak` file stem, stripping a conventional trailing
`_P`; `--repak` can be replaced by `MOONANCHOR_REPAK`. Uninstall removes the
patch pak byte-exactly and removes
directories created by the install. For an explicit live override check, run
`install-pak --apply` against a user-controlled game install, launch the game,
confirm the edited value appears, and then run `uninstall --apply`. Automated
tests use synthetic stand-in game roots and never modify an installed game.

## Repository layout

- [moonanchor](moonanchor) is the stdlib-only framework core package and CLI.
- [validate.py](validate.py) checks manifests and content files locally.
- [importer.py](importer.py) reads validated content into memory or prints it as JSON.
- [preview.py](preview.py) displays validated sample content in the terminal.
- [FRAMEWORK.md](FRAMEWORK.md) describes the framework-first architecture and milestones.
- [examples/lantern](examples/lantern) contains the original sample mod.
- [examples/datatable-patch](examples/datatable-patch) contains the synthetic
  format `1.1.0` declarative DataTable operation example.
- [examples/locres-patch](examples/locres-patch) contains the synthetic
  format `1.1.0` declarative localization operation example.
- [examples/sample-plugin](examples/sample-plugin) contains a runnable
  synthetic third-party plugin using only the public `moonanchor` API.
- [docs/mod-authors.md](docs/mod-authors.md), [docs/adapter-authors.md](docs/adapter-authors.md),
  and [docs/security.md](docs/security.md) document operations, plugin
  contracts, and security rules.
- [tests](tests) contains the automated validation tests.
- [tools/ap-planner](tools/ap-planner) contains the browser-based AP card ledger and its bundled demo card library data.
- [data/ap-planner](data/ap-planner) documents AP planner sources and extraction status.
- [SCOPE.md](SCOPE.md) defines the milestone and boundaries.
- [ARCHITECTURE.md](ARCHITECTURE.md) outlines the future self-owned Unreal sample.

## AP planner

Open [tools/ap-planner/card-ledger-v2.html](tools/ap-planner/card-ledger-v2.html) locally in a browser; no server, accounts, network, or external libraries are needed. The demo card library data is bundled in [tools/ap-planner/card-data.js](tools/ap-planner/card-data.js). Run the planner tests with:

```powershell
node tools/ap-planner/test-card-ledger-v2.cjs
```

For a viewport visual check (requires a local Edge or Chrome; skipped when none is found), run:

```powershell
node tools/ap-planner/visual-regression.cjs
```

Use `--update` to regenerate the baselines in [tools/ap-planner/visual-baselines.json](tools/ap-planner/visual-baselines.json) after an intentional design change.

See [data/ap-planner/SOURCES.md](data/ap-planner/SOURCES.md) for evidence and data provenance. Planned improvements are tracked in [tools/ap-planner/ROADMAP.md](tools/ap-planner/ROADMAP.md).

### AP planner site

The planner is published as a static site at <https://benthic-systems.github.io/MOON-ANCHOR/AP-PLANNER/> from `main` by the GitHub Pages workflow in [.github/workflows/pages.yml](.github/workflows/pages.yml); the site root serves a small landing page linking to it. To build the same static output locally, run:

```powershell
node tools/ap-planner/build-site.cjs
```

This writes the planner to `dist/AP-PLANNER/` (`index.html`, a content-hashed `card-data.<hash>.js`, the bundled fonts, and the bundled card icons under `images/` with `card-icons.js`) and a landing page at `dist/index.html` (`dist/` is gitignored). Run the planner tests with `node tools/ap-planner/test-card-ledger-v2.cjs`.

