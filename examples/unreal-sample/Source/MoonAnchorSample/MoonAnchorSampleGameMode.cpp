#include "MoonAnchorSampleGameMode.h"

#include "Camera/CameraActor.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorSampleHUD.h"
#include "MoonAnchorSamplePlayerController.h"

AMoonAnchorSampleGameMode::AMoonAnchorSampleGameMode()
{
    // The sample uses a fixed camera view target, so no pawn is spawned.
    DefaultPawnClass = nullptr;
    PlayerControllerClass = AMoonAnchorSamplePlayerController::StaticClass();
    HUDClass = AMoonAnchorSampleHUD::StaticClass();

    LoadedContent = nullptr;
    ViewCamera = nullptr;
    bLoadError = false;
}

void AMoonAnchorSampleGameMode::StartPlay()
{
    Super::StartPlay();
    BuildScene();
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
}

const TArray<FMoonAnchorContentEntry>& AMoonAnchorSampleGameMode::GetEntries() const
{
    static const TArray<FMoonAnchorContentEntry> Empty;
    return LoadedContent != nullptr ? LoadedContent->Entries : Empty;
}
