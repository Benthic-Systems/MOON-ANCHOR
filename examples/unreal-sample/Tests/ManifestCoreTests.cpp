// Synthetic tests for the portable MOON ANCHOR sample validation core.
//
// Build without Unreal Engine:
//   g++ -std=c++17 -I Source/MoonAnchorSample Tests/ManifestCoreTests.cpp Source/MoonAnchorSample/MoonAnchorManifestCore.cpp
#include "MoonAnchorManifestCore.h"

#include <iostream>
#include <string>
#include <vector>

using namespace MoonAnchorSample;

namespace
{
int Checks = 0;
int Failures = 0;
}

#define EXPECT(Expression) \
    do \
    { \
        ++Checks; \
        if (!(Expression)) \
        { \
            ++Failures; \
            std::cerr << __FILE__ << ":" << __LINE__ << ": expected " #Expression "\n"; \
        } \
    } while (false)

#define EXPECT_OK(Result) EXPECT((Result).bOk)
#define EXPECT_FAIL(Result) \
    do \
    { \
        const auto& Evaluated = (Result); \
        EXPECT(!Evaluated.bOk); \
        EXPECT(!Evaluated.Error.empty()); \
    } while (false)

namespace
{
std::string Quote(const std::string& Value)
{
    return "\"" + Value + "\"";
}

std::string Repeat(const std::string& Unit, std::size_t Count)
{
    std::string Result;
    Result.reserve(Unit.size() * Count);
    for (std::size_t Index = 0; Index < Count; ++Index)
    {
        Result += Unit;
    }
    return Result;
}

std::string Manifest(
    const std::string& Version = "1.0.0",
    const std::string& Id = "sample",
    const std::vector<std::string>& Paths = {"one.json"})
{
    std::string List = "[";
    for (std::size_t Index = 0; Index < Paths.size(); ++Index)
    {
        if (Index != 0)
        {
            List += ",";
        }
        List += Quote(Paths[Index]);
    }
    List += "]";
    return "{\"format_version\":" + Quote(Version) +
           ",\"id\":" + Quote(Id) + ",\"content\":" + List + "}";
}

std::string Content(
    const std::string& Title = "Title",
    const std::string& Description = "Description")
{
    return "{\"title\":" + Quote(Title) + ",\"description\":" + Quote(Description) + "}";
}

void ExpectHeaderRejected(const std::string& ManifestText)
{
    std::string Version;
    std::string Id;
    std::vector<std::string> Paths;
    const FValidationResult Result = ReadManifestHeader(ManifestText, Version, Id, Paths);
    EXPECT_FAIL(Result);
}

void ExpectContentRejected(const std::string& ContentText, const std::string& Source = "one.json")
{
    FContentRecord Record;
    const FValidationResult Result = ReadContentFile(Source, ContentText, Record);
    EXPECT_FAIL(Result);
}

void ExpectContentAccepted(const std::string& ContentText, const std::string& Source = "one.json")
{
    FContentRecord Record;
    const FValidationResult Result = ReadContentFile(Source, ContentText, Record);
    if (!Result.bOk)
    {
        std::cerr << "unexpected rejection: " << Result.Error << "\n";
    }
    EXPECT_OK(Result);
}

void TestValidManifest()
{
    const std::vector<FContentFile> Files = {
        {"one.json", Content("First", "One.")},
        {"nested/two.json", Content("Second", "Two.")},
    };
    FManifestData Data;
    const FValidationResult Result = ReadManifest(
        Manifest("1.0.0", "moon-anchor-sample", {"one.json", "nested/two.json"}),
        Files,
        Data);
    EXPECT_OK(Result);
    EXPECT(Data.FormatVersion == "1.0.0");
    EXPECT(Data.Id == "moon-anchor-sample");
    EXPECT(Data.Content.size() == 2);
    EXPECT(Data.Content[0].Source == "one.json");
    EXPECT(Data.Content[0].Title == "First");
    EXPECT(Data.Content[1].Description == "Two.");
}

void TestVersionRules()
{
    ExpectHeaderRejected(Manifest("1.1.0"));
    ExpectHeaderRejected(Manifest("1.2.0"));
    ExpectHeaderRejected(Manifest("2.0.0"));
    ExpectHeaderRejected(Manifest("1.0"));
    ExpectHeaderRejected(Manifest(""));
    ExpectHeaderRejected("{\"id\":\"sample\",\"content\":[\"one.json\"]}");
    ExpectHeaderRejected("{\"format_version\":100,\"id\":\"sample\",\"content\":[\"one.json\"]}");
    ExpectHeaderRejected(
        "{\"format_version\":\"1.0.0\",\"id\":\"sample\",\"content\":[\"one.json\"],"
        "\"operations\":[]}");
}

void TestManifestFieldSet()
{
    ExpectHeaderRejected("{\"format_version\":\"1.0.0\",\"id\":\"sample\"}");
    ExpectHeaderRejected("{\"format_version\":\"1.0.0\",\"content\":[\"one.json\"]}");
    ExpectHeaderRejected("[]");
    ExpectHeaderRejected("\"manifest\"");
    ExpectHeaderRejected(
        "{\"format_version\":\"1.0.0\",\"id\":\"sample\",\"content\":[\"one.json\"],"
        "\"extra\":true}");
}

void TestModIdRules()
{
    const std::vector<std::string> Valid = {
        "a",
        "moon-anchor-sample",
        "a1-b2",
        Repeat("a", 64),
    };
    for (const std::string& Id : Valid)
    {
        std::string Version;
        std::string LoadedId;
        std::vector<std::string> Paths;
        const FValidationResult Result = ReadManifestHeader(Manifest("1.0.0", Id), Version, LoadedId, Paths);
        EXPECT_OK(Result);
        EXPECT(LoadedId == Id);
    }

    const std::vector<std::string> Invalid = {
        "",
        "Moon",
        "1moon",
        "moon_id",
        "moon.space",
        "moon space",
        "con",
        "lpt9",
        Repeat("a", 65),
    };
    for (const std::string& Id : Invalid)
    {
        ExpectHeaderRejected(Manifest("1.0.0", Id));
    }
    ExpectHeaderRejected("{\"format_version\":\"1.0.0\",\"id\":7,\"content\":[\"one.json\"]}");
}

void TestContentListRules()
{
    ExpectHeaderRejected(Manifest("1.0.0", "sample", {}));
    ExpectHeaderRejected(Manifest("1.0.0", "sample", {"one.json", "one.json"}));
    ExpectHeaderRejected("{\"format_version\":\"1.0.0\",\"id\":\"sample\",\"content\":\"one.json\"}");
    ExpectHeaderRejected("{\"format_version\":\"1.0.0\",\"id\":\"sample\",\"content\":[7]}");

    std::vector<std::string> TooMany;
    for (int Index = 0; Index < 101; ++Index)
    {
        TooMany.push_back("file" + std::to_string(Index) + ".json");
    }
    ExpectHeaderRejected(Manifest("1.0.0", "sample", TooMany));

    std::vector<std::string> ExactlyMax;
    for (int Index = 0; Index < 100; ++Index)
    {
        ExactlyMax.push_back("file" + std::to_string(Index) + ".json");
    }
    std::string Version;
    std::string Id;
    std::vector<std::string> Paths;
    EXPECT_OK(ReadManifestHeader(Manifest("1.0.0", "sample", ExactlyMax), Version, Id, Paths));
    EXPECT(Paths.size() == 100);
}

void TestContentPathRules()
{
    const std::vector<std::string> Unsafe = {
        "../one.json",
        "/one.json",
        "C:/one.json",
        "a\\one.json",
        "a//one.json",
        "./one.json",
        "one.py",
        "CON.json",
        "content/CON/data.json",
        "One.json",
        "one.json:stream",
        "one..json",
        "manifest.json",
        "",
    };
    for (const std::string& Path : Unsafe)
    {
        ExpectHeaderRejected(Manifest("1.0.0", "sample", {Path}));
    }

    std::string Version;
    std::string Id;
    std::vector<std::string> Paths;
    EXPECT_OK(ReadManifestHeader(
        Manifest("1.0.0", "sample", {"a.json", "dir/sub/file_1-2.json"}),
        Version,
        Id,
        Paths));
    EXPECT(Paths.size() == 2);
}

void TestContentDocumentRules()
{
    ExpectContentRejected("{}");
    ExpectContentRejected("{\"title\":\"Title\"}");
    ExpectContentRejected("{\"title\":\"Title\",\"description\":\"Text\",\"script\":\"code\"}");
    ExpectContentRejected("[]");
    ExpectContentRejected("null");
    ExpectContentRejected("{\"title\":7,\"description\":\"Text\"}");
    ExpectContentRejected("{\"title\":true,\"description\":\"Text\"}");
    ExpectContentRejected("{\"title\":\"Title\",\"description\":null}");
    ExpectContentRejected(Content("", "Text"));
    ExpectContentRejected(Content("   ", "Text"));
    ExpectContentRejected("{\"title\":\"\\u0009\",\"description\":\"Text\"}");
    ExpectContentRejected(Content("\\u0000", "Text"));
    ExpectContentRejected("{\"title\":\"\\u00A0\",\"description\":\"Text\"}");
    ExpectContentRejected("{\"title\":\"\\u2003\",\"description\":\"Text\"}");
    ExpectContentRejected("{\"title\":\"\\u3000\",\"description\":\"Text\"}");

    ExpectContentAccepted(Content(Repeat("a", 2000), "Text"));
    ExpectContentRejected(Content(Repeat("a", 2001), "Text"));
    ExpectContentAccepted(Content("Title", Repeat("\xC3\xA9", 2000)));
    ExpectContentRejected(Content("Title", Repeat("\xC3\xA9", 2001)));
    ExpectContentAccepted(Content("x\u00A0", "Text"));
    ExpectContentAccepted(Content("line\\nbreak", "Text"));
    ExpectContentAccepted(Content("\\uD83D\\uDE00", "Text"));
    ExpectContentRejected(Content("\\uD800", "Text"));
    ExpectContentRejected(Content("\\uDC00", "Text"));
}

void TestJsonSyntax()
{
    ExpectContentRejected("{");
    ExpectContentRejected("{\"title\":\"a\",\"description\":\"b\",}");
    ExpectContentRejected("{\"title\":\"a\",\"title\":\"b\",\"description\":\"c\"}");
    ExpectContentRejected("{\"tit\\u006Ce\":\"a\",\"title\":\"b\",\"description\":\"c\"}");
    ExpectContentRejected("{\"title\":\"a\",\"description\":\"b\"} trailing");
    ExpectContentRejected("{\"title\":\"\\x\",\"description\":\"b\"}");
    ExpectContentRejected("{\"title\":\"line\nbreak\",\"description\":\"b\"}");
    ExpectContentRejected("{\"title\":01,\"description\":\"b\"}");
    ExpectContentRejected("{\"title\":NaN,\"description\":\"b\"}");
    ExpectContentRejected("\xEF\xBB\xBF" "{\"title\":\"a\",\"description\":\"b\"}");
}

void TestUtf8Rules()
{
    ExpectContentRejected(std::string("{\"title\":\"\xFF\",\"description\":\"b\"}"));
    ExpectContentRejected(std::string("{\"title\":\"\xC0\xAF\",\"description\":\"b\"}"));
    ExpectContentRejected(std::string("{\"title\":\"\xED\xA0\x80\",\"description\":\"b\"}"));

    std::string Version;
    std::string Id;
    std::vector<std::string> Paths;
    EXPECT_FAIL(ReadManifestHeader(std::string("{\"format_version\":\"1.0.0\",\"id\":\"\xFF\",\"content\":[\"one.json\"]}"), Version, Id, Paths));
}

void TestLimits()
{
    const std::string Padded = Manifest() + std::string(MaxJsonBytes, ' ');
    ExpectHeaderRejected(Padded);

    ExpectContentRejected(Content() + std::string(MaxJsonBytes, ' '));
    ExpectContentAccepted(Content());
}

void TestFileListRules()
{
    FManifestData Data;
    const std::string ManifestText = Manifest("1.0.0", "sample", {"one.json", "two.json"});
    EXPECT_FAIL(ReadManifest(ManifestText, {{"one.json", Content()}}, Data));
    EXPECT_FAIL(ReadManifest(
        ManifestText,
        {{"one.json", Content()}, {"two.json", Content()}, {"three.json", Content()}},
        Data));
    EXPECT_FAIL(ReadManifest(
        ManifestText,
        {{"one.json", Content()}, {"wrong.json", Content()}},
        Data));
    EXPECT_FAIL(ReadManifest(
        ManifestText,
        {{"two.json", Content()}, {"one.json", Content()}},
        Data));
}

void TestDepthLimit()
{
    std::string Nested = "{\"title\":";
    for (int Index = 0; Index < 200; ++Index)
    {
        Nested += "[";
    }
    Nested += "\"x\"";
    for (int Index = 0; Index < 200; ++Index)
    {
        Nested += "]";
    }
    Nested += ",\"description\":\"Text\"}";
    ExpectContentRejected(Nested);
}

void ExpectLines(
    const std::vector<std::string>& Actual,
    const std::vector<std::string>& Expected)
{
    EXPECT(Actual.size() == Expected.size());
    if (Actual.size() != Expected.size())
    {
        return;
    }
    for (std::size_t Index = 0; Index < Expected.size(); ++Index)
    {
        if (Actual[Index] != Expected[Index])
        {
            std::cerr << "line " << Index << ": got '" << Actual[Index]
                      << "', expected '" << Expected[Index] << "'\n";
        }
        EXPECT(Actual[Index] == Expected[Index]);
    }
}

void TestWrapText()
{
    ExpectLines(WrapText("", 10), {""});
    ExpectLines(WrapText("one two three", 7), {"one two", "three"});
    ExpectLines(WrapText("abcdefgh", 3), {"abc", "def", "gh"});
    ExpectLines(WrapText("a\n\nb", 10), {"a", "", "b"});
    ExpectLines(WrapText("a\n", 10), {"a", ""});
    ExpectLines(WrapText("one two", 0), {"one two"});
    ExpectLines(WrapText("  a   b  ", 10), {"a   b"});
    ExpectLines(
        WrapText(std::string("\xC3\xA9\xC3\xA9\xC3\xA9\xC3\xA9"), 2),
        {"\xC3\xA9\xC3\xA9", "\xC3\xA9\xC3\xA9"});
    ExpectLines(WrapText("word", 4), {"word"});
    ExpectLines(WrapText("word", 5), {"word"});
    ExpectLines(WrapText("a b c", 1), {"a", "b", "c"});
    ExpectLines(
        WrapText("A \xE2\x80\xAE\xD9\x85   \xE2\x80\xAC 1", 9),
        {"A \xE2\x80\xAE\xD9\x85", "1"});
    ExpectLines(
        WrapText("A \xE2\x80\xAE\xD9\x85   \xE2\x80\x8C\xE2\x80\xAC 1", 9),
        {"A \xE2\x80\xAE\xD9\x85", "1"});
    ExpectLines(
        WrapText("First\xE2\x80\xA8" "Second", 100),
        {"First", "Second"});
}

void TestNormalizeLineBreaks()
{
    EXPECT(NormalizeLineBreaks("a<br>b") == "a\nb");
    EXPECT(NormalizeLineBreaks("a<BR>b") == "a\nb");
    EXPECT(NormalizeLineBreaks("a<br/>b") == "a\nb");
    EXPECT(NormalizeLineBreaks("a<br />b") == "a\nb");
    EXPECT(NormalizeLineBreaks("a\r\nb\rc") == "a\nb\nc");
    EXPECT(NormalizeLineBreaks("a\xE2\x80\xA8" "b") == "a\xE2\x80\xA8" "b");
    EXPECT(NormalizeLineBreaks("a\xE2\x80\xA9" "b") == "a\nb");
    EXPECT(NormalizeLineBreaks("a<brb>c") == "a<brb>c");
    EXPECT(NormalizeLineBreaks("a<bravo>b") == "a<bravo>b");
    EXPECT(NormalizeLineBreaks("a<br") == "a<br");
    EXPECT(NormalizeLineBreaks("").empty());
    ExpectLines(WrapText("one<br>two", 20), {"one", "two"});
    ExpectLines(WrapText("one<br />two<br/>three", 20), {"one", "two", "three"});
}

void TestWrapTextToWidth()
{
    const auto Measure = [](const std::string& Text, std::size_t Start, std::size_t End) {
        float Width = 0.0f;
        for (std::size_t Index = Start; Index < End;)
        {
            const unsigned char Lead = static_cast<unsigned char>(Text[Index]);
            if (Text.compare(Index, 3, "\xE2\x84\x96") == 0)
            {
                Width += 3.0f;
                Index += 3;
            }
            else if (Lead < 0x80)
            {
                Width += 1.0f;
                ++Index;
            }
            else
            {
                const std::size_t Length =
                    (Lead & 0xE0) == 0xC0 ? 2 : (Lead & 0xF0) == 0xE0 ? 3 : 4;
                Width += 2.0f;
                Index += Length;
            }
        }
        return Width;
    };

    const std::string Wide = "\xE2\x84\x96";
    ExpectLines(WrapTextToWidth("abc def", 5.0f, Measure), {"abc", "def"});
    ExpectLines(WrapTextToWidth("one two three", 7.0f, Measure), {"one two", "three"});
    ExpectLines(WrapTextToWidth("a" + Wide + "b", 4.0f, Measure), {"a" + Wide, "b"});
    ExpectLines(WrapTextToWidth(Wide + "a", 2.0f, Measure), {Wide, "a"});
    ExpectLines(WrapTextToWidth("abcdef", 2.0f, Measure), {"ab", "cd", "ef"});
    ExpectLines(WrapTextToWidth("one<br>two", 20.0f, Measure), {"one", "two"});
    ExpectLines(WrapTextToWidth("", 10.0f, Measure), {""});
    ExpectLines(WrapTextToWidth("abc", 0.0f, Measure), {"abc"});
    ExpectLines(WrapTextToWidth("a\n\nb", 10.0f, Measure), {"a", "", "b"});

    const std::string EnSpace = "\xE2\x80\x82";
    const std::string Arabic = "\xD9\x85\xD8\xB1\xD8\xAD\xD8\xA8\xD8\xA7";
    ExpectLines(
        WrapTextToWidth("abc" + EnSpace + "def", 5.0f, Measure),
        {"abc", "def"});
    ExpectLines(WrapTextToWidth("abc" + EnSpace, 100.0f, Measure), {"abc"});
    ExpectLines(
        WrapTextToWidth("abc" + std::string("\xC2\xA0"), 100.0f, Measure),
        {"abc" + std::string("\xC2\xA0")});
    ExpectLines(
        WrapTextToWidth(Arabic + EnSpace + "hello", 12.0f, Measure),
        {Arabic, "hello"});

    const std::string FigureSpace = "\xE2\x80\x87";
    ExpectLines(
        WrapText("X 12" + FigureSpace + "345", 6),
        {"X", "12" + FigureSpace + "345"});
}

void TestLineSeparatorOffsets()
{
    std::size_t MaxStart = 0;
    const auto RecordingMeasure =
        [&MaxStart](const std::string&, std::size_t Start, std::size_t) {
            if (Start > MaxStart)
            {
                MaxStart = Start;
            }
            return 1.0f;
        };

    ExpectLines(
        WrapTextToWidth("iiii\xE2\x80\xA8" "WWWW", 100.0f, RecordingMeasure),
        {"iiii", "WWWW"});
    EXPECT(MaxStart == 7);
}

void TestIsolateStripping()
{
    const std::string LRI = "\xE2\x81\xA6";
    const std::string RLI = "\xE2\x81\xA7";
    const std::string FSI = "\xE2\x81\xA8";
    const std::string PDI = "\xE2\x81\xA9";
    const std::string Arabic = "\xD9\x85\xD8\xB1\xD8\xAD\xD8\xA8\xD8\xA7";

    EXPECT(RemoveIsolatedText("hello") == "hello");
    EXPECT(RemoveIsolatedText(RLI + Arabic + PDI + " hello") == " hello");
    EXPECT(RemoveIsolatedText(LRI + "abc" + PDI + " " + Arabic) == " " + Arabic);
    EXPECT(RemoveIsolatedText(FSI + RLI + "x" + PDI + "y" + PDI + "z") == "z");
    EXPECT(RemoveIsolatedText("a" + RLI + "bcd") == "a");
    EXPECT(RemoveIsolatedText("a" + PDI + "b") == "ab");
    EXPECT(RemoveIsolatedText(LRI + "x" + PDI + RLI + "y" + PDI + "z") == "z");
    EXPECT(RemoveIsolatedText("").empty());
}

void TestTrailingBidiWhitespace()
{
    const std::string EnSpace = "\xE2\x80\x82";
    const std::string Nbsp = "\xC2\xA0";
    const std::string FigureSpace = "\xE2\x80\x87";
    const std::string RLI = "\xE2\x81\xA7";
    const std::string PDI = "\xE2\x81\xA9";

    EXPECT(TrimTrailingBidiWhitespace("abc") == "abc");
    EXPECT(TrimTrailingBidiWhitespace("abc   ") == "abc");
    EXPECT(TrimTrailingBidiWhitespace("abc" + EnSpace) == "abc");
    EXPECT(TrimTrailingBidiWhitespace("abc" + Nbsp) == "abc" + Nbsp);
    EXPECT(TrimTrailingBidiWhitespace("abc" + FigureSpace) == "abc" + FigureSpace);
    EXPECT(TrimTrailingBidiWhitespace("A " + RLI + "\xD9\x85 " + PDI) == "A " + RLI + "\xD9\x85");
    EXPECT(TrimTrailingBidiWhitespace("A" + EnSpace + PDI) == "A");
    EXPECT(TrimTrailingBidiWhitespace("A" + RLI + "\xD9\x85" + PDI) == "A" + RLI + "\xD9\x85" + PDI);
    EXPECT(TrimTrailingBidiWhitespace(EnSpace + EnSpace).empty());
    EXPECT(TrimTrailingBidiWhitespace("").empty());

    const std::string RLO = "\xE2\x80\xAE";
    const std::string PDF = "\xE2\x80\xAC";
    const std::string Zwnj = "\xE2\x80\x8C";
    EXPECT(TrimTrailingBidiWhitespace("A " + RLO + "\xD9\x85   " + PDF) == "A " + RLO + "\xD9\x85");
    EXPECT(TrimTrailingBidiWhitespace("A  " + Zwnj) == "A");
}

void TestTrailingBidiSplit()
{
    const std::string EnSpace = "\xE2\x80\x82";
    const std::string FigureSpace = "\xE2\x80\x87";
    const std::string Nbsp = "\xC2\xA0";
    const std::string RLI = "\xE2\x81\xA7";
    const std::string PDI = "\xE2\x81\xA9";

    FBidiLineSplit Split = SplitTrailingBidiSequence("abc");
    EXPECT(Split.Content == "abc");
    EXPECT(Split.Trailing.empty());

    Split = SplitTrailingBidiSequence("abc " + EnSpace);
    EXPECT(Split.Content == "abc");
    EXPECT(Split.Trailing == " " + EnSpace);

    Split = SplitTrailingBidiSequence("A " + RLI + "\xD9\x85" + FigureSpace + PDI);
    EXPECT(Split.Content == "A " + RLI + "\xD9\x85");
    EXPECT(Split.Trailing == FigureSpace + PDI);

    Split = SplitTrailingBidiSequence("abc" + Nbsp);
    EXPECT(Split.Content == "abc" + Nbsp);
    EXPECT(Split.Trailing.empty());

    const std::string RLO = "\xE2\x80\xAE";
    const std::string PDF = "\xE2\x80\xAC";
    const std::string Zwnj = "\xE2\x80\x8C";
    Split = SplitTrailingBidiSequence("A " + RLO + "\xD9\x85" + FigureSpace + PDF);
    EXPECT(Split.Content == "A " + RLO + "\xD9\x85");
    EXPECT(Split.Trailing == FigureSpace + PDF);

    Split = SplitTrailingBidiSequence("A " + RLO + "\xD9\x85" + FigureSpace + Zwnj + PDF);
    EXPECT(Split.Content == "A " + RLO + "\xD9\x85");
    EXPECT(Split.Trailing == FigureSpace + Zwnj + PDF);

    Split = SplitTrailingBidiSequence(RLO + "abc");
    EXPECT(Split.Content == RLO + "abc");
    EXPECT(Split.Trailing.empty());
}

void TestFigureSpaceWrapping()
{
    const std::string FigureSpace = "\xE2\x80\x87";
    const std::vector<std::string> Lines = WrapText("12" + FigureSpace + "345", 3);
    std::string Joined;
    for (const std::string& Line : Lines)
    {
        Joined += Line;
        EXPECT(!(Line.size() >= FigureSpace.size() &&
                 Line.compare(Line.size() - FigureSpace.size(), FigureSpace.size(), FigureSpace) == 0));
    }
    EXPECT(Joined == "12" + FigureSpace + "345");
}

void TestWordJoinerWrapping()
{
    const std::string WordJoiner = "\xE2\x81\xA0";
    const auto MeasureJoinerZero = [](const std::string& Text, std::size_t Start, std::size_t End) {
        float Width = 0.0f;
        for (std::size_t Index = Start; Index < End;)
        {
            if (Text.compare(Index, 3, "\xE2\x81\xA0") == 0)
            {
                Index += 3;
                continue;
            }
            const unsigned char Lead = static_cast<unsigned char>(Text[Index]);
            const std::size_t Length =
                (Lead & 0xE0) == 0xC0 ? 2 :
                (Lead & 0xF0) == 0xE0 ? 3 :
                (Lead & 0xF8) == 0xF0 ? 4 : 1;
            Width += 1.0f;
            Index += Length;
        }
        return Width;
    };

    const std::vector<std::string> Lines =
        WrapTextToWidth("12" + WordJoiner + "345", 2.0f, MeasureJoinerZero);
    std::string Joined;
    for (const std::string& Line : Lines)
    {
        Joined += Line;
        EXPECT(!(Line.size() >= WordJoiner.size() &&
                 Line.compare(Line.size() - WordJoiner.size(), WordJoiner.size(), WordJoiner) == 0));
    }
    EXPECT(Joined == "12" + WordJoiner + "345");

    ExpectLines(
        WrapTextToWidth("abc 10 " + WordJoiner + "kg", 7.0f, MeasureJoinerZero),
        {"abc", "10 " + WordJoiner + "kg"});
    ExpectLines(
        WrapTextToWidth("abc 10 " + WordJoiner + "kg", 6.0f, MeasureJoinerZero),
        {"abc", "10 " + WordJoiner + "kg"});
    ExpectLines(
        WrapTextToWidth("123 " + WordJoiner + "kg", 4.0f, MeasureJoinerZero),
        {"12", "3 " + WordJoiner + "kg"});
}

void TestScrollBounds()
{
    FScrollBounds Bounds = ComputeScrollBounds(100.0f, 500.0f);
    EXPECT(Bounds.Min == -50.0f);
    EXPECT(Bounds.Max == -50.0f);

    Bounds = ComputeScrollBounds(2000.0f, 500.0f);
    EXPECT(Bounds.Min == -1500.0f);
    EXPECT(Bounds.Max == -500.0f);

    Bounds = ComputeScrollBounds(0.0f, 100.0f);
    EXPECT(Bounds.Min == 0.0f);
    EXPECT(Bounds.Max == 0.0f);

    Bounds = ComputeScrollBounds(-10.0f, -5.0f);
    EXPECT(Bounds.Min == 0.0f);
    EXPECT(Bounds.Max == 0.0f);

    const FScrollBounds Range{ -1000.0f, 0.0f };
    EXPECT(ClampScroll(50.0f, Range) == 0.0f);
    EXPECT(ClampScroll(-500.0f, Range) == -500.0f);
    EXPECT(ClampScroll(-2000.0f, Range) == -1000.0f);
    EXPECT(ClampScroll(5.0f, FScrollBounds{ 10.0f, -10.0f }) == -10.0f);
}

void TestSourceRules()
{
    FContentRecord Record;
    EXPECT_FAIL(ReadContentFile("../one.json", Content(), Record));
    EXPECT_FAIL(ReadContentFile("one.py", Content(), Record));
    EXPECT_FAIL(ReadContentFile("manifest.json", Content(), Record));
}
}

int main()
{
    TestValidManifest();
    TestVersionRules();
    TestManifestFieldSet();
    TestModIdRules();
    TestContentListRules();
    TestContentPathRules();
    TestContentDocumentRules();
    TestJsonSyntax();
    TestUtf8Rules();
    TestLimits();
    TestFileListRules();
    TestDepthLimit();
    TestWrapText();
    TestNormalizeLineBreaks();
    TestWrapTextToWidth();
    TestLineSeparatorOffsets();
    TestIsolateStripping();
    TestTrailingBidiWhitespace();
    TestTrailingBidiSplit();
    TestFigureSpaceWrapping();
    TestWordJoinerWrapping();
    TestScrollBounds();
    TestSourceRules();

    std::cout << Checks << " checks, " << Failures << " failure(s)\n";
    return Failures == 0 ? 0 : 1;
}
