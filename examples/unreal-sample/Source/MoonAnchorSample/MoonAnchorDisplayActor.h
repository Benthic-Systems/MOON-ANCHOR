#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorDisplayActor.generated.h"

class UTextRenderComponent;

/** Displays one imported content record as title and description text. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorDisplayActor : public AActor
{
    GENERATED_BODY()

public:
    AMoonAnchorDisplayActor();

    void SetEntry(const FMoonAnchorContentEntry& Entry);

private:
    UPROPERTY(VisibleAnywhere, Category = "Moon Anchor")
    UTextRenderComponent* TitleText;

    UPROPERTY(VisibleAnywhere, Category = "Moon Anchor")
    UTextRenderComponent* DescriptionText;
};
