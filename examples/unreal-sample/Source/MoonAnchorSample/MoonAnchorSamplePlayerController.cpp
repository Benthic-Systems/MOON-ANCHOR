#include "MoonAnchorSamplePlayerController.h"

#include "Components/InputComponent.h"
#include "InputCoreTypes.h"
#include "Kismet/GameplayStatics.h"
#include "MoonAnchorSampleGameMode.h"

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

void AMoonAnchorSamplePlayerController::ScrollUp()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollByLines(1);
    }
}

void AMoonAnchorSamplePlayerController::ScrollDown()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollByLines(-1);
    }
}

void AMoonAnchorSamplePlayerController::PageUp()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollByPages(1);
    }
}

void AMoonAnchorSamplePlayerController::PageDown()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollByPages(-1);
    }
}

void AMoonAnchorSamplePlayerController::JumpToTop()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollToTop();
    }
}

void AMoonAnchorSamplePlayerController::JumpToBottom()
{
    if (AMoonAnchorSampleGameMode* GameMode =
            Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this)))
    {
        GameMode->ScrollToBottom();
    }
}
