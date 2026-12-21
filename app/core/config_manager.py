"""Persistent config.json and protocol_config.json managers + Windows startup helper."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from app.protocol.constants import (
    CMD_HEX_BATTERY_QUERY,
    CMD_HEX_MODE_POLL,
    CMD_HEX_PARTNER_ROUTE_QUERY,
    CMD_HEX_SPEAKTHRU_OFF,
    CMD_HEX_SPEAKTHRU_ON,
    DEFAULT_DEVICE_NAME,
    DEVICE_MAC_DEFAULT,
    RFCOMM_CHANNEL_DEFAULT,
    normalize_hex,
)

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]


def _resolve_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2]


def _resolve_data_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


BUNDLE_DIR = _resolve_bundle_dir()
BASE_DIR = _resolve_data_dir()
CONFIG_PATH = BASE_DIR / "config.json"
PROTOCOL_CONFIG_PATH = BASE_DIR / "protocol_config.json"
BUNDLED_PROTOCOL_CONFIG_PATH = BUNDLE_DIR / "protocol_config.json"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "LucidControlDesktop"

DEFAULT_CONFIG: dict[str, Any] = {
    "device_name": "",
    "mac_address": DEVICE_MAC_DEFAULT,
    "protocol_profile": "auto",     # 'auto' | 'airoha_lucid' | 'generic'
    "rfcomm_channel": RFCOMM_CHANNEL_DEFAULT,
    "finish": "black",              # 'black' (Gunmetal Black) | 'white' (Zinc White)
    "theme_mode": "dark",           # 'dark' | 'light' | 'system'
    "accent_color": "#F4F4F5",      # Clean monochrome default (auto-inverts to ink in Light mode)
    "bud_tint_hue": 0,              # -180 .. +180 degrees hue shift / tint target
    "bud_tint_strength": 0,         # 0 .. 100 % overlay blend strength
    "tray_icon_style": "ring",      # 'ring' | 'earbud' | 'mode_dot'
    "battery_layout": "three",      # 'three' | 'primary_hero'
    "primary_ear_mapping": "auto",  # 'auto' | 'primary_left' | 'primary_right'
    "active_primary_side": "left",  # persisted last confirmed physical primary side: 'left' | 'right'
    "custom_images": {
        "hero": "",
        "bud_left": "",
        "bud_right": "",
        "case": "",
    },
    "eq": {
        "enabled": False,
        "preset": "recommended",    # 'softer' | 'recommended' | 'richer'
        "intensity": 60,            # 0 .. 100 %
    },
    "graphic_eq": {
        "enabled": True,
        "preamp_db": -2.0,
        "bands_db": [2.0, 1.5, 0.0, 0.5, 2.0, 1.5],
        "custom_bands_db": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "active_preset": "Recommended",
        "custom_presets": {},
        "apo_path": "",
        "apo_auto_write": False,
        "apo_live_sync_enabled": True,
        "apo_config_txt": r"C:\Program Files\EqualizerAPO\config\config.txt",
    },
    "auto_eq": {
        "enabled": False,
        "preferred_app": "Spotify.exe",
        "ignore_browsers_when_preferred_running": True,
        "fallback_mode": "hold",    # 'hold' | 'restore'
        "default_preset": "Recommended",
        "rules": [
            {"exe": "Spotify.exe", "preset": "Recommended", "preferred": True, "beast_hint": False},
            {"exe": "cs2.exe", "preset": "Footsteps / FPS", "preferred": False, "beast_hint": True},
            {"exe": "VALORANT-Win64-Shipping.exe", "preset": "Footsteps / FPS", "preferred": False, "beast_hint": True},
            {"exe": "Discord.exe", "preset": "Vocal Clarity / Podcast", "preferred": False, "beast_hint": False},
            {"exe": "chrome.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
            {"exe": "msedge.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
            {"exe": "firefox.exe", "preset": "Pop", "preferred": False, "beast_hint": False},
        ],
    },
    "hotkeys": {
        "flyout_overlay": {"label": "Pop Flyout Overlay to Front", "combo": "Ctrl+Alt+L", "enabled": True},
        "toggle_speakthru": {"label": "Toggle SpeakThru", "combo": "Ctrl+Alt+S", "enabled": True},
        "toggle_main_window": {"label": "Show / Hide Main App", "combo": "Ctrl+Alt+N", "enabled": True},
        "lock_notch_on_top": {"label": "Lock Notch on Top", "combo": "Ctrl+Alt+K", "enabled": True},
    },
    "flyout_stay_on_top_until_dismissed": False,
    "dynamic_island": {
        "enabled": True,
        "auto_hide_idle": True,
        "notch_style": "glass",
        "locked_on_top": False,
    },
    "notch_appearance": {
        "style_version": 4,
        "backdrop_style": "glass",       # 'solid' | 'transparent' | 'translucent' | 'tint' | 'glass'
        "solid_bg": "#18181F",
        "tint_bg": "#24242E",
        "translucent_bg": "#24242E",
        "opacity": 82,                   # % for Tint mode
        "glass_frost": 70,               # % Frost / Intensity for Apple Glass mode
        "text_mode": "auto",             # 'auto' | 'light' | 'dark'
        "subtle_border": True,
    },
    "fastpair_filter_address": "",
    "fastpair_case_cache": {
        "percent": None,
        "charging": False,
        "timestamp": 0.0,
        "source_addr": "",
        "left": None,
        "right": None,
    },
    "bt_devices_connected_only": False,
    "phone_ble_battery_enabled": False,
    "phone_adb_battery_enabled": False,
    "demo_mode": False,
    "show_developer_tools": False,
    "launch_on_startup": False,
    "always_on_top": False,
    "flyout_pinned": False,
    "flyout_opacity": 96,           # 65 .. 100 %
    "flyout_offset_x": 0,
    "flyout_offset_y": 8,
    "minimize_to_tray_on_close": True,
}

DEFAULT_PROTOCOL_CONFIG: dict[str, Any] = {
    "_notes": {
        "capture_analysis": (
            "Analyzed boat_ch3.txt (AB1562EU, 990 lines, HCI/RFCOMM Ch.3). "
            "DISCOVERY: Partner earbud battery IS retrievable via read-only relay "
            "0x0D00 (get partner route, e.g. 05 26) + 0x0D01 (relay 055A0300D60C00). "
            "Capture showed Agent=36% (0x24) and Partner=53% (0x35). "
            "No Case battery opcode exists in boat_ch3.txt. "
            "No Sound Personalisation preset (Softer/Recommended/Richer) or Intensity (0-100%) "
            "SET opcodes were present in boat_ch3.txt. Candidate toggle 0x0100 (055A040000010100/01, "
            "emitting 0x0024 notif) and 0x0101 property reads (0x02 returned 0x64=100) are documented "
            "below as unverified slots and are NOT sent automatically."
        ),
        "how_to_add_hex": (
            "Fill any empty hex slot (e.g. modes.anc_set, eq.preset_softer) with a raw Airoha RACE "
            "hex command (spaces optional). Use '{intensity}' inside eq.intensity_set_template if a "
            "1-byte hex percentage command is discovered later (e.g. '055A0400XXXX{intensity}')."
        ),
        "forbidden": (
            "Do NOT put 0x0900 commands into any automatic slot. 0x0900 is a stub/echo handler "
            "that previously left 0x2003 unresponsive until earbuds were power-cycled in the case."
        ),
    },
    "verified": {
        "speakthru_on": CMD_HEX_SPEAKTHRU_ON,
        "speakthru_off": CMD_HEX_SPEAKTHRU_OFF,
        "battery_query": CMD_HEX_BATTERY_QUERY,
        "mode_poll_get": CMD_HEX_MODE_POLL,
        "partner_route_query": CMD_HEX_PARTNER_ROUTE_QUERY,
    },
    "options": {
        "poll_mode_on_connect": True,
        "partner_battery_relay_enabled": True,
        "battery_poll_interval_seconds": 60,
    },
    "modes": {
        "normal_set": "",
        "anc_set": "",
        "ambient_set": "",
        "beast_on": "",
        "beast_off": "",
    },
    "eq": {
        "enabled_on": "",
        "enabled_off": "",
        "preset_softer": "",
        "preset_recommended": "",
        "preset_richer": "",
        "intensity_set_template": "",
    },
    "unverified_candidates_from_capture": {
        "toggle_0100_off": "055A040000010100",
        "toggle_0100_on": "055A040000010101",
        "prop_0101_read_02_returned_100": "055A0300010102",
        "feature_0320_sub00_off": "055A040020030000",
        "feature_0320_sub00_on": "055A040020030001",
        "feature_0320_sub01_off": "055A040020030100",
        "feature_0320_sub01_on": "055A040020030101",
        "feature_0320_sub06_off": "055A040020030600",
        "feature_0320_sub06_on": "055A040020030601",
    },
}


def _deep_merge(defaults: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for key, val in defaults.items():
        if key in override:
            if isinstance(val, dict) and isinstance(override[key], dict):
                merged[key] = _deep_merge(val, override[key])
            else:
                merged[key] = override[key]
        else:
            merged[key] = val.copy() if isinstance(val, dict) else val
    for key, val in override.items():
        if key not in merged:
            merged[key] = val
    return merged


def migrate_notch_appearance(cfg: dict[str, Any]) -> bool:
    """Migrate legacy Phase 2/3 notch backdrop names into the 5-mode Phase 4 schema cleanly."""
    na = cfg.setdefault("notch_appearance", {})
    isl = cfg.setdefault("dynamic_island", {})
    changed = False

    if not na.get("tint_bg") and na.get("translucent_bg"):
        na["tint_bg"] = str(na["translucent_bg"])
        changed = True

    ver = int(na.get("style_version", 1) or 1)
    raw_style = str(na.get("backdrop_style", isl.get("notch_style", "glass"))).lower().strip()
    valid_styles = ("solid", "transparent", "translucent", "tint", "glass")

    if ver < 4:
        if raw_style == "translucent":
            raw_style = "tint"
        elif raw_style == "frosted":
            raw_style = "glass"
        elif raw_style not in valid_styles:
            raw_style = "glass"
        na["backdrop_style"] = raw_style
        na["style_version"] = 4
        isl["notch_style"] = raw_style
        changed = True
    elif raw_style == "frosted":
        na["backdrop_style"] = "glass"
        isl["notch_style"] = "glass"
        changed = True
    elif raw_style not in valid_styles:
        na["backdrop_style"] = "glass"
        isl["notch_style"] = "glass"
        changed = True

    return changed


class ConfigManager:
    """Loads, validates, and persists user preferences and protocol slot config."""

    def __init__(
        self,
        config_path: Path = CONFIG_PATH,
        protocol_path: Path = PROTOCOL_CONFIG_PATH,
    ) -> None:
        self.config_path = config_path
        self.protocol_path = protocol_path
        self.config: dict[str, Any] = {}
        self.protocol: dict[str, Any] = {}
        self.load_all()

    def load_all(self) -> None:
        self.config = self._load_json(self.config_path, DEFAULT_CONFIG)
        hks = self.config.get("hotkeys")
        if isinstance(hks, dict) and "battery_popup" in hks:
            hks.pop("battery_popup", None)
        migrate_notch_appearance(self.config)
        protocol_defaults = DEFAULT_PROTOCOL_CONFIG
        if (
            not self.protocol_path.exists()
            and BUNDLED_PROTOCOL_CONFIG_PATH != self.protocol_path
            and BUNDLED_PROTOCOL_CONFIG_PATH.exists()
        ):
            try:
                bundled = json.loads(BUNDLED_PROTOCOL_CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(bundled, dict):
                    protocol_defaults = _deep_merge(DEFAULT_PROTOCOL_CONFIG, bundled)
            except (OSError, json.JSONDecodeError):
                pass
        self.protocol = self._load_json(self.protocol_path, protocol_defaults)
        self.save_config()
        self.save_protocol()

    def _load_json(self, path: Path, defaults: dict[str, Any]) -> dict[str, Any]:
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return _deep_merge(defaults, loaded)
            except (OSError, json.JSONDecodeError):
                pass
        return _deep_merge(defaults, {})

    def save_config(self) -> None:
        self.config_path.write_text(
            json.dumps(self.config, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def save_protocol(self) -> None:
        self.protocol_path.write_text(
            json.dumps(self.protocol, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any, save: bool = True) -> None:
        self.config[key] = value
        if save:
            self.save_config()

    def get_eq(self) -> dict[str, Any]:
        eq = self.config.setdefault("eq", {})
        return eq

    def set_eq(self, key: str, value: Any, save: bool = True) -> None:
        eq = self.config.setdefault("eq", {})
        eq[key] = value
        if save:
            self.save_config()

    def get_mode_setter_hex(self, mode_key: str) -> str:
        """Return configured setter hex for a mode key, or '' if unconfigured."""
        if mode_key == "speakthru":
            return normalize_hex(
                self.protocol.get("verified", {}).get("speakthru_on", CMD_HEX_SPEAKTHRU_ON)
            )
        return normalize_hex(self.protocol.get("modes", {}).get(f"{mode_key}_set", ""))

    def has_any_eq_hex(self) -> bool:
        eq_slots = self.protocol.get("eq", {})
        return any(bool(normalize_hex(str(v))) for v in eq_slots.values())

    def get_eq_hex(self, slot: str, intensity: int | None = None) -> str:
        eq_slots = self.protocol.get("eq", {})
        raw = str(eq_slots.get(slot, "")).strip()
        if not raw:
            return ""
        if slot == "intensity_set_template" and intensity is not None:
            clamped = max(0, min(100, int(intensity)))
            raw = raw.replace("{intensity}", f"{clamped:02X}")
        return normalize_hex(raw)

    def reload_protocol(self) -> None:
        self.protocol = self._load_json(self.protocol_path, DEFAULT_PROTOCOL_CONFIG)


def get_startup_command() -> str:
    """Build the command string registered under HKCU Run for Windows startup."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    python_exe = Path(sys.executable)
    pythonw_exe = python_exe.with_name("pythonw.exe")
    runner = pythonw_exe if pythonw_exe.exists() else python_exe
    main_py = BASE_DIR / "main.py"
    return f'"{runner}" "{main_py}" --minimized'


def is_startup_enabled() -> bool:
    if winreg is None or sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> tuple[bool, str]:
    """Enable or disable HKCU Run startup entry cleanly."""
    if winreg is None or sys.platform != "win32":
        return False, "Windows registry unavailable on this platform."
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                cmd = get_startup_command()
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
                return True, "Added to Windows startup (HKCU Run)."
            try:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "Removed from Windows startup."
    except OSError as exc:
        return False, f"Could not update Windows startup entry: {exc}"
