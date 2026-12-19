"""Adapters for the Fate/EXTRA Record demo profile (UE4.27, pak V11, MCPK)."""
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
from .profile import ProfileError, RecordProfile
from .repak import RepakCli, RepakError
from .source import CatalogAssetSource

__all__ = [
    "AssetCatalog",
    "CatalogAssetSource",
    "CatalogEntry",
    "CatalogError",
    "DataTable",
    "DataTableCodec",
    "DataTableColor",
    "DataTableError",
    "DataTableLinearColor",
    "DataTableOpaque",
    "DataTableProperty",
    "DataTableQuat",
    "DataTableRotator",
    "DataTableRow",
    "DataTableSoftObject",
    "DataTableStruct",
    "DataTableText",
    "DataTableVector",
    "LocResCodec",
    "LocResEntry",
    "LocResError",
    "LocResFile",
    "LocResNamespace",
    "LocResString",
    "McpkArchive",
    "McpkCodec",
    "McpkDirectory",
    "McpkError",
    "McpkFile",
    "ProfileError",
    "RecordProfile",
    "RepakCli",
    "RepakError",
]
