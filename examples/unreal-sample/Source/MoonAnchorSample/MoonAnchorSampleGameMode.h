#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "MoonAnchorSampleGameMode.generated.h"

class ACameraActor;
class UMoonAnchorContentAsset;

/**
 * Loads the sample manifest and lays every entry out in one scrollable chain.
 *
 * Text keeps a fixed world size, so the camera scrolls instead of pulling back
 * when content grows. This keeps 100 entries and 2,000-character values
 * readable, and the same path displays long load errors.
 */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleGameMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    AMoonAnchorSampleGameMode();

    virtual void StartPlay() override;

    void ScrollBySteps(int32 Steps);
    void ScrollByPages(int32 Pages);
    void ScrollToTop();
    void ScrollToBottom();

    float GetScrollPosition() const { return ScrollPosition; }
    float GetScrollMin() const { return ScrollMin; }
    float GetScrollMax() const { return ScrollMax; }

private:
    void BuildScene();
    void ScrollTo(float Position);

    UPROPERTY(Transient)
    UMoonAnchorContentAsset* LoadedContent;

    UPROPERTY(Transient)
    ACameraActor* ViewCamera;

    float ScrollPosition;
    float ScrollMin;
    float ScrollMax;
};
