#pragma once

#include "CoreMinimal.h"
#include "Brushes/SlateColorBrush.h"
#include "Fonts/ShapedTextFwd.h"
#include "Fonts/SlateFontInfo.h"
#include "MoonAnchorContentTypes.h"
#include "Widgets/DeclarativeSyntaxSupport.h"
#include "Widgets/SLeafWidget.h"

class FSlateFontCache;

/** One shaped bidirectional run within a wrapped display line. */
struct FMoonAnchorDisplayRun
{
    FShapedGlyphSequenceRef Shaped;
};

/** One wrapped line in the sample's scrollable text layout. */
struct FMoonAnchorDisplayLine
{
    TArray<FMoonAnchorDisplayRun> Runs;
    FLinearColor Color = FLinearColor::White;
    float Y = 0.0f;
    float Width = 0.0f;
    float Height = 0.0f;
    int32 FontSize = 16;
    bool bRightToLeft = false;
};

/** Slate text view with shaped glyphs and viewport clipping. */
class SMoonAnchorTextView : public SLeafWidget
{
public:
    SLATE_BEGIN_ARGS(SMoonAnchorTextView) {}
    SLATE_END_ARGS()

    void Construct(const FArguments& InArgs);

    void SetContent(
        const TArray<FMoonAnchorContentEntry>& InEntries,
        const FString& InError,
        bool bInLoadError);

    void ScrollByLines(int32 Count);
    void ScrollByPages(int32 Count);
    void ScrollToTop();
    void ScrollToBottom();

    virtual int32 OnPaint(
        const FPaintArgs& Args,
        const FGeometry& AllottedGeometry,
        const FSlateRect& MyCullingRect,
        FSlateWindowElementList& OutDrawElements,
        int32 LayerId,
        const FWidgetStyle& InWidgetStyle,
        bool bParentEnabled) const override;

    virtual FVector2D ComputeDesiredSize(float LayoutScaleMultiplier) const override;

private:
    void RebuildLayout(FSlateFontCache& FontCache, const FVector2D& Size, float FontScale) const;
    void ScrollTo(float Position);
    void DrawLine(
        FSlateWindowElementList& OutDrawElements,
        int32 LayerId,
        const FGeometry& Geometry,
        float FontScale,
        const FMoonAnchorDisplayLine& Line,
        const FVector2D& Position) const;
    void DrawText(
        FSlateWindowElementList& OutDrawElements,
        int32 LayerId,
        const FGeometry& Geometry,
        float FontScale,
        FSlateFontCache& FontCache,
        const FString& Text,
        int32 FontSize,
        const FLinearColor& Color,
        bool bRightToLeft,
        const FVector2D& Position) const;
    FShapedGlyphSequenceRef ShapeText(
        const FString& Text,
        int32 FontSize,
        bool bRightToLeft,
        float FontScale,
        FSlateFontCache& FontCache) const;
    FShapedGlyphSequenceRef ShapeRun(
        const FString& Paragraph,
        int32 Start,
        int32 Length,
        int32 FontSize,
        bool bRightToLeft,
        float FontScale,
        FSlateFontCache& FontCache) const;
    FSlateFontInfo MakeFont(int32 Size) const;
    float MeasureWidth(
        FSlateFontCache& FontCache,
        const FString& Text,
        int32 Size,
        bool bRightToLeft,
        float FontScale) const;
    float MeasureHeight(FSlateFontCache& FontCache, int32 Size, float FontScale) const;

    TArray<FMoonAnchorContentEntry> Entries;
    FString LoadError;
    bool bLoadError = false;

    TSharedPtr<FSlateColorBrush> BackgroundBrush;

    mutable TArray<FMoonAnchorDisplayLine> Lines;
    mutable float ContentHeight = 0.0f;
    mutable float ScrollMin = 0.0f;
    mutable float ScrollMax = 0.0f;
    mutable float ScrollPosition = 0.0f;
    mutable FVector2D LayoutSize = FVector2D::ZeroVector;
    mutable float LayoutScale = 1.0f;
    mutable bool bLayoutValid = false;
    mutable bool bHasScrollPosition = false;
};
