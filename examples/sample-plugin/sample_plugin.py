"""Runnable third-party plugin example using only MOON ANCHOR's public API.

The synthetic ``sample.pair`` codec reads and writes a canonical two-file
bundle (``sample.meta`` JSON plus UTF-8 ``sample.body``), the
``sample.set_title`` handler edits one metadata field, and ``SampleProfile``
serves one in-memory asset. Nothing here touches an installed game or
requires third-party packages.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

# Allow running this file directly from a repository checkout.
_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    ContractError,
    MemoryAssetSource,
    ModOperation,
    build_mod,
    check_codec_roundtrip,
    preflight_mod,
)

TARGET = "Sample/Example.sample"
SAMPLE_CODEC_ID = "sample.pair"
SAMPLE_OPERATION = "sample.set_title"


def _encode_meta(meta: dict[str, object]) -> bytes:
    try:
        return json.dumps(
            meta, separators=(",", ":"), sort_keys=True, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractError(
            f"sample.meta must contain finite JSON data: {exc}"
        ) from exc


def _canonical_bundle(meta: dict[str, object], body: str) -> AssetBundle:
    return AssetBundle(
        {
            "sample.meta": _encode_meta(meta),
            "sample.body": body.encode("utf-8"),
        }
    )


def sample_bundle() -> AssetBundle:
    """Return the synthetic canonical asset bundle used by the example."""
    return _canonical_bundle(
        {"title": "Original title", "count": 1}, "sample payload"
    )


class SampleCodec:
    """Lossless synthetic two-file codec registered through public protocols."""

    codec_id = SAMPLE_CODEC_ID
    api_version = API_VERSION

    def decode(self, bundle: AssetBundle) -> dict[str, object]:
        if not isinstance(bundle, AssetBundle):
            raise ContractError("sample.pair requires an AssetBundle")
        if set(bundle.files) != {"sample.meta", "sample.body"}:
            raise ContractError(
                "sample.pair bundle must contain sample.meta and sample.body"
            )
        raw_meta = bundle.read("sample.meta")
        try:
            meta = json.loads(raw_meta.decode("utf-8"))
            body = bundle.read("sample.body").decode("utf-8")
        except (UnicodeDecodeError, ValueError) as exc:
            raise ContractError(f"invalid sample.pair bundle: {exc}") from exc
        if not isinstance(meta, dict):
            raise ContractError("sample.meta must contain a JSON object")
        if raw_meta != _encode_meta(meta):
            raise ContractError(
                "sample.meta must use canonical compact sorted-key JSON"
            )
        return {"meta": meta, "body": body}

    def encode(
        self, value: object, original: AssetBundle
    ) -> AssetBundle:
        if not isinstance(original, AssetBundle):
            raise ContractError("sample.pair requires an AssetBundle")
        if not isinstance(value, dict) or set(value) != {"meta", "body"}:
            raise ContractError("sample.pair value must contain meta and body")
        meta = value["meta"]
        body = value["body"]
        if not isinstance(meta, dict) or not isinstance(body, str):
            raise ContractError("sample.pair value has invalid meta or body")
        return _canonical_bundle(meta, body)


class SampleSetTitleHandler:
    """Optional conflict and diagnostic capabilities demonstrated together."""

    op = SAMPLE_OPERATION
    codec_id = SAMPLE_CODEC_ID
    api_version = API_VERSION

    def validate(self, operation: ModOperation) -> None:
        if not isinstance(operation, ModOperation) or operation.op != self.op:
            raise ContractError(
                f"sample.set_title requires a {self.op!r} ModOperation"
            )
        if set(operation.params) != {"title"}:
            raise ContractError(
                "sample.set_title requires exactly a title parameter"
            )
        title = operation.params["title"]
        if not isinstance(title, str) or not title:
            raise ContractError("title must be a non-empty string")

    def conflict_key(self, operation: ModOperation) -> str:
        self.validate(operation)
        return "meta.title"

    def apply(self, value: object, operation: ModOperation) -> dict[str, object]:
        self.validate(operation)
        if not isinstance(value, dict) or not isinstance(value.get("meta"), dict):
            raise ContractError("sample.set_title requires a decoded sample value")
        updated_meta = dict(value["meta"])
        updated_meta["title"] = operation.params["title"]
        return {"meta": updated_meta, "body": value["body"]}

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        old_title = before["meta"]["title"]
        new_title = after["meta"]["title"]
        return f"title {old_title!r} -> {new_title!r}"


class SampleProfile:
    """Minimal game profile returning the in-memory synthetic asset source."""

    profile_id = "sample.profile"
    api_version = API_VERSION

    def asset_source(self) -> MemoryAssetSource:
        return MemoryAssetSource({TARGET: sample_bundle()})


def register(registry: AdapterRegistry) -> None:
    """Entry-point callable registering all example adapters."""
    if not isinstance(registry, AdapterRegistry):
        raise ContractError(
            "sample plugin register() requires an AdapterRegistry"
        )
    registry.register_profile(SampleProfile())
    registry.register_codec(SampleCodec())
    registry.register_operation(SampleSetTitleHandler())


def build_registry() -> AdapterRegistry:
    """Register all example adapters through the documented public API."""
    registry = AdapterRegistry()
    register(registry)
    return registry


def write_sample_manifest(
    root: Path, *, title: str = "Demo title"
) -> Path:
    """Write a synthetic manifest and content file under ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    content = root / "content"
    content.mkdir(parents=True, exist_ok=True)
    (content / "notes.json").write_text(
        json.dumps(
            {
                "title": "Sample plugin demo",
                "description": "Synthetic in-memory plugin demonstration.",
            }
        ),
        encoding="utf-8",
    )
    manifest = root / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": "1.1.0",
                "id": "sample-plugin-demo",
                "content": ["content/notes.json"],
                "operations": [
                    {
                        "op": SAMPLE_OPERATION,
                        "target": TARGET,
                        "params": {"title": title},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest


def run_demo() -> int:
    """Check conformance and print preflight/build reports for the plugin."""
    profile = SampleProfile()
    registry = build_registry()
    check_codec_roundtrip(
        registry.codec(SAMPLE_CODEC_ID), sample_bundle()
    )
    with tempfile.TemporaryDirectory() as temporary:
        manifest = write_sample_manifest(Path(temporary))
        preflight = preflight_mod(
            manifest, profile.asset_source(), registry
        )
        result = build_mod(manifest, profile.asset_source(), registry)
    print(preflight.report(), end="")
    print(result.report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_demo())
