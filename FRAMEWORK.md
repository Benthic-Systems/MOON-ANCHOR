# MOON ANCHOR framework architecture

MOON ANCHOR is intended to become a community-facing modding framework for
Fate/EXTRA Record and compatible Unreal Engine 4 titles. The framework is
local-first, declarative, and split into small layers so mod authors can use it
without owning private reverse-engineering tooling.

## Principles

- **Framework first.** Build stable core contracts, validation, and a
  deterministic build pipeline before relying on a single game-specific path.
- **Declarative mods.** A mod package contains text/JSON descriptions of
  changes, not opaque binaries or executable installers. Validation and
  inspection never execute mod content.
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
- unified CLI via `python -m moonanchor validate|inspect|preview`;
- compatibility entry points `validate.py`, `importer.py`, and `preview.py`.

The current manifest format is `1.0.0` (ordered title/description content).
Future format versions must be explicit and backward compatible or migrate
through a documented versioned loader.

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
- **Raw fallback:** handles opaque files without interpreting them.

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
  reserializing edited values with updated export sizes/offsets; opaque map
  bodies are preserved until their element schemas are modelled;
- `RepakCli` wraps the optional external `repak` binary without using a shell
  and redacts keys from errors.

DataTable operation handlers (typed cell edits in manifests) remain to be
added on top of these foundations.

### 3. Mod operations and build pipeline

Mod authors describe typed operations against stable targets, for example a
DataTable cell update or a localized string replacement. The pipeline is:

1. validate the manifest and operation schema;
2. resolve targets and check conflicts/dependencies;
3. load pristine vanilla assets from the private cache/catalog;
4. apply operations to an isolated copy;
5. verify structural and no-op invariants;
6. stage deterministic outputs and a human-readable build report.

### 4. Packaging and installation

A build produces installable artifacts appropriate to the profile (for example
a patch pak or a patched script archive). The installer is a separate step:

- dry-run by default in the CLI before any confirmation;
- writes an install record listing every changed file and its hash;
- backs up originals before replacement;
- supports clean uninstall and verification;
- never bundles base game assets inside a distributed mod package.

### 5. Community surface

- stable imports from `moonanchor` plus documented CLI commands;
- plugin entry points for profiles/codecs with an explicit API version;
- synthetic fixture harness and unit tests runnable without the game;
- opt-in integration tests enabled by a local environment variable pointing at
  the user's own game install;
- contributor docs for mod authors, adapter authors, and security rules.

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
3. **First vertical slice:** one declarative data patch built and installed
   through the pipeline, proving the game's load/override path; uninstall and
   restore verified. The slice is an acceptance test for the architecture, not
   the architecture itself.
4. **Community beta:** additional operations, conflict diagnostics, docs, and
   plugin API stability.

## Non-goals for now

- loading mods at runtime inside the game executable;
- distributing encryption keys, extracted game content, or decompiled scripts;
- executing arbitrary scripts shipped in a mod package;
- supporting a game build or engine version without a profile and tests.
