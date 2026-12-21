"""Deterministic declarative build pipeline and staged artifact format.

The pipeline validates a mod manifest, resolves targets and operation handlers,
loads pristine assets through an ``AssetSource``, applies declarative edits,
verifies no-op and structural codec invariants, and stages deterministic
outputs plus a human-readable report. ``preflight_mod`` runs the same checks
in memory without staging artifacts. The pipeline never executes mod content
and never writes to the game installation.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
from types import MappingProxyType
from typing import Any

from .conformance import ConformanceError, check_codec_roundtrip
from .contracts import (
    AssetBundle,
    AssetSource,
    ContractError,
    ModOperation,
    is_platform_root_system_link,
    validate_asset_path,
    validate_mod_id,
)
from .importer import load_mod
from .manifest import SUPPORTED_FORMAT_VERSIONS, payload_path
from .model import PayloadRecord
from .registry import AdapterRegistry
from .terminal import terminal_text


class BuildError(ValueError):
    """Raised when a mod cannot be validated, built, or staged safely."""


STAGED_BUILD_VERSION = 2
STAGED_BUILD_VERSION_LEGACY = 1
_MAX_BUILD_JSON = 4 * 1024 * 1024
_MAX_STAGED_FILES = 10_000
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_manifest_payloads(
    manifest_path: str | os.PathLike[str],
    payloads: tuple[PayloadRecord, ...],
) -> Mapping[str, bytes]:
    """Read and verify every manifest-declared raw payload file."""
    manifest = Path(manifest_path)
    try:
        resolved_manifest = manifest.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BuildError(f"cannot resolve manifest path: {exc}") from exc
    root = resolved_manifest.parent
    loaded: dict[str, bytes] = {}
    for payload in payloads:
        name = payload.path
        expected_size = payload.size
        expected_sha256 = payload.sha256
        try:
            source = payload_path(root, name)
        except (ValueError, OSError, RuntimeError) as exc:
            raise BuildError(
                f"invalid manifest payload path {name!r}: {exc}"
            ) from exc
        try:
            if source.resolve() == resolved_manifest:
                raise BuildError(
                    f"manifest payload path must not reference the manifest: {name!r}"
                )
            if source.is_symlink() or source.is_junction():
                raise BuildError(
                    f"manifest payload must not be a link: {name!r}"
                )
            info = source.stat()
            if not stat.S_ISREG(info.st_mode):
                raise BuildError(
                    f"manifest payload must be a regular file: {name!r}"
                )
            if info.st_size != expected_size:
                raise BuildError(
                    f"manifest payload {name!r} size mismatch: expected "
                    f"{expected_size}, got {info.st_size}"
                )
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(source, flags)
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode):
                    raise BuildError(
                        f"manifest payload must be a regular file: {name!r}"
                    )
                with os.fdopen(descriptor, "rb", closefd=False) as handle:
                    data = handle.read(expected_size + 1)
            finally:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
        except BuildError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise BuildError(
                f"cannot read manifest payload {name!r}: {exc}"
            ) from exc
        if len(data) != expected_size:
            raise BuildError(
                f"manifest payload {name!r} size mismatch: expected "
                f"{expected_size}, read {len(data)}"
            )
        actual_sha256 = _sha256(data)
        if actual_sha256 != expected_sha256:
            raise BuildError(
                f"manifest payload {name!r} SHA-256 mismatch: expected "
                f"{expected_sha256}, got {actual_sha256}"
            )
        loaded[name] = data
    return MappingProxyType(loaded)


def _validate_install_paths(paths: list[str]) -> None:
    seen: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    for path in paths:
        validate_asset_path(path)
        key = path.casefold()
        if key in seen:
            raise BuildError(
                f"duplicate or case-colliding staged output path: {path!r} "
                f"conflicts with {seen[key]!r}"
            )
        parts = key.split("/")
        for index in range(1, len(parts)):
            prefixes.setdefault("/".join(parts[:index]), path)
        seen[key] = path
    for key, path in seen.items():
        if key in prefixes:
            raise BuildError(f"staged output path collides with a directory: {path!r}")


@dataclass(frozen=True)
class BuildFile:
    """One file staged from a built asset bundle."""

    path: str
    data: bytes = field(repr=False)
    sha256: str
    size: int
    target: str

    @classmethod
    def from_bytes(cls, path: str, data: bytes, target: str) -> "BuildFile":
        return cls(
            path=validate_asset_path(path),
            data=bytes(data),
            sha256=_sha256(data),
            size=len(data),
            target=validate_asset_path(target),
        )


@dataclass(frozen=True)
class BuildOutput:
    """One built target asset and its staged files."""

    target: str
    codec_id: str
    changed: bool
    files: tuple[BuildFile, ...]


@dataclass(frozen=True)
class OperationDiagnostic:
    """Resolved in-memory diagnostic for one manifest operation."""

    index: int
    op: str
    target: str
    changed: bool
    description: str | None = None


def _render_operation_lines(
    operations: tuple[ModOperation, ...],
    diagnostics: tuple[OperationDiagnostic, ...],
) -> list[str]:
    by_index = {
        item.index: item
        for item in diagnostics
        if isinstance(item, OperationDiagnostic)
    }
    lines: list[str] = []
    for index, operation in enumerate(operations, start=1):
        diagnostic = by_index.get(index)
        matches = (
            diagnostic is not None
            and diagnostic.op == operation.op
            and diagnostic.target == operation.target
        )
        state = ""
        if matches:
            state = " [changed]" if diagnostic.changed else " [unchanged]"
        lines.append(
            f"  {index}. {operation.op} -> {terminal_text(operation.target)}{state}"
        )
        if matches and diagnostic.description is not None:
            lines.append(f"     {terminal_text(diagnostic.description)}")
    return lines


@dataclass(frozen=True)
class BuildResult:
    """Verified in-memory result of building one declarative mod."""

    format_version: str
    mod_id: str
    operations: tuple[ModOperation, ...]
    outputs: tuple[BuildOutput, ...]
    diagnostics: tuple[OperationDiagnostic, ...] = ()

    @property
    def files(self) -> tuple[BuildFile, ...]:
        return tuple(item for output in self.outputs for item in output.files)

    def report(self) -> str:
        lines = [
            "MOON ANCHOR build report",
            f"Mod: {self.mod_id}",
            f"Format: {self.format_version}",
            f"Operations: {len(self.operations)}",
            f"Targets: {len(self.outputs)}",
            f"Files: {len(self.files)}",
            "Operations:",
        ]
        lines.extend(_render_operation_lines(self.operations, self.diagnostics))
        for output in self.outputs:
            state = "changed" if output.changed else "unchanged"
            lines.append(
                f"Target: {terminal_text(output.target)} "
                f"[{state}, codec={output.codec_id}]"
            )
            for item in output.files:
                lines.append(
                    f"  {terminal_text(item.path)} "
                    f"sha256={item.sha256} size={item.size}"
                )
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class PreflightTarget:
    """One target validated in memory by preflight."""

    target: str
    codec_id: str
    changed: bool


@dataclass(frozen=True)
class PreflightResult:
    """Verified in-memory preflight result; no build artifacts are written."""

    format_version: str
    mod_id: str
    operations: tuple[ModOperation, ...]
    diagnostics: tuple[OperationDiagnostic, ...]
    targets: tuple[PreflightTarget, ...]

    def report(self) -> str:
        lines = [
            "MOON ANCHOR preflight report",
            f"Mod: {self.mod_id}",
            f"Format: {self.format_version}",
            f"Operations: {len(self.operations)}",
            f"Targets: {len(self.targets)}",
            "Operations:",
        ]
        lines.extend(_render_operation_lines(self.operations, self.diagnostics))
        for target in self.targets:
            state = "changed" if target.changed else "unchanged"
            lines.append(
                f"Target: {terminal_text(target.target)} "
                f"[{state}, codec={target.codec_id}]"
            )
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class StagedFile:
    """Verified staged output file ready for installation."""

    path: str
    target: str
    data: bytes = field(repr=False)
    sha256: str
    size: int
    changed: bool = True


@dataclass(frozen=True)
class StagedBuild:
    """Validated staged build loaded from a stage directory."""

    root: Path
    mod_id: str
    format_version: str
    files: tuple[StagedFile, ...]
    stage_version: int = STAGED_BUILD_VERSION

    @property
    def changed_files(self) -> tuple[StagedFile, ...]:
        return tuple(item for item in self.files if item.changed)


def _structural_equal(left: object, right: object) -> bool:
    """Compare decoded models with NaN equality and signed-zero distinction."""
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        if math.isnan(left) or math.isnan(right):
            return math.isnan(left) and math.isnan(right)
        return struct.pack("<d", left) == struct.pack("<d", right)
    if is_dataclass(left):
        return all(
            _structural_equal(getattr(left, item.name), getattr(right, item.name))
            for item in fields(left)
            if item.compare
        )
    if isinstance(left, Mapping):
        if len(left) != len(right):
            return False
        return all(
            key in right and _structural_equal(value, right[key])
            for key, value in left.items()
        )
    if isinstance(left, (tuple, list)):
        return len(left) == len(right) and all(
            _structural_equal(first, second)
            for first, second in zip(left, right)
        )
    return left == right


def _operation_key(operation: ModOperation) -> str:
    return json.dumps(
        operation.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _operation_conflict_key(handler, operation: ModOperation, index: int) -> str | None:
    method = getattr(handler, "conflict_key", None)
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflict_key must be callable"
        )
    try:
        location = method(operation)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot identify its "
            f"edit location: {exc}"
        ) from exc
    if not isinstance(location, str) or not location:
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflict_key must return "
            "a non-empty string"
        )
    return location


class _ConflictPathNode:
    __slots__ = ("children", "operation", "first")

    def __init__(self) -> None:
        self.children: dict[object, "_ConflictPathNode"] = {}
        self.operation: tuple[int, ModOperation, str | None] | None = None
        self.first: tuple[int, ModOperation, str | None] | None = None


def _find_conflict_path(
    root: _ConflictPathNode, path: tuple[object, ...]
) -> tuple[int, ModOperation, str | None] | None:
    node = root
    for token in path:
        child = node.children.get(token)
        if child is None:
            return None
        node = child
        if node.operation is not None:
            return node.operation
    return node.first


def _insert_conflict_path(
    root: _ConflictPathNode,
    path: tuple[object, ...],
    record: tuple[int, ModOperation, str | None],
) -> None:
    node = root
    if node.first is None:
        node.first = record
    for token in path:
        child = node.children.get(token)
        if child is None:
            child = _ConflictPathNode()
            node.children[token] = child
        node = child
        if node.first is None:
            node.first = record
    node.operation = record


def _operation_conflict_path(
    handler, operation: ModOperation, index: int
) -> tuple[object, ...] | None:
    try:
        method = getattr(handler, "conflict_path", None)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot inspect its "
            f"conflict_path hook: {exc}"
        ) from exc
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflict_path must "
            "be callable"
        )
    try:
        path = method(operation)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot identify its "
            f"conflict path: {exc}"
        ) from exc
    if path is None:
        return None
    if not isinstance(path, tuple) or not path:
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflict_path must "
            "return a non-empty tuple or None"
        )
    try:
        hash(path)
    except TypeError as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflict_path tokens "
            "must be hashable"
        ) from exc
    return path


def _operation_conflict_overlap_method(
    handler, operation: ModOperation, index: int
):
    try:
        method = getattr(handler, "conflicts_with", None)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot inspect its "
            f"conflicts_with hook: {exc}"
        ) from exc
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} conflicts_with must "
            "be callable"
        )
    return method


def _overlapping_operations_error(
    previous_index: int,
    previous_operation: ModOperation,
    previous_location: str | None,
    index: int,
    operation: ModOperation,
    location: str | None,
    target: str,
) -> BuildError:
    previous_desc = (
        previous_location
        if previous_location is not None
        else previous_operation.op
    )
    current_desc = location if location is not None else operation.op
    return BuildError(
        f"conflicting operations {previous_index} and {index} edit "
        f"overlapping locations ({previous_desc} and {current_desc}) on "
        f"target {target!r}; combine them into one operation"
    )


def _operation_overlaps(
    operation: ModOperation,
    index: int,
    overlap_method,
    previous_operation: ModOperation,
    previous_index: int,
    previous_overlap_method,
    *,
    same_handler: bool,
) -> bool:
    if same_handler or operation.op == previous_operation.op:
        if overlap_method is None:
            return False
        try:
            overlaps = overlap_method(operation, previous_operation)
        except Exception as exc:
            raise BuildError(
                f"operation {index} handler {operation.op!r} cannot compare "
                f"edit locations with operation {previous_index}: {exc}"
            ) from exc
        if not isinstance(overlaps, bool):
            raise BuildError(
                f"operation {index} handler {operation.op!r} conflicts_with "
                "must return a boolean"
            )
        return overlaps
    for hook, own_operation, other_operation in (
        (overlap_method, operation, previous_operation),
        (previous_overlap_method, previous_operation, operation),
    ):
        if hook is None:
            continue
        try:
            overlaps = hook(own_operation, other_operation)
        except Exception:
            continue
        if isinstance(overlaps, bool) and overlaps:
            return True
    return False


def _operation_change_description(
    handler,
    operation: ModOperation,
    before: object,
    after: object,
    index: int,
    target: str,
) -> str | None:
    try:
        method = getattr(handler, "describe_change", None)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot inspect its "
            f"describe_change hook on target {target!r}: {exc}"
        ) from exc
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} describe_change must "
            f"be callable on target {target!r}"
        )
    try:
        description = method(operation, before, after)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot describe its "
            f"change on target {target!r}: {exc}"
        ) from exc
    if not isinstance(description, str) or not description:
        raise BuildError(
            f"operation {index} handler {operation.op!r} describe_change must "
            f"return a non-empty string on target {target!r}"
        )
    return description


def _operation_payload_method(
    handler,
    operation: ModOperation,
    index: int,
    target: str,
):
    try:
        method = getattr(handler, "apply_with_payloads", None)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot inspect its "
            f"apply_with_payloads hook on target {target!r}: {exc}"
        ) from exc
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} "
            f"apply_with_payloads must be callable on target {target!r}"
        )
    return method


def _operation_asset_pack_method(
    handler,
    operation: ModOperation,
    index: int,
):
    try:
        method = getattr(handler, "apply_asset_pack", None)
    except Exception as exc:
        raise BuildError(
            f"operation {index} handler {operation.op!r} cannot inspect its "
            f"apply_asset_pack hook: {exc}"
        ) from exc
    if method is None:
        return None
    if not callable(method):
        raise BuildError(
            f"operation {index} handler {operation.op!r} apply_asset_pack "
            "must be callable"
        )
    return method


def _output_file_path(target: str, bundle_path: str) -> str:
    directory, separator, _ = target.rpartition("/")
    combined = f"{directory}/{bundle_path}" if separator else bundle_path
    try:
        return validate_asset_path(combined)
    except ContractError as exc:
        raise BuildError(
            f"invalid output path derived from target {target!r} and bundle file "
            f"{bundle_path!r}: {exc}"
        ) from exc


def build_mod(
    manifest: str | os.PathLike[str],
    source: AssetSource,
    registry: AdapterRegistry,
) -> BuildResult:
    """Build one manifest through the verified declarative pipeline."""
    if not isinstance(registry, AdapterRegistry):
        raise BuildError("registry must be an AdapterRegistry")
    if not isinstance(source, AssetSource):
        raise BuildError("source must implement the AssetSource contract")
    try:
        mod = load_mod(manifest)
    except (ValueError, OSError, RecursionError, ContractError) as exc:
        raise BuildError(f"invalid manifest: {exc}") from exc
    if not mod.operations:
        raise BuildError("manifest has no operations to build")

    try:
        available = {info.path for info in source.list_assets()}
    except (ContractError, ValueError, OSError) as exc:
        raise BuildError(f"cannot list asset source: {exc}") from exc

    seen_operations: dict[str, int] = {}
    seen_locations: dict[tuple[str, str], int] = {}
    target_path_index: dict[str, _ConflictPathNode] = {}
    target_path_history: dict[
        str,
        list[tuple[int, ModOperation, object, str | None, object]],
    ] = {}
    target_plain_history: dict[
        str,
        list[tuple[int, ModOperation, object, str | None, object]],
    ] = {}
    target_order: list[str] = []
    target_codecs: dict[str, str] = {}
    target_operations: dict[str, list[tuple[int, ModOperation]]] = {}
    asset_pack_targets: set[str] = set()
    pack_operations: list[tuple[int, ModOperation, object, object]] = []
    for index, operation in enumerate(mod.operations, start=1):
        key = _operation_key(operation)
        if key in seen_operations:
            raise BuildError(
                f"duplicate operation {index} matches operation {seen_operations[key]}"
            )
        seen_operations[key] = index
        try:
            handler = registry.validate_operation(operation)
        except ContractError as exc:
            raise BuildError(f"operation {index} is invalid: {exc}") from exc
        codec_id = getattr(handler, "codec_id", None)
        if not isinstance(codec_id, str) or not codec_id:
            raise BuildError(
                f"operation handler {operation.op!r} does not declare a codec_id"
            )
        try:
            registry.codec(codec_id)
        except ContractError as exc:
            raise BuildError(
                f"operation {index} references an unknown codec {codec_id!r}: {exc}"
            ) from exc
        pack_method = _operation_asset_pack_method(handler, operation, index)
        if pack_method is None and operation.target not in available:
            raise BuildError(
                f"operation {index} target is not present in the asset source: "
                f"{operation.target!r}"
            )
        if pack_method is not None and operation.target in target_operations:
            raise BuildError(
                f"operation {index} target {operation.target!r} cannot mix an "
                "asset pack operation with single-target operations"
            )
        if pack_method is not None and operation.target in available:
            raise BuildError(
                f"operation {index} target {operation.target!r} is an existing "
                "asset file and cannot be used as an asset pack prefix"
            )
        if pack_method is None and operation.target in asset_pack_targets:
            raise BuildError(
                f"operation {index} target {operation.target!r} cannot mix "
                "single-target operations with an asset pack operation"
            )
        previous_codec = target_codecs.get(operation.target)
        if previous_codec is not None and previous_codec != codec_id:
            raise BuildError(
                f"conflicting codecs for target {operation.target!r}: "
                f"{previous_codec!r} and {codec_id!r}"
            )
        location = _operation_conflict_key(handler, operation, index)
        if location is not None:
            location_key = (operation.target, location)
            previous_index = seen_locations.get(location_key)
            if previous_index is not None:
                raise BuildError(
                    f"conflicting operations {previous_index} and {index} edit the "
                    f"same location ({location}) on target {operation.target!r}; "
                    "combine them into one operation"
                )
            seen_locations[location_key] = index
        overlap_method = _operation_conflict_overlap_method(
            handler, operation, index
        )
        conflict_path = _operation_conflict_path(handler, operation, index)
        if conflict_path is not None:
            root = target_path_index.get(operation.target)
            if root is not None:
                previous = _find_conflict_path(root, conflict_path)
                if previous is not None:
                    (
                        previous_index,
                        previous_operation,
                        previous_location,
                    ) = previous
                    raise _overlapping_operations_error(
                        previous_index,
                        previous_operation,
                        previous_location,
                        index,
                        operation,
                        location,
                        operation.target,
                    )
            for (
                previous_index,
                previous_operation,
                previous_handler,
                previous_location,
                previous_overlap_method,
            ) in target_plain_history.get(operation.target, ()):
                if _operation_overlaps(
                    operation,
                    index,
                    overlap_method,
                    previous_operation,
                    previous_index,
                    previous_overlap_method,
                    same_handler=handler is previous_handler,
                ):
                    raise _overlapping_operations_error(
                        previous_index,
                        previous_operation,
                        previous_location,
                        index,
                        operation,
                        location,
                        operation.target,
                    )
        else:
            for history in (
                target_plain_history.get(operation.target, ()),
                target_path_history.get(operation.target, ()),
            ):
                for (
                    previous_index,
                    previous_operation,
                    previous_handler,
                    previous_location,
                    previous_overlap_method,
                ) in history:
                    if _operation_overlaps(
                        operation,
                        index,
                        overlap_method,
                        previous_operation,
                        previous_index,
                        previous_overlap_method,
                        same_handler=handler is previous_handler,
                    ):
                        raise _overlapping_operations_error(
                            previous_index,
                            previous_operation,
                            previous_location,
                            index,
                            operation,
                            location,
                            operation.target,
                        )
        history_record = (
            index,
            operation,
            handler,
            location,
            overlap_method,
        )
        if conflict_path is not None:
            root = target_path_index.get(operation.target)
            if root is None:
                root = _ConflictPathNode()
                target_path_index[operation.target] = root
            _insert_conflict_path(
                root,
                conflict_path,
                (index, operation, location),
            )
            target_path_history.setdefault(operation.target, []).append(
                history_record
            )
        else:
            target_plain_history.setdefault(operation.target, []).append(
                history_record
            )
        if pack_method is not None:
            target_codecs.setdefault(operation.target, codec_id)
            asset_pack_targets.add(operation.target)
            pack_operations.append((index, operation, handler, pack_method))
            continue
        if previous_codec is None:
            target_order.append(operation.target)
            target_codecs[operation.target] = codec_id
            target_operations[operation.target] = []
        target_operations[operation.target].append((index, operation))

    try:
        payloads = _load_manifest_payloads(manifest, mod.payloads)
    except BuildError:
        raise
    except (ContractError, ValueError, OSError) as exc:
        raise BuildError(f"cannot load manifest payloads: {exc}") from exc

    outputs: list[BuildOutput] = []
    diagnostics: dict[int, OperationDiagnostic] = {}
    staged_paths: list[str] = []
    for target in target_order:
        codec_id = target_codecs[target]
        codec = registry.codec(codec_id)
        try:
            bundle = source.read_asset(target)
        except (ContractError, ValueError, OSError) as exc:
            raise BuildError(f"cannot read target asset {target!r}: {exc}") from exc
        if not isinstance(bundle, AssetBundle):
            raise BuildError(
                f"asset source returned a non-AssetBundle for target {target!r}"
            )
        try:
            value = check_codec_roundtrip(codec, bundle)
        except (ConformanceError, ContractError, ValueError, AssertionError) as exc:
            raise BuildError(
                f"codec {codec_id!r} failed no-op round-trip verification for "
                f"{target!r}: {exc}"
            ) from exc
        for index, operation in target_operations[target]:
            before = value
            try:
                handler = registry.validate_operation(operation)
            except (ContractError, ValueError) as exc:
                raise BuildError(
                    f"operation {index} ({operation.op!r}) failed on target "
                    f"{target!r}: {exc}"
                ) from exc
            payload_method = _operation_payload_method(
                handler, operation, index, target
            )
            try:
                if payload_method is None:
                    value = handler.apply(value, operation)
                else:
                    value = payload_method(value, operation, payloads)
            except (ContractError, ValueError) as exc:
                raise BuildError(
                    f"operation {index} ({operation.op!r}) failed on target "
                    f"{target!r}: {exc}"
                ) from exc
            description = _operation_change_description(
                handler,
                operation,
                before,
                value,
                index,
                target,
            )
            diagnostics[index] = OperationDiagnostic(
                index=index,
                op=operation.op,
                target=target,
                changed=not _structural_equal(before, value),
                description=description,
            )
        try:
            rebuilt = codec.encode(value, bundle)
        except (ContractError, ValueError) as exc:
            raise BuildError(
                f"codec {codec_id!r} cannot encode edited target {target!r}: {exc}"
            ) from exc
        if not isinstance(rebuilt, AssetBundle):
            raise BuildError(
                f"codec {codec_id!r} returned a non-AssetBundle for {target!r}"
            )
        if set(rebuilt.files) != set(bundle.files):
            raise BuildError(
                f"codec {codec_id!r} changed the bundle file set for {target!r}"
            )
        try:
            redecoded = codec.decode(rebuilt)
        except (ContractError, ValueError) as exc:
            raise BuildError(
                f"codec {codec_id!r} produced undecodable output for {target!r}: {exc}"
            ) from exc
        # Handlers return values in the codec's canonical decoded model (for
        # example float32-rounded FloatProperty values), so re-decoding the
        # encoded output must reproduce the edited model exactly. Treat NaNs as
        # equal across decode while still distinguishing signed zero.
        if not _structural_equal(value, redecoded):
            raise BuildError(
                f"codec {codec_id!r} failed structural verification after editing "
                f"{target!r}"
            )
        files: list[BuildFile] = []
        for bundle_path in rebuilt.paths:
            output_path = _output_file_path(target, bundle_path)
            files.append(
                BuildFile.from_bytes(
                    output_path, rebuilt.files[bundle_path], target
                )
            )
            staged_paths.append(output_path)
        outputs.append(
            BuildOutput(
                target=target,
                codec_id=codec_id,
                changed=rebuilt.digest != bundle.digest,
                files=tuple(files),
            )
        )

    for index, operation, handler, pack_method in pack_operations:
        target = operation.target
        try:
            pack_files = pack_method(operation, payloads)
        except (ContractError, ValueError) as exc:
            raise BuildError(
                f"operation {index} ({operation.op!r}) failed on target "
                f"{target!r}: {exc}"
            ) from exc
        if not isinstance(pack_files, Mapping) or not pack_files:
            raise BuildError(
                f"operation {index} ({operation.op!r}) apply_asset_pack must "
                "return a non-empty mapping of relative paths to bytes"
            )
        normalized: list[tuple[str, bytes]] = []
        seen_pack_paths: set[str] = set()
        for relative, data in pack_files.items():
            try:
                relative_path = validate_asset_path(relative)
            except ContractError as exc:
                raise BuildError(
                    f"operation {index} ({operation.op!r}) asset pack path is "
                    f"invalid: {exc}"
                ) from exc
            folded = relative_path.casefold()
            if folded in seen_pack_paths:
                raise BuildError(
                    f"operation {index} ({operation.op!r}) asset pack has "
                    f"case-colliding path {relative_path!r}"
                )
            seen_pack_paths.add(folded)
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise BuildError(
                    f"operation {index} ({operation.op!r}) asset pack file "
                    f"{relative_path!r} must contain bytes"
                )
            output_path = f"{target}/{relative_path}"
            try:
                validate_asset_path(output_path)
            except ContractError as exc:
                raise BuildError(
                    f"operation {index} ({operation.op!r}) asset pack output "
                    f"path is invalid: {exc}"
                ) from exc
            normalized.append((output_path, bytes(data)))
        normalized.sort(key=lambda item: item[0])
        files = [
            BuildFile.from_bytes(output_path, data, target)
            for output_path, data in normalized
        ]
        staged_paths.extend(item.path for item in files)
        outputs.append(
            BuildOutput(
                target=target,
                codec_id=handler.codec_id,
                changed=True,
                files=tuple(files),
            )
        )
        diagnostics[index] = OperationDiagnostic(
            index=index,
            op=operation.op,
            target=target,
            changed=True,
            description=(
                f"asset pack: {len(files)} file(s), "
                f"{sum(item.size for item in files)} bytes"
            ),
        )

    _validate_install_paths(staged_paths)
    return BuildResult(
        format_version=mod.format_version,
        mod_id=mod.id,
        operations=mod.operations,
        outputs=tuple(outputs),
        diagnostics=tuple(diagnostics[index] for index in sorted(diagnostics)),
    )


def preflight_mod(
    manifest: str | os.PathLike[str],
    source: AssetSource,
    registry: AdapterRegistry,
) -> PreflightResult:
    """Validate and resolve a declarative mod without staging artifacts.

    Runs the same manifest, handler, asset-source, conflict, no-op codec,
    edit, encode, and structural verification as :func:`build_mod`, and
    returns the resolved per-operation diagnostics and target states. No
    build or stage artifacts are written; any configured asset source keeps
    its own caching behavior.
    """
    result = build_mod(manifest, source, registry)
    return PreflightResult(
        format_version=result.format_version,
        mod_id=result.mod_id,
        operations=result.operations,
        diagnostics=result.diagnostics,
        targets=tuple(
            PreflightTarget(
                target=output.target,
                codec_id=output.codec_id,
                changed=output.changed,
            )
            for output in result.outputs
        ),
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _is_link(path: Path, label: str) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError as exc:
        raise BuildError(f"cannot inspect {label} {path}: {exc}") from exc


def _assert_no_link_components(path: Path, label: str) -> None:
    # Walk lexical components without normalizing away ``..``: on POSIX,
    # resolving ``link/..`` first would skip checking ``link`` entirely.
    candidate = Path(os.fspath(path))
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    parts = candidate.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if _is_link(current, label):
            if is_platform_root_system_link(current):
                continue
            raise BuildError(f"{label} must not traverse or be a link: {path}")


def _safe_child(root: Path, relative: str) -> Path:
    validate_asset_path(relative)
    _assert_no_link_components(root, "staged path root")
    path = root
    for part in relative.split("/"):
        path = path / part
        if _is_link(path, "staged path"):
            raise BuildError(f"staged path traverses a link: {relative!r}")
    return path


def stage_build(result: BuildResult, stage_dir: str | os.PathLike[str]) -> Path:
    """Write deterministic artifacts and a report into an empty directory."""
    if not isinstance(result, BuildResult):
        raise BuildError("result must be a BuildResult")
    try:
        validate_mod_id(result.mod_id)
    except ContractError as exc:
        raise BuildError(
            f"invalid staged build mod id: {result.mod_id!r}"
        ) from exc
    stage = Path(stage_dir)
    _assert_no_link_components(stage, "stage directory")
    if stage.exists() and (not stage.is_dir() or any(stage.iterdir())):
        raise BuildError("stage directory must be empty and must not be a link")
    stage.mkdir(parents=True, exist_ok=True)
    files = result.files
    _validate_install_paths([item.path for item in files])
    changed_by_target: dict[str, bool] = {}
    for output in result.outputs:
        if not isinstance(output.changed, bool):
            raise BuildError(
                f"build output for {output.target!r} has a non-boolean changed flag"
            )
        changed_by_target[output.target] = output.changed
    for item in files:
        changed = changed_by_target.get(item.target)
        if not isinstance(changed, bool):
            raise BuildError(
                f"staged build file {item.path!r} references unknown target "
                f"{item.target!r}"
            )
        destination = _safe_child(stage / "files", item.path)
        if destination.exists() or _is_link(destination, "staged path"):
            raise BuildError(f"staged path already exists: {item.path!r}")
        _atomic_write(destination, item.data)
    document = {
        "version": STAGED_BUILD_VERSION,
        "mod_id": result.mod_id,
        "format_version": result.format_version,
        "files": [
            {
                "path": item.path,
                "target": item.target,
                "sha256": item.sha256,
                "size": item.size,
                "changed": changed_by_target[item.target],
            }
            for item in files
        ],
    }
    encoded = (
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    _atomic_write(stage / "build.json", encoded)
    _atomic_write(stage / "build-report.txt", result.report().encode("utf-8"))
    return stage


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BuildError(f"duplicate key in staged build metadata: {key!r}")
        result[key] = value
    return result


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_staged_build(stage_dir: str | os.PathLike[str]) -> StagedBuild:
    """Load and verify a staged build produced by :func:`stage_build`."""
    stage = Path(stage_dir)
    _assert_no_link_components(stage, "staged build directory")
    if not stage.is_dir():
        raise BuildError("staged build directory is missing or linked")
    metadata_path = stage / "build.json"
    if _is_link(metadata_path, "staged build metadata") or not metadata_path.is_file():
        raise BuildError("staged build is missing build.json")
    try:
        raw = metadata_path.read_bytes()
    except OSError as exc:
        raise BuildError(f"cannot read staged build metadata: {exc}") from exc
    if len(raw) > _MAX_BUILD_JSON:
        raise BuildError("staged build metadata is too large")
    try:
        document = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except BuildError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"invalid staged build metadata JSON: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {
        "version",
        "mod_id",
        "format_version",
        "files",
    }:
        raise BuildError("staged build metadata has unexpected fields")
    version = document["version"]
    if not _is_int(version) or version not in (
        STAGED_BUILD_VERSION_LEGACY,
        STAGED_BUILD_VERSION,
    ):
        raise BuildError("unsupported staged build version")
    mod_id = document["mod_id"]
    try:
        validate_mod_id(mod_id)
    except ContractError as exc:
        raise BuildError("invalid staged build mod id") from exc
    format_version = document["format_version"]
    if format_version not in SUPPORTED_FORMAT_VERSIONS:
        raise BuildError("unsupported staged build format version")
    raw_files = document["files"]
    if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= _MAX_STAGED_FILES:
        raise BuildError("invalid staged build file list")
    files: list[StagedFile] = []
    paths: list[str] = []
    expected_fields = {"path", "target", "sha256", "size"}
    if version == STAGED_BUILD_VERSION:
        expected_fields.add("changed")
    for index, record in enumerate(raw_files, start=1):
        if not isinstance(record, dict) or set(record) != expected_fields:
            raise BuildError(f"staged build file record {index} is malformed")
        if version == STAGED_BUILD_VERSION:
            changed = record["changed"]
            if not isinstance(changed, bool):
                raise BuildError(
                    f"staged build file record {index} has a non-boolean changed flag"
                )
        else:
            changed = True
        try:
            path = validate_asset_path(record["path"])
            target = validate_asset_path(record["target"])
        except ContractError as exc:
            raise BuildError(f"staged build file record {index}: {exc}") from exc
        digest = record["sha256"]
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise BuildError(f"staged build file record {index} has invalid sha256")
        size = record["size"]
        if not _is_int(size) or size < 0:
            raise BuildError(f"staged build file record {index} has invalid size")
        artifact = _safe_child(stage / "files", path)
        if _is_link(artifact, "staged artifact") or not artifact.is_file():
            raise BuildError(f"staged artifact is missing or linked: {path!r}")
        try:
            data = artifact.read_bytes()
        except OSError as exc:
            raise BuildError(f"cannot read staged artifact {path!r}: {exc}") from exc
        if len(data) != size or _sha256(data) != digest:
            raise BuildError(f"staged artifact failed integrity check: {path!r}")
        paths.append(path)
        files.append(
            StagedFile(
                path=path,
                target=target,
                data=data,
                sha256=digest,
                size=size,
                changed=changed,
            )
        )
    try:
        _validate_install_paths(paths)
    except BuildError as exc:
        raise BuildError(f"invalid staged build file list: {exc}") from exc
    return StagedBuild(
        root=stage,
        mod_id=mod_id,
        format_version=format_version,
        files=tuple(files),
        stage_version=version,
    )


__all__ = [
    "BuildError",
    "BuildFile",
    "BuildOutput",
    "BuildResult",
    "OperationDiagnostic",
    "PreflightResult",
    "PreflightTarget",
    "STAGED_BUILD_VERSION",
    "StagedBuild",
    "StagedFile",
    "build_mod",
    "load_staged_build",
    "preflight_mod",
    "stage_build",
]
