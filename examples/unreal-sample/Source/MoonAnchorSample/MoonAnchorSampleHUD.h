#pragma once

#include "CoreMinimal.h"
#include "GameFramework/HUD.h"
#include "MoonAnchorSampleHUD.generated.h"

/** Screen-space controls and scroll status for the sample scene. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleHUD : public AHUD
{
    GENERATED_BODY()

public:
    virtual void DrawHUD() override;
};
