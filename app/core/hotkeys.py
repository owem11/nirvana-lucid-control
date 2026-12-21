"""Native Win32 global hotkeys (RegisterHotKey) and topmost overlay helper for Windows 11."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
from dataclasses import dataclass

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_SHOWWINDOW = 0x0040
SW_RESTORE = 9

DEFAULT_HOTKEYS: dict[str, dict[str, object]] = {
    "flyout_overlay": {"label": "Pop Flyout Overlay to Front", "combo": "Ctrl+Alt+L", "enabled": True},
    "toggle_speakthru": {"label": "Toggle SpeakThru", "combo": "Ctrl+Alt+S", "enabled": True},
    "toggle_main_window": {"label": "Show / Hide Main App", "combo": "Ctrl+Alt+N", "enabled": True},
    "lock_notch_on_top": {"label": "Lock Notch on Top", "combo": "Ctrl+Alt+K", "enabled": True},
}

_SPECIAL_VK: dict[str, int] = {
    "SPACE": 0x20,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PGDN": 0x22,
    "INS": 0x2D,
    "DEL": 0x2E,
    "BACKSPACE": 0x08,
    "MINUS": 0xBD,
    "EQUALS": 0xBB,
    "PLUS": 0xBB,
    "COMMA": 0xBC,
    "PERIOD": 0xBE,
    "SLASH": 0xBF,
    "SEMICOLON": 0xBA,
    "QUOTE": 0xDE,
    "LBRACKET": 0xDB,
    "RBRACKET": 0xDD,
    "BACKSLASH": 0xDC,
    "GRAVE": 0xC0,
}


def parse_hotkey_combo(combo: str) -> tuple[int, int] | None:
    """Parse 'Ctrl+Alt+L' into (win32_modifiers, virtual_key) or None if invalid."""
    if not combo or not combo.strip():
        return None
    parts = [p.strip().upper() for p in combo.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    vk: int | None = None
    for part in parts:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        elif part in ("WIN", "META", "SUPER"):
            mods |= MOD_WIN
        elif len(part) == 1 and ("A" <= part <= "Z" or "0" <= part <= "9"):
            vk = ord(part)
        elif part.startswith("F") and part[1:].isdigit():
            fn = int(part[1:])
            if 1 <= fn <= 24:
                vk = 0x70 + (fn - 1)
        elif part in _SPECIAL_VK:
            vk = _SPECIAL_VK[part]
        else:
            return None
    if vk is None:
        return None
    return mods, vk


def format_hotkey_from_qt(modifiers: int, key: int) -> str:
    """Convert Qt key press modifiers + key code into 'Ctrl+Alt+L' style string."""
    from PyQt6.QtCore import Qt

    parts: list[str] = []
    if modifiers & Qt.KeyboardModifier.ControlModifier.value:
        parts.append("Ctrl")
    if modifiers & Qt.KeyboardModifier.AltModifier.value:
        parts.append("Alt")
    if modifiers & Qt.KeyboardModifier.ShiftModifier.value:
        parts.append("Shift")
    if modifiers & Qt.KeyboardModifier.MetaModifier.value:
        parts.append("Win")

    if Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value:
        parts.append(chr(key))
    elif Qt.Key.Key_0.value <= key <= Qt.Key.Key_9.value:
        parts.append(chr(key))
    elif Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F24.value:
        parts.append(f"F{key - Qt.Key.Key_F1.value + 1}")
    elif key == Qt.Key.Key_Space.value:
        parts.append("Space")
    elif key == Qt.Key.Key_Up.value:
        parts.append("Up")
    elif key == Qt.Key.Key_Down.value:
        parts.append("Down")
    elif key == Qt.Key.Key_Left.value:
        parts.append("Left")
    elif key == Qt.Key.Key_Right.value:
        parts.append("Right")
    else:
        return ""
    # Require at least one modifier for global hotkeys
    if len(parts) < 2:
        return ""
    return "+".join(parts)


ERROR_ACCESS_DENIED = 5
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_U32 = None
_K32 = None


def _win32_apis():
    """Return lazily initialized 64-bit-safe user32/kernel32 handles with use_last_error=True."""
    global _U32, _K32
    if _U32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        u32.RegisterHotKey.restype = ctypes.wintypes.BOOL
        u32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.UnregisterHotKey.restype = ctypes.wintypes.BOOL
        u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.ShowWindow.restype = ctypes.wintypes.BOOL
        u32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        u32.SetWindowPos.restype = ctypes.wintypes.BOOL
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = ctypes.c_void_p
        u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
        u32.AttachThreadInput.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
        u32.AttachThreadInput.restype = ctypes.wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        u32.SetForegroundWindow.restype = ctypes.wintypes.BOOL
        u32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        u32.BringWindowToTop.restype = ctypes.wintypes.BOOL
        _U32 = u32
    if _K32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = ctypes.wintypes.DWORD
        _K32 = k32
    return _U32, _K32


def bring_window_topmost(hwnd: int) -> bool:
    """Force a window cleanly above borderless fullscreen / topmost apps on Windows 11."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        u32, k32 = _win32_apis()
        hwnd_ptr = ctypes.c_void_p(int(hwnd))
        u32.ShowWindow(hwnd_ptr, SW_RESTORE)
        u32.SetWindowPos(
            hwnd_ptr,
            ctypes.c_void_p(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )
        # Safe foreground activation fallback (AttachThreadInput trick if needed)
        cur_fg = u32.GetForegroundWindow()
        if cur_fg and cur_fg != int(hwnd):
            fg_tid = u32.GetWindowThreadProcessId(ctypes.c_void_p(cur_fg), None)
            my_tid = k32.GetCurrentThreadId()
            if fg_tid != my_tid:
                u32.AttachThreadInput(fg_tid, my_tid, True)
                u32.SetForegroundWindow(hwnd_ptr)
                u32.BringWindowToTop(hwnd_ptr)
                u32.AttachThreadInput(fg_tid, my_tid, False)
            else:
                u32.SetForegroundWindow(hwnd_ptr)
        else:
            u32.SetForegroundWindow(hwnd_ptr)
        return True
    except Exception:
        return False


class _WinHotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey_id) -> None:
        super().__init__()
        self._cb = on_hotkey_id

    def nativeEventFilter(self, eventType, message):
        if sys.platform == "win32" and eventType == b"windows_generic_MSG" and message:
            try:
                msg = ctypes.wintypes.MSG.from_address(message.__int__())
                if msg.message == WM_HOTKEY:
                    self._cb(int(msg.wParam))
                    return True, 0
            except Exception:
                pass
        return False, 0


@dataclass(slots=True)
class HotkeyStatus:
    action_id: str
    combo: str
    enabled: bool
    registered: bool
    error: str = ""


class GlobalHotkeyManager(QObject):
    """Registers and dispatches Win32 global hotkeys with conflict detection and clean teardown."""

    hotkey_triggered = pyqtSignal(str)  # action_id

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._id_to_action: dict[int, str] = {}
        self._registered_ids: list[int] = []
        self._next_id = 0x5100
        self._filter = _WinHotkeyEventFilter(self._dispatch_id)
        self._installed = False

    def _ensure_filter(self) -> None:
        if not self._installed:
            app = QApplication.instance()
            if app is not None:
                app.installNativeEventFilter(self._filter)
                self._installed = True

    def _dispatch_id(self, hk_id: int) -> None:
        action = self._id_to_action.get(hk_id)
        if action:
            self.hotkey_triggered.emit(action)

    def apply_bindings(self, bindings: dict[str, dict[str, object]]) -> dict[str, HotkeyStatus]:
        """Unregister previous hotkeys and register valid active actions safely (skipping removed legacy IDs)."""
        self.unregister_all()
        filtered = {k: v for k, v in bindings.items() if k in DEFAULT_HOTKEYS}
        bindings = filtered
        statuses: dict[str, HotkeyStatus] = {}
        seen_combos: dict[str, str] = {}

        if sys.platform != "win32":
            for aid, cfg in bindings.items():
                statuses[aid] = HotkeyStatus(
                    aid, str(cfg.get("combo", "")), bool(cfg.get("enabled", False)), False, "Win32 only"
                )
            return statuses

        self._ensure_filter()
        u32, _ = _win32_apis()

        for aid, cfg in bindings.items():
            combo = str(cfg.get("combo", "")).strip()
            enabled = bool(cfg.get("enabled", True))
            if not enabled:
                statuses[aid] = HotkeyStatus(aid, combo, False, False, "")
                continue

            parsed = parse_hotkey_combo(combo)
            if parsed is None:
                statuses[aid] = HotkeyStatus(aid, combo, True, False, f"Invalid combo '{combo}'")
                continue

            norm_combo = combo.upper().replace(" ", "")
            if norm_combo in seen_combos:
                statuses[aid] = HotkeyStatus(
                    aid, combo, True, False, f"Duplicate of '{seen_combos[norm_combo]}'"
                )
                continue

            mods, vk = parsed
            hk_id = self._next_id
            self._next_id += 1
            ctypes.set_last_error(0)
            ok = bool(u32.RegisterHotKey(None, hk_id, mods, vk))
            if ok:
                self._id_to_action[hk_id] = aid
                self._registered_ids.append(hk_id)
                seen_combos[norm_combo] = aid
                statuses[aid] = HotkeyStatus(aid, combo, True, True, "")
            else:
                err = ctypes.get_last_error()
                if err == ERROR_HOTKEY_ALREADY_REGISTERED:
                    err_msg = f"Conflict: '{combo}' is already registered by Windows or another app"
                elif err == ERROR_ACCESS_DENIED:
                    err_msg = f"Blocked by Windows permissions or sandbox (WinError {err})"
                else:
                    err_msg = f"RegisterHotKey failed for '{combo}' (WinError {err})"
                statuses[aid] = HotkeyStatus(aid, combo, True, False, err_msg)
        return statuses

    def unregister_all(self) -> None:
        if sys.platform == "win32":
            u32, _ = _win32_apis()
            for hk_id in self._registered_ids:
                try:
                    u32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
        self._registered_ids.clear()
        self._id_to_action.clear()

    def shutdown(self) -> None:
        self.unregister_all()
        if self._installed:
            app = QApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._filter)
            self._installed = False
