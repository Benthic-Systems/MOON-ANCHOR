#include "MoonAnchorSampleHUD.h"

#include "CanvasItem.h"
#include "Engine/Canvas.h"
#include "Engine/Engine.h"
#include "Engine/Font.h"
#include "Fonts/FontMeasure.h"
#include "Framework/Application/SlateApplication.h"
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

const FLinearColor TitleColor(1.0f, 0.84f, 0.55f, 1.0f);
const FLinearColor BodyColor(0.66f, 0.80f, 1.0f, 1.0f);
const FLinearColor ErrorTitleColor(1.0f, 0.35f, 0.30f, 1.0f);
const FLinearColor ErrorBodyColor(1.0f, 0.72f, 0.68f, 1.0f);
}

void AMoonAnchorSampleHUD::DrawHUD()
{
    Super::DrawHUD();
    if (Canvas == nullptr || !FSlateApplication::IsInitialized())
    {
        return;
    }

    FSlateRenderer* Renderer = FSlateApplication::Get().GetRenderer();
    if (Renderer == nullptr)
    {
        return;
    }
    const TSharedRef<FSlateFontMeasure> FontMeasure = Renderer->GetFontMeasureService();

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
        RebuildLayout(*GameMode, FontMeasure.Get(), Width, Height);
    }

    FCanvasTileItem Background(
        FVector2D::ZeroVector,
        FVector2D(Width, Height),
        FLinearColor(0.01f, 0.02f, 0.05f, 0.82f));
    Background.BlendMode = SE_BLEND_Translucent;
    Canvas->DrawItem(Background);

    const float ViewHeight = FMath::Max(1.0f, Height - ChromeHeight - BottomMargin);
    const float HalfView = ViewHeight * 0.5f;
    const float Top = -ScrollPosition - HalfView;

    for (const FMoonAnchorDisplayLine& Line : Lines)
    {
        const float ScreenY = ChromeHeight + (Line.Y - Top);
        if (ScreenY + Line.Height < ChromeHeight || ScreenY > Height - BottomMargin)
        {
            continue;
        }
        const float X = FMath::Max(SideMargin, (Width - Line.Width) * 0.5f);
        DrawLine(Line.Text, Line.Color, Line.FontSize, X, ScreenY);
    }

    DrawLine(TEXT("MOON ANCHOR - Unreal sample"), TitleColor, 20, SideMargin, 18.0f);
    DrawLine(
        TEXT("Up/Down or PageUp/PageDown to scroll; Home/End to jump"),
        BodyColor,
        ChromeFontSize,
        SideMargin,
        44.0f);

    const float Span = ScrollMax - ScrollMin;
    const FString Status = Span > KINDA_SMALL_NUMBER
        ? FString::Printf(
              TEXT("Scroll %.0f%%"),
              (ScrollMax - ScrollPosition) / Span * 100.0f)
        : FString(TEXT("All content visible"));
    DrawLine(Status, FLinearColor::White, ChromeFontSize, SideMargin, 64.0f);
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
    FSlateFontMeasure& Measure,
    float Width,
    float Height)
{
    Lines.Reset();
    ContentHeight = 0.0f;

    const float MaxWidth = FMath::Max(120.0f, Width - 2.0f * SideMargin);
    const auto AddBlock = [&](const FString& Text, int32 FontSize, const FLinearColor& Color, float GapAfter)
    {
        const float WideWidth = FMath::Max3(
            MeasureWidth(Measure, TEXT("W"), FontSize),
            MeasureWidth(Measure, TEXT("あ"), FontSize),
            1.0f);
        const int32 Columns = FMath::Max(8, FMath::FloorToInt(MaxWidth / WideWidth));
        const std::vector<std::string> Wrapped = MoonAnchorSample::WrapText(
            TCHAR_TO_UTF8(*Text), static_cast<std::size_t>(Columns));
        const float LineHeight = MeasureHeight(Measure, FontSize);
        for (const std::string& WrappedLine : Wrapped)
        {
            FMoonAnchorDisplayLine& Line = Lines.AddDefaulted_GetRef();
            Line.Text = UTF8_TO_TCHAR(WrappedLine.c_str());
            Line.Color = Color;
            Line.Y = ContentHeight;
            Line.Height = LineHeight;
            Line.FontSize = FontSize;
            Line.Width = MeasureWidth(Measure, Line.Text, FontSize);
            ContentHeight += LineHeight;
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

    const float ViewHeight = FMath::Max(1.0f, Height - ChromeHeight - BottomMargin);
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
    float Y)
{
    if (Canvas == nullptr || Text.IsEmpty())
    {
        return;
    }
    FCanvasTextItem Item(FVector2D(X, Y), FText::FromString(Text), MakeFont(FontSize), Color);
    Canvas->DrawItem(Item);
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
    FSlateFontMeasure& Measure,
    const FString& Text,
    int32 Size)
{
    const float DPIScale = Canvas != nullptr ? Canvas->GetDPIScale() : 1.0f;
    return Measure.Measure(Text, MakeFont(Size), DPIScale).X;
}

float AMoonAnchorSampleHUD::MeasureHeight(FSlateFontMeasure& Measure, int32 Size)
{
    const FSlateFontInfo Font = MakeFont(Size);
    const float DPIScale = Canvas != nullptr ? Canvas->GetDPIScale() : 1.0f;
    const float LatinHeight = Measure.Measure(TEXT("Ag"), Font, DPIScale).Y;
    const float FallbackHeight = Measure.Measure(TEXT("あ"), Font, DPIScale).Y;
    return FMath::Max(LatinHeight, FallbackHeight) + 2.0f;
}
