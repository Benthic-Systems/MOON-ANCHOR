#include "MoonAnchorContentLoader.h"

#include "HAL/PlatformFileManager.h"
#include "Misc/Paths.h"
#include "MoonAnchorManifestCore.h"

#include <utility>

#if PLATFORM_WINDOWS
#include "Windows/WindowsHWrapper.h"
#else
#include <sys/stat.h>
#endif

namespace
{
constexpr int64 MaxJsonBytes = static_cast<int64>(MoonAnchorSample::MaxJsonBytes);

FString ToFString(const std::string& Text)
{
    return FString(UTF8_TO_TCHAR(Text.c_str()));
}

bool ReadBoundedFile(const FString& Path, std::string& OutText, FString& OutError)
{
    IPlatformFile& PlatformFile = FPlatformFileManager::Get().GetPlatformFile();
    TUniquePtr<IFileHandle> Handle(PlatformFile.OpenRead(*Path));
    if (!Handle)
    {
        OutError = FString::Printf(TEXT("cannot open %s"), *Path);
        return false;
    }

    const int64 Size = Handle->Size();
    if (Size < 0 || Size > MaxJsonBytes)
    {
        OutError = FString::Printf(TEXT("%s exceeds the 64 KiB JSON limit"), *Path);
        return false;
    }

    std::string Bytes;
    Bytes.resize(static_cast<std::size_t>(Size));
    if (Size > 0 && !Handle->Read(reinterpret_cast<uint8*>(&Bytes[0]), Size))
    {
        OutError = FString::Printf(TEXT("cannot read %s"), *Path);
        return false;
    }
    OutText = std::move(Bytes);
    return true;
}

bool IsLinkLike(const FString& Path)
{
#if PLATFORM_WINDOWS
    const DWORD Attributes = GetFileAttributesW(*Path);
    return Attributes != INVALID_FILE_ATTRIBUTES &&
           (Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
#else
    struct stat Info;
    if (lstat(TCHAR_TO_UTF8(*Path), &Info) != 0)
    {
        return false;
    }
    return S_ISLNK(Info.st_mode);
#endif
}

bool ResolveContentPath(
    const FString& ManifestDirectory,
    const std::string& Source,
    FString& OutPath,
    FString& OutError)
{
    const FString Relative = ToFString(Source);
    const FString Root = FPaths::ConvertRelativePathToFull(ManifestDirectory);
    const FString Full = FPaths::ConvertRelativePathToFull(FPaths::Combine(Root, Relative));

    FString Prefix = Root;
    Prefix.ReplaceInline(TEXT("\\"), TEXT("/"));
    if (!Prefix.EndsWith(TEXT("/")))
    {
        Prefix += TEXT("/");
    }
    FString Comparable = Full;
    Comparable.ReplaceInline(TEXT("\\"), TEXT("/"));

#if PLATFORM_WINDOWS
    const bool bInside = Comparable.StartsWith(Prefix, ESearchCase::IgnoreCase);
#else
    const bool bInside = Comparable.StartsWith(Prefix, ESearchCase::CaseSensitive);
#endif
    if (!bInside)
    {
        OutError = FString::Printf(TEXT("content path escapes the manifest directory: %s"), *Relative);
        return false;
    }

    // Reject symbolic links and junctions in every segment below the manifest
    // directory. Packed builds have no loose segments, so this check is a no-op
    // there and containment remains enforced lexically above.
    FString Current = Root;
    TArray<FString> Segments;
    Relative.ParseIntoArray(Segments, TEXT("/"), true);
    for (const FString& Segment : Segments)
    {
        Current = FPaths::Combine(Current, Segment);
        if (IsLinkLike(Current))
        {
            OutError = FString::Printf(TEXT("linked content paths are forbidden: %s"), *Current);
            return false;
        }
    }

    OutPath = Full;
    return true;
}
}

FString UMoonAnchorContentLoader::DefaultManifestPath()
{
    return FPaths::Combine(
        FPaths::Combine(FPaths::ProjectContentDir(), TEXT("MoonAnchor")),
        TEXT("manifest.json"));
}

UMoonAnchorContentAsset* UMoonAnchorContentLoader::LoadManifest(
    const FString& ManifestPath,
    FString& OutError)
{
    OutError.Empty();

    const FString FullManifestPath = FPaths::ConvertRelativePathToFull(ManifestPath);
    if (IsLinkLike(FullManifestPath))
    {
        OutError = FString::Printf(TEXT("linked manifest paths are forbidden: %s"), *FullManifestPath);
        return nullptr;
    }

    std::string ManifestText;
    if (!ReadBoundedFile(FullManifestPath, ManifestText, OutError))
    {
        return nullptr;
    }

    std::string FormatVersion;
    std::string ModId;
    std::vector<std::string> ContentPaths;
    const MoonAnchorSample::FValidationResult Header = MoonAnchorSample::ReadManifestHeader(
        ManifestText, FormatVersion, ModId, ContentPaths);
    if (!Header.bOk)
    {
        OutError = ToFString(Header.Error);
        return nullptr;
    }

    const FString ManifestDirectory = FPaths::GetPath(FullManifestPath);
    std::vector<MoonAnchorSample::FContentFile> ContentFiles;
    ContentFiles.reserve(ContentPaths.size());
    for (const std::string& Source : ContentPaths)
    {
        FString FullContentPath;
        if (!ResolveContentPath(ManifestDirectory, Source, FullContentPath, OutError))
        {
            return nullptr;
        }
        MoonAnchorSample::FContentFile File;
        File.Source = Source;
        if (!ReadBoundedFile(FullContentPath, File.Text, OutError))
        {
            return nullptr;
        }
        ContentFiles.push_back(std::move(File));
    }

    MoonAnchorSample::FManifestData Manifest;
    const MoonAnchorSample::FValidationResult Loaded = MoonAnchorSample::ReadManifest(
        ManifestText, ContentFiles, Manifest);
    if (!Loaded.bOk)
    {
        OutError = ToFString(Loaded.Error);
        return nullptr;
    }

    UMoonAnchorContentAsset* Asset = NewObject<UMoonAnchorContentAsset>();
    Asset->FormatVersion = ToFString(Manifest.FormatVersion);
    Asset->ModId = ToFString(Manifest.Id);
    Asset->Entries.Reserve(static_cast<int32>(Manifest.Content.size()));
    for (const MoonAnchorSample::FContentRecord& Record : Manifest.Content)
    {
        FMoonAnchorContentEntry Entry;
        Entry.Source = ToFString(Record.Source);
        Entry.Title = ToFString(Record.Title);
        Entry.Description = ToFString(Record.Description);
        Asset->Entries.Add(MoveTemp(Entry));
    }
    return Asset;
}
