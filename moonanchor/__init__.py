"""MOON ANCHOR: a local, declarative content modding framework.

The core package depends only on the Python standard library and never
executes mod content. Game-specific asset backends live behind separate
modules so the manifest and validation rules remain stable.
"""
from .build import (
    BuildError,
    BuildFile,
    BuildOutput,
    BuildResult,
    OperationDiagnostic,
    PreflightResult,
    PreflightTarget,
    StagedBuild,
    StagedFile,
    build_mod,
    load_staged_build,
    preflight_mod,
    stage_build,
)
from .cache import AssetCache, CacheError
from .conformance import ConformanceError, MemoryAssetSource, check_codec_roundtrip
from .contracts import (
    API_VERSION,
    AssetBundle,
    AssetInfo,
    AssetSource,
    Codec,
    ContractError,
    GameProfile,
    ModOperation,
    OperationAssetPackHandler,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    OperationPayloadHandler,
)
from .importer import load_mod
from .install import (
    InstallError,
    InstallPayload,
    InstallPayloadFile,
    InstallPlan,
    InstallPlannedFile,
    InstallRecord,
    InstallRecordFile,
    Installer,
    UninstallPlan,
    UninstallPlannedFile,
    UpdatePlan,
    UpdatePlannedFile,
)
from .manifest import read_validated_manifest, validate
from .model import ContentRecord, LoadedMod, PayloadRecord
from .paths import STATE_DIR_ENV, default_state_dir
from .preview import render_preview
from .processes import (
    ProcessCheckError,
    RunningProcess,
    ensure_game_not_running,
    find_running_game_processes,
)
from .registry import (
    PLUGIN_ENTRY_POINT_GROUP,
    AdapterRegistry,
    PluginEntryPoint,
    discover_plugin_entry_points,
)
from .discovery import (
    AssetBrowser,
    BrowserAsset,
    BrowserError,
    DirectoryAssetSource,
    OpenedAsset,
    catalog_from_directory,
)
from .workbench import (
    PROJECT_FORMAT_VERSION,
    ProjectAsset,
    ProjectEdit,
    ProjectError,
    ProjectPreset,
    WorkbenchProject,
)

__version__ = "1.13.0"

__all__ = [
    "API_VERSION",
    "AdapterRegistry",
    "AssetBrowser",
    "AssetBundle",
    "AssetCache",
    "AssetInfo",
    "AssetSource",
    "BuildError",
    "BuildFile",
    "BuildOutput",
    "BuildResult",
    "CacheError",
    "Codec",
    "ConformanceError",
    "ContentRecord",
    "ContractError",
    "DirectoryAssetSource",
    "GameProfile",
    "InstallError",
    "InstallPayload",
    "InstallPayloadFile",
    "InstallPlan",
    "InstallPlannedFile",
    "InstallRecord",
    "InstallRecordFile",
    "Installer",
    "LoadedMod",
    "MemoryAssetSource",
    "ModOperation",
    "OpenedAsset",
    "OperationAssetPackHandler",
    "OperationConflictHandler",
    "OperationDiagnostic",
    "OperationDiagnosticHandler",
    "OperationHandler",
    "OperationPayloadHandler",
    "PLUGIN_ENTRY_POINT_GROUP",
    "PROJECT_FORMAT_VERSION",
    "PayloadRecord",
    "PluginEntryPoint",
    "PreflightResult",
    "PreflightTarget",
    "ProjectAsset",
    "ProjectEdit",
    "ProjectError",
    "ProjectPreset",
    "ProcessCheckError",
    "RunningProcess",
    "STATE_DIR_ENV",
    "StagedBuild",
    "StagedFile",
    "UninstallPlan",
    "UninstallPlannedFile",
    "UpdatePlan",
    "UpdatePlannedFile",
    "WorkbenchProject",
    "__version__",
    "build_mod",
    "catalog_from_directory",
    "check_codec_roundtrip",
    "default_state_dir",
    "discover_plugin_entry_points",
    "ensure_game_not_running",
    "find_running_game_processes",
    "load_mod",
    "load_staged_build",
    "preflight_mod",
    "read_validated_manifest",
    "render_preview",
    "stage_build",
    "validate",
]
