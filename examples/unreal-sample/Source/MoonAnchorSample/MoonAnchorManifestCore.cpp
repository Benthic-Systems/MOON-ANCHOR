#include "MoonAnchorManifestCore.h"

#include <cctype>
#include <cstdint>
#include <initializer_list>
#include <set>
#include <utility>

namespace MoonAnchorSample
{
namespace
{
constexpr int MaxJsonDepth = 128;

bool IsAsciiWhitespace(char Character)
{
    return Character == ' ' || Character == '\t' || Character == '\n' || Character == '\r';
}

bool IsValidUtf8(const std::string& Text, std::size_t& OutBadOffset)
{
    const unsigned char* Data = reinterpret_cast<const unsigned char*>(Text.data());
    const std::size_t Size = Text.size();
    std::size_t Index = 0;
    while (Index < Size)
    {
        const unsigned char Lead = Data[Index];
        if (Lead <= 0x7F)
        {
            ++Index;
            continue;
        }

        std::size_t Length = 0;
        std::uint32_t CodePoint = 0;
        std::uint32_t Minimum = 0;
        if (Lead >= 0xC2 && Lead <= 0xDF)
        {
            Length = 2;
            CodePoint = Lead & 0x1F;
            Minimum = 0x80;
        }
        else if (Lead >= 0xE0 && Lead <= 0xEF)
        {
            Length = 3;
            CodePoint = Lead & 0x0F;
            Minimum = 0x800;
        }
        else if (Lead >= 0xF0 && Lead <= 0xF4)
        {
            Length = 4;
            CodePoint = Lead & 0x07;
            Minimum = 0x10000;
        }
        else
        {
            OutBadOffset = Index;
            return false;
        }

        if (Index + Length > Size)
        {
            OutBadOffset = Index;
            return false;
        }
        for (std::size_t Offset = 1; Offset < Length; ++Offset)
        {
            const unsigned char Next = Data[Index + Offset];
            if ((Next & 0xC0) != 0x80)
            {
                OutBadOffset = Index;
                return false;
            }
            CodePoint = (CodePoint << 6) | (Next & 0x3F);
        }
        if (CodePoint < Minimum || CodePoint > 0x10FFFF ||
            (CodePoint >= 0xD800 && CodePoint <= 0xDFFF))
        {
            OutBadOffset = Index;
            return false;
        }
        Index += Length;
    }
    return true;
}

void AppendUtf8(std::string& Out, std::uint32_t CodePoint)
{
    if (CodePoint <= 0x7F)
    {
        Out.push_back(static_cast<char>(CodePoint));
    }
    else if (CodePoint <= 0x7FF)
    {
        Out.push_back(static_cast<char>(0xC0 | (CodePoint >> 6)));
        Out.push_back(static_cast<char>(0x80 | (CodePoint & 0x3F)));
    }
    else if (CodePoint <= 0xFFFF)
    {
        Out.push_back(static_cast<char>(0xE0 | (CodePoint >> 12)));
        Out.push_back(static_cast<char>(0x80 | ((CodePoint >> 6) & 0x3F)));
        Out.push_back(static_cast<char>(0x80 | (CodePoint & 0x3F)));
    }
    else
    {
        Out.push_back(static_cast<char>(0xF0 | (CodePoint >> 18)));
        Out.push_back(static_cast<char>(0x80 | ((CodePoint >> 12) & 0x3F)));
        Out.push_back(static_cast<char>(0x80 | ((CodePoint >> 6) & 0x3F)));
        Out.push_back(static_cast<char>(0x80 | (CodePoint & 0x3F)));
    }
}

std::size_t CountCodePoints(const std::string& Text)
{
    std::size_t Count = 0;
    for (const unsigned char Character : Text)
    {
        if ((Character & 0xC0) != 0x80)
        {
            ++Count;
        }
    }
    return Count;
}

bool IsBidiWhitespace(std::uint32_t CodePoint)
{
    // UAX#9 L1 resets characters with bidirectional class WS, S, or B.
    return (CodePoint >= 0x09 && CodePoint <= 0x0D) ||
           (CodePoint >= 0x1C && CodePoint <= 0x20) ||
           CodePoint == 0x85 || CodePoint == 0x1680 ||
           (CodePoint >= 0x2000 && CodePoint <= 0x200A) ||
           CodePoint == 0x2028 || CodePoint == 0x2029 ||
           CodePoint == 0x205F || CodePoint == 0x3000;
}

bool IsNonBreakingSpace(std::uint32_t CodePoint)
{
    // UAX#14 class GL: these spaces never provide a line break.
    return CodePoint == 0x00A0 || CodePoint == 0x2007 || CodePoint == 0x202F;
}

bool IsLineBreakSpace(std::uint32_t CodePoint)
{
    return IsBidiWhitespace(CodePoint) && !IsNonBreakingSpace(CodePoint);
}

bool IsIsolateControl(std::uint32_t CodePoint)
{
    return CodePoint >= 0x2066 && CodePoint <= 0x2069;
}

bool IsBidiFormattingControl(std::uint32_t CodePoint)
{
    // X9 removes explicit embeddings and overrides from reordering; isolates
    // are handled by L1 alongside whitespace.
    return IsIsolateControl(CodePoint) ||
           (CodePoint >= 0x202A && CodePoint <= 0x202E);
}

bool IsBoundaryNeutral(std::uint32_t CodePoint)
{
    // X9 also removes boundary neutrals from reordering. Joiners are kept in
    // the display suffix so shaping still sees them.
    return CodePoint == 0x00AD || CodePoint == 0x180E ||
           (CodePoint >= 0x200B && CodePoint <= 0x200D) ||
           (CodePoint >= 0x2060 && CodePoint <= 0x2064) ||
           (CodePoint >= 0x206A && CodePoint <= 0x206F) ||
           CodePoint == 0xFEFF;
}

bool IsBidiTransparent(std::uint32_t CodePoint)
{
    return IsBidiFormattingControl(CodePoint) || IsBoundaryNeutral(CodePoint);
}

bool IsUnicodeWhitespace(std::uint32_t CodePoint)
{
    // Matches Python str.isspace(), which the Python validator uses.
    if ((CodePoint >= 0x09 && CodePoint <= 0x0D) ||
        (CodePoint >= 0x1C && CodePoint <= 0x20) ||
        CodePoint == 0x85 || CodePoint == 0xA0 || CodePoint == 0x1680 ||
        (CodePoint >= 0x2000 && CodePoint <= 0x200A) ||
        CodePoint == 0x2028 || CodePoint == 0x2029 || CodePoint == 0x202F ||
        CodePoint == 0x205F || CodePoint == 0x3000)
    {
        return true;
    }
    return false;
}

bool HasNonWhitespace(const std::string& Text)
{
    const unsigned char* Data = reinterpret_cast<const unsigned char*>(Text.data());
    std::size_t Index = 0;
    while (Index < Text.size())
    {
        const unsigned char Lead = Data[Index];
        std::size_t Length = 1;
        std::uint32_t CodePoint = Lead;
        if ((Lead & 0xE0) == 0xC0)
        {
            Length = 2;
            CodePoint = Lead & 0x1F;
        }
        else if ((Lead & 0xF0) == 0xE0)
        {
            Length = 3;
            CodePoint = Lead & 0x0F;
        }
        else if ((Lead & 0xF8) == 0xF0)
        {
            Length = 4;
            CodePoint = Lead & 0x07;
        }
        for (std::size_t Offset = 1; Offset < Length; ++Offset)
        {
            CodePoint = (CodePoint << 6) | (Data[Index + Offset] & 0x3F);
        }
        if (!IsUnicodeWhitespace(CodePoint))
        {
            return true;
        }
        Index += Length;
    }
    return false;
}

struct FJsonValue
{
    enum class EType
    {
        Object,
        Array,
        String,
        Number,
        Boolean,
        Null
    };

    EType Type = EType::Null;
    std::string String;
    bool Boolean = false;
    std::vector<FJsonValue> Array;
    std::vector<std::pair<std::string, FJsonValue>> Object;

    const FJsonValue* Find(const std::string& Key) const
    {
        for (const auto& Member : Object)
        {
            if (Member.first == Key)
            {
                return &Member.second;
            }
        }
        return nullptr;
    }
};

class FJsonParser
{
public:
    explicit FJsonParser(const std::string& InText)
        : Text(InText)
    {
    }

    bool Parse(FJsonValue& OutValue, std::string& OutError)
    {
        std::size_t BadOffset = 0;
        if (!IsValidUtf8(Text, BadOffset))
        {
            OutError = "invalid UTF-8 at byte " + std::to_string(BadOffset);
            return false;
        }
        if (!ParseValue(OutValue, 0))
        {
            OutError = Error;
            return false;
        }
        SkipWhitespace();
        if (!AtEnd())
        {
            return FailWith(OutError, "unexpected trailing data");
        }
        return true;
    }

private:
    const std::string& Text;
    std::size_t Position = 0;
    std::string Error;

    bool AtEnd() const
    {
        return Position >= Text.size();
    }

    char Peek() const
    {
        return Text[Position];
    }

    void SkipWhitespace()
    {
        while (!AtEnd() && IsAsciiWhitespace(Text[Position]))
        {
            ++Position;
        }
    }

    std::string Describe(const std::string& Message) const
    {
        std::size_t Line = 1;
        std::size_t Column = 1;
        for (std::size_t Index = 0; Index < Position && Index < Text.size(); ++Index)
        {
            if (Text[Index] == '\n')
            {
                ++Line;
                Column = 1;
            }
            else
            {
                ++Column;
            }
        }
        return Message + " at line " + std::to_string(Line) + ", column " + std::to_string(Column);
    }

    bool Fail(const std::string& Message)
    {
        Error = Describe(Message);
        return false;
    }

    bool FailWith(std::string& OutError, const std::string& Message)
    {
        OutError = Describe(Message);
        return false;
    }

    bool ParseValue(FJsonValue& OutValue, int Depth)
    {
        SkipWhitespace();
        if (AtEnd())
        {
            return Fail("unexpected end of JSON");
        }
        switch (Peek())
        {
        case '{':
            return ParseObject(OutValue, Depth);
        case '[':
            return ParseArray(OutValue, Depth);
        case '"':
            OutValue.Type = FJsonValue::EType::String;
            return ParseString(OutValue.String);
        case 't':
            OutValue.Type = FJsonValue::EType::Boolean;
            OutValue.Boolean = true;
            return ParseLiteral("true");
        case 'f':
            OutValue.Type = FJsonValue::EType::Boolean;
            OutValue.Boolean = false;
            return ParseLiteral("false");
        case 'n':
            OutValue.Type = FJsonValue::EType::Null;
            return ParseLiteral("null");
        default:
            if (Peek() == '-' || (Peek() >= '0' && Peek() <= '9'))
            {
                return ParseNumber(OutValue);
            }
            return Fail("unexpected character");
        }
    }

    bool ParseObject(FJsonValue& OutValue, int Depth)
    {
        if (Depth >= MaxJsonDepth)
        {
            return Fail("JSON nesting is too deep");
        }
        ++Position;
        OutValue.Type = FJsonValue::EType::Object;
        SkipWhitespace();
        if (!AtEnd() && Peek() == '}')
        {
            ++Position;
            return true;
        }
        while (true)
        {
            SkipWhitespace();
            if (AtEnd() || Peek() != '"')
            {
                return Fail("expected an object key");
            }
            std::string Key;
            if (!ParseString(Key))
            {
                return false;
            }
            if (OutValue.Find(Key) != nullptr)
            {
                return Fail("duplicate key: " + Key);
            }
            SkipWhitespace();
            if (AtEnd() || Peek() != ':')
            {
                return Fail("expected ':' after object key");
            }
            ++Position;
            FJsonValue Member;
            if (!ParseValue(Member, Depth + 1))
            {
                return false;
            }
            OutValue.Object.emplace_back(std::move(Key), std::move(Member));
            SkipWhitespace();
            if (AtEnd())
            {
                return Fail("unterminated object");
            }
            if (Peek() == ',')
            {
                ++Position;
                continue;
            }
            if (Peek() == '}')
            {
                ++Position;
                return true;
            }
            return Fail("expected ',' or '}' in object");
        }
    }

    bool ParseArray(FJsonValue& OutValue, int Depth)
    {
        if (Depth >= MaxJsonDepth)
        {
            return Fail("JSON nesting is too deep");
        }
        ++Position;
        OutValue.Type = FJsonValue::EType::Array;
        SkipWhitespace();
        if (!AtEnd() && Peek() == ']')
        {
            ++Position;
            return true;
        }
        while (true)
        {
            FJsonValue Element;
            if (!ParseValue(Element, Depth + 1))
            {
                return false;
            }
            OutValue.Array.push_back(std::move(Element));
            SkipWhitespace();
            if (AtEnd())
            {
                return Fail("unterminated array");
            }
            if (Peek() == ',')
            {
                ++Position;
                continue;
            }
            if (Peek() == ']')
            {
                ++Position;
                return true;
            }
            return Fail("expected ',' or ']' in array");
        }
    }

    bool ParseString(std::string& OutValue)
    {
        ++Position;
        OutValue.clear();
        while (true)
        {
            if (AtEnd())
            {
                return Fail("unterminated string");
            }
            const unsigned char Character = static_cast<unsigned char>(Text[Position]);
            if (Character == '"')
            {
                ++Position;
                return true;
            }
            if (Character < 0x20)
            {
                return Fail("control character in string");
            }
            if (Character == '\\')
            {
                ++Position;
                if (AtEnd())
                {
                    return Fail("unterminated escape");
                }
                const char Escape = Text[Position++];
                switch (Escape)
                {
                case '"':
                    OutValue.push_back('"');
                    break;
                case '\\':
                    OutValue.push_back('\\');
                    break;
                case '/':
                    OutValue.push_back('/');
                    break;
                case 'b':
                    OutValue.push_back('\b');
                    break;
                case 'f':
                    OutValue.push_back('\f');
                    break;
                case 'n':
                    OutValue.push_back('\n');
                    break;
                case 'r':
                    OutValue.push_back('\r');
                    break;
                case 't':
                    OutValue.push_back('\t');
                    break;
                case 'u':
                {
                    std::uint32_t CodePoint = 0;
                    if (!ParseHex4(CodePoint))
                    {
                        return false;
                    }
                    if (CodePoint >= 0xD800 && CodePoint <= 0xDBFF)
                    {
                        if (Position + 1 >= Text.size() || Text[Position] != '\\' || Text[Position + 1] != 'u')
                        {
                            return Fail("high surrogate without a low surrogate");
                        }
                        Position += 2;
                        std::uint32_t Low = 0;
                        if (!ParseHex4(Low))
                        {
                            return false;
                        }
                        if (Low < 0xDC00 || Low > 0xDFFF)
                        {
                            return Fail("high surrogate without a low surrogate");
                        }
                        CodePoint = 0x10000 + ((CodePoint - 0xD800) << 10) + (Low - 0xDC00);
                    }
                    else if (CodePoint >= 0xDC00 && CodePoint <= 0xDFFF)
                    {
                        return Fail("unpaired low surrogate");
                    }
                    AppendUtf8(OutValue, CodePoint);
                    break;
                }
                default:
                    return Fail("invalid escape sequence");
                }
                continue;
            }
            OutValue.push_back(Text[Position++]);
        }
    }

    bool ParseHex4(std::uint32_t& OutValue)
    {
        if (Position + 4 > Text.size())
        {
            return Fail("truncated \\u escape");
        }
        OutValue = 0;
        for (int Index = 0; Index < 4; ++Index)
        {
            const char Digit = Text[Position++];
            OutValue <<= 4;
            if (Digit >= '0' && Digit <= '9')
            {
                OutValue |= static_cast<std::uint32_t>(Digit - '0');
            }
            else if (Digit >= 'a' && Digit <= 'f')
            {
                OutValue |= static_cast<std::uint32_t>(Digit - 'a' + 10);
            }
            else if (Digit >= 'A' && Digit <= 'F')
            {
                OutValue |= static_cast<std::uint32_t>(Digit - 'A' + 10);
            }
            else
            {
                return Fail("invalid \\u escape");
            }
        }
        return true;
    }

    bool ParseLiteral(const char* Literal)
    {
        const std::size_t Length = std::char_traits<char>::length(Literal);
        if (Text.compare(Position, Length, Literal) != 0)
        {
            return Fail("invalid literal");
        }
        Position += Length;
        return true;
    }

    bool ParseNumber(FJsonValue& OutValue)
    {
        const std::size_t Start = Position;
        if (Peek() == '-')
        {
            ++Position;
        }
        if (AtEnd())
        {
            return Fail("truncated number");
        }
        if (Peek() == '0')
        {
            ++Position;
        }
        else if (Peek() >= '1' && Peek() <= '9')
        {
            while (!AtEnd() && Peek() >= '0' && Peek() <= '9')
            {
                ++Position;
            }
        }
        else
        {
            return Fail("invalid number");
        }
        if (!AtEnd() && Peek() == '.')
        {
            ++Position;
            if (AtEnd() || Peek() < '0' || Peek() > '9')
            {
                return Fail("invalid number");
            }
            while (!AtEnd() && Peek() >= '0' && Peek() <= '9')
            {
                ++Position;
            }
        }
        if (!AtEnd() && (Peek() == 'e' || Peek() == 'E'))
        {
            ++Position;
            if (!AtEnd() && (Peek() == '+' || Peek() == '-'))
            {
                ++Position;
            }
            if (AtEnd() || Peek() < '0' || Peek() > '9')
            {
                return Fail("invalid number");
            }
            while (!AtEnd() && Peek() >= '0' && Peek() <= '9')
            {
                ++Position;
            }
        }
        OutValue.Type = FJsonValue::EType::Number;
        OutValue.String = Text.substr(Start, Position - Start);
        return true;
    }
};

bool IsLowerPathCharacter(char Character)
{
    return (Character >= 'a' && Character <= 'z') ||
           (Character >= '0' && Character <= '9') ||
           Character == '_' || Character == '-';
}

std::string UppercaseAscii(const std::string& Text)
{
    std::string Result;
    Result.reserve(Text.size());
    for (const char Character : Text)
    {
        Result.push_back(static_cast<char>(
            std::toupper(static_cast<unsigned char>(Character))));
    }
    return Result;
}

bool IsReservedWindowsName(const std::string& Name)
{
    static const std::set<std::string> Reserved = {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"};
    return Reserved.count(UppercaseAscii(Name)) != 0;
}

FValidationResult ValidateContentPath(const std::string& Path)
{
    if (Path.empty())
    {
        return FValidationResult::Fail("unsafe content path: empty path");
    }

    std::size_t Start = 0;
    while (true)
    {
        const std::size_t Slash = Path.find('/', Start);
        const bool bLast = Slash == std::string::npos;
        const std::string Segment = Path.substr(Start, bLast ? std::string::npos : Slash - Start);
        if (Segment.empty())
        {
            return FValidationResult::Fail("unsafe content path: " + Path);
        }

        if (bLast)
        {
            const std::size_t Dot = Segment.rfind('.');
            if (Dot == std::string::npos || Dot == 0 ||
                Segment.compare(Dot, std::string::npos, ".json") != 0)
            {
                return FValidationResult::Fail("unsafe content path: " + Path);
            }
            for (std::size_t Index = 0; Index < Dot; ++Index)
            {
                if (!IsLowerPathCharacter(Segment[Index]))
                {
                    return FValidationResult::Fail("unsafe content path: " + Path);
                }
            }
        }
        else
        {
            for (const char Character : Segment)
            {
                if (!IsLowerPathCharacter(Character))
                {
                    return FValidationResult::Fail("unsafe content path: " + Path);
                }
            }
        }

        const std::size_t FirstDot = Segment.find('.');
        if (IsReservedWindowsName(Segment.substr(0, FirstDot)))
        {
            return FValidationResult::Fail("reserved content path: " + Path);
        }
        if (bLast)
        {
            break;
        }
        Start = Slash + 1;
    }

    if (Path == "manifest.json")
    {
        return FValidationResult::Fail("content path refers to the manifest itself: manifest.json");
    }
    return FValidationResult::Ok();
}

FValidationResult ValidateModId(const std::string& Id)
{
    if (Id.empty() || Id.size() > 64)
    {
        return FValidationResult::Fail("invalid mod id: must be 1 to 64 characters");
    }
    if (Id[0] < 'a' || Id[0] > 'z')
    {
        return FValidationResult::Fail("invalid mod id: must start with a lowercase letter");
    }
    for (const char Character : Id)
    {
        if (!((Character >= 'a' && Character <= 'z') ||
              (Character >= '0' && Character <= '9') || Character == '-'))
        {
            return FValidationResult::Fail("invalid mod id: use lowercase letters, digits, and hyphens");
        }
    }
    if (IsReservedWindowsName(Id))
    {
        return FValidationResult::Fail("invalid mod id: reserved Windows name");
    }
    return FValidationResult::Ok();
}

bool HasExactKeys(
    const FJsonValue& Object,
    std::initializer_list<const char*> Keys)
{
    if (Object.Type != FJsonValue::EType::Object || Object.Object.size() != Keys.size())
    {
        return false;
    }
    for (const char* Key : Keys)
    {
        if (Object.Find(Key) == nullptr)
        {
            return false;
        }
    }
    return true;
}

FValidationResult ParseDocument(const std::string& Text, const std::string& Label, FJsonValue& OutValue)
{
    std::string ParseError;
    if (!FJsonParser(Text).Parse(OutValue, ParseError))
    {
        return FValidationResult::Fail(Label + ": " + ParseError);
    }
    return FValidationResult::Ok();
}

FValidationResult ValidateTextField(
    const FJsonValue& Value,
    const std::string& Name,
    const std::string& Source)
{
    if (Value.Type != FJsonValue::EType::String)
    {
        return FValidationResult::Fail(
            "content " + Source + ": " + Name + " must be a string");
    }
    if (!HasNonWhitespace(Value.String))
    {
        return FValidationResult::Fail(
            "content " + Source + ": " + Name + " must not be empty");
    }
    if (Value.String.find('\0') != std::string::npos)
    {
        // FString conversion would truncate at an embedded NUL.
        return FValidationResult::Fail(
            "content " + Source + ": " + Name + " must not contain a NUL character");
    }
    if (CountCodePoints(Value.String) > MaxTextLength)
    {
        return FValidationResult::Fail(
            "content " + Source + ": " + Name + " exceeds " +
            std::to_string(MaxTextLength) + " characters");
    }
    return FValidationResult::Ok();
}

std::uint32_t DecodeCodePoint(const std::string& Text, std::size_t Offset, std::size_t& OutLength)
{
    const unsigned char Lead = static_cast<unsigned char>(Text[Offset]);
    std::size_t Length = 1;
    std::uint32_t CodePoint = Lead;
    if ((Lead & 0xE0) == 0xC0)
    {
        Length = 2;
        CodePoint = Lead & 0x1F;
    }
    else if ((Lead & 0xF0) == 0xE0)
    {
        Length = 3;
        CodePoint = Lead & 0x0F;
    }
    else if ((Lead & 0xF8) == 0xF0)
    {
        Length = 4;
        CodePoint = Lead & 0x07;
    }
    if (Offset + Length > Text.size())
    {
        OutLength = Text.size() - Offset;
        return Lead;
    }
    for (std::size_t Index = 1; Index < Length; ++Index)
    {
        CodePoint = (CodePoint << 6) |
            (static_cast<unsigned char>(Text[Offset + Index]) & 0x3F);
    }
    OutLength = Length;
    return CodePoint;
}

std::size_t AdvanceCodePoint(const std::string& Text, std::size_t Offset)
{
    std::size_t Length = 1;
    DecodeCodePoint(Text, Offset, Length);
    return Offset + Length <= Text.size() ? Offset + Length : Text.size();
}

bool IsBreakProhibited(std::uint32_t CodePoint)
{
    // UAX#14 GL (non-breaking spaces) and WJ (word joiner, ZWNBSP).
    return IsNonBreakingSpace(CodePoint) ||
           CodePoint == 0x2060 || CodePoint == 0xFEFF;
}

bool IsBreakProhibitedAt(const std::string& Text, std::size_t Offset)
{
    if (Offset >= Text.size())
    {
        return false;
    }
    std::size_t Length = 0;
    return IsBreakProhibited(DecodeCodePoint(Text, Offset, Length));
}

bool IsBoundaryAdjacentToBreakProhibited(
    const std::string& Text,
    std::size_t Boundary,
    std::size_t Start)
{
    if (Boundary > Start)
    {
        std::size_t Previous = Boundary - 1;
        while (Previous > Start &&
               (static_cast<unsigned char>(Text[Previous]) & 0xC0) == 0x80)
        {
            --Previous;
        }
        if (IsBreakProhibitedAt(Text, Previous))
        {
            return true;
        }
    }
    return IsBreakProhibitedAt(Text, Boundary);
}

bool IsLineBreakSpaceAt(const std::string& Text, std::size_t Offset, std::size_t& OutLength)
{
    OutLength = 1;
    if (Offset >= Text.size())
    {
        return false;
    }
    const std::uint32_t CodePoint = DecodeCodePoint(Text, Offset, OutLength);
    return IsLineBreakSpace(CodePoint);
}

std::vector<std::string> WrapParagraphToWidth(
    const std::string& Paragraph,
    float MaxWidth,
    const FTextMeasure& Measure)
{
    std::vector<std::string> Lines;
    if (Paragraph.empty())
    {
        Lines.emplace_back();
        return Lines;
    }
    if (!(MaxWidth > 0.0f))
    {
        Lines.push_back(Paragraph);
        return Lines;
    }

    std::size_t Start = 0;
    while (Start < Paragraph.size())
    {
        std::size_t SpaceLength = 0;
        while (Start < Paragraph.size() &&
               IsLineBreakSpaceAt(Paragraph, Start, SpaceLength))
        {
            Start += SpaceLength;
        }
        if (Start >= Paragraph.size())
        {
            break;
        }

        std::vector<std::size_t> Offsets;
        for (std::size_t Offset = Start; Offset < Paragraph.size();
             Offset = AdvanceCodePoint(Paragraph, Offset))
        {
            Offsets.push_back(Offset);
        }
        Offsets.push_back(Paragraph.size());

        std::size_t Best = 1;
        std::size_t Low = 1;
        std::size_t High = Offsets.size() - 1;
        while (Low <= High)
        {
            const std::size_t Mid = Low + (High - Low) / 2;
            if (Measure(Paragraph, Start, Offsets[Mid]) <= MaxWidth)
            {
                Best = Mid;
                Low = Mid + 1;
            }
            else
            {
                High = Mid - 1;
            }
        }

        std::size_t End = Offsets[Best];
        std::size_t EndSpaceLength = 0;
        bool bNeedsBreak = false;
        if (End < Paragraph.size())
        {
            if (IsLineBreakSpaceAt(Paragraph, End, EndSpaceLength))
            {
                // Breaking here means the next line skips this whitespace,
                // so validate the boundary on both sides of the whole run.
                std::size_t AfterSpace = End;
                while (AfterSpace < Paragraph.size() &&
                       IsLineBreakSpaceAt(Paragraph, AfterSpace, EndSpaceLength))
                {
                    AfterSpace += EndSpaceLength;
                }
                bNeedsBreak =
                    IsBoundaryAdjacentToBreakProhibited(Paragraph, End, Start) ||
                    IsBoundaryAdjacentToBreakProhibited(Paragraph, AfterSpace, Start);
            }
            else
            {
                bNeedsBreak = true;
            }
        }

        if (bNeedsBreak)
        {
            std::size_t Break = std::string::npos;
            for (std::size_t Scan = Start; Scan < End; Scan = AdvanceCodePoint(Paragraph, Scan))
            {
                std::size_t ScanSpaceLength = 0;
                if (!IsLineBreakSpaceAt(Paragraph, Scan, ScanSpaceLength))
                {
                    continue;
                }

                // A break at this space sits between the preceding text and
                // the first non-space after it. Skip it when either side is a
                // character UAX#14 forbids breaking next to (WJ, GL, ...).
                std::size_t AfterSpace = Scan;
                while (AfterSpace < Paragraph.size() &&
                       IsLineBreakSpaceAt(Paragraph, AfterSpace, ScanSpaceLength))
                {
                    AfterSpace += ScanSpaceLength;
                }
                if (!IsBoundaryAdjacentToBreakProhibited(Paragraph, Scan, Start) &&
                    !IsBoundaryAdjacentToBreakProhibited(Paragraph, AfterSpace, Start))
                {
                    Break = Scan;
                }
            }
            if (Break != std::string::npos && Break > Start)
            {
                End = Break;
            }
            else
            {
                // Emergency break inside a long token: prefer a boundary
                // that does not separate a word joiner or non-breaking space
                // from its neighbors, including whitespace the next line
                // would skip.
                for (std::size_t Index = Best; Index > 0; --Index)
                {
                    const std::size_t Boundary = Offsets[Index];
                    std::size_t BoundarySpaceLength = 0;
                    std::size_t AfterBoundarySpace = Boundary;
                    while (AfterBoundarySpace < Paragraph.size() &&
                           IsLineBreakSpaceAt(
                               Paragraph, AfterBoundarySpace, BoundarySpaceLength))
                    {
                        AfterBoundarySpace += BoundarySpaceLength;
                    }
                    if (!IsBoundaryAdjacentToBreakProhibited(Paragraph, Boundary, Start) &&
                        !IsBoundaryAdjacentToBreakProhibited(
                            Paragraph, AfterBoundarySpace, Start))
                    {
                        End = Boundary;
                        break;
                    }
                }
            }
        }

        // UAX#9 L1 resets trailing whitespace to the paragraph level on each
        // line. Removing it has the same visible result and keeps a wrapped
        // space from being drawn at the wrong end of the line. The remaining
        // run order is the paragraph's L2 order restricted to this line.
        Lines.push_back(TrimTrailingBidiWhitespace(Paragraph.substr(Start, End - Start)));
        Start = End;
    }
    if (Lines.empty())
    {
        Lines.emplace_back();
    }
    return Lines;
}
}

FValidationResult FValidationResult::Ok()
{
    FValidationResult Result;
    Result.bOk = true;
    return Result;
}

FValidationResult FValidationResult::Fail(std::string InError)
{
    FValidationResult Result;
    Result.bOk = false;
    Result.Error = std::move(InError);
    return Result;
}

FValidationResult ReadManifestHeader(
    const std::string& ManifestText,
    std::string& OutFormatVersion,
    std::string& OutId,
    std::vector<std::string>& OutContentPaths)
{
    if (ManifestText.size() > MaxJsonBytes)
    {
        return FValidationResult::Fail(
            "manifest exceeds " + std::to_string(MaxJsonBytes) + " bytes");
    }

    FJsonValue Root;
    FValidationResult Parsed = ParseDocument(ManifestText, "invalid manifest JSON", Root);
    if (!Parsed.bOk)
    {
        return Parsed;
    }
    if (Root.Type != FJsonValue::EType::Object)
    {
        return FValidationResult::Fail("manifest must be a JSON object");
    }

    const FJsonValue* Version = Root.Find("format_version");
    if (Version == nullptr || Version->Type != FJsonValue::EType::String)
    {
        return FValidationResult::Fail("unsupported format version");
    }
    if (Version->String != "1.0.0")
    {
        return FValidationResult::Fail(
            "unsupported format version " + Version->String +
            " (the Unreal sample loader accepts content-only 1.0.0 manifests)");
    }
    if (!HasExactKeys(Root, {"format_version", "id", "content"}))
    {
        return FValidationResult::Fail("unexpected or missing manifest fields");
    }

    const FJsonValue* Id = Root.Find("id");
    if (Id->Type != FJsonValue::EType::String)
    {
        return FValidationResult::Fail("invalid mod id: must be a string");
    }
    FValidationResult IdResult = ValidateModId(Id->String);
    if (!IdResult.bOk)
    {
        return IdResult;
    }

    const FJsonValue* Content = Root.Find("content");
    if (Content->Type != FJsonValue::EType::Array ||
        Content->Array.empty() || Content->Array.size() > MaxContentFiles)
    {
        return FValidationResult::Fail(
            "content must contain 1 to " + std::to_string(MaxContentFiles) + " paths");
    }

    std::set<std::string> Seen;
    std::vector<std::string> Paths;
    for (const FJsonValue& Entry : Content->Array)
    {
        if (Entry.Type != FJsonValue::EType::String)
        {
            return FValidationResult::Fail("content paths must be strings");
        }
        FValidationResult PathResult = ValidateContentPath(Entry.String);
        if (!PathResult.bOk)
        {
            return PathResult;
        }
        if (!Seen.insert(Entry.String).second)
        {
            return FValidationResult::Fail("duplicate content path: " + Entry.String);
        }
        Paths.push_back(Entry.String);
    }

    OutFormatVersion = Version->String;
    OutId = Id->String;
    OutContentPaths = std::move(Paths);
    return FValidationResult::Ok();
}

FValidationResult ReadContentFile(
    const std::string& Source,
    const std::string& ContentText,
    FContentRecord& OutRecord)
{
    FValidationResult PathResult = ValidateContentPath(Source);
    if (!PathResult.bOk)
    {
        return PathResult;
    }
    if (ContentText.size() > MaxJsonBytes)
    {
        return FValidationResult::Fail(
            "content " + Source + " exceeds " + std::to_string(MaxJsonBytes) + " bytes");
    }

    FJsonValue Root;
    FValidationResult Parsed = ParseDocument(ContentText, "invalid content JSON in " + Source, Root);
    if (!Parsed.bOk)
    {
        return Parsed;
    }
    if (!HasExactKeys(Root, {"title", "description"}))
    {
        return FValidationResult::Fail(
            "content " + Source + " must contain only title and description text");
    }

    const FJsonValue* Title = Root.Find("title");
    const FJsonValue* Description = Root.Find("description");
    FValidationResult TitleResult = ValidateTextField(*Title, "title", Source);
    if (!TitleResult.bOk)
    {
        return TitleResult;
    }
    FValidationResult DescriptionResult = ValidateTextField(*Description, "description", Source);
    if (!DescriptionResult.bOk)
    {
        return DescriptionResult;
    }

    OutRecord.Source = Source;
    OutRecord.Title = Title->String;
    OutRecord.Description = Description->String;
    return FValidationResult::Ok();
}

FValidationResult ReadManifest(
    const std::string& ManifestText,
    const std::vector<FContentFile>& ContentFiles,
    FManifestData& OutManifest)
{
    std::string FormatVersion;
    std::string Id;
    std::vector<std::string> ContentPaths;
    FValidationResult Header = ReadManifestHeader(ManifestText, FormatVersion, Id, ContentPaths);
    if (!Header.bOk)
    {
        return Header;
    }

    if (ContentFiles.size() != ContentPaths.size())
    {
        return FValidationResult::Fail(
            "manifest declares " + std::to_string(ContentPaths.size()) +
            " content files but " + std::to_string(ContentFiles.size()) +
            " were provided");
    }

    FManifestData Manifest;
    Manifest.FormatVersion = FormatVersion;
    Manifest.Id = Id;
    for (std::size_t Index = 0; Index < ContentPaths.size(); ++Index)
    {
        if (ContentFiles[Index].Source != ContentPaths[Index])
        {
            return FValidationResult::Fail(
                "content files must follow manifest order: expected " +
                ContentPaths[Index] + ", got " + ContentFiles[Index].Source);
        }
        FContentRecord Record;
        FValidationResult ContentResult = ReadContentFile(
            ContentFiles[Index].Source, ContentFiles[Index].Text, Record);
        if (!ContentResult.bOk)
        {
            return ContentResult;
        }
        Manifest.Content.push_back(std::move(Record));
    }

    OutManifest = std::move(Manifest);
    return FValidationResult::Ok();
}

std::string NormalizeLineBreaks(const std::string& Text)
{
    const auto ToLower = [](char Character) {
        return (Character >= 'A' && Character <= 'Z')
            ? static_cast<char>(Character - 'A' + 'a')
            : Character;
    };

    std::string Result;
    Result.reserve(Text.size());
    for (std::size_t Index = 0; Index < Text.size();)
    {
        const char Character = Text[Index];
        if (Character == '\r')
        {
            Result.push_back('\n');
            ++Index;
            if (Index < Text.size() && Text[Index] == '\n')
            {
                ++Index;
            }
            continue;
        }
        if (Index + 2 < Text.size() &&
            static_cast<unsigned char>(Text[Index]) == 0xE2 &&
            static_cast<unsigned char>(Text[Index + 1]) == 0x80 &&
            static_cast<unsigned char>(Text[Index + 2]) == 0xA9)
        {
            // U+2029 PARAGRAPH SEPARATOR ends a bidi paragraph. U+2028 LINE
            // SEPARATOR is kept: wrapping breaks there, but bidi formatting
            // continues across it.
            Result.push_back('\n');
            Index += 3;
            continue;
        }
        if (Character == '<' && Index + 3 < Text.size() &&
            ToLower(Text[Index + 1]) == 'b' && ToLower(Text[Index + 2]) == 'r')
        {
            const std::size_t End = Index + 3;
            if (Text[End] == '>')
            {
                Result.push_back('\n');
                Index = End + 1;
                continue;
            }
            if (Text[End] == '/' && End + 1 < Text.size() && Text[End + 1] == '>')
            {
                Result.push_back('\n');
                Index = End + 2;
                continue;
            }
            if (Text[End] == ' ' && End + 2 < Text.size() &&
                Text[End + 1] == '/' && Text[End + 2] == '>')
            {
                Result.push_back('\n');
                Index = End + 3;
                continue;
            }
        }
        Result.push_back(Character);
        ++Index;
    }
    return Result;
}

std::string RemoveIsolatedText(const std::string& Text)
{
    std::string Result;
    Result.reserve(Text.size());
    int IsolateDepth = 0;
    for (std::size_t Offset = 0; Offset < Text.size();)
    {
        std::size_t Length = 0;
        const std::uint32_t CodePoint = DecodeCodePoint(Text, Offset, Length);
        if (CodePoint == 0x2066 || CodePoint == 0x2067 || CodePoint == 0x2068)
        {
            ++IsolateDepth;
        }
        else if (CodePoint == 0x2069)
        {
            if (IsolateDepth > 0)
            {
                --IsolateDepth;
            }
        }
        else if (IsolateDepth == 0)
        {
            Result.append(Text, Offset, Length);
        }
        Offset += Length;
    }
    return Result;
}

std::string TrimTrailingBidiWhitespace(const std::string& Text)
{
    // UAX#9 L1 also resets isolate formatting characters around trailing
    // whitespace, so the whole suffix is treated as one sequence. Isolate
    // controls are zero width: cutting them with the whitespace gives the
    // same visible result and keeps the line a contiguous prefix.
    std::size_t End = Text.size();
    std::size_t Scan = Text.size();
    while (Scan > 0)
    {
        std::size_t Start = Scan - 1;
        while (Start > 0 &&
               (static_cast<unsigned char>(Text[Start]) & 0xC0) == 0x80)
        {
            --Start;
        }
        std::size_t Length = 0;
        const std::uint32_t CodePoint = DecodeCodePoint(Text, Start, Length);
        if (IsLineBreakSpace(CodePoint))
        {
            End = Start;
        }
        else if (!IsBidiTransparent(CodePoint))
        {
            break;
        }
        Scan = Start;
    }
    return Text.substr(0, End);
}

FBidiLineSplit SplitTrailingBidiSequence(const std::string& Text)
{
    std::size_t Start = Text.size();
    while (Start > 0)
    {
        std::size_t CodeStart = Start - 1;
        while (CodeStart > 0 &&
               (static_cast<unsigned char>(Text[CodeStart]) & 0xC0) == 0x80)
        {
            --CodeStart;
        }
        std::size_t Length = 0;
        const std::uint32_t CodePoint = DecodeCodePoint(Text, CodeStart, Length);
        if (!IsBidiWhitespace(CodePoint) && !IsBidiTransparent(CodePoint))
        {
            break;
        }
        Start = CodeStart;
    }

    FBidiLineSplit Result;
    Result.Content = Text.substr(0, Start);
    Result.Trailing = Text.substr(Start);
    return Result;
}

std::vector<std::string> WrapText(const std::string& Text, std::size_t MaxColumns)
{
    return WrapTextToWidth(
        Text,
        static_cast<float>(MaxColumns),
        [](const std::string& Paragraph, std::size_t Start, std::size_t End) {
            return static_cast<float>(
                CountCodePoints(Paragraph.substr(Start, End - Start)));
        });
}

std::vector<std::string> WrapTextToWidth(
    const std::string& Text,
    float MaxWidth,
    const FTextMeasure& Measure)
{
    const std::string Normalized = NormalizeLineBreaks(Text);
    std::vector<std::string> Lines;
    std::size_t Start = 0;
    while (true)
    {
        const std::size_t Newline = Normalized.find('\n', Start);
        const std::string Paragraph = Normalized.substr(
            Start, Newline == std::string::npos ? std::string::npos : Newline - Start);

        // U+2028 LINE SEPARATOR forces a line break but stays inside the bidi
        // paragraph, so the caller's paragraph context still spans it.
        std::size_t SegmentStart = 0;
        while (true)
        {
            const std::size_t LineSeparator = Paragraph.find(
                "\xE2\x80\xA8", SegmentStart);
            const std::string Segment = Paragraph.substr(
                SegmentStart,
                LineSeparator == std::string::npos
                    ? std::string::npos
                    : LineSeparator - SegmentStart);
            // Report offsets relative to the whole paragraph so a measure
            // that uses paragraph context stays aligned across separators.
            const std::vector<std::string> Wrapped = WrapParagraphToWidth(
                Segment,
                MaxWidth,
                [&Measure, &Paragraph, SegmentStart](
                    const std::string&, std::size_t SegmentOffsetStart, std::size_t SegmentOffsetEnd)
                {
                    return Measure(
                        Paragraph,
                        SegmentStart + SegmentOffsetStart,
                        SegmentStart + SegmentOffsetEnd);
                });
            Lines.insert(Lines.end(), Wrapped.begin(), Wrapped.end());
            if (LineSeparator == std::string::npos)
            {
                break;
            }
            SegmentStart = LineSeparator + 3;
        }

        if (Newline == std::string::npos)
        {
            break;
        }
        Start = Newline + 1;
    }
    return Lines;
}

FScrollBounds ComputeScrollBounds(float ContentHeight, float ViewHalfHeight)
{
    FScrollBounds Bounds;
    const float Height = ContentHeight > 0.0f ? ContentHeight : 0.0f;
    const float HalfView = ViewHalfHeight > 0.0f ? ViewHalfHeight : 0.0f;
    if (Height <= 2.0f * HalfView)
    {
        Bounds.Min = -Height * 0.5f;
        Bounds.Max = Bounds.Min;
    }
    else
    {
        Bounds.Min = -(Height - HalfView);
        Bounds.Max = -HalfView;
    }
    return Bounds;
}

float ClampScroll(float Value, const FScrollBounds& Bounds)
{
    if (Bounds.Min > Bounds.Max)
    {
        return Bounds.Max;
    }
    if (Value < Bounds.Min)
    {
        return Bounds.Min;
    }
    if (Value > Bounds.Max)
    {
        return Bounds.Max;
    }
    return Value;
}
}
