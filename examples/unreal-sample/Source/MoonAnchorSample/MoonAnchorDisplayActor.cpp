#include "MoonAnchorDisplayActor.h"

#include "Components/TextRenderComponent.h"

AMoonAnchorDisplayActor::AMoonAnchorDisplayActor()
{
    PrimaryActorTick.bCanEverTick = false;

    USceneComponent* SceneRoot = CreateDefaultSubobject<USceneComponent>(TEXT("Root"));
    RootComponent = SceneRoot;

    TitleText = CreateDefaultSubobject<UTextRenderComponent>(TEXT("TitleText"));
    TitleText->SetupAttachment(SceneRoot);
    TitleText->SetRelativeLocation(FVector(0.0f, 0.0f, 26.0f));
    TitleText->SetHorizontalAlignment(EHTA_Center);
    TitleText->SetVerticalAlignment(EVRTA_TextCenter);
    TitleText->SetWorldSize(34.0f);
    TitleText->SetTextRenderColor(FColor(255, 214, 140));

    DescriptionText = CreateDefaultSubobject<UTextRenderComponent>(TEXT("DescriptionText"));
    DescriptionText->SetupAttachment(SceneRoot);
    DescriptionText->SetRelativeLocation(FVector(0.0f, 0.0f, -18.0f));
    DescriptionText->SetHorizontalAlignment(EHTA_Center);
    DescriptionText->SetVerticalAlignment(EVRTA_TextCenter);
    DescriptionText->SetWorldSize(16.0f);
    DescriptionText->SetTextRenderColor(FColor(170, 205, 255));
}

void AMoonAnchorDisplayActor::SetEntry(const FMoonAnchorContentEntry& Entry)
{
    TitleText->SetText(FText::FromString(Entry.Title));
    DescriptionText->SetText(FText::FromString(Entry.Description));
}
