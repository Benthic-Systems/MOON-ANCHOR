"""Immutable public data models returned by the MOON ANCHOR importer."""
from dataclasses import dataclass

from .contracts import ModOperation


@dataclass(frozen=True)
class ContentRecord:
    source: str
    title: str
    description: str


@dataclass(frozen=True)
class LoadedMod:
    format_version: str
    id: str
    content: tuple[ContentRecord, ...]
    operations: tuple[ModOperation, ...] = ()
