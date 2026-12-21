#include "MoonAnchorSampleGameMode.h"

#include "Camera/CameraActor.h"
#include "Engine/Engine.h"
#include "Engine/World.h"
#include "GameFramework/DefaultPawn.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorDisplayActor.h"

AMoonAnchorSampleGameMode::AMoonAnchorSampleGameMode()
{
    DefaultPawnClass = ADefaultPawn::StaticClass();
    LoadedContent = nullptr;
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
    if (LoadedContent == nullptr)
    {
        UE_LOG(LogTemp, Error, TEXT("MOON ANCHOR: %s"), *Error);
        if (GEngine != nullptr)
        {
            GEngine->AddOnScreenDebugMessage(
                -1, 30.0f, FColor::Red, FString::Printf(TEXT("MOON ANCHOR: %s"), *Error));
        }
        return;
    }

    UE_LOG(
        LogTemp,
        Display,
        TEXT("MOON ANCHOR: loaded %d entries from mod '%s' (%s)"),
        LoadedContent->Entries.Num(),
        *LoadedContent->ModId,
        *LoadedContent->FormatVersion);
    if (GEngine != nullptr)
    {
        GEngine->AddOnScreenDebugMessage(
            -1,
            10.0f,
            FColor(255, 214, 140),
            FString::Printf(
                TEXT("MOON ANCHOR '%s' (%s): %d entries"),
                *LoadedContent->ModId,
                *LoadedContent->FormatVersion,
                LoadedContent->Entries.Num()));
    }

    // A vertical chain of entries, centered on the camera's view.
    constexpr float Spacing = 170.0f;
    const float StartZ = 160.0f + 0.5f * Spacing * (LoadedContent->Entries.Num() - 1);
    for (int32 Index = 0; Index < LoadedContent->Entries.Num(); ++Index)
    {
        const FVector Location(0.0f, 0.0f, StartZ - Index * Spacing);
        const FRotator Rotation(0.0f, -90.0f, 0.0f);
        AMoonAnchorDisplayActor* Display = World->SpawnActor<AMoonAnchorDisplayActor>(Location, Rotation);
        if (Display != nullptr)
        {
            Display->SetEntry(LoadedContent->Entries[Index]);
        }
    }

    const float CameraDistance = FMath::Max(
        1000.0f, 160.0f * LoadedContent->Entries.Num());
    ACameraActor* Camera = World->SpawnActor<ACameraActor>(
        FVector(0.0f, -CameraDistance, 160.0f), FRotator(0.0f, 90.0f, 0.0f));
    if (Camera != nullptr)
    {
        if (APlayerController* PlayerController = World->GetFirstPlayerController())
        {
            PlayerController->SetViewTarget(Camera);
        }
    }
}
