"""Select Gal data roots without probing disks or creating directories."""
from __future__ import annotations

from pathlib import Path


def home(tools: Path) -> Path:
    return Path(tools) / "resources"


def reading(tools: Path) -> Path:
    return home(tools) / "reading"
