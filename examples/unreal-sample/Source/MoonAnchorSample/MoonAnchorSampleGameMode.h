#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "MoonAnchorSampleGameMode.generated.h"

class UMoonAnchorContentAsset;

/** Loads the sample manifest at start and builds the display scene in code. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleGameMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    AMoonAnchorSampleGameMode();

    virtual void StartPlay() override;

private:
    void BuildScene();

    UPROPERTY(Transient)
    UMoonAnchorContentAsset* LoadedContent;
};
