"""Equalizer APO detection, writable AppData EQ sync, and safe UAC link/setup helpers."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
import webbrowser
from pathlib import Path

from app.core.eq_presets import format_equalizer_apo

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

DEFAULT_APO_CONFIG_TXT = Path(r"C:\Program Files\EqualizerAPO\config\config.txt")
APO_DOWNLOAD_URL = "https://sourceforge.net/projects/equalizerapo/"
INCLUDE_FILENAME = "lucid_eq.txt"
INCLUDE_MARKER = "# Nirvana Lucid Control live EQ"


def get_user_eq_file_path() -> Path:
    """Return a user-writable AppData path for lucid_eq.txt (never hits Program Files ACLs)."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    cand = Path(base) / "NirvanaLucidControl" / INCLUDE_FILENAME
    try:
        cand.parent.mkdir(parents=True, exist_ok=True)
        return cand
    except OSError:
        fallback = Path(__file__).resolve().parents[2] / "data" / INCLUDE_FILENAME
        return fallback


def _include_directive(include_path: Path | None = None) -> str:
    target = include_path if include_path is not None else get_user_eq_file_path()
    return f"Include: {target}"


def _registry_apo_dir() -> Path | None:
    if winreg is None or sys.platform != "win32":
        return None
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\EqualizerAPO", r"SOFTWARE\WOW6432Node\EqualizerAPO"):
            try:
                with winreg.OpenKey(root, sub) as key:
                    val, _ = winreg.QueryValueEx(key, "InstallPath")
                    if val:
                        return Path(str(val))
            except OSError:
                continue
    return None


def detect_equalizer_apo(config_txt_path: Path | None = None) -> tuple[bool, Path]:
    """Check explicit path, standard Program Files paths, and registry for Equalizer APO."""
    candidates: list[Path] = []
    if config_txt_path is not None:
        candidates.append(config_txt_path)
    candidates.extend(
        [
            DEFAULT_APO_CONFIG_TXT,
            Path(r"C:\Program Files (x86)\EqualizerAPO\config\config.txt"),
        ]
    )
    reg_dir = _registry_apo_dir()
    if reg_dir is not None:
        candidates.append(reg_dir / "config" / "config.txt")

    for path in candidates:
        try:
            if path.exists() and path.is_file():
                return True, path
        except OSError:
            continue
    return False, (config_txt_path if config_txt_path is not None else DEFAULT_APO_CONFIG_TXT)


def get_configurator_path(config_txt_path: Path | None = None) -> Path | None:
    """Locate Equalizer APO Configurator.exe if installed."""
    installed, cfg_path = detect_equalizer_apo(config_txt_path)
    if not installed:
        return None
    cand = cfg_path.parent.parent / "Configurator.exe"
    return cand if cand.exists() else None


def is_linked_in_config(config_txt_path: Path, include_path: Path | None = None) -> bool:
    """Return True if an active Include directive pointing to lucid_eq.txt is present in config.txt."""
    if not config_txt_path.exists():
        return False
    target = (include_path if include_path is not None else get_user_eq_file_path()).resolve()
    target_norm = str(target).lower()
    try:
        for raw_line in config_txt_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if line.startswith("#") or not line.lower().startswith("include:"):
                continue
            rhs = line.split(":", 1)[1].strip().strip('"').lower()
            if rhs == target_norm or rhs.endswith(INCLUDE_FILENAME.lower()):
                return True
        return False
    except OSError:
        return False


def write_lucid_eq_atomic(
    config_txt_path: Path | None,
    bands_db: list[float],
    preamp_db: float | None,
    enabled: bool,
    preset_name: str = "Custom",
    device_name: str = "",
) -> tuple[bool, str]:
    """Write `lucid_eq.txt` atomically to the user-writable AppData folder."""
    target = get_user_eq_file_path()
    content = format_equalizer_apo(
        bands_db=bands_db,
        preamp_db=preamp_db,
        enabled=enabled,
        preset_name=preset_name,
        device_name=device_name,
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".lucid_eq_", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True, f"Saved EQ curve ({preset_name})"
    except OSError as exc:
        return False, f"Could not save EQ file: {exc}"


def link_into_config_txt(config_txt_path: Path, include_path: Path | None = None) -> tuple[bool, str]:
    """Back up config.txt (once) and append `Include: <user_eq_file>` if missing."""
    if not config_txt_path.exists():
        return False, f"Equalizer APO config.txt not found at {config_txt_path}"
    target = include_path if include_path is not None else get_user_eq_file_path()
    if is_linked_in_config(config_txt_path, target):
        return True, "Already linked to Equalizer APO."
    directive = _include_directive(target)
    try:
        bak = config_txt_path.with_suffix(config_txt_path.suffix + ".bak")
        if not bak.exists():
            shutil.copy2(config_txt_path, bak)
        existing = config_txt_path.read_text(encoding="utf-8", errors="replace")
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        updated = f"{existing}{sep}\n{INCLUDE_MARKER}\n{directive}\n"
        config_txt_path.write_text(updated, encoding="utf-8")
        return True, "Linked to Equalizer APO successfully."
    except PermissionError:
        return False, "permission_required"
    except OSError as exc:
        return False, f"Failed linking config.txt: {exc}"


def link_into_config_txt_elevated(config_txt_path: Path, include_path: Path | None = None) -> tuple[bool, str]:
    """Prompt UAC once to back up config.txt and append `Include: <user_eq_file>`."""
    if sys.platform != "win32":
        return False, "UAC elevation is only supported on Windows."
    target = include_path if include_path is not None else get_user_eq_file_path()
    cfg_esc = str(config_txt_path).replace("'", "''")
    bak_esc = str(config_txt_path.with_suffix(config_txt_path.suffix + ".bak")).replace("'", "''")
    dir_esc = _include_directive(target).replace("'", "''")
    ps_script = (
        f"if (-not (Test-Path '{bak_esc}')) {{ Copy-Item '{cfg_esc}' '{bak_esc}' -Force }}; "
        f"$txt = Get-Content -Raw '{cfg_esc}' -ErrorAction SilentlyContinue; "
        f"if ($null -eq $txt) {{ $txt = '' }}; "
        f"if ($txt -notmatch '(?im)^\\s*Include:.*lucid_eq\\.txt') {{ "
        f"  $sep = if ($txt.Length -eq 0 -or $txt.EndsWith(\"`n\")) {{ '' }} else {{ \"`r`n\" }}; "
        f"  Add-Content -Path '{cfg_esc}' -Value ($sep + \"`r`n{INCLUDE_MARKER}`r`n{dir_esc}\") -Encoding UTF8 "
        f"}}"
    )
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            f"-NoProfile -WindowStyle Hidden -Command \"{ps_script}\"",
            None,
            0,
        )
        if rc > 32:
            return True, "Requested permission to link Equalizer APO. Approve the Windows prompt, then click Re-check."
        return False, "Permission prompt was cancelled."
    except Exception as exc:
        return False, f"Could not launch permission prompt: {exc}"


def unlink_from_config_txt(config_txt_path: Path) -> tuple[bool, str]:
    """Remove Nirvana Lucid Include line from config.txt safely."""
    if not config_txt_path.exists():
        return False, "config.txt not found."
    try:
        lines = config_txt_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        kept = [
            ln for ln in lines
            if not (ln.strip().lower().startswith("include:") and INCLUDE_FILENAME.lower() in ln.lower())
            and ln.strip() != INCLUDE_MARKER
        ]
        config_txt_path.write_text("".join(kept), encoding="utf-8")
        return True, "Unlinked from Equalizer APO."
    except PermissionError:
        return False, "Administrator permission required to edit config.txt."
    except OSError as exc:
        return False, f"Failed unlinking config.txt: {exc}"


def open_apo_setup_or_download(config_txt_path: Path | None = None) -> tuple[bool, str]:
    """Open Equalizer APO Configurator if installed, otherwise open the official download page."""
    cfg_exe = get_configurator_path(config_txt_path)
    if cfg_exe is not None and sys.platform == "win32":
        try:
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", str(cfg_exe), None, str(cfg_exe.parent), 1)
            if rc > 32:
                return True, "Opened Equalizer APO Configurator — tick your earbuds and restart if prompted."
            return False, "Configurator launch was cancelled."
        except Exception as exc:
            return False, f"Could not launch Configurator: {exc}"
    try:
        webbrowser.open(APO_DOWNLOAD_URL)
        return True, "Opened the official Equalizer APO download page in your browser."
    except Exception as exc:
        return False, f"Could not open browser: {exc}"
