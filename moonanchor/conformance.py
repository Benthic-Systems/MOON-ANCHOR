"""Reusable conformance checks for codecs and synthetic fixture helpers."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import copy

from .contracts import API_VERSION, AssetBundle, AssetInfo, Codec, ContractError


class ConformanceError(AssertionError):
    """Raised when an adapter fails a framework conformance check."""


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
    baseline is deep-copied before encoding so a mutating encoder cannot affect
    it, even when a caching codec returns the same decoded object each time.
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
        # Deep-copy the baseline before encoding so an encoder that mutates
        # its input cannot hide the mutation, even if decode() returns a
        # cached object shared with the value passed to encode().
        try:
            baseline = copy.deepcopy(value)
        except Exception as exc:
            raise ConformanceError(
                f"codec {codec.codec_id!r} decode() returned a value that cannot be "
                f"independently copied for semantic comparison: {exc}"
            ) from exc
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
