#pragma once

#include "CoreMinimal.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorSamplePlayerController.generated.h"

/** Binds scroll keys for the sample scene without needing input config. */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSamplePlayerController : public APlayerController
{
    GENERATED_BODY()

public:
    virtual void SetupInputComponent() override;

private:
    void ScrollUp();
    void ScrollDown();
    void PageUp();
    void PageDown();
    void JumpToTop();
    void JumpToBottom();
};
