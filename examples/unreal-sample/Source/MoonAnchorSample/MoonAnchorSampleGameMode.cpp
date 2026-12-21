#include "MoonAnchorSampleGameMode.h"

#include "Camera/CameraActor.h"
#include "Components/LightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorDisplayActor.h"
#include "MoonAnchorManifestCore.h"
#include "MoonAnchorSampleHUD.h"
#include "MoonAnchorSamplePlayerController.h"

namespace
{
constexpr float EntryGap = 70.0f;
constexpr float CameraDistance = 1000.0f;
constexpr float ScrollStep = 120.0f;
constexpr float PageStep = 600.0f;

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

/** Lay entries downward from Z=0 and return the total height. */
float LayoutEntries(
    UWorld* World,
    const TArray<FMoonAnchorContentEntry>& Entries,
    bool bError)
{
    float TotalHeight = 0.0f;
    for (const FMoonAnchorContentEntry& Entry : Entries)
    {
        TotalHeight += AMoonAnchorDisplayActor::EstimateBlockHeight(Entry);
    }
    TotalHeight += EntryGap * FMath::Max(0, Entries.Num() - 1);

    float Cursor = 0.0f;
    for (const FMoonAnchorContentEntry& Entry : Entries)
    {
        const float Height = AMoonAnchorDisplayActor::EstimateBlockHeight(Entry);
        AMoonAnchorDisplayActor* Display =
            SpawnDisplay(World, FVector(0.0f, 0.0f, Cursor - Height * 0.5f));
        if (Display != nullptr)
        {
            if (bError)
            {
                Display->SetError(Entry.Description);
            }
            else
            {
                Display->SetEntry(Entry);
            }
        }
        Cursor -= Height + EntryGap;
    }
    return TotalHeight;
}
}

AMoonAnchorSampleGameMode::AMoonAnchorSampleGameMode()
{
    // The sample uses a fixed camera view target, so no pawn is spawned.
    DefaultPawnClass = nullptr;
    PlayerControllerClass = AMoonAnchorSamplePlayerController::StaticClass();
    HUDClass = AMoonAnchorSampleHUD::StaticClass();

    LoadedContent = nullptr;
    ViewCamera = nullptr;
    ScrollPosition = 0.0f;
    ScrollMin = 0.0f;
    ScrollMax = 0.0f;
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

    float ContentHeight = 0.0f;
    if (LoadedContent == nullptr)
    {
        // In-world text stays visible in Shipping, unlike debug messages.
        UE_LOG(LogTemp, Error, TEXT("MOON ANCHOR: %s"), *Error);
        TArray<FMoonAnchorContentEntry> ErrorEntries;
        FMoonAnchorContentEntry& Entry = ErrorEntries.AddDefaulted_GetRef();
        Entry.Source = TEXT("manifest");
        Entry.Title = TEXT("MOON ANCHOR: content load failed");
        Entry.Description = Error.IsEmpty() ? TEXT("Unknown error.") : Error;
        ContentHeight = LayoutEntries(World, ErrorEntries, true);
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
        ContentHeight = LayoutEntries(World, LoadedContent->Entries, false);
    }

    const MoonAnchorSample::FScrollBounds Bounds =
        MoonAnchorSample::ComputeScrollBounds(ContentHeight, CameraDistance * 0.5f);
    ScrollMin = Bounds.Min;
    ScrollMax = Bounds.Max;
    ScrollPosition = ScrollMax;

    ViewCamera = World->SpawnActor<ACameraActor>(
        FVector(0.0f, -CameraDistance, ScrollPosition),
        FRotator(0.0f, 90.0f, 0.0f));
    if (ViewCamera != nullptr)
    {
        if (APlayerController* PlayerController = World->GetFirstPlayerController())
        {
            PlayerController->SetViewTarget(ViewCamera);
        }
    }
}

void AMoonAnchorSampleGameMode::ScrollBySteps(int32 Steps)
{
    ScrollTo(ScrollPosition + Steps * ScrollStep);
}

void AMoonAnchorSampleGameMode::ScrollByPages(int32 Pages)
{
    ScrollTo(ScrollPosition + Pages * PageStep);
}

void AMoonAnchorSampleGameMode::ScrollToTop()
{
    ScrollTo(ScrollMax);
}

void AMoonAnchorSampleGameMode::ScrollToBottom()
{
    ScrollTo(ScrollMin);
}

void AMoonAnchorSampleGameMode::ScrollTo(float Position)
{
    MoonAnchorSample::FScrollBounds Bounds;
    Bounds.Min = ScrollMin;
    Bounds.Max = ScrollMax;
    ScrollPosition = MoonAnchorSample::ClampScroll(Position, Bounds);

    if (ViewCamera != nullptr)
    {
        ViewCamera->SetActorLocation(
            FVector(0.0f, -CameraDistance, ScrollPosition));
    }
}
