"""Immutable public data models returned by the MOON ANCHOR importer."""
from dataclasses import dataclass

from .contracts import ModOperation


@dataclass(frozen=True)
class ContentRecord:
    """One validated content entry from a mod."""
    source: str
    title: str
    description: str


@dataclass(frozen=True)
class PayloadRecord:
    """One validated manifest payload declaration and its integrity pins."""
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class LoadedMod:
    """A validated mod loaded into memory."""
    format_version: str
    id: str
    content: tuple[ContentRecord, ...]
    operations: tuple[ModOperation, ...] = ()
    payloads: tuple[PayloadRecord, ...] = ()
