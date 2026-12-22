#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "MoonAnchorSampleGameMode.generated.h"

/**
 * Sample game mode.
 *
 * The local player controller owns the content overlay and scrolling, so this
 * class only selects the sample's controller and keeps the fixed-camera setup
 * pawn-free.
 */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleGameMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    AMoonAnchorSampleGameMode();
};
