#include "MoonAnchorSampleHUD.h"

#include "CanvasItem.h"
#include "Engine/Canvas.h"
#include "Engine/Engine.h"
#include "Engine/Font.h"
#include "Fonts/FontCache.h"
#include "Framework/Application/SlateApplication.h"
#include "Internationalization/Text.h"
#include "Kismet/GameplayStatics.h"
#include "MoonAnchorManifestCore.h"
#include "MoonAnchorSampleGameMode.h"
#include "Rendering/SlateRenderer.h"
#include "UObject/UObjectGlobals.h"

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

void AMoonAnchorSampleHUD::DrawHUD()
{
    Super::DrawHUD();
    if (Canvas == nullptr || Canvas->Canvas == nullptr || !FSlateApplication::IsInitialized())
    {
        return;
    }

    FSlateRenderer* Renderer = FSlateApplication::Get().GetRenderer();
    if (Renderer == nullptr)
    {
        return;
    }
    const TSharedRef<FSlateFontCache> FontCache = Renderer->GetFontCache();

    AMoonAnchorSampleGameMode* GameMode =
        Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this));
    if (GameMode == nullptr)
    {
        return;
    }

    const float Width = Canvas->ClipX;
    const float Height = Canvas->ClipY;
    if (!bLayoutValid ||
        !FMath::IsNearlyEqual(LayoutWidth, Width) ||
        !FMath::IsNearlyEqual(LayoutHeight, Height))
    {
        RebuildLayout(*GameMode, FontCache.Get(), Width, Height);
    }

    const int32 ContentTop = FMath::RoundToInt(ChromeHeight);
    const int32 ContentBottom =
        FMath::Max(ContentTop, FMath::RoundToInt(Height - BottomMargin));
    const float ViewHeight =
        FMath::Max(1.0f, static_cast<float>(ContentBottom - ContentTop));
    const float HalfView = ViewHeight * 0.5f;
    const float Top = -ScrollPosition - HalfView;

    FCanvasTileItem Background(
        FVector2D::ZeroVector,
        FVector2D(Width, Height),
        BackgroundColor);
    Background.BlendMode = SE_BLEND_Translucent;
    Canvas->DrawItem(Background);

    FCanvas* SceneCanvas = Canvas->Canvas;
    const bool bCanClip =
        (SceneCanvas->GetAllowedModes() & FCanvas::Allow_DeleteOnRender) != 0;
    if (bCanClip)
    {
        SceneCanvas->SetRenderTargetScissorRect(FIntRect(
            FIntPoint(0, ContentTop),
            FIntPoint(FMath::RoundToInt(Width), ContentBottom)));
    }

    for (const FMoonAnchorDisplayLine& Line : Lines)
    {
        const float ScreenY = static_cast<float>(ContentTop) + (Line.Y - Top);
        if (bCanClip)
        {
            if (ScreenY + Line.Height < static_cast<float>(ContentTop) ||
                ScreenY > static_cast<float>(ContentBottom))
            {
                continue;
            }
        }
        else if (ScreenY < static_cast<float>(ContentTop) ||
                 ScreenY + Line.Height > static_cast<float>(ContentBottom))
        {
            // Without a scissor, only draw lines that are fully inside the view.
            continue;
        }

        const float X = FMath::Max(SideMargin, (Width - Line.Width) * 0.5f);
        DrawLine(Line.Text, Line.Color, Line.FontSize, X, ScreenY, FontCache.Get());
    }

    if (bCanClip)
    {
        // Render the clipped content before drawing the header and footer.
        SceneCanvas->Flush_GameThread(true);
        SceneCanvas->SetRenderTargetScissorRect(FIntRect());

        FCanvasTileItem TopBar(
            FVector2D::ZeroVector,
            FVector2D(Width, ChromeHeight),
            BackgroundColor);
        TopBar.BlendMode = SE_BLEND_Translucent;
        Canvas->DrawItem(TopBar);

        FCanvasTileItem BottomBar(
            FVector2D(0.0f, Height - BottomMargin),
            FVector2D(Width, BottomMargin),
            BackgroundColor);
        BottomBar.BlendMode = SE_BLEND_Translucent;
        Canvas->DrawItem(BottomBar);
    }

    DrawLine(
        TEXT("MOON ANCHOR - Unreal sample"),
        TitleColor,
        20,
        SideMargin,
        18.0f,
        FontCache.Get());
    DrawLine(
        TEXT("Up/Down or PageUp/PageDown to scroll; Home/End to jump"),
        BodyColor,
        ChromeFontSize,
        SideMargin,
        44.0f,
        FontCache.Get());

    const float Span = ScrollMax - ScrollMin;
    const FString Status = Span > KINDA_SMALL_NUMBER
        ? FString::Printf(
              TEXT("Scroll %.0f%%"),
              (ScrollMax - ScrollPosition) / Span * 100.0f)
        : FString(TEXT("All content visible"));
    DrawLine(Status, FLinearColor::White, ChromeFontSize, SideMargin, 64.0f, FontCache.Get());
}

void AMoonAnchorSampleHUD::ScrollByLines(int32 Count)
{
    if (!bLayoutValid)
    {
        return;
    }
    ScrollTo(ScrollPosition + static_cast<float>(Count) * ScrollLineStep);
}

void AMoonAnchorSampleHUD::ScrollByPages(int32 Count)
{
    if (!bLayoutValid || Canvas == nullptr)
    {
        return;
    }
    const float PageStep =
        FMath::Max(1.0f, (Canvas->ClipY - ChromeHeight - BottomMargin) * 0.9f);
    ScrollTo(ScrollPosition + static_cast<float>(Count) * PageStep);
}

void AMoonAnchorSampleHUD::ScrollToTop()
{
    if (bLayoutValid)
    {
        ScrollTo(ScrollMax);
    }
}

void AMoonAnchorSampleHUD::ScrollToBottom()
{
    if (bLayoutValid)
    {
        ScrollTo(ScrollMin);
    }
}

void AMoonAnchorSampleHUD::ScrollTo(float Position)
{
    MoonAnchorSample::FScrollBounds Bounds;
    Bounds.Min = ScrollMin;
    Bounds.Max = ScrollMax;
    ScrollPosition = MoonAnchorSample::ClampScroll(Position, Bounds);
}

void AMoonAnchorSampleHUD::RebuildLayout(
    AMoonAnchorSampleGameMode& GameMode,
    FSlateFontCache& FontCache,
    float Width,
    float Height)
{
    Lines.Reset();
    ContentHeight = 0.0f;

    const float MaxWidth = FMath::Max(120.0f, Width - 2.0f * SideMargin);
    const auto AddBlock = [&](const FString& Text, int32 FontSize, const FLinearColor& Color, float GapAfter)
    {
        const std::vector<std::string> Wrapped = MoonAnchorSample::WrapTextToWidth(
            TCHAR_TO_UTF8(*Text),
            MaxWidth,
            [this, FontSize, &FontCache](const std::string& Candidate) {
                return MeasureWidth(FontCache, UTF8_TO_TCHAR(Candidate.c_str()), FontSize);
            });
        const float BaseHeight = MeasureHeight(FontCache, FontSize);
        for (const std::string& WrappedLine : Wrapped)
        {
            FMoonAnchorDisplayLine& Line = Lines.AddDefaulted_GetRef();
            Line.Text = UTF8_TO_TCHAR(WrappedLine.c_str());
            Line.Color = Color;
            Line.Y = ContentHeight;
            Line.FontSize = FontSize;
            if (Line.Text.IsEmpty())
            {
                Line.Height = BaseHeight;
            }
            else
            {
                const FShapedGlyphSequenceRef Shaped =
                    ShapeText(Line.Text, FontSize, FontCache);
                Line.Width = static_cast<float>(Shaped->GetMeasuredWidth());
                Line.Height = FMath::Max(
                    BaseHeight,
                    static_cast<float>(Shaped->GetMaxTextHeight()) + 2.0f);
            }
            ContentHeight += Line.Height;
        }
        ContentHeight += GapAfter;
    };

    if (GameMode.HasLoadError())
    {
        AddBlock(TEXT("MOON ANCHOR: content load failed"), TitleFontSize, ErrorTitleColor, 8.0f);
        AddBlock(GameMode.GetLoadError(), BodyFontSize, ErrorBodyColor, 0.0f);
    }
    else
    {
        const TArray<FMoonAnchorContentEntry>& Entries = GameMode.GetEntries();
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

    const int32 ContentTop = FMath::RoundToInt(ChromeHeight);
    const int32 ContentBottom =
        FMath::Max(ContentTop, FMath::RoundToInt(Height - BottomMargin));
    const float ViewHeight =
        FMath::Max(1.0f, static_cast<float>(ContentBottom - ContentTop));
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

    LayoutWidth = Width;
    LayoutHeight = Height;
    bLayoutValid = true;
}

void AMoonAnchorSampleHUD::DrawLine(
    const FString& Text,
    const FLinearColor& Color,
    int32 FontSize,
    float X,
    float Y,
    FSlateFontCache& FontCache)
{
    if (Canvas == nullptr || Text.IsEmpty())
    {
        return;
    }
    FCanvasShapedTextItem Item(
        FVector2D(X, Y),
        ShapeText(Text, FontSize, FontCache),
        Color);
    Canvas->DrawItem(Item);
}

FShapedGlyphSequenceRef AMoonAnchorSampleHUD::ShapeText(
    const FString& Text,
    int32 FontSize,
    FSlateFontCache& FontCache)
{
    const FSlateFontInfo Font = MakeFont(FontSize);
    const float DPIScale = Canvas != nullptr ? Canvas->GetDPIScale() : 1.0f;
    const TextBiDi::ETextDirection BaseDirection = TextBiDi::ComputeBaseDirection(Text);
    return FontCache.ShapeBidirectionalText(
        Text,
        Font,
        DPIScale,
        BaseDirection,
        ETextShapingMethod::FullShaping);
}

FSlateFontInfo AMoonAnchorSampleHUD::MakeFont(int32 Size)
{
    if (DisplayFont == nullptr && GEngine != nullptr)
    {
        DisplayFont = GEngine->GetMediumFont();
        if (DisplayFont == nullptr)
        {
            DisplayFont = LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto"));
        }
    }
    return FSlateFontInfo(DisplayFont, Size, FName(TEXT("Regular")));
}

float AMoonAnchorSampleHUD::MeasureWidth(
    FSlateFontCache& FontCache,
    const FString& Text,
    int32 Size)
{
    if (Text.IsEmpty())
    {
        return 0.0f;
    }
    return static_cast<float>(ShapeText(Text, Size, FontCache)->GetMeasuredWidth());
}

float AMoonAnchorSampleHUD::MeasureHeight(FSlateFontCache& FontCache, int32 Size)
{
    const float LatinHeight =
        static_cast<float>(ShapeText(TEXT("Ag"), Size, FontCache)->GetMaxTextHeight());
    const float FallbackHeight =
        static_cast<float>(ShapeText(TEXT("あ"), Size, FontCache)->GetMaxTextHeight());
    return FMath::Max(LatinHeight, FallbackHeight) + 2.0f;
}
