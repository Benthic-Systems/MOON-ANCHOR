# MOON ANCHOR architecture

See [FRAMEWORK.md](FRAMEWORK.md) for the current framework-first plan: a
stdlib-only core package, game-specific asset adapters behind versioned
contracts, a declarative build pipeline, and explicit install/uninstall steps.

## Self-owned Unreal sample

The sample in [examples/unreal-sample](examples/unreal-sample) is a minimal
UE 4.27 project that demonstrates the declarative boundary without touching a
game installation.

The manifest stays data. `MoonAnchorManifestCore` (C++17, no Unreal headers)
parses and validates the manifest and content documents, then returns fixed
`FContentRecord` values. It enforces the content-only `1.0.0` version, the
manifest field set, the mod-id and content-path grammar, reserved Windows
names, duplicate paths, 64 KiB JSON bounds, strict UTF-8, duplicate JSON keys,
nesting depth, and the title/description data rules (nonempty Unicode text up
to 2,000 code points, no NUL).

The Unreal layer performs bounded read-only file IO through `IFileManager`,
verifies that every content path stays under the manifest directory and is not
a symbolic link or junction, and converts accepted records into
`UMoonAnchorContentAsset` / `FMoonAnchorContentEntry`. A game mode spawns text
actors for the records and a camera, so the scene needs no binary map assets
(the engine `Entry` map is used).

The Python validator and importer remain independent preflight checks, and the
portable core has its own synthetic test harness. Engine-side compile, play,
and packaged-read acceptance still requires a local UE 4.27 install and a C++
toolchain; the sample README records those remaining checks.

Keep executable extensions outside this format.
