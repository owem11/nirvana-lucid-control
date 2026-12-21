"""Centralized bundled-resource and writable user-data path helpers."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.version import APP_DATA_DIR_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def resource_path(rel_path: str | Path) -> Path:
    """Resolve a read-only bundled resource (supports PyInstaller 6 _internal / _MEIPASS)."""
    base = Path(sys._MEIPASS) if (is_frozen() and hasattr(sys, "_MEIPASS")) else repo_root()  # type: ignore[attr-defined]
    return base / rel_path


def get_appdata_dir(ensure: bool = True) -> Path:
    """Return %APPDATA%\\NirvanaLucidControl (always user-writable across installs/upgrades)."""
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Roaming")
    target = Path(base) / APP_DATA_DIR_NAME
    if ensure:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return target


def get_user_data_dir(ensure: bool = True) -> Path:
    """Writable app data dir: %APPDATA%\\NirvanaLucidControl when frozen, repo root in dev mode."""
    if is_frozen():
        return get_appdata_dir(ensure=ensure)
    return repo_root()
