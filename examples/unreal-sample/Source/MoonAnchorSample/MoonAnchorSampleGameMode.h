#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorSampleGameMode.generated.h"

class ACameraActor;
class UMoonAnchorContentAsset;

/**
 * Loads the sample manifest and exposes it to the HUD display.
 *
 * The HUD renders through the Canvas/Slate runtime font path, which supports
 * composite-font fallback and has no 16-bit text mesh limit.
 */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleGameMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    AMoonAnchorSampleGameMode();

    virtual void StartPlay() override;

    const TArray<FMoonAnchorContentEntry>& GetEntries() const;
    const FString& GetLoadError() const { return LoadError; }
    bool HasLoadError() const { return bLoadError; }

private:
    void BuildScene();

    UPROPERTY(Transient)
    UMoonAnchorContentAsset* LoadedContent;

    UPROPERTY(Transient)
    ACameraActor* ViewCamera;

    FString LoadError;
    bool bLoadError;
};
