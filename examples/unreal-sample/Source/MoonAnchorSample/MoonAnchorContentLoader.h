#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "MoonAnchorContentTypes.h"
#include "MoonAnchorContentLoader.generated.h"

/**
 * Reads a declarative MOON ANCHOR manifest and its content files.
 *
 * All version, path, and data rules live in MoonAnchorManifestCore, which has
 * no engine dependencies and is also exercised by plain C++ tests. This class
 * only performs bounded file IO, link/containment checks, and conversion into
 * Unreal types.
 */
UCLASS()
class MOONANCHORSAMPLE_API UMoonAnchorContentLoader : public UBlueprintFunctionLibrary
{
    GENERATED_BODY()

public:
    /** Load Content/MoonAnchor/manifest.json from this project. */
    static FString DefaultManifestPath();

    /**
     * Load and validate a manifest plus every declared content file.
     * Returns null and fills OutError when anything is rejected.
     */
    UFUNCTION(BlueprintCallable, Category = "Moon Anchor")
    static UMoonAnchorContentAsset* LoadManifest(const FString& ManifestPath, FString& OutError);
};
