#include "MoonAnchorDisplayActor.h"

#include "Components/TextRenderComponent.h"
#include "MoonAnchorManifestCore.h"

namespace
{
constexpr std::size_t TitleColumns = 36;
constexpr std::size_t DescriptionColumns = 72;
constexpr float TitleWorldSize = 28.0f;
constexpr float DescriptionWorldSize = 14.0f;
constexpr float TitleLineHeight = 34.0f;
constexpr float DescriptionLineHeight = 17.0f;
constexpr float TitleDescriptionGap = 12.0f;

FString JoinLines(const std::vector<std::string>& Lines)
{
    FString Result;
    for (std::size_t Index = 0; Index < Lines.size(); ++Index)
    {
        if (Index != 0)
        {
            Result += TEXT("\n");
        }
        Result += FString(UTF8_TO_TCHAR(Lines[Index].c_str()));
    }
    return Result;
}
}

AMoonAnchorDisplayActor::AMoonAnchorDisplayActor()
{
    PrimaryActorTick.bCanEverTick = false;

    USceneComponent* SceneRoot = CreateDefaultSubobject<USceneComponent>(TEXT("Root"));
    RootComponent = SceneRoot;

    TitleText = CreateDefaultSubobject<UTextRenderComponent>(TEXT("TitleText"));
    TitleText->SetupAttachment(SceneRoot);
    TitleText->SetHorizontalAlignment(EHTA_Center);
    TitleText->SetVerticalAlignment(EVRTA_TextCenter);
    TitleText->SetWorldSize(TitleWorldSize);

    DescriptionText = CreateDefaultSubobject<UTextRenderComponent>(TEXT("DescriptionText"));
    DescriptionText->SetupAttachment(SceneRoot);
    DescriptionText->SetHorizontalAlignment(EHTA_Center);
    DescriptionText->SetVerticalAlignment(EVRTA_TextCenter);
    DescriptionText->SetWorldSize(DescriptionWorldSize);
}

void AMoonAnchorDisplayActor::SetEntry(const FMoonAnchorContentEntry& Entry)
{
    ApplyText(
        Entry.Title,
        Entry.Description,
        FColor(255, 214, 140),
        FColor(170, 205, 255));
}

void AMoonAnchorDisplayActor::SetError(const FString& Message)
{
    ApplyText(
        TEXT("MOON ANCHOR: content load failed"),
        Message,
        FColor(255, 120, 110),
        FColor(255, 190, 180));
}

float AMoonAnchorDisplayActor::EstimateBlockHeight(const FMoonAnchorContentEntry& Entry)
{
    const std::size_t TitleLines = MoonAnchorSample::WrapText(
        TCHAR_TO_UTF8(*Entry.Title), TitleColumns).size();
    const std::size_t DescriptionLines = MoonAnchorSample::WrapText(
        TCHAR_TO_UTF8(*Entry.Description), DescriptionColumns).size();
    return static_cast<float>(TitleLines) * TitleLineHeight +
           static_cast<float>(DescriptionLines) * DescriptionLineHeight +
           TitleDescriptionGap;
}

void AMoonAnchorDisplayActor::ApplyText(
    const FString& Title,
    const FString& Description,
    const FColor& TitleColor,
    const FColor& DescriptionColor)
{
    const std::vector<std::string> TitleLines = MoonAnchorSample::WrapText(
        TCHAR_TO_UTF8(*Title), TitleColumns);
    const std::vector<std::string> DescriptionLines = MoonAnchorSample::WrapText(
        TCHAR_TO_UTF8(*Description), DescriptionColumns);

    TitleText->SetText(FText::FromString(JoinLines(TitleLines)));
    DescriptionText->SetText(FText::FromString(JoinLines(DescriptionLines)));
    TitleText->SetTextRenderColor(TitleColor);
    DescriptionText->SetTextRenderColor(DescriptionColor);

    const float TitleHeight = static_cast<float>(TitleLines.size()) * TitleLineHeight;
    const float DescriptionHeight =
        static_cast<float>(DescriptionLines.size()) * DescriptionLineHeight;
    const float TotalHeight = TitleHeight + DescriptionHeight + TitleDescriptionGap;

    TitleText->SetRelativeLocation(
        FVector(0.0f, 0.0f, TotalHeight * 0.5f - TitleHeight * 0.5f));
    DescriptionText->SetRelativeLocation(
        FVector(0.0f, 0.0f, -TotalHeight * 0.5f + DescriptionHeight * 0.5f));
}
