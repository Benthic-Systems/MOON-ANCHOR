// Portable MOON ANCHOR sample manifest and content validation.
//
// This header deliberately has no Unreal Engine dependencies. The Unreal
// module and the plain C++17 test harness compile the same rules, so the
// import boundary can be verified without an engine installation.
#pragma once

#include <cstddef>
#include <functional>
#include <string>
#include <vector>

namespace MoonAnchorSample
{
constexpr std::size_t MaxContentFiles = 100;
constexpr std::size_t MaxTextLength = 2000;
constexpr std::size_t MaxJsonBytes = 64 * 1024;

struct FValidationResult
{
    bool bOk = false;
    std::string Error;

    static FValidationResult Ok();
    static FValidationResult Fail(std::string InError);
};

/** One content file read from disk, keyed by its manifest-relative path. */
struct FContentFile
{
    std::string Source;
    std::string Text;
};

/** One validated content entry in the fixed structure used by the sample. */
struct FContentRecord
{
    std::string Source;
    std::string Title;
    std::string Description;
};

/** A fully validated manifest and its content, in manifest order. */
struct FManifestData
{
    std::string FormatVersion;
    std::string Id;
    std::vector<FContentRecord> Content;
};

/**
 * Parse and check only the manifest header.
 *
 * The sample loader accepts content-only format 1.0.0 manifests and rejects
 * operations/payload versions it cannot display.
 */
FValidationResult ReadManifestHeader(
    const std::string& ManifestText,
    std::string& OutFormatVersion,
    std::string& OutId,
    std::vector<std::string>& OutContentPaths);

/** Parse and check one content document, enforcing the path and data rules. */
FValidationResult ReadContentFile(
    const std::string& Source,
    const std::string& ContentText,
    FContentRecord& OutRecord);

/** Validate a complete manifest and its content files in declared order. */
FValidationResult ReadManifest(
    const std::string& ManifestText,
    const std::vector<FContentFile>& ContentFiles,
    FManifestData& OutManifest);

/**
 * Normalize display line breaks.
 *
 * CRLF, lone CR, and U+2029 PARAGRAPH SEPARATOR become LF, and the
 * HTML-style tags UE text renders as breaks (<br>, <br/>, <br />,
 * case-insensitive) become LF. U+2028 LINE SEPARATOR is kept: bidi
 * formatting continues across it while wrapping breaks there.
 */
std::string NormalizeLineBreaks(const std::string& Text);

/**
 * Remove Unicode isolate controls and the text they isolate.
 *
 * UAX#9 rule P2 skips characters between an isolate initiator (LRI, RLI,
 * FSI) and its matching PDI when determining the paragraph direction. The
 * engine's base-direction helper does not, so callers pass display text
 * through this first. Nested isolates are matched; an unmatched initiator
 * removes the rest of the text, and stray PDIs are dropped.
 */
std::string RemoveIsolatedText(const std::string& Text);

/**
 * Trim the trailing sequence that UAX#9 L1 resets at a line end.
 *
 * This covers the bidirectional classes WS, S, and B (for example U+2002)
 * together with surrounding isolate formatting characters (LRI, RLI, FSI,
 * PDI) and explicit formatting controls (LRE, RLE, PDF, LRO, RLO) that UAX#9
 * X9 removes from reordering. Non-breaking spaces such as U+2007 are kept:
 * UAX#14 forbids a break there, so they stay attached to their text.
 * Wrapping applies it to every line, so trailing whitespace cannot be drawn
 * at the wrong visual end of a wrapped line.
 */
std::string TrimTrailingBidiWhitespace(const std::string& Text);

/** A line split into content and its UAX#9 L1 trailing sequence. */
struct FBidiLineSplit
{
    std::string Content;
    std::string Trailing;
};

/**
 * Split the UAX#9 L1 trailing sequence from a line.
 *
 * Trailing is the suffix made of bidirectional whitespace (WS, S, B),
 * isolate formatting characters (LRI, RLI, FSI, PDI), the explicit
 * formatting controls (LRE, RLE, PDF, LRO, RLO), and boundary neutrals
 * (including ZWNJ and ZWJ) that UAX#9 X9 removes from reordering. Display
 * code draws that suffix in the paragraph direction instead of leaving each
 * character in its resolved run; joiners stay in the suffix so shaping still
 * sees them. Non-breaking spaces that are not bidi whitespace (U+00A0,
 * U+202F) are not part of the sequence.
 */
FBidiLineSplit SplitTrailingBidiSequence(const std::string& Text);

/**
 * Wrap display text into lines of at most MaxColumns Unicode code points.
 *
 * Line breaks are normalized first (see NormalizeLineBreaks). A value of 0
 * disables wrapping but still splits explicit newlines. UTF-8 sequences are
 * never split.
 */
std::vector<std::string> WrapText(const std::string& Text, std::size_t MaxColumns);

/** Measures the display width of the UTF-8 range [Start, End) in Paragraph. */
using FTextMeasure = std::function<float(
    const std::string& Paragraph,
    std::size_t Start,
    std::size_t End)>;

/**
 * Wrap display text into lines no wider than MaxWidth.
 *
 * Line breaks are normalized first, and U+2028 LINE SEPARATOR forces a break
 * without ending the bidi paragraph. The callback measures each candidate
 * line with the real display font, so wide glyphs and kerning are accounted
 * for.
 * A single code point wider than MaxWidth gets its own line so progress is
 * guaranteed.
 */
std::vector<std::string> WrapTextToWidth(
    const std::string& Text,
    float MaxWidth,
    const FTextMeasure& Measure);

/** Vertical scroll range for content laid out downward from Z=0. */
struct FScrollBounds
{
    float Min = 0.0f;
    float Max = 0.0f;
};

/**
 * Compute the camera scroll range for a content height and half-view height.
 *
 * Content shorter than the view is centered (Min == Max). Taller content can
 * scroll from the top (Max = 0) to the bottom (Min = -(Height - view)).
 */
FScrollBounds ComputeScrollBounds(float ContentHeight, float ViewHalfHeight);

/** Clamp a scroll position to the given bounds. */
float ClampScroll(float Value, const FScrollBounds& Bounds);
}
