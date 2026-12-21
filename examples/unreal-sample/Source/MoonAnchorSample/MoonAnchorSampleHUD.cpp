#include "MoonAnchorSampleHUD.h"

#include "Kismet/GameplayStatics.h"
#include "MoonAnchorSampleGameMode.h"

void AMoonAnchorSampleHUD::DrawHUD()
{
    Super::DrawHUD();
    if (Canvas == nullptr)
    {
        return;
    }

    DrawText(
        TEXT("MOON ANCHOR - Unreal sample"),
        FLinearColor(1.0f, 0.84f, 0.55f, 1.0f),
        24.0f,
        24.0f);
    DrawText(
        TEXT("Up/Down or PageUp/PageDown to scroll; Home/End to jump"),
        FLinearColor(0.66f, 0.80f, 1.0f, 1.0f),
        24.0f,
        44.0f);

    AMoonAnchorSampleGameMode* GameMode =
        Cast<AMoonAnchorSampleGameMode>(UGameplayStatics::GetGameMode(this));
    if (GameMode != nullptr)
    {
        const float Span = GameMode->GetScrollMax() - GameMode->GetScrollMin();
        const FString Status = Span > KINDA_SMALL_NUMBER
            ? FString::Printf(
                  TEXT("Scroll %.0f%%"),
                  (GameMode->GetScrollMax() - GameMode->GetScrollPosition()) / Span * 100.0f)
            : FString(TEXT("All content visible"));
        DrawText(Status, FLinearColor::White, 24.0f, 64.0f);
    }
}
