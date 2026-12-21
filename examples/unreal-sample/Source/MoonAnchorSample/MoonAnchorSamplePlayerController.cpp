#include "MoonAnchorSamplePlayerController.h"

#include "Components/InputComponent.h"
#include "InputCoreTypes.h"
#include "MoonAnchorSampleHUD.h"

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
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollByLines(1);
    }
}

void AMoonAnchorSamplePlayerController::ScrollDown()
{
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollByLines(-1);
    }
}

void AMoonAnchorSamplePlayerController::PageUp()
{
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollByPages(1);
    }
}

void AMoonAnchorSamplePlayerController::PageDown()
{
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollByPages(-1);
    }
}

void AMoonAnchorSamplePlayerController::JumpToTop()
{
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollToTop();
    }
}

void AMoonAnchorSamplePlayerController::JumpToBottom()
{
    if (AMoonAnchorSampleHUD* HUD = GetHUD<AMoonAnchorSampleHUD>())
    {
        HUD->ScrollToBottom();
    }
}
