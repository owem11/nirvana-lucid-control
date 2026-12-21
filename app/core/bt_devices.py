"""Non-blocking Windows 11 Bluetooth device enumerator + tiered Phone battery reader.

Why Android phone battery appears in 10% increments over Windows Bluetooth:
- Standard Windows Bluetooth HFP (AT+IPHONEACCEV / PnP {104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2)
  quantizes Android phone battery levels into 10% steps (e.g., 10, 20, 30, 40...).
- Never let Windows PnP battery overwrite Nirvana Lucid's exact 1% Airoha RACE (0x0CD6 / 0x0D01)
  or Fast Pair (0xFE2C) readings.

Tiered exact-percentage reader for connected phones (opt-in, graceful fallback):
  Tier 1: BLE Battery Service (0x180F / 0x2A19) via bleak -> tagged 'BLE'
  Tier 2: Optional ADB polling (`adb shell dumpsys battery`) -> tagged 'ADB'
  Tier 3: Honest HFP/PnP fallback -> tagged 'HFP' (labeled '~10% step')
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

LUCID_MAC_COMPACT = ""
BLE_BATTERY_CHAR_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

_PS_QUERY = r"""
$ErrorActionPreference = 'SilentlyContinue'
$devs = Get-PnpDevice | Where-Object {
    ($_.InstanceId -like 'BTHENUM\DEV_*' -or $_.InstanceId -like 'BTHLE\DEV_*') -and $_.FriendlyName
}
$allBt = Get-PnpDevice | Where-Object {
    $_.InstanceId -like 'BTHENUM\*' -or $_.InstanceId -like 'BTHLE\*'
}
$out = foreach ($d in $devs) {
    $id = $d.InstanceId
    $mac = ''
    if ($id -match 'DEV_([0-9A-Fa-f]{12})') { $mac = $matches[1].ToUpper() }
    $connProp = Get-PnpDeviceProperty -InstanceId $id -KeyName '{83DA6326-97A6-4088-9453-A1923F573B29} 15' -ErrorAction SilentlyContinue
    $isConn = if ($connProp -and $null -ne $connProp.Data) { [bool]$connProp.Data } else { $false }
    $batt = $null
    $bProp = Get-PnpDeviceProperty -InstanceId $id -KeyName '{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2' -ErrorAction SilentlyContinue
    if ($bProp -and $null -ne $bProp.Data) { $batt = [int]$bProp.Data }
    if ($null -eq $batt -and $mac) {
        $sibs = $allBt | Where-Object { $_.InstanceId -like "*$mac*" -and $_.InstanceId -ne $id }
        foreach ($s in $sibs) {
            $sb = Get-PnpDeviceProperty -InstanceId $s.InstanceId -KeyName '{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2' -ErrorAction SilentlyContinue
            if ($sb -and $null -ne $sb.Data) { $batt = [int]$sb.Data; break }
        }
    }
    $cls = if ($d.Class) { [string]$d.Class } else { 'Bluetooth' }
    $svcNames = @()
    if ($mac) {
        $svcNames = ($allBt | Where-Object { $_.InstanceId -like "*$mac*" } | ForEach-Object { $_.FriendlyName }) -join ' '
    }
    [PSCustomObject]@{
        name = [string]$d.FriendlyName
        mac = $mac
        instance_id = [string]$id
        connected = $isConn
        battery = $batt
        pnp_class = $cls
        services = $svcNames
        is_ble = ($id -like 'BTHLE\*')
    }
}
@($out) | ConvertTo-Json -Compress
"""


@dataclass(slots=True)
class BluetoothDeviceInfo:
    name: str
    mac: str
    formatted_mac: str
    category: str              # 'Audio' | 'Phone' | 'Input' | 'Controller' | 'Other'
    connected: bool
    battery: int | None
    is_ble: bool
    is_lucid: bool
    instance_id: str
    battery_source: str = ""   # 'BLE' | 'ADB' | 'HFP' | 'PnP' | ''
    battery_charging: bool = False


def _format_mac(compact: str) -> str:
    clean = re.sub(r"[^0-9A-Fa-f]", "", compact).upper()
    if len(clean) == 12:
        return ":".join(clean[i : i + 2] for i in range(0, 12, 2))
    return compact or "Unknown"


def _infer_category(name: str, services: str, pnp_class: str) -> str:
    blob = f"{name} {services} {pnp_class}".lower()
    if any(k in blob for k in ("pixel", "iphone", "phonebook", "sim access", "audio gateway")):
        return "Phone"
    if any(k in blob for k in ("headset", "headphone", "earbud", "buds", "airpod", "speaker", "audio", "hands-free", "avrcp", "nirvana", "sony wh", "bose")):
        return "Audio"
    if any(k in blob for k in ("keyboard", "mouse", "trackpad", "hid", "pen", "stylus")):
        return "Input"
    if any(k in blob for k in ("controller", "gamepad", "xbox", "dualsense", "joy-con")):
        return "Controller"
    return "Other"


def parse_ble_battery_level(data: bytes | bytearray | None) -> int | None:
    """Parse standard GATT Battery Level characteristic (0x2A19) single uint8 byte."""
    if not data:
        return None
    val = int(data[0])
    if 0 <= val <= 100:
        return val
    return None


def parse_adb_battery_output(text: str) -> tuple[int | None, bool]:
    """Parse `adb shell dumpsys battery` stdout into (exact_level_0_100, is_charging)."""
    if not text:
        return None, False
    level: int | None = None
    scale = 100
    charging = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip().lower()
        if k == "level":
            try:
                level = int(v)
            except ValueError:
                pass
        elif k == "scale":
            try:
                parsed_scale = int(v)
                if parsed_scale > 0:
                    scale = parsed_scale
            except ValueError:
                pass
        elif k in ("ac powered", "usb powered", "wireless powered", "dock powered") and v == "true":
            charging = True
        elif k == "status" and v in ("2", "5"):  # 2=Charging, 5=Full (plugged)
            charging = True if v == "2" else charging
    if level is None:
        return None, False
    pct = max(0, min(100, int(round((level / scale) * 100.0))))
    return pct, charging


def query_adb_phone_battery(timeout_sec: float = 4.0) -> tuple[int | None, bool, str]:
    """Optionally query an authorized Android device over ADB (hidden window, graceful fallback)."""
    adb_path = shutil.which("adb")
    if not adb_path:
        return None, False, "ADB not found on PATH"
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [adb_path, "shell", "dumpsys", "battery"],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=creation_flags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, False, f"ADB poll failed: {exc}"
    if proc.returncode != 0:
        err = (proc.stderr or "").strip().splitlines()
        return None, False, err[0] if err else "No authorized ADB device"
    pct, charging = parse_adb_battery_output(proc.stdout)
    if pct is None:
        return None, False, "Could not parse ADB battery level"
    return pct, charging, ""


def query_ble_battery_level(formatted_mac: str, timeout_sec: float = 4.0) -> int | None:
    """Best-effort BLE GATT Battery Service (0x180F / 0x2A19) read via bleak."""
    if not formatted_mac or formatted_mac == "Unknown":
        return None

    async def _read() -> int | None:
        from bleak import BleakClient

        async with BleakClient(formatted_mac, timeout=timeout_sec) as client:
            raw = await client.read_gatt_char(BLE_BATTERY_CHAR_UUID)
            return parse_ble_battery_level(raw)

    try:
        return asyncio.run(_read())
    except Exception:
        return None


def parse_pnp_devices_json(raw_json: str, lucid_mac: str = LUCID_MAC_COMPACT) -> list[BluetoothDeviceInfo]:
    """Parse PowerShell JSON payload into sorted BluetoothDeviceInfo objects."""
    txt = (raw_json or "").strip()
    if not txt:
        return []
    try:
        parsed: Any = json.loads(txt)
    except json.JSONDecodeError:
        return []

    items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    lucid_clean = re.sub(r"[^0-9A-Fa-f]", "", lucid_mac).upper()
    devices: list[BluetoothDeviceInfo] = []
    seen_macs: set[str] = set()

    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        mac = re.sub(r"[^0-9A-Fa-f]", "", str(entry.get("mac") or "")).upper()
        dedup_key = mac or f"{name}:{entry.get('instance_id', '')}"
        if dedup_key in seen_macs:
            continue
        seen_macs.add(dedup_key)

        cat = _infer_category(
            name,
            str(entry.get("services") or ""),
            str(entry.get("pnp_class") or ""),
        )
        is_lucid = (bool(lucid_clean) and mac == lucid_clean) or ("nirvana lucid" in name.lower())

        batt_raw = entry.get("battery")
        battery: int | None = None
        source = ""
        if isinstance(batt_raw, (int, float)) and 0 <= int(batt_raw) <= 100:
            battery = int(batt_raw)
            source = "HFP" if (cat == "Phone" and not bool(entry.get("is_ble", False))) else "PnP"

        devices.append(
            BluetoothDeviceInfo(
                name=name,
                mac=mac,
                formatted_mac=_format_mac(mac),
                category=cat,
                connected=bool(entry.get("connected", False)),
                battery=battery,
                is_ble=bool(entry.get("is_ble", False)),
                is_lucid=is_lucid,
                instance_id=str(entry.get("instance_id") or ""),
                battery_source=source,
            )
        )

    devices.sort(key=lambda d: (not d.is_lucid, not d.connected, d.name.lower()))
    return devices


def query_windows_bt_devices(lucid_mac: str = LUCID_MAC_COMPACT, timeout_sec: float = 12.0) -> tuple[list[BluetoothDeviceInfo], str]:
    """Run hidden PowerShell PnP query and return (devices, error_message)."""
    if sys.platform != "win32":
        return [], "Windows Bluetooth enumeration unavailable on this platform."
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _PS_QUERY],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=creation_flags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"Bluetooth device scan timed out or failed: {exc}"

    if proc.returncode != 0 and not proc.stdout.strip():
        err = (proc.stderr or "").strip().splitlines()
        return [], err[0] if err else "Bluetooth device scan failed."
    if "CimException" in (proc.stderr or "") and not proc.stdout.strip():
        return [], "Windows CIM/PnP access unavailable in current context."

    return parse_pnp_devices_json(proc.stdout, lucid_mac=lucid_mac), ""


class BluetoothDevicesWorker(QThread):
    """Background cached refresher for Windows Bluetooth devices + opt-in exact Phone battery."""

    devices_updated = pyqtSignal(list, str)  # (list[BluetoothDeviceInfo], error_msg)

    def __init__(self, lucid_mac: str = LUCID_MAC_COMPACT, cache_seconds: float = 12.0, parent=None) -> None:
        super().__init__(parent)
        self._lucid_mac = lucid_mac
        self._cache_seconds = cache_seconds
        self._last_fetch = 0.0
        self._last_result: list[BluetoothDeviceInfo] = []
        self._force = False
        self._ble_phone_enabled = False
        self._adb_phone_enabled = False
        self._last_adb_fetch = 0.0
        self._last_adb_result: tuple[int | None, bool] = (None, False)

    def set_lucid_mac(self, mac: str) -> None:
        self._lucid_mac = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
        self._last_fetch = 0.0

    def stop(self) -> None:
        self.requestInterruption()
        if self.isRunning():
            self.wait(1000)

    def set_phone_battery_options(self, ble_enabled: bool, adb_enabled: bool) -> None:
        self._ble_phone_enabled = bool(ble_enabled)
        self._adb_phone_enabled = bool(adb_enabled)

    def request_refresh(self, force: bool = False) -> None:
        self._force = force
        if not self.isRunning():
            self.start()

    def run(self) -> None:
        now = time.monotonic()
        if not self._force and self._last_result and (now - self._last_fetch) < self._cache_seconds:
            self.devices_updated.emit(self._last_result, "")
            return
        self._force = False
        devs, err = query_windows_bt_devices(lucid_mac=self._lucid_mac)

        # Tiered exact battery upgrade strictly for Phone devices (never overrides Nirvana Lucid!)
        if not err and devs:
            adb_pct: int | None = None
            adb_chg = False
            if self._adb_phone_enabled:
                if (now - self._last_adb_fetch) >= 30.0 or self._last_adb_result[0] is None:
                    p, c, adb_err = query_adb_phone_battery()
                    self._last_adb_fetch = time.monotonic()
                    self._last_adb_result = (p, c) if not adb_err else (None, False)
                adb_pct, adb_chg = self._last_adb_result

            for d in devs:
                if d.is_lucid or d.category != "Phone":
                    continue
                if self._adb_phone_enabled and adb_pct is not None:
                    d.battery = adb_pct
                    d.battery_charging = adb_chg
                    d.battery_source = "ADB"
                elif self._ble_phone_enabled and d.connected:
                    ble_pct = query_ble_battery_level(d.formatted_mac)
                    if ble_pct is not None:
                        d.battery = ble_pct
                        d.battery_source = "BLE"

        if not err:
            self._last_result = devs
            self._last_fetch = time.monotonic()
        self.devices_updated.emit(devs, err)
