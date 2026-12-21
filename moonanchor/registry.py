"""In-process registry for versioned MOON ANCHOR adapters."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata as importlib_metadata
import re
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

PLUGIN_ENTRY_POINT_GROUP = "moonanchor.plugins"
_ENTRY_POINT_GROUP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_MAX_ENTRY_POINT_NAME = 200


def _validate_entry_point_group(group: object) -> str:
    if (
        not isinstance(group, str)
        or _ENTRY_POINT_GROUP_RE.fullmatch(group) is None
    ):
        raise ContractError(
            "plugin entry point group must be an ASCII identifier of at "
            "most 128 characters (letters, digits, '.', '_', '-')"
        )
    return group


def _validate_entry_point_name(name: object, group: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or len(name) > _MAX_ENTRY_POINT_NAME
        or name != name.strip()
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name)
    ):
        raise ContractError(
            f"invalid plugin entry point name in group {group!r}: {name!r}"
        )
    return name


def _discover_entry_points(
    group: object,
) -> tuple[str, tuple[tuple[str, object], ...]]:
    validated_group = _validate_entry_point_group(group)
    try:
        discovered = importlib_metadata.entry_points(group=validated_group)
        items = list(discovered)
    except Exception as exc:
        raise ContractError(
            "cannot discover plugin entry points for group "
            f"{validated_group!r}: {exc}"
        ) from exc
    ordered: list[tuple[str, object]] = []
    seen: set[str] = set()
    for entry_point in items:
        name = _validate_entry_point_name(
            getattr(entry_point, "name", None), validated_group
        )
        entry_group = getattr(entry_point, "group", None)
        if entry_group != validated_group:
            raise ContractError(
                f"plugin entry point {name!r} belongs to group "
                f"{entry_group!r}, not requested group {validated_group!r}"
            )
        if name in seen:
            raise ContractError(
                f"duplicate plugin entry point name {name!r} in group "
                f"{validated_group!r}"
            )
        seen.add(name)
        ordered.append((name, entry_point))
    ordered.sort(key=lambda item: item[0])
    return validated_group, tuple(ordered)


@dataclass(frozen=True)
class PluginEntryPoint:
    """Metadata for one installed plugin entry point without loading it."""

    name: str
    group: str
    value: str
    distribution_name: str | None = None
    distribution_version: str | None = None

    def __post_init__(self) -> None:
        group = _validate_entry_point_group(self.group)
        _validate_entry_point_name(self.name, group)
        if (
            not isinstance(self.value, str)
            or not self.value
            or _has_control_char(self.value)
        ):
            raise ContractError(
                f"plugin entry point {self.name!r} in group {group!r} has "
                "invalid value metadata"
            )
        for label, item in (
            ("distribution_name", self.distribution_name),
            ("distribution_version", self.distribution_version),
        ):
            if item is not None and (
                not isinstance(item, str) or not item or _has_control_char(item)
            ):
                raise ContractError(
                    f"plugin entry point {self.name!r} has invalid {label} "
                    "metadata"
                )

    def to_dict(self) -> dict[str, str | None]:
        return {
            "distribution_name": self.distribution_name,
            "distribution_version": self.distribution_version,
            "group": self.group,
            "name": self.name,
            "value": self.value,
        }


def _has_control_char(value: str) -> bool:
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _distribution_metadata(entry_point: object) -> tuple[str | None, str | None]:
    dist = getattr(entry_point, "dist", None)
    if dist is None:
        return None, None
    values: list[str | None] = []
    for attribute in ("name", "version"):
        try:
            candidate = getattr(dist, attribute, None)
        except Exception:
            candidate = None
        values.append(
            candidate
            if isinstance(candidate, str)
            and candidate
            and not _has_control_char(candidate)
            else None
        )
    return values[0], values[1]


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
        if isinstance(version, bool) or not isinstance(version, int):
            raise ContractError(
                f"{kind} {name!r} must declare an integer api_version; "
                f"got {version!r}"
            )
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

    def load_plugin_entry_points(
        self, group: str = PLUGIN_ENTRY_POINT_GROUP
    ) -> tuple[str, ...]:
        """Load installed plugin entry points into this registry atomically.

        Each entry point in *group* must resolve to a callable
        register(registry) that registers adapters through this registry.
        Entry points are processed in sorted name order. If discovery,
        loading, or registration fails for any entry point, all adapters
        registered by this call are rolled back and ContractError is raised.
        Returns the loaded entry point names in load order.
        """
        _, ordered = _discover_entry_points(group)
        snapshot = (
            dict(self._profiles),
            dict(self._codecs),
            dict(self._operations),
        )
        loaded: list[str] = []
        try:
            for name, entry_point in ordered:
                try:
                    register = entry_point.load()
                except Exception as exc:
                    raise ContractError(
                        f"plugin entry point {name!r} failed to load: {exc}"
                    ) from exc
                if not callable(register):
                    raise ContractError(
                        f"plugin entry point {name!r} must load a callable "
                        "register(registry)"
                    )
                try:
                    register(self)
                except Exception as exc:
                    raise ContractError(
                        f"plugin entry point {name!r} failed to register: "
                        f"{exc}"
                    ) from exc
                loaded.append(name)
        except BaseException:
            self._profiles, self._codecs, self._operations = snapshot
            raise
        return tuple(loaded)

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


def discover_plugin_entry_points(
    group: str = PLUGIN_ENTRY_POINT_GROUP,
) -> tuple[PluginEntryPoint, ...]:
    """Return installed plugin entry point metadata without loading plugins.

    Entry points are discovered through importlib.metadata in *group*,
    validated (group, names, duplicates), and returned in sorted name order.
    Calling this function never imports plugin modules or executes plugin
    code. Use AdapterRegistry.load_plugin_entry_points when loading is
    explicitly desired.
    """
    validated_group, ordered = _discover_entry_points(group)
    entries: list[PluginEntryPoint] = []
    for name, entry_point in ordered:
        value = getattr(entry_point, "value", None)
        if not isinstance(value, str) or not value or _has_control_char(value):
            raise ContractError(
                f"plugin entry point {name!r} in group {validated_group!r} "
                "has invalid value metadata"
            )
        distribution_name, distribution_version = _distribution_metadata(
            entry_point
        )
        entries.append(
            PluginEntryPoint(
                name=name,
                group=validated_group,
                value=value,
                distribution_name=distribution_name,
                distribution_version=distribution_version,
            )
        )
    return tuple(entries)
