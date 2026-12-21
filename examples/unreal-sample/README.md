# MOON ANCHOR Unreal sample

A minimal, self-owned Unreal Engine 4.27 project that imports validated,
declarative MOON ANCHOR JSON content into a fixed structure and displays it in
a simple scene. It is a framework sample, not a game integration: it never
loads mods into Fate/EXTRA Record, never executes content, and never writes to
a game installation.

The import boundary is `MoonAnchorManifestCore`, a dependency-free C++17
validator that the Unreal module and the plain C++ test harness both compile.
Unreal code only performs bounded file reads, link/containment checks, and
conversion into `UMoonAnchorContentAsset` / `FMoonAnchorContentEntry`.

## Layout

```text
examples/unreal-sample/
  MoonAnchorSample.uproject
  Config/DefaultEngine.ini        Entry map and default game mode
  Config/DefaultGame.ini         Project metadata and UFS staging of Content/MoonAnchor
  Content/MoonAnchor/manifest.json
  Content/MoonAnchor/content/*.json
  Source/MoonAnchorSample/
    MoonAnchorManifestCore.h/.cpp   portable rules (no Unreal dependencies)
    MoonAnchorContentLoader.h/.cpp  bounded IO, path checks, Unreal conversion
    MoonAnchorContentTypes.h        FMoonAnchorContentEntry, UMoonAnchorContentAsset
    MoonAnchorDisplayActor.h/.cpp   wrapped title and description text
    MoonAnchorSampleGameMode.h/.cpp loads content, builds the scene, scrolls the camera
    MoonAnchorSamplePlayerController.h/.cpp  scroll key bindings
    MoonAnchorSampleHUD.h/.cpp      controls and depth readout
  Tests/ManifestCoreTests.cpp      synthetic tests for the portable core
```

## Requirements

- Unreal Engine 4.27. The sample targets the engine generation used by the
  Record profile; other engine versions are untested.
- A C++ toolchain for your platform (on Windows, Visual Studio 2019 with the
  "Game development with C++" workload).
- Python 3.12 or newer only for the repository validation tests.

## Build

1. Right-click `MoonAnchorSample.uproject` and choose **Generate Visual
   Studio project files**.
2. Open `MoonAnchorSample.sln`, select **Development Editor** and **Win64**,
   and build.
3. Open `MoonAnchorSample.uproject` in Unreal Editor.

Or build from a command line, replacing `%UE_ROOT%` with your engine install:

```powershell
& "%UE_ROOT%\Engine\Build\BatchFiles\Build.bat" MoonAnchorSampleEditor Win64 Development -Project="$PWD\MoonAnchorSample.uproject" -WaitMutex
```

## Run

Press Play in the editor, or run the packaged-style game target:

```powershell
& "%UE_ROOT%\Engine\Binaries\Win64\UE4Editor.exe" "$PWD\MoonAnchorSample.uproject" -game
```

The project uses the engine's empty `/Engine/Maps/Entry` map. The game mode
spawns a camera, a vertical chain of text entries, and an on-screen summary.
A rejected manifest shows the error in red on screen and in the log.

## Import

The loader reads `Content/MoonAnchor/manifest.json` and each content path
declared there, relative to the manifest directory. Records arrive in manifest
order as:

```cpp
USTRUCT(BlueprintType)
struct FMoonAnchorContentEntry
{
    FString Source;
    FString Title;
    FString Description;
};
```

`UMoonAnchorContentAsset` adds `FormatVersion`, `ModId`, and the ordered
`Entries` array. Packaged builds stage `Content/MoonAnchor` as UFS through
`DefaultGame.ini`, so the same reads work from loose files or a pak.

## Display

The scene is built in code on the engine `Entry` map:

- Two movable directional lights illuminate the text. The engine's default text
  material is lit, so an unlit empty map would leave it dark.
- Title and description text is wrapped to fixed column widths without
  splitting UTF-8 sequences, and each entry's vertical slot is sized from its
  wrapped line count.
- Text keeps a fixed world size. The camera stays at a fixed distance and
  scrolls vertically with Up/Down, PageUp/PageDown, or Home/End, so 100 entries
  and maximum-length values stay readable instead of shrinking.
- A screen-space HUD shows the controls and the current depth.
- Load failures are shown as in-world error text (not only debug messages or
  logs) and use the same scrolling path, so long errors remain visible and
  readable in Shipping builds.

## Validate and test

From the repository root, run the Python preflight and importer:

```powershell
python -B validate.py examples/unreal-sample/Content/MoonAnchor/manifest.json
python -B importer.py examples/unreal-sample/Content/MoonAnchor/manifest.json
```

Run the sample's synthetic tests (the C++ core test is skipped when no portable
compiler is available):

```powershell
python -B -m unittest tests.test_unreal_sample -v
```

Or build the portable core tests directly:

```powershell
g++ -std=c++17 -Wall -Wextra -pedantic -I Source/MoonAnchorSample Tests/ManifestCoreTests.cpp Source/MoonAnchorSample/MoonAnchorManifestCore.cpp -o ManifestCoreTests
./ManifestCoreTests
```

## Enforced rules

The Unreal loader enforces the same declarative boundary as the Python
validator for content-only manifests:

| Area | Rule |
| --- | --- |
| Version | `format_version` is exactly `1.0.0`. Versions with operations or payloads are rejected because the sample cannot display them. |
| Manifest fields | Exactly `format_version`, `id`, and `content`; unknown or missing fields are rejected. |
| Mod id | `[a-z][a-z0-9-]{0,63}`, not a reserved Windows device name. |
| Content list | 1 to 100 unique manifest-relative paths, in order. |
| Content path | `(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json`; no absolute paths, traversal, backslashes, drive or stream syntax, reserved device names, or self-reference to `manifest.json`. |
| JSON | At most 64 KiB per file, strict UTF-8, no duplicate keys, no BOM, maximum nesting depth 128. |
| Content data | Exactly `title` and `description` strings; nonempty after Unicode whitespace; at most 2,000 Unicode code points; no embedded NUL. |
| Files | Every declared content file is present in declared order; extra, missing, or reordered files are rejected. |
| Filesystem | Content paths stay under the manifest directory; symbolic links and Windows junctions are rejected for loose files. |

Sample-specific differences from the Python validator are intentional and
documented: only content-only `1.0.0` is accepted, text containing NUL is
rejected so the FString conversion cannot truncate, and nesting depth is capped
at 128. Operations, payloads, and executable extensions are outside this
sample.

## Verification status

Verified in this repository without an engine:

- The sample manifest and every content file pass the Python validator and
  importer.
- `MoonAnchorManifestCore` compiles with a plain C++17 compiler and its
  synthetic suite (238 checks) passes, including UTF-8-aware text wrapping and
  scroll-range math.
- The `.uproject`, module wiring, config references, and declarative content
  extensions are checked by `tests/test_unreal_sample.py`.

Remaining engine-side acceptance tests, which require Unreal Engine 4.27 plus a
C++ toolchain:

- Compile and link `MoonAnchorSample` with Unreal Build Tool.
- Play the scene and confirm lighting, wrapped text, HUD controls, and
  scrolling through a 100-entry manifest and maximum-length values.
- Point the loader at an invalid manifest and confirm the in-world red error
  text is readable and scrollable when long.
- Package the project and confirm `Content/MoonAnchor` is staged and readable
  through UFS from a pak.
- Confirm link/junction rejection with a loose content directory on Windows.

## Security notes

Content under `Content/` is JSON data only. The loader is read-only, never
executes content, and rejects unknown fields, unsafe paths, oversized files,
invalid encodings, and links. Keep executable extensions out of the format.

All sample text in this directory is original to this repository.
