#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorSampleGameMode.generated.h"

class ACameraActor;
class SMoonAnchorTextView;
class UGameViewportClient;
class UMoonAnchorContentAsset;

/**
 * Loads the sample manifest and hosts the Slate text view.
 *
 * The text view uses Slate shaped glyphs and clipping, so complex scripts and
 * partially visible lines are handled by the renderer rather than a text mesh.
 */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSampleGameMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    AMoonAnchorSampleGameMode();

    virtual void StartPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

    void ScrollByLines(int32 Count);
    void ScrollByPages(int32 Count);
    void ScrollToTop();
    void ScrollToBottom();

    const TArray<FMoonAnchorContentEntry>& GetEntries() const;
    const FString& GetLoadError() const { return LoadError; }
    bool HasLoadError() const { return bLoadError; }

private:
    void BuildScene();
    void CreateContentWidget();

    UPROPERTY(Transient)
    UMoonAnchorContentAsset* LoadedContent;

    UPROPERTY(Transient)
    ACameraActor* ViewCamera;

    /** The world's viewport that owns ContentWidget, retained for cleanup. */
    UPROPERTY(Transient)
    UGameViewportClient* ContentViewport;

    TSharedPtr<SMoonAnchorTextView> ContentWidget;
    FString LoadError;
    bool bLoadError;
};
