#include "MoonAnchorSampleGameMode.h"

#include "MoonAnchorSamplePlayerController.h"

AMoonAnchorSampleGameMode::AMoonAnchorSampleGameMode()
{
    // The sample uses a fixed camera view target, so no pawn is spawned.
    DefaultPawnClass = nullptr;
    PlayerControllerClass = AMoonAnchorSamplePlayerController::StaticClass();
}
