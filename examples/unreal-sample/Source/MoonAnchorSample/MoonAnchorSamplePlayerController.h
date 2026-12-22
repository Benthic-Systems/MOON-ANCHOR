#pragma once

#include "CoreMinimal.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorSamplePlayerController.generated.h"

class ACameraActor;
class SMoonAnchorTextView;
class UGameViewportClient;
class ULocalPlayer;

/**
 * Owns the sample's local view: the scene camera, the Slate content overlay,
 * and its scrolling.
 *
 * A game mode only exists on the server, so overlay ownership lives on the
 * local player controller instead. Each client or split-screen player drives
 * its own widget and its own world's viewport.
 */
UCLASS()
class MOONANCHORSAMPLE_API AMoonAnchorSamplePlayerController : public APlayerController
{
    GENERATED_BODY()

public:
    AMoonAnchorSamplePlayerController();

    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;
    virtual void ReceivedPlayer() override;
    virtual void SetupInputComponent() override;

    void ScrollByLines(int32 Count);
    void ScrollByPages(int32 Count);
    void ScrollToTop();
    void ScrollToBottom();

private:
    void InitializeLocalView();
    void LoadContent();
    void SetupSceneCamera();
    void CreateContentWidget();

    const TArray<FMoonAnchorContentEntry>& GetEntries() const;

    void ScrollUp();
    void ScrollDown();
    void PageUp();
    void PageDown();
    void JumpToTop();
    void JumpToBottom();

    UPROPERTY(Transient)
    UMoonAnchorContentAsset* LoadedContent;

    UPROPERTY(Transient)
    ACameraActor* ViewCamera;

    /** The world's viewport that owns ContentWidget, retained for cleanup. */
    UPROPERTY(Transient)
    UGameViewportClient* ContentViewport;

    /** The local player whose viewport sub-rect owns ContentWidget. */
    UPROPERTY(Transient)
    ULocalPlayer* ContentPlayer;

    TSharedPtr<SMoonAnchorTextView> ContentWidget;
    FString LoadError;
    bool bLoadError;
    bool bViewInitialized;
};
