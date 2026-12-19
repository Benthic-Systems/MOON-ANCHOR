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
from .operations import DataTableOperationError, DataTableSetCellHandler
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
    "DataTableOperationError",
    "DataTableProperty",
    "DataTableQuat",
    "DataTableRotator",
    "DataTableRow",
    "DataTableSetCellHandler",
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


def record_registry(profile=None):
    """Return a registry with the built-in Record codecs and handlers."""
    from ...registry import AdapterRegistry

    registry = AdapterRegistry()
    registry.register_codec(DataTableCodec())
    registry.register_codec(LocResCodec())
    registry.register_codec(McpkCodec())
    registry.register_operation(DataTableSetCellHandler())
    if profile is not None:
        registry.register_profile(profile)
    return registry
