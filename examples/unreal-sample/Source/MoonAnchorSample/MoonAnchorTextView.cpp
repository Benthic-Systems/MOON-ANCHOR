#include "MoonAnchorTextView.h"

#include "Fonts/FontCache.h"
#include "Framework/Application/SlateApplication.h"
#include "Internationalization/Text.h"
#include "Layout/Clipping.h"
#include "MoonAnchorManifestCore.h"
#include "Rendering/DrawElements.h"
#include "Rendering/SlateRenderer.h"
#include "Styling/CoreStyle.h"

namespace
{
constexpr float SideMargin = 48.0f;
constexpr float ChromeHeight = 84.0f;
constexpr float BottomMargin = 40.0f;
constexpr float EntryGap = 22.0f;
constexpr float TitleGap = 4.0f;
constexpr int32 TitleFontSize = 24;
constexpr int32 BodyFontSize = 16;
constexpr int32 ChromeFontSize = 14;
constexpr float ScrollLineStep = 26.0f;

const FLinearColor BackgroundColor(0.01f, 0.02f, 0.05f, 0.82f);
const FLinearColor TitleColor(1.0f, 0.84f, 0.55f, 1.0f);
const FLinearColor BodyColor(0.66f, 0.80f, 1.0f, 1.0f);
const FLinearColor ErrorTitleColor(1.0f, 0.35f, 0.30f, 1.0f);
const FLinearColor ErrorBodyColor(1.0f, 0.72f, 0.68f, 1.0f);
}

void SMoonAnchorTextView::Construct(const FArguments& InArgs)
{
    SetVisibility(EVisibility::SelfHitTestInvisible);
    BackgroundBrush = MakeShareable(new FSlateColorBrush(BackgroundColor));
}

void SMoonAnchorTextView::SetContent(
    const TArray<FMoonAnchorContentEntry>& InEntries,
    const FString& InError,
    bool bInLoadError)
{
    Entries = InEntries;
    LoadError = InError;
    bLoadError = bInLoadError;
    bLayoutValid = false;
    Invalidate(EInvalidateWidgetReason::Paint);
}

void SMoonAnchorTextView::ScrollByLines(int32 Count)
{
    if (!bLayoutValid)
    {
        return;
    }
    ScrollTo(ScrollPosition + static_cast<float>(Count) * ScrollLineStep);
    Invalidate(EInvalidateWidgetReason::Paint);
}

void SMoonAnchorTextView::ScrollByPages(int32 Count)
{
    if (!bLayoutValid)
    {
        return;
    }
    const float ViewHeight =
        FMath::Max(1.0f, LayoutSize.Y - ChromeHeight - BottomMargin);
    ScrollTo(ScrollPosition + static_cast<float>(Count) * ViewHeight * 0.9f);
    Invalidate(EInvalidateWidgetReason::Paint);
}

void SMoonAnchorTextView::ScrollToTop()
{
    if (bLayoutValid)
    {
        ScrollTo(ScrollMax);
        Invalidate(EInvalidateWidgetReason::Paint);
    }
}

void SMoonAnchorTextView::ScrollToBottom()
{
    if (bLayoutValid)
    {
        ScrollTo(ScrollMin);
        Invalidate(EInvalidateWidgetReason::Paint);
    }
}

void SMoonAnchorTextView::ScrollTo(float Position)
{
    MoonAnchorSample::FScrollBounds Bounds;
    Bounds.Min = ScrollMin;
    Bounds.Max = ScrollMax;
    ScrollPosition = MoonAnchorSample::ClampScroll(Position, Bounds);
}

FVector2D SMoonAnchorTextView::ComputeDesiredSize(float LayoutScaleMultiplier) const
{
    return FVector2D::ZeroVector;
}

int32 SMoonAnchorTextView::OnPaint(
    const FPaintArgs& Args,
    const FGeometry& AllottedGeometry,
    const FSlateRect& MyCullingRect,
    FSlateWindowElementList& OutDrawElements,
    int32 LayerId,
    const FWidgetStyle& InWidgetStyle,
    bool bParentEnabled) const
{
    const FVector2D Size = AllottedGeometry.GetLocalSize();
    const float FontScale = AllottedGeometry.GetAccumulatedLayoutTransform().GetScale();
    FSlateRenderer* Renderer = FSlateApplication::Get().GetRenderer();
    if (Renderer == nullptr)
    {
        return LayerId;
    }
    const TSharedPtr<FSlateFontCache> FontCache = Renderer->GetFontCache();
    if (!FontCache.IsValid())
    {
        return LayerId;
    }

    if (!bLayoutValid || !LayoutSize.Equals(Size) || !FMath::IsNearlyEqual(LayoutScale, FontScale))
    {
        RebuildLayout(*FontCache, Size, FontScale);
    }

    FSlateDrawElement::MakeBox(
        OutDrawElements,
        LayerId,
        AllottedGeometry.ToPaintGeometry(
            Size,
            FSlateLayoutTransform(FVector2D::ZeroVector)),
        BackgroundBrush.Get(),
        ESlateDrawEffect::None,
        FLinearColor::White);

    const float ContentTop = ChromeHeight;
    const float ContentBottom = FMath::Max(ContentTop, Size.Y - BottomMargin);
    const float ViewHeight = FMath::Max(1.0f, ContentBottom - ContentTop);
    const float HalfView = ViewHeight * 0.5f;
    const float Top = -ScrollPosition - HalfView;

    const FPaintGeometry ClipGeometry = AllottedGeometry.ToPaintGeometry(
        FVector2D(Size.X, ContentBottom - ContentTop),
        FSlateLayoutTransform(FVector2D(0.0f, ContentTop)));
    OutDrawElements.PushClip(FSlateClippingZone(ClipGeometry));

    for (const FMoonAnchorDisplayLine& Line : Lines)
    {
        const float ScreenY = ContentTop + (Line.Y - Top);
        if (ScreenY + Line.Height < ContentTop || ScreenY > ContentBottom)
        {
            continue;
        }
        const float X = Line.bRightToLeft
            ? FMath::Max(SideMargin, Size.X - SideMargin - Line.Width)
            : FMath::Max(SideMargin, (Size.X - Line.Width) * 0.5f);
        DrawLine(
            OutDrawElements,
            LayerId + 1,
            AllottedGeometry,
            FontScale,
            Line,
            FVector2D(X, ScreenY));
    }

    OutDrawElements.PopClip();

    DrawText(
        OutDrawElements,
        LayerId + 1,
        AllottedGeometry,
        FontScale,
        *FontCache,
        TEXT("MOON ANCHOR - Unreal sample"),
        20,
        TitleColor,
        false,
        FVector2D(SideMargin, 18.0f));
    DrawText(
        OutDrawElements,
        LayerId + 1,
        AllottedGeometry,
        FontScale,
        *FontCache,
        TEXT("Up/Down or PageUp/PageDown to scroll; Home/End to jump"),
        ChromeFontSize,
        BodyColor,
        false,
        FVector2D(SideMargin, 44.0f));

    const float Span = ScrollMax - ScrollMin;
    const FString Status = Span > KINDA_SMALL_NUMBER
        ? FString::Printf(
              TEXT("Scroll %.0f%%"),
              (ScrollMax - ScrollPosition) / Span * 100.0f)
        : FString(TEXT("All content visible"));
    DrawText(
        OutDrawElements,
        LayerId + 1,
        AllottedGeometry,
        FontScale,
        *FontCache,
        Status,
        ChromeFontSize,
        FLinearColor::White,
        false,
        FVector2D(SideMargin, 64.0f));

    return LayerId + 2;
}

void SMoonAnchorTextView::RebuildLayout(
    FSlateFontCache& FontCache,
    const FVector2D& Size,
    float FontScale) const
{
    Lines.Reset();
    ContentHeight = 0.0f;

    const float MaxWidth = FMath::Max(120.0f, Size.X - 2.0f * SideMargin);
    const auto AddBlock = [&](const FString& Text, int32 FontSize, const FLinearColor& Color, float GapAfter)
    {
        const FString Normalized = UTF8_TO_TCHAR(
            MoonAnchorSample::NormalizeLineBreaks(TCHAR_TO_UTF8(*Text)).c_str());
        TArray<FString> Paragraphs;
        Normalized.ParseIntoArray(Paragraphs, TEXT("\n"), false);
        if (Paragraphs.Num() == 0)
        {
            Paragraphs.Add(FString());
        }

        const float BaseHeight = MeasureHeight(FontCache, FontSize, FontScale);
        for (const FString& Paragraph : Paragraphs)
        {
            // UAX#9 P2 skips isolate content when it picks the paragraph
            // direction. The engine helper counts strong characters inside
            // isolates, so remove them first.
            const FString DirectionText = UTF8_TO_TCHAR(
                MoonAnchorSample::RemoveIsolatedText(TCHAR_TO_UTF8(*Paragraph)).c_str());
            const TextBiDi::ETextDirection BaseDirection =
                TextBiDi::ComputeBaseDirection(DirectionText);
            const bool bRightToLeft =
                BaseDirection == TextBiDi::ETextDirection::RightToLeft;

            // Resolve bidirectional runs once for the whole paragraph so
            // embeddings and overrides that span a soft wrap keep their
            // direction on the following lines.
            TArray<TextBiDi::FTextDirectionInfo> RunInfos;
            if (!Paragraph.IsEmpty())
            {
                TextBiDi::CreateTextBiDi()->ComputeTextDirection(
                    Paragraph, BaseDirection, RunInfos);
            }

            const std::string ParagraphUtf8 = TCHAR_TO_UTF8(*Paragraph);
            const std::vector<std::string> Wrapped = MoonAnchorSample::WrapTextToWidth(
                ParagraphUtf8,
                MaxWidth,
                [this, FontSize, FontScale, &FontCache, &Paragraph, &RunInfos](
                    const std::string& Text, std::size_t Start, std::size_t End)
                {
                    // Measure exactly what will be drawn: shape each
                    // paragraph bidi run clipped to the candidate range, so
                    // Arabic joining across a break uses the same context.
                    const int32 TCharStart =
                        FString(UTF8_TO_TCHAR(Text.substr(0, Start).c_str())).Len();
                    const int32 TCharLength = FString(
                        UTF8_TO_TCHAR(Text.substr(Start, End - Start).c_str())).Len();
                    float Width = 0.0f;
                    for (const TextBiDi::FTextDirectionInfo& RunInfo : RunInfos)
                    {
                        const int32 ClipStart = FMath::Max(TCharStart, RunInfo.StartIndex);
                        const int32 ClipEnd = FMath::Min(
                            TCharStart + TCharLength,
                            RunInfo.StartIndex + RunInfo.Length);
                        if (ClipEnd <= ClipStart)
                        {
                            continue;
                        }
                        Width += static_cast<float>(ShapeRun(
                            Paragraph,
                            ClipStart,
                            ClipEnd - ClipStart,
                            FontSize,
                            RunInfo.TextDirection == TextBiDi::ETextDirection::RightToLeft,
                            FontScale,
                            FontCache)->GetMeasuredWidth()) / FontScale;
                    }
                    return Width;
                });

            int32 SearchFrom = 0;
            for (const std::string& WrappedLine : Wrapped)
            {
                const FString LineText = UTF8_TO_TCHAR(WrappedLine.c_str());
                int32 LineStart = Paragraph.Find(
                    *LineText,
                    ESearchCase::CaseSensitive,
                    ESearchDir::FromStart,
                    SearchFrom);
                if (LineStart == INDEX_NONE)
                {
                    LineStart = FMath::Min(SearchFrom, Paragraph.Len());
                }
                const int32 LineEnd = FMath::Min(
                    LineStart + LineText.Len(), Paragraph.Len());
                SearchFrom = LineEnd;

                // UAX#9 L1 resets trailing whitespace and isolate controls to
                // the paragraph level. Wrapping already removed the breakable
                // part; draw what remains (for example U+2007) as one run at
                // the paragraph-direction end of the line.
                const MoonAnchorSample::FBidiLineSplit LineSplit =
                    MoonAnchorSample::SplitTrailingBidiSequence(TCHAR_TO_UTF8(*LineText));
                const FString ContentText = UTF8_TO_TCHAR(LineSplit.Content.c_str());
                const int32 ContentEnd = FMath::Min(
                    LineEnd, LineStart + ContentText.Len());

                FMoonAnchorDisplayLine& Line = Lines.AddDefaulted_GetRef();
                Line.Color = Color;
                Line.Y = ContentHeight;
                Line.FontSize = FontSize;
                Line.bRightToLeft = bRightToLeft;

                float RunHeight = 0.0f;
                for (const TextBiDi::FTextDirectionInfo& RunInfo : RunInfos)
                {
                    const int32 ClipStart = FMath::Max(LineStart, RunInfo.StartIndex);
                    const int32 ClipEnd = FMath::Min(
                        ContentEnd, RunInfo.StartIndex + RunInfo.Length);
                    if (ClipEnd <= ClipStart)
                    {
                        continue;
                    }
                    const FShapedGlyphSequenceRef Shaped = ShapeRun(
                        Paragraph,
                        ClipStart,
                        ClipEnd - ClipStart,
                        FontSize,
                        RunInfo.TextDirection == TextBiDi::ETextDirection::RightToLeft,
                        FontScale,
                        FontCache);
                    Line.Runs.Add(FMoonAnchorDisplayRun{Shaped});
                    Line.Width +=
                        static_cast<float>(Shaped->GetMeasuredWidth()) / FontScale;
                    RunHeight = FMath::Max(
                        RunHeight,
                        static_cast<float>(Shaped->GetMaxTextHeight()) / FontScale + 2.0f);
                }
                if (ContentEnd < LineEnd)
                {
                    const FShapedGlyphSequenceRef Shaped = ShapeRun(
                        Paragraph,
                        ContentEnd,
                        LineEnd - ContentEnd,
                        FontSize,
                        bRightToLeft,
                        FontScale,
                        FontCache);
                    if (bRightToLeft)
                    {
                        Line.Runs.Insert(FMoonAnchorDisplayRun{Shaped}, 0);
                    }
                    else
                    {
                        Line.Runs.Add(FMoonAnchorDisplayRun{Shaped});
                    }
                    Line.Width +=
                        static_cast<float>(Shaped->GetMeasuredWidth()) / FontScale;
                    RunHeight = FMath::Max(
                        RunHeight,
                        static_cast<float>(Shaped->GetMaxTextHeight()) / FontScale + 2.0f);
                }
                Line.Height = FMath::Max(BaseHeight, RunHeight);
                ContentHeight += Line.Height;
            }
        }
        ContentHeight += GapAfter;
    };

    if (bLoadError)
    {
        AddBlock(TEXT("MOON ANCHOR: content load failed"), TitleFontSize, ErrorTitleColor, 8.0f);
        AddBlock(LoadError, BodyFontSize, ErrorBodyColor, 0.0f);
    }
    else
    {
        if (Entries.Num() == 0)
        {
            AddBlock(TEXT("No content entries."), BodyFontSize, FLinearColor::White, 0.0f);
        }
        for (const FMoonAnchorContentEntry& Entry : Entries)
        {
            AddBlock(Entry.Title, TitleFontSize, TitleColor, TitleGap);
            AddBlock(Entry.Description, BodyFontSize, BodyColor, EntryGap);
        }
    }

    const float ContentTop = ChromeHeight;
    const float ContentBottom = FMath::Max(ContentTop, Size.Y - BottomMargin);
    const float ViewHeight = FMath::Max(1.0f, ContentBottom - ContentTop);
    const MoonAnchorSample::FScrollBounds Bounds =
        MoonAnchorSample::ComputeScrollBounds(ContentHeight, ViewHeight * 0.5f);
    ScrollMin = Bounds.Min;
    ScrollMax = Bounds.Max;
    if (!bHasScrollPosition)
    {
        ScrollPosition = ScrollMax;
        bHasScrollPosition = true;
    }
    else
    {
        ScrollPosition = MoonAnchorSample::ClampScroll(ScrollPosition, Bounds);
    }

    LayoutSize = Size;
    LayoutScale = FontScale;
    bLayoutValid = true;
}

void SMoonAnchorTextView::DrawLine(
    FSlateWindowElementList& OutDrawElements,
    int32 LayerId,
    const FGeometry& Geometry,
    float FontScale,
    const FMoonAnchorDisplayLine& Line,
    const FVector2D& Position) const
{
    const float InverseScale = 1.0f / FontScale;
    float X = Position.X;
    for (const FMoonAnchorDisplayRun& Run : Line.Runs)
    {
        FSlateDrawElement::MakeShapedText(
            OutDrawElements,
            static_cast<uint32>(LayerId),
            Geometry.ToPaintGeometry(
                FVector2D(
                    static_cast<float>(Run.Shaped->GetMeasuredWidth()) * InverseScale,
                    static_cast<float>(Run.Shaped->GetMaxTextHeight()) * InverseScale),
                FSlateLayoutTransform(FVector2D(X, Position.Y))),
            Run.Shaped,
            ESlateDrawEffect::None,
            Line.Color,
            FLinearColor::Transparent);
        X += static_cast<float>(Run.Shaped->GetMeasuredWidth()) * InverseScale;
    }
}

void SMoonAnchorTextView::DrawText(
    FSlateWindowElementList& OutDrawElements,
    int32 LayerId,
    const FGeometry& Geometry,
    float FontScale,
    FSlateFontCache& FontCache,
    const FString& Text,
    int32 FontSize,
    const FLinearColor& Color,
    bool bRightToLeft,
    const FVector2D& Position) const
{
    if (Text.IsEmpty())
    {
        return;
    }
    const FShapedGlyphSequenceRef Shaped =
        ShapeText(Text, FontSize, bRightToLeft, FontScale, FontCache);
    const float InverseScale = 1.0f / FontScale;
    FSlateDrawElement::MakeShapedText(
        OutDrawElements,
        static_cast<uint32>(LayerId),
        Geometry.ToPaintGeometry(
            FVector2D(
                static_cast<float>(Shaped->GetMeasuredWidth()) * InverseScale,
                static_cast<float>(Shaped->GetMaxTextHeight()) * InverseScale),
            FSlateLayoutTransform(Position)),
        Shaped,
        ESlateDrawEffect::None,
        Color,
        FLinearColor::Transparent);
}

FShapedGlyphSequenceRef SMoonAnchorTextView::ShapeText(
    const FString& Text,
    int32 FontSize,
    bool bRightToLeft,
    float FontScale,
    FSlateFontCache& FontCache) const
{
    const FSlateFontInfo Font = MakeFont(FontSize);
    const TextBiDi::ETextDirection Direction = bRightToLeft
        ? TextBiDi::ETextDirection::RightToLeft
        : TextBiDi::ETextDirection::LeftToRight;
    return FontCache.ShapeBidirectionalText(
        Text,
        Font,
        FontScale,
        Direction,
        ETextShapingMethod::FullShaping);
}

FShapedGlyphSequenceRef SMoonAnchorTextView::ShapeRun(
    const FString& Paragraph,
    int32 Start,
    int32 Length,
    int32 FontSize,
    bool bRightToLeft,
    float FontScale,
    FSlateFontCache& FontCache) const
{
    const TextBiDi::ETextDirection Direction = bRightToLeft
        ? TextBiDi::ETextDirection::RightToLeft
        : TextBiDi::ETextDirection::LeftToRight;
    return FontCache.ShapeUnidirectionalText(
        *Paragraph,
        Start,
        Length,
        MakeFont(FontSize),
        FontScale,
        Direction,
        ETextShapingMethod::FullShaping);
}

FSlateFontInfo SMoonAnchorTextView::MakeFont(int32 Size) const
{
    // The default composite font includes Roboto, the CJK fallback, and the
    // Arabic fallback (NotoNaskhArabicUI), so shaped text has glyph coverage.
    return FCoreStyle::GetDefaultFontStyle(FName(TEXT("Regular")), Size);
}

float SMoonAnchorTextView::MeasureHeight(
    FSlateFontCache& FontCache,
    int32 Size,
    float FontScale) const
{
    const float LatinHeight = static_cast<float>(
        ShapeText(TEXT("Ag"), Size, false, FontScale, FontCache)->GetMaxTextHeight());
    const float FallbackHeight = static_cast<float>(
        ShapeText(TEXT("あ"), Size, false, FontScale, FontCache)->GetMaxTextHeight());
    const float ArabicHeight = static_cast<float>(
        ShapeText(FString::Chr(0x0645), Size, true, FontScale, FontCache)->GetMaxTextHeight());
    return FMath::Max3(LatinHeight, FallbackHeight, ArabicHeight) / FontScale + 2.0f;
}
