# MOON ANCHOR scope and boundaries

MOON ANCHOR is a local-first, declarative content modding framework for
Fate/EXTRA Record and compatible Unreal Engine 4 titles. The latest published stable release is `v1.14.0` (2026-12-28). Current `main` also contains post-release Workbench Studio preview packaging changes; these remain merged source and are not included in the published release. The project includes an offline browser AP planner.

## In scope now

- A stdlib-only `moonanchor` package: manifest validation, importer, preview,
  and a unified CLI.
- Versioned adapter contracts (`API_VERSION`), an in-process
  `AdapterRegistry`, metadata-only `moonanchor.plugins` entry point discovery
  and CLI listing, explicit atomic plugin loading (API and CLI `--plugins`)
  with rollback on failure, and an installable sample plugin package with
  plugin beta/API stability documentation and a copyable plugin author
  compatibility test template.
- Record profile adapters: asset catalog/cache, DataTable, `.locres`, and
  `Script.uep` (MCPK) codecs with no-op round-trip verification, plus an
  explicit opt-in loose-file `Script.uep` source/install route and typed
  container-level opaque entry replacement.
- Declarative Record operations for DataTable scalar/FText/struct/array/row
  edits, reference-bearing map entries and arrays, LocRes string updates,
  opaque whole-bundle raw asset replacement, `raw.asset_pack` opaque
  multi-file asset packs staged beneath one target prefix (new or replaced
  assets from one hash-pinned ZIP payload), and strict `mcpk.replace_entry`
  opaque entry replacement from manifest 1.2.0 size- and SHA-256-pinned
  payload files, with conflict and resolved-change diagnostics.
- A deterministic declarative build pipeline (`format 1.1.0`) with staged
  artifacts, resolved diagnostics, `preflight`, and patch-pak packaging via
  `repak` (bundled as a pinned executable in the Windows standalone archive).
- A dry-run-first transactional installer with backup, byte-exact
  uninstall/restore, patch-pak installation (`install-pak`), auto-detected
  Record game roots, per-user state defaults, `repak` discovery (including
  the bundled standalone executable), installed-mod
  `list`/`status`, and a running-game guard before apply.
- A local-first Modding Workbench authoring layer: versioned
  `.moonproject` project files that reference local assets by path and
  SHA-256 without embedding game content; a searchable Asset Browser over
  Record catalogs, local asset folders, and the configured game profile;
  multi-asset Mod Creator editing for DataTable scalar cells, DataAsset
  property paths, and `.locres` localization strings; project undo/redo,
  reusable presets, conflict surfacing, and project-to-`.moonmod` export
  through the existing build pipeline.
- A desktop mod manager window (`gui`; also opened by the frozen Windows
  standalone executable with no arguments) and a terminal guided menu
  (`menu`) for installing `.moonmod` files, updating installed mods with
  backup-preserving rollback, removing mods with restore, checking setup,
  opening the AP Planner on explicit request, and managing an optional
  local-only startup splash patch. Neither interface changes game files
  without showing a plan and asking for confirmation; splash patch assets are
  not bundled in the framework.
- Verified application self-updates (`self-update`; startup check with an
  opt-out setting and explicit confirmation, SHA-256 checksum verification,
  staged extraction, and rollback-capable folder swap on Windows) plus mod
  updates from a selected `.moonmod` bundle or an optional static catalog URL.
- An offline browser AP card planner with bundled demo data.
- Stdlib-only wheel/sdist releases with a `moonanchor` console script and
  tag-driven, checksummed GitHub Release artifacts.
- Portable `.moonmod` mod bundles containing a verified patch pak and
  declarative source provenance (including manifest 1.2.0 source payloads)
  with strict archive, size, and checksum validation.
- Static mod catalog generation (format versions 1 and 2), optional strict
  display metadata, `catalog list`/`show`/`install`/`download` UX, local
  verification with strict JSON, checksum, and metadata validation, hosted
  `https://` catalog URLs with relative bundle resolution, and explicit opt-in
  verified remote bundle downloads (offline by default), a generated
  script-free static catalog browser page, plus optional bundle SHA-256
  pinning on install.
- The Windows archive requires supported Windows 10 or 11 x64 and the
  official Microsoft Visual C++ v14 x64 Redistributable. Microsoft runtime
  DLLs are supplied by the target system.
- An optional Windows standalone executable archive with reproducible
  same-toolchain builds (seeded PyInstaller hash/epoch and deterministic ZIP
  metadata), built and smoke-tested in CI from the same Python package; the
  wheel remains the primary runtime.
- Deterministic mutation/fuzz robustness tests, Windows/Linux/macOS CI across
  Python 3.12 and 3.14, a compatibility/support matrix, and an API stability
  policy.
- Synthetic fixture tests runnable without the game.
- A self-owned Unreal 4.27 sample project (`examples/unreal-sample`) with an
  engine-independent manifest/content validation core, a declarative JSON
  content loader and display scene, and synthetic core tests. Engine-side
  build and scene acceptance remains manual.
- Completed user-local live Record acceptance checks: a new-pak patch-pak
  check confirming loading, DataTable override, status verification, and
  clean uninstall/restore, and a loose `Script.uep` container probe where
  synthetic entry replacement hung startup and stock restore launched
  normally; evidence is recorded in `docs/acceptance-record.md` (valid
  `Script.uep` payload compatibility remains unverified).

## Boundaries

- Mods are data only. Validation and inspection never execute mod content;
  opaque raw replacement and MCPK entry payloads are bounded, hash-pinned data
  files that are never executed, parsed, or rendered. MCPK entry replacement
  edits only opaque stored entry bytes and does not validate script syntax,
  bytecode, compression/encryption, or engine compatibility.
- The core package stays stdlib-only. Optional adapters may invoke external
  tools.
- The repository checkout retains planner reference artwork and data in
  `data/ap-planner` and `tools/ap-planner`. These reference trees are excluded
  from Git source archives and Python source distributions. Their presence in
  a checkout does not establish redistribution rights. Do not distribute
  extracted game assets, encryption keys, decompiled scripts, or build caches
  in release packages.
- Build and package steps write only to user-selected output/staging paths.
  Game files are written only by an explicit install step, which is dry-run
  by default and keeps backups and an uninstall record. Applying install or
  uninstall changes refuses while a visible process is running from the game
  root.
- Base game assets must not be bundled inside a distributed mod package or
  framework release. Planner reference material retained in the checkout is
  outside the scoped release archives. Bundle archive members are validated and never extracted
  to caller-controlled paths; the contained patch pak is re-verified with
  `repak` before apply.

## Future work

Current priorities and candidates are tracked in [ROADMAP.md](ROADMAP.md).

- Compatibility validation against the Fate/EXTRA Record full release
  (currently scheduled for 2027-01-28) when it is available; support stays on
  the documented demo layout until re-verified.
- Optional PyPI trusted publishing for the wheel and sdist (the gated
  workflow is ready; publishing stays disabled until `PYPI_AUTHORIZED` and
  the protected `pypi` environment are configured).
- Further operation handlers and conflict diagnostics; script/bytecode-level
  editing (MCPK Option C) remains rejected, and valid `Script.uep` payload
  compatibility remains unverified after the 2026-12-20 loose-file startup
  probe.
- Plugin API stability work and a broader community beta on top of the current
  plugin beta (entry-point loading, metadata-only discovery, CLI listing, and
  explicit CLI plugin loading).
- Byte-for-byte reproducible standalone executable builds across
  toolchains; same-toolchain rebuilds are reproducible and CI-verified via
  `--verify-reproducible`, and the release checksum pins each artifact.

## Distribution authorization

Status: confirmed for `v1.0.0` on 2026-12-19 by the project owner, who
confirmed the supported-route or written-permission requirement in this scope
is satisfied. `v1.1.0`, `v1.2.0`, `v1.3.0`, `v1.4.0`, `v1.5.0`, `v1.6.0`,
`v1.7.0`, `v1.8.0`, `v1.9.0`, `v1.10.0`, `v1.11.0`, `v1.12.0`, and `v1.13.0`
are compatible minor releases and `v1.4.1`, `v1.7.1`, and `v1.12.1` are
compatible patch releases within the same scope and distribution route. The user-local live acceptance check passed and is
recorded in `docs/acceptance-record.md`. Authorization specifics are kept
separately and are not committed to the repository.

## Not supported

- Runtime loading of mods inside the game executable.
- Executing arbitrary scripts shipped in a mod package.
- Supporting a game build or engine version without a profile and tests.
- Game builds or engine versions outside the documented Fate/EXTRA Record demo
  layout and verified formats remain unverified; integration requires a
  supported route or written permission and safe, authorized validation.
Publication of `v1.14.0` does not extend the recorded authorization. Any subsequent release or change to distribution scope or route still requires applicable confirmation and safe, authorized validation.
