#include "MoonAnchorSamplePlayerController.h"

#include "Camera/CameraActor.h"
#include "Components/InputComponent.h"
#include "Engine/GameViewportClient.h"
#include "Engine/LocalPlayer.h"
#include "Engine/World.h"
#include "InputCoreTypes.h"
#include "MoonAnchorContentLoader.h"
#include "MoonAnchorTextView.h"

AMoonAnchorSamplePlayerController::AMoonAnchorSamplePlayerController()
{
    LoadedContent = nullptr;
    ViewCamera = nullptr;
    ContentViewport = nullptr;
    ContentPlayer = nullptr;
    bLoadError = false;
    bViewInitialized = false;

    // The sample uses a fixed camera. Without this, pawn/login handling can
    // replace the view target with the controller after a failed spawn.
    bAutoManageActiveCameraTarget = false;
}

void AMoonAnchorSamplePlayerController::BeginPlay()
{
    Super::BeginPlay();
    InitializeLocalView();
}

void AMoonAnchorSamplePlayerController::ReceivedPlayer()
{
    Super::ReceivedPlayer();
    InitializeLocalView();
}

void AMoonAnchorSamplePlayerController::InitializeLocalView()
{
    // BeginPlay can run before SetPlayer assigns the local player, so this is
    // also called from ReceivedPlayer and is idempotent once it succeeds.
    if (bViewInitialized || !IsLocalController() || GetLocalPlayer() == nullptr)
    {
        return;
    }

    LoadContent();
    SetupSceneCamera();
    CreateContentWidget();
    bViewInitialized = ContentWidget.IsValid();
}

void AMoonAnchorSamplePlayerController::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
    if (ContentWidget.IsValid() && ContentViewport != nullptr && ContentPlayer != nullptr)
    {
        ContentViewport->RemoveViewportWidgetForPlayer(ContentPlayer, ContentWidget.ToSharedRef());
    }
    ContentWidget.Reset();
    ContentViewport = nullptr;
    ContentPlayer = nullptr;
    if (ViewCamera != nullptr)
    {
        ViewCamera->Destroy();
        ViewCamera = nullptr;
    }
    Super::EndPlay(EndPlayReason);
}

void AMoonAnchorSamplePlayerController::SetupInputComponent()
{
    Super::SetupInputComponent();
    if (InputComponent == nullptr)
    {
        return;
    }

    InputComponent->BindKey(EKeys::Up, IE_Pressed, this, &AMoonAnchorSamplePlayerController::ScrollUp);
    InputComponent->BindKey(EKeys::Up, IE_Repeat, this, &AMoonAnchorSamplePlayerController::ScrollUp);
    InputComponent->BindKey(EKeys::Down, IE_Pressed, this, &AMoonAnchorSamplePlayerController::ScrollDown);
    InputComponent->BindKey(EKeys::Down, IE_Repeat, this, &AMoonAnchorSamplePlayerController::ScrollDown);
    InputComponent->BindKey(EKeys::PageUp, IE_Pressed, this, &AMoonAnchorSamplePlayerController::PageUp);
    InputComponent->BindKey(EKeys::PageDown, IE_Pressed, this, &AMoonAnchorSamplePlayerController::PageDown);
    InputComponent->BindKey(EKeys::Home, IE_Pressed, this, &AMoonAnchorSamplePlayerController::JumpToTop);
    InputComponent->BindKey(EKeys::End, IE_Pressed, this, &AMoonAnchorSamplePlayerController::JumpToBottom);
}

void AMoonAnchorSamplePlayerController::LoadContent()
{
    if (LoadedContent != nullptr || bLoadError)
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
}

void AMoonAnchorSamplePlayerController::SetupSceneCamera()
{
    if (ViewCamera != nullptr)
    {
        return;
    }

    UWorld* World = GetWorld();
    if (World == nullptr)
    {
        return;
    }

    ViewCamera = World->SpawnActor<ACameraActor>(
        FVector(0.0f, -1000.0f, 0.0f), FRotator(0.0f, 90.0f, 0.0f));
    if (ViewCamera != nullptr)
    {
        SetViewTarget(ViewCamera);
    }
}

void AMoonAnchorSamplePlayerController::CreateContentWidget()
{
    if (ContentWidget.IsValid())
    {
        return;
    }

    // Use this world's viewport rather than the global one: with multiple PIE
    // worlds, GEngine->GameViewport may belong to a different world.
    UWorld* World = GetWorld();
    UGameViewportClient* GameViewport = World != nullptr ? World->GetGameViewport() : nullptr;
    ULocalPlayer* LocalPlayer = GetLocalPlayer();
    if (GameViewport == nullptr || LocalPlayer == nullptr)
    {
        return;
    }

    ContentViewport = GameViewport;
    ContentPlayer = LocalPlayer;
    ContentWidget = SNew(SMoonAnchorTextView);
    ContentWidget->SetContent(GetEntries(), LoadError, bLoadError);
    // Attach per local player so split-screen views keep their own sub-rect.
    ContentViewport->AddViewportWidgetForPlayer(
        ContentPlayer, ContentWidget.ToSharedRef(), 0);
}

const TArray<FMoonAnchorContentEntry>& AMoonAnchorSamplePlayerController::GetEntries() const
{
    static const TArray<FMoonAnchorContentEntry> Empty;
    return LoadedContent != nullptr ? LoadedContent->Entries : Empty;
}

void AMoonAnchorSamplePlayerController::ScrollByLines(int32 Count)
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollByLines(Count);
    }
}

void AMoonAnchorSamplePlayerController::ScrollByPages(int32 Count)
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollByPages(Count);
    }
}

void AMoonAnchorSamplePlayerController::ScrollToTop()
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollToTop();
    }
}

void AMoonAnchorSamplePlayerController::ScrollToBottom()
{
    if (ContentWidget.IsValid())
    {
        ContentWidget->ScrollToBottom();
    }
}

void AMoonAnchorSamplePlayerController::ScrollUp()
{
    ScrollByLines(1);
}

void AMoonAnchorSamplePlayerController::ScrollDown()
{
    ScrollByLines(-1);
}

void AMoonAnchorSamplePlayerController::PageUp()
{
    ScrollByPages(1);
}

void AMoonAnchorSamplePlayerController::PageDown()
{
    ScrollByPages(-1);
}

void AMoonAnchorSamplePlayerController::JumpToTop()
{
    ScrollToTop();
}

void AMoonAnchorSamplePlayerController::JumpToBottom()
{
    ScrollToBottom();
}
