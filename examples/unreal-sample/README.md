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
    MoonAnchorSampleGameMode.h/.cpp  sample game mode (controller selection)
    MoonAnchorSamplePlayerController.h/.cpp  local camera, content view, scrolling
    MoonAnchorTextView.h/.cpp       shaped Slate text, clipping, scrolling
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

The project uses the engine's empty `/Engine/Maps/Entry` map. The local
player controller spawns a camera, loads the manifest, and adds a Slate text
view to its world's viewport. A game mode only exists on the server, so client
worlds and split-screen players each drive their own overlay and scrolling;
widgets are attached per local player so split-screen views keep their own
sub-rect. Automatic camera management is off so login or pawn handling cannot
replace the fixed view, and the controller destroys its camera when it ends
play. A rejected manifest shows the error in red through the same scrollable
layout and in the log.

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

The Slate text view draws the content:

- It uses the engine's default composite font, which includes Roboto,
  `DroidSansFallback` for CJK, and `NotoNaskhArabicUI` for Arabic, so those
  scripts render instead of disappearing. TextRender components are not used:
  UE 4.27 rejects runtime composite fonts there, and their 16-bit index buffer
  cannot hold unbounded text.
- `<br>`, `<br/>`, `<br />`, CRLF, lone CR, and U+2029 PARAGRAPH
  SEPARATOR are normalized to newlines in the portable core before wrapping,
  matching UE's line-break semantics. U+2028 LINE SEPARATOR forces a line
  break but stays inside the bidi paragraph, so an override continues across
  it.
- Lines wrap against the measured width of each candidate line, shaped with
  the same paragraph context as drawing, so wide glyphs such as `№` cannot
  overflow, UTF-8 sequences are never split, and Arabic joining at an
  emergency break cannot change the width after wrapping.
- Paragraph direction follows Unicode UAX#9 P2/P3 with the contents of
  isolates skipped, so `RLI ... PDI` cannot flip the direction of the text
  around it. Right-to-left paragraphs are aligned to the right edge.
- Bidirectional runs are resolved once per paragraph, and each wrapped line
  is shaped from those runs with full shaping, so Arabic and other complex
  scripts render in the right order and explicit embeddings or overrides that
  span a soft wrap keep their direction. The remaining run order is the
  paragraph's L2 order restricted to the line.
- Trailing Unicode whitespace (for example U+2002), together with surrounding
  isolate controls, is removed from every wrapped line before shaping, which
  is the visible result of UAX#9 L1 resetting the line-end sequence, so it can
  never be drawn on the wrong side of a mixed-direction line. Non-breaking
  spaces such as U+2007 are never wrap points, stay attached to their text,
  and are drawn in the paragraph direction when they remain at a line end.
- Glyphs are shaped at the Slate layout scale, so text stays crisp and
  correctly sized on high-DPI displays; layout measurements are converted back
  to local units.
- Slate clips content drawing to the content viewport, so partially visible
  lines never overlap the header or status text.
- Text keeps a fixed size. Up/Down, PageUp/PageDown, and Home/End scroll the
  view; the header shows the controls and scroll percentage.
- Load failures use the same wrapped, scrollable layout, so long errors stay
  readable and cannot overflow a text mesh. They are also written to the log.
- The sample's Tide Ledger entry includes Japanese text and its Anchor Relay
  entry includes Arabic text, so both the fallback and bidirectional paths are
  exercised in the scene.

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
  synthetic suite (360 checks) passes, including `<br>`/CRLF/paragraph-
  separator normalization, line-separator wrapping that keeps bidi context
  and paragraph-relative measure offsets,
  measured-width wrapping, UTF-8-aware text wrapping, isolate stripping for
  paragraph direction, bidi line-end trimming and splitting (including
  explicit formatting controls and boundary neutrals), figure-space and
  word-joiner preservation under wrapping, and scroll-range math.
- The `.uproject`, module wiring, config references, and declarative content
  extensions are checked by `tests/test_unreal_sample.py`.

Remaining engine-side acceptance tests, which require Unreal Engine 4.27 plus a
C++ toolchain:

- Compile and link `MoonAnchorSample` with Unreal Build Tool.
- Play the scene and confirm wrapped text, the header controls, scrolling
  through a 100-entry manifest, maximum-length values, Japanese text, Arabic
  text, and clipping at the viewport edges.
- Play at a non-100% DPI scale and confirm text keeps its size and alignment.
- Confirm Arabic text wrapped at a forced break does not overflow its line.
- Run two PIE clients and confirm each client's local player controller
  creates its own overlay, scrolls independently, and removes it when that
  world ends.
- Run two local players in split-screen and confirm each overlay is confined
  to its own player sub-rect.
- Confirm a player assigned after `BeginPlay` (for example a late PIE client)
  still receives its overlay through `ReceivedPlayer`.
- Confirm a failed pawn spawn during login leaves the fixed camera as the
  view target.
- Point the loader at an invalid manifest and confirm the red error text is
  readable and scrollable when long.
- Package the project and confirm `Content/MoonAnchor` is staged and readable
  through UFS from a pak, with Japanese fallback text still rendering.
- Confirm link/junction rejection with a loose content directory on Windows.

## Security notes

Content under `Content/` is JSON data only. The loader is read-only, never
executes content, and rejects unknown fields, unsafe paths, oversized files,
invalid encodings, and links. Keep executable extensions out of the format.

All sample text in this directory is original to this repository.
