"""Opaque/raw asset replacement codec and operation handler.

Raw replacement treats a whole asset bundle as opaque bytes: the codec never
interprets file formats, and the handler requires replacement bytes for every
bundle file supplied through manifest-declared, hash-verified payloads.
"""
from __future__ import annotations

from collections.abc import Mapping

from ...contracts import (
    API_VERSION,
    AssetBundle,
    ContractError,
    ModOperation,
    validate_asset_path,
)


class RawAssetError(ContractError):
    """Raised when opaque raw asset encoding or replacement is invalid."""


class RawAssetOperationError(RawAssetError):
    """Raised when a raw replacement operation is malformed or unsupported."""


_MAX_BUNDLE_FILES = 64


class RawAssetCodec:
    """Lossless opaque codec preserving every bundle file byte-for-byte."""

    codec_id = "record.raw"
    api_version = API_VERSION

    def decode(self, bundle: object) -> AssetBundle:
        if not isinstance(bundle, AssetBundle):
            raise RawAssetError("raw codec requires an AssetBundle")
        return bundle

    def encode(self, value: object, original: object) -> AssetBundle:
        if not isinstance(value, AssetBundle):
            raise RawAssetError("raw codec can only encode an AssetBundle")
        if not isinstance(original, AssetBundle):
            raise RawAssetError("raw codec requires the original AssetBundle")
        if set(value.files) != set(original.files):
            missing = sorted(set(original.files) - set(value.files))
            extra = sorted(set(value.files) - set(original.files))
            details = []
            if missing:
                details.append(
                    "missing " + ", ".join(repr(path) for path in missing)
                )
            if extra:
                details.append(
                    "unexpected " + ", ".join(repr(path) for path in extra)
                )
            raise RawAssetError(
                "raw codec cannot change the bundle file set: "
                + "; ".join(details)
            )
        return AssetBundle(dict(value.files))


class RawReplaceAssetHandler:
    """Replace a whole uninterpreted asset bundle from declared payloads.

    The operation supplies every file of the decoded target bundle and maps
    each bundle file to a manifest-declared payload path. The build pipeline
    verifies payload sizes and SHA-256 digests before calling
    ``apply_with_payloads()``. Raw bytes are opaque: the handler and codec
    preserve them exactly and do not parse or validate the asset format.
    """

    op = "raw.replace_asset"
    codec_id = "record.raw"
    api_version = API_VERSION

    @staticmethod
    def _params(operation: object) -> dict[str, str]:
        if not isinstance(operation, ModOperation):
            raise RawAssetOperationError("operation must be a ModOperation")
        if operation.op != RawReplaceAssetHandler.op:
            raise RawAssetOperationError(
                "raw.replace_asset cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        if keys != {"files"}:
            missing = {"files"} - keys
            unknown = keys - {"files"}
            parts = []
            if missing:
                parts.append(
                    "is missing parameter(s): " + ", ".join(sorted(missing))
                )
            if unknown:
                parts.append(
                    "has unknown parameter(s): " + ", ".join(sorted(unknown))
                )
            raise RawAssetOperationError(
                "raw.replace_asset " + "; ".join(parts)
            )
        files = operation.params["files"]
        if (
            not isinstance(files, Mapping)
            or not 1 <= len(files) <= _MAX_BUNDLE_FILES
        ):
            raise RawAssetOperationError(
                "raw.replace_asset files must be an object with 1 to "
                f"{_MAX_BUNDLE_FILES} entries"
            )
        normalized: dict[str, str] = {}
        seen: set[str] = set()
        for bundle_path, payload_name in files.items():
            try:
                validated_bundle_path = validate_asset_path(bundle_path)
            except ContractError as exc:
                raise RawAssetOperationError(
                    "raw.replace_asset bundle file path is invalid: "
                    f"{exc}"
                ) from exc
            folded = validated_bundle_path.casefold()
            if folded in seen:
                raise RawAssetOperationError(
                    "raw.replace_asset has case-colliding bundle file "
                    f"{validated_bundle_path!r}"
                )
            seen.add(folded)
            if not isinstance(payload_name, str):
                raise RawAssetOperationError(
                    "raw.replace_asset payload for "
                    f"{validated_bundle_path!r} must be a path string"
                )
            try:
                validated_payload = validate_asset_path(payload_name)
            except ContractError as exc:
                raise RawAssetOperationError(
                    "raw.replace_asset payload path for "
                    f"{validated_bundle_path!r} is invalid: {exc}"
                ) from exc
            normalized[validated_bundle_path] = validated_payload
        return normalized

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        self._params(operation)
        return "raw asset bundle"

    @staticmethod
    def _bundle(value: object, label: str) -> AssetBundle:
        if not isinstance(value, AssetBundle):
            raise RawAssetOperationError(
                f"raw.replace_asset {label} must be an AssetBundle"
            )
        return value

    def apply(self, value: object, operation: ModOperation) -> AssetBundle:
        self._params(operation)
        raise RawAssetOperationError(
            "raw.replace_asset requires manifest-declared payloads; use the "
            "build or preflight pipeline"
        )

    def apply_with_payloads(
        self,
        value: object,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> AssetBundle:
        files = self._params(operation)
        original = self._bundle(value, "value")
        if not isinstance(payloads, Mapping):
            raise RawAssetOperationError(
                "raw.replace_asset payloads must be a mapping"
            )
        expected = set(original.files)
        supplied = set(files)
        if supplied != expected:
            missing = sorted(expected - supplied)
            extra = sorted(supplied - expected)
            parts = []
            if missing:
                parts.append(
                    "missing bundle file(s): "
                    + ", ".join(repr(path) for path in missing)
                )
            if extra:
                parts.append(
                    "unexpected bundle file(s): "
                    + ", ".join(repr(path) for path in extra)
                )
            raise RawAssetOperationError(
                "raw.replace_asset must supply every bundle file exactly; "
                + "; ".join(parts)
            )
        replacement: dict[str, bytes] = {}
        for bundle_path in original.files:
            payload_name = files[bundle_path]
            if payload_name not in payloads:
                raise RawAssetOperationError(
                    "raw.replace_asset payload "
                    f"{payload_name!r} for file {bundle_path!r} is not "
                    "declared in manifest payloads"
                )
            data = payloads[payload_name]
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise RawAssetOperationError(
                    "raw.replace_asset payload "
                    f"{payload_name!r} must contain bytes"
                )
            replacement[bundle_path] = bytes(data)
        if all(
            replacement[bundle_path] == original.files[bundle_path]
            for bundle_path in original.files
        ):
            return original
        return AssetBundle(replacement)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        self._params(operation)
        old_bundle = self._bundle(before, "before value")
        new_bundle = self._bundle(after, "after value")
        if set(old_bundle.files) != set(new_bundle.files):
            raise RawAssetOperationError(
                "raw.replace_asset cannot change the bundle file set"
            )
        names = sorted(old_bundle.files)
        old_total = sum(len(old_bundle.files[name]) for name in names)
        new_total = sum(len(new_bundle.files[name]) for name in names)
        return (
            f"asset bundle {len(names)} file(s) ({', '.join(names)}): "
            f"{old_total} -> {new_total} bytes"
        )


__all__ = [
    "RawAssetCodec",
    "RawAssetError",
    "RawAssetOperationError",
    "RawReplaceAssetHandler",
]
