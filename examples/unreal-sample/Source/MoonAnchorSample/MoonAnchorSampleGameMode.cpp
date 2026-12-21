#include "MoonAnchorSampleGameMode.h"

#include "Camera/CameraActor.h"
#include "Engine/GameViewportClient.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorSamplePlayerController.h"
#include "MoonAnchorTextView.h"

AMoonAnchorSampleGameMode::AMoonAnchorSampleGameMode()
{
    // The sample uses a fixed camera view target, so no pawn is spawned.
    DefaultPawnClass = nullptr;
    PlayerControllerClass = AMoonAnchorSamplePlayerController::StaticClass();

    LoadedContent = nullptr;
    ViewCamera = nullptr;
    ContentViewport = nullptr;
    bLoadError = false;
}

void AMoonAnchorSampleGameMode::StartPlay()
{
    Super::StartPlay();
    BuildScene();
}

void AMoonAnchorSampleGameMode::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
    if (ContentWidget.IsValid() && ContentViewport != nullptr)
    {
        ContentViewport->RemoveViewportWidgetContent(ContentWidget.ToSharedRef());
    }
    ContentWidget.Reset();
    ContentViewport = nullptr;
    Super::EndPlay(EndPlayReason);
}

void AMoonAnchorSampleGameMode::BuildScene()
{
    UWorld* World = GetWorld();
    if (World == nullptr)
    {
        return;
    }

    FString Error;
    LoadedContent = UMoonAnchorContentLoader::LoadManifest(
        UMoonAnchorContentLoader::DefaultManifestPath(), Error);
    bLoadError = LoadedContent == nullptr;
    if (bLoadError)
    {
        LoadError = Error.IsEmpty() ? TEXT("Unknown error.") : Error;
        UE_LOG(LogTemp, Error, TEXT("MOON ANCHOR: %s"), *LoadError);
    }
    else
    {
        UE_LOG(
            LogTemp,
            Display,
            TEXT("MOON ANCHOR: loaded %d entries from mod '%s' (%s)"),
            LoadedContent->Entries.Num(),
            *LoadedContent->ModId,
            *LoadedContent->FormatVersion);
    }

    ViewCamera = World->SpawnActor<ACameraActor>(
        FVector(0.0f, -1000.0f, 0.0f), FRotator(0.0f, 90.0f, 0.0f));
    if (ViewCamera != nullptr)
    {
        if (APlayerController* PlayerController = World->GetFirstPlayerController())
        {
            PlayerController->SetViewTarget(ViewCamera);
        }
    }

    CreateContentWidget();
}

void AMoonAnchorSampleGameMode::CreateContentWidget()
{
    if (ContentWidget.IsValid())
    {
        return;
    }

    // Use this world's viewport rather than the global one: with multiple PIE
    // worlds, GEngine->GameViewport may belong to a different world.
    UWorld* World = GetWorld();
    UGameViewportClient* GameViewport = World != nullptr ? World->GetGameViewport() : nullptr;
    if (GameViewport == nullptr)
    {
        return;
    }

    ContentViewport = GameViewport;
    ContentWidget = SNew(SMoonAnchorTextView);
    ContentWidget->SetContent(GetEntries(), LoadError, bLoadError);
    ContentViewport->AddViewportWidgetContent(ContentWidget.ToSharedRef());
}

void AMoonAnchorSampleGameMode::ScrollByLines(int32 Count)
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollByLines(Count);
    }
}

void AMoonAnchorSampleGameMode::ScrollByPages(int32 Count)
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollByPages(Count);
    }
}

void AMoonAnchorSampleGameMode::ScrollToTop()
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollToTop();
    }
}

void AMoonAnchorSampleGameMode::ScrollToBottom()
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollToBottom();
    }
}

const TArray<FMoonAnchorContentEntry>& AMoonAnchorSampleGameMode::GetEntries() const
{
    static const TArray<FMoonAnchorContentEntry> Empty;
    return LoadedContent != nullptr ? LoadedContent->Entries : Empty;
}
