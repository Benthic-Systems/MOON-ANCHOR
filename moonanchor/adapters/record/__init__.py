"""Adapters for the Fate/EXTRA Record demo profile (UE4.27, pak V11, MCPK)."""
from ...contracts import (
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationPayloadHandler,
)
from .bundle import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_PROFILE,
    BUNDLE_SUFFIX,
    BundleError,
    BundleSourceFile,
    ModBundle,
    build_mod_bundle,
    load_mod_bundle,
    verify_mod_bundle,
)
from .catalog import AssetCatalog, CatalogEntry, CatalogError
from .datatable import (
    DataTable,
    DataTableCodec,
    DataTableColor,
    DataTableError,
    DataTableLinearColor,
    DataTableOpaque,
    DataTableProperty,
    DataTableQuat,
    DataTableRotator,
    DataTableRow,
    DataTableSoftObject,
    DataTableStruct,
    DataTableText,
    DataTableVector,
)
from .locres import LocResCodec, LocResEntry, LocResError, LocResFile, LocResNamespace, LocResString
from .mcpk import McpkArchive, McpkCodec, McpkDirectory, McpkError, McpkFile
from .mod_catalog import (
    MOD_CATALOG_FORMAT_VERSION,
    ModCatalog,
    ModCatalogDisplay,
    ModCatalogEntry,
    ModCatalogError,
    build_mod_catalog,
    download_catalog_bundle,
    load_catalog_metadata,
    load_mod_catalog,
    load_mod_catalog_url,
    render_catalog_page,
    resolve_catalog_bundle_path,
    resolve_catalog_bundle_url,
    verify_mod_catalog,
    verify_mod_catalog_entry,
    write_catalog_page,
)
from .operations import (
    DataTableAddRowHandler,
    DataTableInsertArrayElementHandler,
    DataTableMoveArrayElementHandler,
    DataTableOperationError,
    DataTableRemoveArrayElementHandler,
    DataTableRemoveMapEntryHandler,
    DataTableRemoveRowHandler,
    DataTableRenameRowHandler,
    DataTableSetArrayHandler,
    DataTableSetCellHandler,
    DataTableSetMapEntryHandler,
    DataTableSetStructFieldHandler,
    DataTableSetStructHandler,
    DataTableSetTextHandler,
    LocResAddStringHandler,
    LocResOperationError,
    LocResRemoveStringHandler,
    LocResReplaceStringHandler,
)
from .patch_pak import (
    PatchPak,
    PatchPakError,
    PatchPakFile,
    RECORD_PAK_INSTALL_DIR,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RECORD_PATCH_PAK_SUFFIX,
    build_patch_pak,
    patch_pak_install_path,
    patch_pak_install_payload,
    verify_patch_pak,
)
from .profile import (
    ProfileError,
    RecordProfile,
    discover_record_game_root,
    find_record_game_roots,
)
from .raw import (
    RawAssetCodec,
    RawAssetError,
    RawAssetOperationError,
    RawReplaceAssetHandler,
)
from .repak import (
    PakInfo,
    RepakCli,
    RepakError,
    find_repak_executable,
)
from .source import (
    MAX_SCRIPT_ARCHIVE_BYTES,
    SCRIPT_ARCHIVE_TARGET,
    CatalogAssetSource,
    ScriptArchiveAssetSource,
    ScriptArchiveError,
)

__all__ = [
    "AssetCatalog",
    "BUNDLE_FORMAT_VERSION",
    "BUNDLE_PROFILE",
    "BUNDLE_SUFFIX",
    "BundleError",
    "BundleSourceFile",
    "CatalogAssetSource",
    "CatalogEntry",
    "CatalogError",
    "DataTable",
    "DataTableAddRowHandler",
    "DataTableCodec",
    "DataTableColor",
    "DataTableError",
    "DataTableInsertArrayElementHandler",
    "DataTableLinearColor",
    "DataTableOpaque",
    "DataTableMoveArrayElementHandler",
    "DataTableOperationError",
    "DataTableProperty",
    "DataTableQuat",
    "DataTableRemoveArrayElementHandler",
    "DataTableRemoveMapEntryHandler",
    "DataTableRemoveRowHandler",
    "DataTableRenameRowHandler",
    "DataTableRotator",
    "DataTableRow",
    "DataTableSetArrayHandler",
    "DataTableSetCellHandler",
    "DataTableSetMapEntryHandler",
    "DataTableSetStructFieldHandler",
    "DataTableSetStructHandler",
    "DataTableSetTextHandler",
    "DataTableSoftObject",
    "DataTableStruct",
    "DataTableText",
    "DataTableVector",
    "LocResAddStringHandler",
    "LocResCodec",
    "LocResEntry",
    "LocResError",
    "LocResFile",
    "LocResNamespace",
    "LocResOperationError",
    "LocResRemoveStringHandler",
    "LocResReplaceStringHandler",
    "LocResString",
    "MAX_SCRIPT_ARCHIVE_BYTES",
    "MOD_CATALOG_FORMAT_VERSION",
    "McpkArchive",
    "McpkCodec",
    "McpkDirectory",
    "McpkError",
    "McpkFile",
    "ModBundle",
    "ModCatalog",
    "ModCatalogDisplay",
    "ModCatalogEntry",
    "ModCatalogError",
    "OperationConflictHandler",
    "OperationDiagnosticHandler",
    "OperationPayloadHandler",
    "PakInfo",
    "PatchPak",
    "PatchPakError",
    "PatchPakFile",
    "ProfileError",
    "RECORD_PAK_INSTALL_DIR",
    "RECORD_PAK_MOUNT_POINT",
    "RECORD_PAK_VERSION",
    "RECORD_PATCH_PAK_SUFFIX",
    "SCRIPT_ARCHIVE_TARGET",
    "RawAssetCodec",
    "RawAssetError",
    "RawAssetOperationError",
    "RawReplaceAssetHandler",
    "RecordProfile",
    "RepakCli",
    "RepakError",
    "ScriptArchiveAssetSource",
    "ScriptArchiveError",
    "build_mod_bundle",
    "build_mod_catalog",
    "download_catalog_bundle",
    "build_patch_pak",
    "discover_record_game_root",
    "find_record_game_roots",
    "find_repak_executable",
    "load_catalog_metadata",
    "load_mod_bundle",
    "load_mod_catalog",
    "load_mod_catalog_url",
    "patch_pak_install_path",
    "patch_pak_install_payload",
    "render_catalog_page",
    "resolve_catalog_bundle_path",
    "resolve_catalog_bundle_url",
    "verify_mod_bundle",
    "verify_mod_catalog",
    "verify_mod_catalog_entry",
    "verify_patch_pak",
    "write_catalog_page",
]


def record_registry(profile=None):
    """Return a registry with the built-in Record codecs and handlers."""
    from ...registry import AdapterRegistry

    registry = AdapterRegistry()
    registry.register_codec(DataTableCodec())
    registry.register_codec(LocResCodec())
    registry.register_codec(McpkCodec())
    registry.register_codec(RawAssetCodec())
    registry.register_operation(DataTableSetCellHandler())
    registry.register_operation(DataTableSetTextHandler())
    registry.register_operation(DataTableSetStructHandler())
    registry.register_operation(DataTableSetStructFieldHandler())
    registry.register_operation(DataTableSetArrayHandler())
    registry.register_operation(DataTableInsertArrayElementHandler())
    registry.register_operation(DataTableRemoveArrayElementHandler())
    registry.register_operation(DataTableMoveArrayElementHandler())
    registry.register_operation(DataTableSetMapEntryHandler())
    registry.register_operation(DataTableRemoveMapEntryHandler())
    registry.register_operation(DataTableAddRowHandler())
    registry.register_operation(DataTableRemoveRowHandler())
    registry.register_operation(DataTableRenameRowHandler())
    registry.register_operation(LocResReplaceStringHandler())
    registry.register_operation(LocResAddStringHandler())
    registry.register_operation(LocResRemoveStringHandler())
    registry.register_operation(RawReplaceAssetHandler())
    if profile is not None:
        registry.register_profile(profile)
    return registry
