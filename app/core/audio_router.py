"""Windows audio output endpoint detector, HFP telephony alert, and Sound Settings launcher."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

_PS_AUDIO_QUERY = r"""
$ErrorActionPreference = 'SilentlyContinue'
$eps = Get-PnpDevice -Class AudioEndpoint -Status OK | Where-Object { $_.FriendlyName }
$out = foreach ($e in $eps) {
    $isMic = ($e.InstanceId -like '*0.0.1.*') -or ($e.FriendlyName -match 'Microphone|Headset Mic|Input')
    [PSCustomObject]@{
        name = [string]$e.FriendlyName
        instance_id = [string]$e.InstanceId
        is_input = [bool]$isMic
        status = [string]$e.Status
    }
}
@($out) | ConvertTo-Json -Compress
"""


@dataclass(slots=True)
class AudioState:
    outputs: list[str]
    inputs: list[str]
    hfp_active: bool
    hfp_detail: str
    error: str = ""


def parse_audio_endpoints_json(raw_json: str, target_name: str = "") -> AudioState:
    """Parse PowerShell AudioEndpoint JSON into active outputs, inputs, and HFP flag."""
    txt = (raw_json or "").strip()
    if not txt:
        return AudioState([], [], False, "")
    try:
        parsed: Any = json.loads(txt)
    except json.JSONDecodeError:
        return AudioState([], [], False, "", "Could not parse audio endpoint JSON.")

    items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    outputs: list[str] = []
    inputs: list[str] = []
    hfp_hits: list[str] = []
    tn = target_name.lower()

    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        is_in = bool(entry.get("is_input", False))
        if is_in:
            if name not in inputs:
                inputs.append(name)
        else:
            if name not in outputs:
                outputs.append(name)
        low = name.lower()
        if tn and tn in low and ("hands-free" in low or "ag audio" in low or "headset" in low):
            hfp_hits.append(name)

    hfp_active = bool(hfp_hits)
    detail = f"Hands-Free (HFP) endpoint present: {hfp_hits[0]}" if hfp_hits else ""
    return AudioState(outputs=outputs, inputs=inputs, hfp_active=hfp_active, hfp_detail=detail)


def query_audio_state(target_name: str = "", timeout_sec: float = 8.0) -> AudioState:
    if sys.platform != "win32":
        return AudioState([], [], False, "", "Windows audio detection unavailable.")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _PS_AUDIO_QUERY],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=creation_flags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return AudioState([], [], False, "", f"Audio query failed: {exc}")
    if proc.returncode != 0 and not proc.stdout.strip():
        return AudioState([], [], False, "", "Audio endpoint scan unavailable.")
    return parse_audio_endpoints_json(proc.stdout, target_name=target_name)


def open_sound_settings() -> None:
    """Open Windows 11 Sound output switcher Settings cleanly."""
    if sys.platform == "win32":
        try:
            os.startfile("ms-settings:sound")
        except OSError:
            subprocess.Popen(
                ["control.exe", "mmsys.cpl"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )


class AudioRouterWorker(QThread):
    """Cached background audio endpoint & HFP detector."""

    audio_updated = pyqtSignal(object)  # AudioState

    def __init__(self, target_name: str = "", cache_seconds: float = 10.0, parent=None) -> None:
        super().__init__(parent)
        self._target_name = target_name
        self._cache_seconds = cache_seconds
        self._last_fetch = 0.0
        self._last_state: AudioState | None = None
        self._force = False

    def set_target_name(self, target_name: str) -> None:
        self._target_name = str(target_name or "")
        self._last_fetch = 0.0
        self._last_state = None

    def stop(self) -> None:
        self.requestInterruption()
        if self.isRunning():
            self.wait(1000)

    def request_refresh(self, force: bool = False) -> None:
        self._force = force
        if not self.isRunning():
            self.start()

    def run(self) -> None:
        now = time.monotonic()
        if not self._force and self._last_state is not None and (now - self._last_fetch) < self._cache_seconds:
            self.audio_updated.emit(self._last_state)
            return
        self._force = False
        state = query_audio_state(self._target_name)
        if not state.error:
            self._last_state = state
            self._last_fetch = time.monotonic()
        self.audio_updated.emit(state)
