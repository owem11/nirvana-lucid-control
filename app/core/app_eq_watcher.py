"""Per-app foreground executable watcher for opt-in Auto-EQ preset switching."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

DEFAULT_APP_EQ_RULES: list[dict[str, Any]] = [
    {"exe": "Spotify.exe", "preset": "Recommended", "preferred": True, "beast_hint": False},
    {"exe": "cs2.exe", "preset": "Footsteps / FPS", "preferred": False, "beast_hint": True},
    {"exe": "VALORANT-Win64-Shipping.exe", "preset": "Footsteps / FPS", "preferred": False, "beast_hint": True},
    {"exe": "Discord.exe", "preset": "Vocal Clarity / Podcast", "preferred": False, "beast_hint": False},
    {"exe": "chrome.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
    {"exe": "msedge.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
    {"exe": "firefox.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
]

BROWSER_EXES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"}


def get_foreground_exe_name() -> str:
    """Return foreground window executable basename (e.g. 'Spotify.exe'), or '' if unavailable."""
    if sys.platform != "win32":
        return ""
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.c_ulong(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            buf_len = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                return Path(buf.value).name
            return ""
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ""


def is_process_running(exe_name: str) -> bool:
    """Check quickly via Win32 Toolhelp32 snapshot whether an exe (e.g. Spotify.exe) is running."""
    if sys.platform != "win32" or not exe_name:
        return False
    try:
        import ctypes.wintypes

        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.wintypes.DWORD),
                ("cntUsage", ctypes.wintypes.DWORD),
                ("th32ProcessID", ctypes.wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", ctypes.wintypes.DWORD),
                ("cntThreads", ctypes.wintypes.DWORD),
                ("th32ParentProcessID", ctypes.wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        k32 = ctypes.windll.kernel32
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == -1:
            return False
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            target = exe_name.lower()
            ok = k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                if pe.szExeFile.lower() == target:
                    return True
                ok = k32.Process32NextW(snap, ctypes.byref(pe))
            return False
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return False


def match_app_eq_rule(
    exe_name: str,
    rules: list[dict[str, Any]],
    ignore_browsers_when_preferred_running: bool = True,
    preferred_app: str = "Spotify.exe",
    preferred_running: bool = False,
    fallback_mode: str = "hold",
    default_preset: str = "Flat",
) -> tuple[str | None, bool, str]:
    """Pure decision helper returning (target_preset_or_None, beast_hint, matched_exe).

    Returns target_preset=None when 'hold' mode applies or a browser is ignored.
    """
    clean = (exe_name or "").strip().lower()
    if not clean:
        return None, False, ""

    if ignore_browsers_when_preferred_running and preferred_running and clean in BROWSER_EXES:
        return None, False, ""

    for rule in rules:
        r_exe = str(rule.get("exe", "")).strip().lower()
        if r_exe and r_exe == clean:
            preset = str(rule.get("preset", "")).strip() or default_preset
            return preset, bool(rule.get("beast_hint", False)), str(rule.get("exe", exe_name))

    if fallback_mode == "restore":
        return default_preset, False, ""
    return None, False, ""


class AppEQWatcher(QObject):
    """Polls foreground window exe every ~1.2s and applies matching EQ presets."""

    preset_auto_switched = pyqtSignal(str, str, bool)  # (exe_name, preset_name, beast_hint)
    override_changed = pyqtSignal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._enabled = False
        self._rules: list[dict[str, Any]] = list(DEFAULT_APP_EQ_RULES)
        self._preferred_app = "Spotify.exe"
        self._ignore_browsers = True
        self._fallback_mode = "hold"
        self._default_preset = "Flat"
        self._manual_override = False
        self._last_exe = ""
        self._last_applied_preset = ""

        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._poll)

    def configure(
        self,
        enabled: bool,
        rules: list[dict[str, Any]],
        preferred_app: str = "Spotify.exe",
        ignore_browsers: bool = True,
        fallback_mode: str = "hold",
        default_preset: str = "Flat",
    ) -> None:
        self._enabled = bool(enabled)
        self._rules = list(rules)
        self._preferred_app = preferred_app or "Spotify.exe"
        self._ignore_browsers = bool(ignore_browsers)
        self._fallback_mode = fallback_mode
        self._default_preset = default_preset
        if self._enabled:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._manual_override = False
            self.override_changed.emit(False)

    def set_manual_override(self, active: bool) -> None:
        if self._manual_override != active:
            self._manual_override = active
            self.override_changed.emit(active)

    def resume_auto(self) -> None:
        self._manual_override = False
        self._last_exe = ""
        self.override_changed.emit(False)
        if self._enabled:
            self._poll()

    def stop(self) -> None:
        self._timer.stop()

    def _poll(self) -> None:
        if not self._enabled or self._manual_override:
            return
        exe = get_foreground_exe_name()
        if not exe or exe == self._last_exe:
            return
        self._last_exe = exe
        pref_running = is_process_running(self._preferred_app) if self._ignore_browsers else False
        preset, beast_hint, matched_exe = match_app_eq_rule(
            exe_name=exe,
            rules=self._rules,
            ignore_browsers_when_preferred_running=self._ignore_browsers,
            preferred_app=self._preferred_app,
            preferred_running=pref_running,
            fallback_mode=self._fallback_mode,
            default_preset=self._default_preset,
        )
        if preset and preset != self._last_applied_preset:
            self._last_applied_preset = preset
            self.preset_auto_switched.emit(matched_exe or exe, preset, beast_hint)
