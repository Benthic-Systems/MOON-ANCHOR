#pragma once

#include "CoreMinimal.h"
#include "Brushes/SlateColorBrush.h"
#include "Fonts/ShapedTextFwd.h"
#include "Fonts/SlateFontInfo.h"
#include "MoonAnchorContentTypes.h"
#include "Widgets/DeclarativeSyntaxSupport.h"
#include "Widgets/SLeafWidget.h"

class FSlateFontCache;

/** One wrapped line in the sample's scrollable text layout. */
struct FMoonAnchorDisplayLine
{
    FString Text;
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
    void RebuildLayout(FSlateFontCache& FontCache, const FVector2D& Size) const;
    void ScrollTo(float Position);
    void DrawText(
        FSlateWindowElementList& OutDrawElements,
        int32 LayerId,
        const FGeometry& Geometry,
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
        FSlateFontCache& FontCache) const;
    FSlateFontInfo MakeFont(int32 Size) const;
    float MeasureWidth(
        FSlateFontCache& FontCache,
        const FString& Text,
        int32 Size,
        bool bRightToLeft) const;
    float MeasureHeight(FSlateFontCache& FontCache, int32 Size) const;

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
    mutable bool bLayoutValid = false;
    mutable bool bHasScrollPosition = false;
};
