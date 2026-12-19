"""MOON ANCHOR: a local, declarative content modding framework.

The core package depends only on the Python standard library and never
executes mod content. Game-specific asset backends live behind separate
modules so the manifest and validation rules remain stable.
"""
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
    OperationHandler,
)
from .importer import load_mod
from .manifest import read_validated_manifest, validate
from .model import ContentRecord, LoadedMod
from .preview import render_preview
from .registry import AdapterRegistry

__version__ = "0.3.0"

__all__ = [
    "API_VERSION",
    "AdapterRegistry",
    "AssetBundle",
    "AssetCache",
    "AssetInfo",
    "AssetSource",
    "CacheError",
    "Codec",
    "ConformanceError",
    "ContentRecord",
    "ContractError",
    "GameProfile",
    "LoadedMod",
    "MemoryAssetSource",
    "ModOperation",
    "OperationHandler",
    "__version__",
    "check_codec_roundtrip",
    "load_mod",
    "read_validated_manifest",
    "render_preview",
    "validate",
]
