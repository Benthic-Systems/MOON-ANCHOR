"""Reusable conformance checks for codecs and synthetic fixture helpers."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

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
    ``semantic_compare`` callable; it receives the original and re-decoded
    values and must return true. The decoded value is returned for convenience.
    """
    if getattr(codec, "api_version", None) != API_VERSION:
        raise ConformanceError(
            f"codec {getattr(codec, 'codec_id', codec)!r} does not support adapter API version {API_VERSION}"
        )
    if not isinstance(bundle, AssetBundle):
        raise TypeError("bundle must be an AssetBundle")
    value = codec.decode(bundle)
    # Decode a separate baseline before encoding so an encoder that mutates
    # its input cannot hide the mutation from semantic comparison.
    baseline = codec.decode(bundle) if semantic_compare is not None else None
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
