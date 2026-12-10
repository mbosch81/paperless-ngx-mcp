"""Shared application context passed to tool registrations."""

from __future__ import annotations

from dataclasses import dataclass

from .client import PaperlessClient
from .config import Settings


@dataclass(frozen=True, slots=True)
class AppContext:
    settings: Settings
    client: PaperlessClient
