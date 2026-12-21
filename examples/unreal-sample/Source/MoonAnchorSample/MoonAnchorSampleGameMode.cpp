#include "MoonAnchorSampleGameMode.h"

#include "Camera/CameraActor.h"
#include "Components/LightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/World.h"
#include "GameFramework/DefaultPawn.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorDisplayActor.h"

#include <vector>

namespace
{
constexpr float EntryGap = 70.0f;

void SpawnLighting(UWorld* World)
{
    // TextRender uses the lit DefaultTextMaterialOpaque, so the empty Entry map
    // needs its own movable lights. Runtime-spawned lights must be Movable.
    ADirectionalLight* KeyLight = World->SpawnActor<ADirectionalLight>(
        FVector::ZeroVector, FRotator(-25.0f, 90.0f, 0.0f));
    if (KeyLight != nullptr)
    {
        ULightComponent* Light = KeyLight->GetLightComponent();
        Light->SetMobility(EComponentMobility::Movable);
        Light->SetIntensity(5.0f);
        Light->SetLightColor(FLinearColor(1.0f, 0.93f, 0.82f));
        Light->SetCastShadows(false);
    }

    ADirectionalLight* FillLight = World->SpawnActor<ADirectionalLight>(
        FVector::ZeroVector, FRotator(10.0f, 55.0f, 0.0f));
    if (FillLight != nullptr)
    {
        ULightComponent* Light = FillLight->GetLightComponent();
        Light->SetMobility(EComponentMobility::Movable);
        Light->SetIntensity(2.0f);
        Light->SetLightColor(FLinearColor(0.62f, 0.78f, 1.0f));
        Light->SetCastShadows(false);
    }
}

AMoonAnchorDisplayActor* SpawnDisplay(UWorld* World, const FVector& Location)
{
    return World->SpawnActor<AMoonAnchorDisplayActor>(
        Location, FRotator(0.0f, -90.0f, 0.0f));
}

void SpawnCamera(UWorld* World, float ContentHeight)
{
    const float CameraDistance = FMath::Max(1000.0f, ContentHeight * 1.2f + 300.0f);
    ACameraActor* Camera = World->SpawnActor<ACameraActor>(
        FVector(0.0f, -CameraDistance, 0.0f), FRotator(0.0f, 90.0f, 0.0f));
    if (Camera != nullptr)
    {
        if (APlayerController* PlayerController = World->GetFirstPlayerController())
        {
            PlayerController->SetViewTarget(Camera);
        }
    }
}
}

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

    SpawnLighting(World);

    FString Error;
    LoadedContent = UMoonAnchorContentLoader::LoadManifest(
        UMoonAnchorContentLoader::DefaultManifestPath(), Error);

    float ContentHeight = 120.0f;
    if (LoadedContent == nullptr)
    {
        // In-world text stays visible in Shipping, unlike debug messages.
        UE_LOG(LogTemp, Error, TEXT("MOON ANCHOR: %s"), *Error);
        AMoonAnchorDisplayActor* ErrorDisplay = SpawnDisplay(World, FVector::ZeroVector);
        if (ErrorDisplay != nullptr)
        {
            ErrorDisplay->SetError(Error.IsEmpty() ? TEXT("Unknown error.") : Error);
        }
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

        std::vector<float> BlockHeights;
        BlockHeights.reserve(static_cast<std::size_t>(LoadedContent->Entries.Num()));
        float TotalHeight = 0.0f;
        for (const FMoonAnchorContentEntry& Entry : LoadedContent->Entries)
        {
            const float Height = AMoonAnchorDisplayActor::EstimateBlockHeight(Entry);
            BlockHeights.push_back(Height);
            TotalHeight += Height;
        }
        TotalHeight += EntryGap * FMath::Max(0, LoadedContent->Entries.Num() - 1);
        ContentHeight = TotalHeight;

        float Cursor = TotalHeight * 0.5f;
        for (int32 Index = 0; Index < LoadedContent->Entries.Num(); ++Index)
        {
            const float Height = BlockHeights[static_cast<std::size_t>(Index)];
            const float CenterZ = Cursor - Height * 0.5f;
            AMoonAnchorDisplayActor* Display =
                SpawnDisplay(World, FVector(0.0f, 0.0f, CenterZ));
            if (Display != nullptr)
            {
                Display->SetEntry(LoadedContent->Entries[Index]);
            }
            Cursor -= Height + EntryGap;
        }
    }

    SpawnCamera(World, ContentHeight);
}
