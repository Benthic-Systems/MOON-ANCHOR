#pragma once

#include "CoreMinimal.h"
#include "Fonts/ShapedTextFwd.h"
#include "Fonts/SlateFontInfo.h"
#include "GameFramework/HUD.h"
#include "MoonAnchorSampleHUD.generated.h"

class AMoonAnchorSampleGameMode;
class FSlateFontCache;
class UFont;

/** One wrapped line in the sample's scrollable text layout. */
struct FMoonAnchorDisplayLine
{
    FString Text;
    FLinearColor Color = FLinearColor::White;
    float Y = 0.0f;
    float Width = 0.0f;
    float Height = 0.0f;
    int32 FontSize = 16;
};

/** Draws imported content with Slate shaped text and handles scrolling. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleHUD : public AHUD
{
    GENERATED_BODY()

public:
    virtual void DrawHUD() override;

    void ScrollByLines(int32 Count);
    void ScrollByPages(int32 Count);
    void ScrollToTop();
    void ScrollToBottom();

private:
    void RebuildLayout(
        AMoonAnchorSampleGameMode& GameMode,
        FSlateFontCache& FontCache,
        float Width,
        float Height);
    void ScrollTo(float Position);
    void DrawLine(
        const FString& Text,
        const FLinearColor& Color,
        int32 FontSize,
        float X,
        float Y,
        FSlateFontCache& FontCache);
    FShapedGlyphSequenceRef ShapeText(
        const FString& Text,
        int32 FontSize,
        FSlateFontCache& FontCache);
    FSlateFontInfo MakeFont(int32 Size);
    float MeasureWidth(FSlateFontCache& FontCache, const FString& Text, int32 Size);
    float MeasureHeight(FSlateFontCache& FontCache, int32 Size);

    UPROPERTY(Transient)
    UFont* DisplayFont;

    TArray<FMoonAnchorDisplayLine> Lines;

    float ContentHeight = 0.0f;
    float ScrollPosition = 0.0f;
    float ScrollMin = 0.0f;
    float ScrollMax = 0.0f;
    float LayoutWidth = 0.0f;
    float LayoutHeight = 0.0f;
    bool bLayoutValid = false;
    bool bHasScrollPosition = false;
};
