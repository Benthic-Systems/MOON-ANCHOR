#pragma once

#include "CoreMinimal.h"
#include "Engine/DataAsset.h"
#include "MoonAnchorContentTypes.generated.h"

/** One validated content entry, imported into the sample's fixed structure. */
USTRUCT(BlueprintType)
struct FMoonAnchorContentEntry
{
    GENERATED_BODY()

    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    FString Source;

    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    FString Title;

    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    FString Description;
};

/** Immutable-by-convention result of importing a validated manifest. */
UCLASS(BlueprintType)
class MOONANCHORSAMPLE_API UMoonAnchorContentAsset : public UDataAsset
{
    GENERATED_BODY()

public:
    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    FString FormatVersion;

    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    FString ModId;

    UPROPERTY(BlueprintReadOnly, Category = "Moon Anchor")
    TArray<FMoonAnchorContentEntry> Entries;
};
