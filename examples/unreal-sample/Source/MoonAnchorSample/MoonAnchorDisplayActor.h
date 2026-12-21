#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorDisplayActor.generated.h"

class UTextRenderComponent;

/** Displays one imported content record as wrapped title and description text. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorDisplayActor : public AActor
{
    GENERATED_BODY()

public:
    AMoonAnchorDisplayActor();

    void SetEntry(const FMoonAnchorContentEntry& Entry);
    void SetError(const FString& Message);

    /** Approximate world-space height of the wrapped block, for scene layout. */
    static float EstimateBlockHeight(const FMoonAnchorContentEntry& Entry);

private:
    void ApplyText(
        const FString& Title,
        const FString& Description,
        const FColor& TitleColor,
        const FColor& DescriptionColor);

    UPROPERTY(VisibleAnywhere, Category = "Moon Anchor")
    UTextRenderComponent* TitleText;

    UPROPERTY(VisibleAnywhere, Category = "Moon Anchor")
    UTextRenderComponent* DescriptionText;
};
