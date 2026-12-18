"""In-process registry for versioned MOON ANCHOR adapters."""
from __future__ import annotations

from typing import TypeVar

from .contracts import (
    API_VERSION,
    Codec,
    ContractError,
    GameProfile,
    ModOperation,
    OperationHandler,
    validate_identifier,
)

T = TypeVar("T")


class AdapterRegistry:
    """Register and look up game profiles, codecs, and operation handlers."""

    def __init__(self, api_version: int = API_VERSION) -> None:
        if isinstance(api_version, bool) or not isinstance(api_version, int) or api_version < 1:
            raise ContractError("registry API version must be a positive integer")
        self.api_version = api_version
        self._profiles: dict[str, GameProfile] = {}
        self._codecs: dict[str, Codec] = {}
        self._operations: dict[str, OperationHandler] = {}

    def _checked(self, plugin: object, kind: str, identifier: object) -> str:
        name = validate_identifier(identifier, kind)
        version = getattr(plugin, "api_version", None)
        if version != self.api_version:
            raise ContractError(
                f"{kind} {name!r} requires adapter API version {version!r}; "
                f"registry supports version {self.api_version}"
            )
        return name

    def _add(self, table: dict[str, T], key: str, plugin: T, kind: str) -> None:
        if key in table:
            raise ContractError(f"{kind} {key!r} is already registered")
        table[key] = plugin

    def register_profile(self, profile: GameProfile) -> None:
        key = self._checked(profile, "profile", getattr(profile, "profile_id", None))
        if not callable(getattr(profile, "asset_source", None)):
            raise ContractError(f"profile {key!r} does not implement asset_source()")
        self._add(self._profiles, key, profile, "profile")

    def register_codec(self, codec: Codec) -> None:
        key = self._checked(codec, "codec", getattr(codec, "codec_id", None))
        for method in ("decode", "encode"):
            if not callable(getattr(codec, method, None)):
                raise ContractError(f"codec {key!r} does not implement {method}()")
        self._add(self._codecs, key, codec, "codec")

    def register_operation(self, handler: OperationHandler) -> None:
        key = self._checked(handler, "operation", getattr(handler, "op", None))
        for method in ("validate", "apply"):
            if not callable(getattr(handler, method, None)):
                raise ContractError(f"operation handler {key!r} does not implement {method}()")
        self._add(self._operations, key, handler, "operation")

    def profile(self, profile_id: str) -> GameProfile:
        return self._lookup(self._profiles, profile_id, "profile")

    def codec(self, codec_id: str) -> Codec:
        return self._lookup(self._codecs, codec_id, "codec")

    def operation(self, op: str) -> OperationHandler:
        return self._lookup(self._operations, op, "operation")

    @staticmethod
    def _lookup(table: dict[str, T], key: str, kind: str) -> T:
        validate_identifier(key, kind)
        try:
            return table[key]
        except KeyError as exc:
            raise ContractError(f"unknown {kind}: {key!r}") from exc

    def validate_operation(self, operation: ModOperation) -> OperationHandler:
        handler = self.operation(operation.op)
        handler.validate(operation)
        return handler

    def apply_operation(self, value: object, operation: ModOperation) -> object:
        return self.validate_operation(operation).apply(value, operation)

    @property
    def profile_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._profiles))

    @property
    def codec_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._codecs))

    @property
    def operation_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._operations))
