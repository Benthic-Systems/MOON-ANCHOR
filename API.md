# MOON ANCHOR Python API

Public, supported imports come from the `moonanchor` package. The package is
stdlib-only and never executes mod content.

```python
import moonanchor
from moonanchor import LoadedMod, ContentRecord
```

## Version

- `moonanchor.__version__` - package version string (currently `0.12.0`).
- `moonanchor.API_VERSION` - adapter contract version (currently `1`).

## Core data model

- `ContentRecord` - `source`, `title`, `description`.
- `LoadedMod` - `format_version`, `id`, `content`.

## Manifests

- `read_validated_manifest(manifest)` - read and validate a manifest path.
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

- `Installer(game_root, state_dir)` - plan/apply/verify/uninstall.
- `InstallPayload`, `InstallPayloadFile`.
- `InstallPlan`, `InstallPlannedFile`.
- `UninstallPlan`, `UninstallPlannedFile`.
- `InstallRecord`, `InstallRecordFile`.
- `InstallError`.

## Assets and adapters

- `AssetBundle`, `AssetInfo`, `AssetSource`.
- `AssetCache`, `CacheError`.
- `Codec`, `GameProfile`, `ModOperation`.
- `OperationConflictHandler`, `OperationDiagnosticHandler`,
  `OperationHandler`.
- `AdapterRegistry`.
- `ConformanceError`, `MemoryAssetSource`, `check_codec_roundtrip`.
- `ContractError`.

## CLI

Run via the installed `moonanchor` console script or `python -m moonanchor
<command>`:

- `validate <manifest>`
- `inspect <manifest>`
- `preview <manifest>`
- `preflight <manifest>`
- `build <manifest> --stage <dir>`
- `install <build> --game-root <dir> --state-dir <dir> [--apply]`
- `uninstall <mod-id> --game-root <dir> --state-dir <dir> [--apply]`
- `verify-install <mod-id> --game-root <dir> --state-dir <dir>`
- `install-pak <pak> --mod-id <id> --game-root <dir> --state-dir <dir> [--repak <exe>] [--apply]`
- `package <build> --output <pak> [--repak <exe>]`

See `FRAMEWORK.md` for architecture and adapter details. See `docs/` for
mod-author, adapter-author, and security documentation.