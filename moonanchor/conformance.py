"""Reusable conformance checks for codecs and synthetic fixture helpers."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import copy
from types import MappingProxyType
from typing import Any

from .contracts import API_VERSION, AssetBundle, AssetInfo, Codec, ContractError


class ConformanceError(AssertionError):
    """Raised when an adapter fails a framework conformance check."""


def _copy_memoryview(view: memoryview) -> memoryview:
    """Return an independent memoryview preserving format, shape, strides, and writability.

    Raises ``ConformanceError`` when the properties cannot be preserved instead
    of silently returning a snapshot with different semantics.
    """
    data = view.tobytes()
    backing = data if view.readonly else bytearray(data)
    copied = memoryview(backing)
    if copied.format != view.format or copied.shape != view.shape:
        try:
            copied = copied.cast(view.format, shape=view.shape)
        except (TypeError, ValueError) as exc:
            raise ConformanceError(
                "cannot snapshot memoryview while preserving format, shape, "
                f"strides, and writability (format={view.format!r}, "
                f"shape={view.shape!r}, readonly={view.readonly}): {exc}"
            ) from exc
    if (
        copied.format != view.format
        or copied.shape != view.shape
        or copied.strides != view.strides
        or copied.readonly != view.readonly
        or copied.ndim != view.ndim
        or copied.itemsize != view.itemsize
        or copied.tobytes() != data
    ):
        raise ConformanceError(
            "cannot snapshot memoryview while preserving format, shape, "
            f"strides, and writability (format={view.format!r}, "
            f"shape={view.shape!r}, readonly={view.readonly})"
        )
    return copied


def _default_snapshot(value: Any) -> Any:
    """Deep-copy a decoded value, with support for mappingproxy and memoryview."""
    try:
        return copy.deepcopy(value)
    except Exception as exc:
        copy_error = exc
    if isinstance(value, dict):
        return {
            _default_snapshot(key): _default_snapshot(item)
            for key, item in value.items()
        }
    if isinstance(value, MappingProxyType):
        return MappingProxyType({
            _default_snapshot(key): _default_snapshot(item)
            for key, item in value.items()
        })
    if isinstance(value, Mapping):
        return MappingProxyType({
            _default_snapshot(key): _default_snapshot(item)
            for key, item in value.items()
        })
    if isinstance(value, list):
        return [_default_snapshot(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_default_snapshot(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return type(value)(_default_snapshot(item) for item in value)
    if isinstance(value, memoryview):
        return _copy_memoryview(value)
    if isinstance(value, bytearray):
        return bytearray(value)
    raise copy_error


def _snapshot_for_comparison(codec: Codec, value: object) -> object:
    snapshot = getattr(codec, "snapshot", None)
    if snapshot is None:
        try:
            return _default_snapshot(value)
        except ConformanceError:
            raise
        except Exception as exc:
            raise ConformanceError(
                f"codec {codec.codec_id!r} decode() returned a value that cannot be "
                f"independently copied for semantic comparison; define snapshot(value) "
                f"on the codec: {exc}"
            ) from exc
    if not callable(snapshot):
        raise ConformanceError(
            f"codec {codec.codec_id!r} snapshot must be callable, got {type(snapshot).__name__}"
        )
    try:
        return snapshot(value)
    except ConformanceError:
        raise
    except Exception as exc:
        raise ConformanceError(
            f"codec {codec.codec_id!r} snapshot() failed: {exc}"
        ) from exc


def check_codec_roundtrip(
    codec: Codec,
    bundle: AssetBundle,
    *,
    semantic_compare: Callable[[object, object], bool] | None = None,
) -> object:
    """Decode then re-encode an unchanged bundle and verify the contract.

    By default the re-encoded bundle must be byte-for-byte identical. Codecs
    that intentionally normalize bytes (for example recompression) can pass a
    ``semantic_compare`` callable; it receives an independent baseline copy of
    the decoded value and the re-decoded value and must return true. The
    baseline is snapshotted before encoding so a mutating encoder cannot affect
    it, even when a caching codec returns the same decoded object each time.

    By default the snapshot uses ``copy.deepcopy`` with structural support for
    values such as ``MappingProxyType`` and ``memoryview``. A codec may provide
    an optional ``snapshot(value)`` method when its decoded values need a
    custom independent copy.

    The baseline (or the decoded value for byte-for-byte checks) is returned for
    convenience.
    """
    if getattr(codec, "api_version", None) != API_VERSION:
        raise ConformanceError(
            f"codec {getattr(codec, 'codec_id', codec)!r} does not support adapter API version {API_VERSION}"
        )
    if not isinstance(bundle, AssetBundle):
        raise TypeError("bundle must be an AssetBundle")
    value = codec.decode(bundle)
    baseline = None
    if semantic_compare is not None:
        # Snapshot the baseline before encoding so an encoder that mutates
        # its input cannot hide the mutation, even if decode() returns a
        # cached object shared with the value passed to encode().
        baseline = _snapshot_for_comparison(codec, value)
    rebuilt = codec.encode(value, bundle)
    if not isinstance(rebuilt, AssetBundle):
        raise ConformanceError(
            f"codec {codec.codec_id!r} encode() must return an AssetBundle, got {type(rebuilt).__name__}"
        )
    if set(rebuilt.files) != set(bundle.files):
        raise ConformanceError(
            f"codec {codec.codec_id!r} changed bundle file set: "
            f"expected {sorted(bundle.files)}, got {sorted(rebuilt.files)}"
        )
    if semantic_compare is None:
        mismatched = [path for path in bundle.paths if rebuilt.files[path] != bundle.files[path]]
        if mismatched:
            raise ConformanceError(
                f"codec {codec.codec_id!r} did not round-trip bytes for: {', '.join(mismatched)}"
            )
    else:
        if not semantic_compare(baseline, codec.decode(rebuilt)):
            raise ConformanceError(f"codec {codec.codec_id!r} failed semantic round-trip comparison")
        return baseline
    return value


class MemoryAssetSource:
    """In-memory AssetSource for synthetic fixtures and pipeline tests."""

    def __init__(self, assets: Mapping[str, AssetBundle]) -> None:
        if not isinstance(assets, Mapping) or not assets:
            raise ContractError("memory asset source requires a non-empty mapping")
        checked: dict[str, AssetBundle] = {}
        for path, bundle in assets.items():
            if not isinstance(bundle, AssetBundle):
                raise ContractError(f"asset {path!r} must be an AssetBundle")
            checked[path] = bundle
        self._assets = checked
        self._infos = tuple(
            AssetInfo(path=path, size=sum(len(data) for data in bundle.files.values()))
            for path, bundle in sorted(checked.items())
        )

    def list_assets(self) -> Iterable[AssetInfo]:
        return self._infos

    def read_asset(self, path: str) -> AssetBundle:
        try:
            return self._assets[path]
        except KeyError as exc:
            raise ContractError(f"unknown asset: {path!r}") from exc


__all__ = [
    "ConformanceError",
    "MemoryAssetSource",
    "check_codec_roundtrip",
]
