"""Passive Google Fast Pair BLE (0xFE2C) advertisement watcher for Case battery telemetry.

Runs bleak BleakScanner inside a dedicated daemon thread with its own asyncio event loop
so it never blocks the PyQt6 UI thread or interferes with RFCOMM Channel 3.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

FASTPAIR_SERVICE_UUID = "0000fe2c-0000-1000-8000-00805f9b34fb"
FASTPAIR_BATT_SHOW_TYPE = 0b0011  # 0x3: show battery UI notification
FASTPAIR_BATT_HIDE_TYPE = 0b0100  # 0x4: hide battery UI notification


@dataclass(slots=True)
class FastPairBatteryReading:
    """Decoded Google Fast Pair Account Data battery extension block."""

    left_pct: int | None
    left_charging: bool
    right_pct: int | None
    right_charging: bool
    case_pct: int | None
    case_charging: bool
    show_ui: bool
    raw_hex: str
    address: str = ""
    rssi: int | None = None
    timestamp: float = 0.0


def _decode_battery_byte(b: int) -> tuple[int | None, bool]:
    """Decode one Fast Pair battery byte formatted as 0bSVVVVVVV.

    S = bit 7 (1 = charging, 0 = not charging)
    V = bits 0..6 (0..100 = percent, 127 = unknown / unavailable)
    """
    charging = bool((b >> 7) & 0x01)
    value = b & 0x7F
    if value == 127 or value > 100:
        return None, charging
    return value, charging


def parse_fastpair_service_data(
    service_data: bytes,
    address: str = "",
    rssi: int | None = None,
    timestamp: float | None = None,
) -> FastPairBatteryReading | None:
    """Parse Account Data (Not Discoverable) 0xFE2C payload for the 3-byte battery block.

    Google Fast Pair Account Data format:
    - Byte 0: flags/version = 0x00 (high nibble 0b0000) for standard Account Data filter
    - Byte 1: len_type (high nibble L = account key filter length, low nibble T = 0b0000/0b0010)
    - Next L bytes: account key filter
    - Salt field: len_type (L=1, T=0b0001) + 1 byte salt (typically, though L can vary)
    - Optional extension blocks (each starts with byte `0bLLLLTTTT`):
      - Battery block: L == 3 and T in (0b0011 show, 0b0100 hide), followed by 3 bytes (Left, Right, Case)
    """
    if not service_data or len(service_data) < 4:
        return None

    ts = time.time() if timestamp is None else timestamp

    # Direct raw battery-block check (useful for unit tests or trimmed payloads):
    # First byte 0x33 (show) or 0x34 (hide) with exactly 4 bytes.
    if len(service_data) == 4 and service_data[0] in (
        (3 << 4) | FASTPAIR_BATT_SHOW_TYPE,
        (3 << 4) | FASTPAIR_BATT_HIDE_TYPE,
    ):
        return _build_reading(service_data, 0, address, rssi, ts)

    # Walk structured Account Data TLV fields starting after byte 0 (version/flags)
    # Fast Pair spec: byte 0 = 0x00 (sometimes contains reserved/RFU bits, low nibble 0x00)
    idx = 1 if (service_data[0] & 0x0F) == 0 else 0
    # Verify structured walk first
    found_idx: int | None = None
    walk = idx
    while walk < len(service_data):
        hdr = service_data[walk]
        length = (hdr >> 4) & 0x0F
        ftype = hdr & 0x0F
        if length == 0 and ftype == 0:
            walk += 1
            continue
        if length == 3 and ftype in (FASTPAIR_BATT_SHOW_TYPE, FASTPAIR_BATT_HIDE_TYPE):
            if walk + 4 <= len(service_data):
                found_idx = walk
                break
        # Advance past header + length bytes
        nxt = walk + 1 + length
        if nxt > len(service_data):
            break
        walk = nxt

    if found_idx is None:
        return None

    return _build_reading(service_data, found_idx, address, rssi, ts)


def _build_reading(
    service_data: bytes,
    hdr_idx: int,
    address: str,
    rssi: int | None,
    ts: float,
) -> FastPairBatteryReading | None:
    hdr = service_data[hdr_idx]
    ftype = hdr & 0x0F
    left_pct, left_chg = _decode_battery_byte(service_data[hdr_idx + 1])
    right_pct, right_chg = _decode_battery_byte(service_data[hdr_idx + 2])
    case_pct, case_chg = _decode_battery_byte(service_data[hdr_idx + 3])

    # Sanity guard: ignore empty all-unknown payloads unless hide event
    show_ui = ftype == FASTPAIR_BATT_SHOW_TYPE
    return FastPairBatteryReading(
        left_pct=left_pct,
        left_charging=left_chg,
        right_pct=right_pct,
        right_charging=right_chg,
        case_pct=case_pct,
        case_charging=case_chg,
        show_ui=show_ui,
        raw_hex=service_data.hex(" "),
        address=address,
        rssi=rssi,
        timestamp=ts,
    )


def _human_ble_error(exc: Exception) -> str:
    msg = str(exc) or exc.__class__.__name__
    low = msg.lower()
    if "disabled_by_user" in low or ("radio" in low and "off" in low) or "not ready" in low:
        return "BLE scanner waiting: Bluetooth radio disabled or off."
    if "permission" in low or "access denied" in low or "0x80070005" in low:
        return "BLE scanner permission denied by Windows privacy settings."
    if "no bluetooth" in low or "adapter" in low:
        return "BLE adapter not found or unavailable."
    return f"BLE Fast Pair watcher error: {msg}"


class FastPairWatcher(QObject):
    """Background passive BLE watcher emitting Case/L/R Fast Pair battery updates."""

    battery_detected = pyqtSignal(object)   # FastPairBatteryReading
    status_changed = pyqtSignal(str, str)   # (state: 'scanning'|'disabled'|'error'|'stopped', message)
    raw_advert_logged = pyqtSignal(str)     # diagnostic line for Protocol Lab

    def __init__(
        self,
        filter_address: str = "",
        min_rssi: int = -78,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._filter_address = filter_address.strip().upper()
        self._min_rssi = int(min_rssi)
        self._running = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._last_log_key: tuple[str, str] | None = None
        self._last_log_ts = 0.0
        self._last_emit_sig: tuple[int | None, bool, int | None, bool, int | None, bool] | None = None
        self._last_emit_ts = 0.0

    def set_filter_address(self, addr: str) -> None:
        self._filter_address = addr.strip().upper()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_thread, name="FastPairBLEWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        loop = self._loop
        ev = self._stop_event
        if loop is not None and ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.5)
            self._thread = None

    def _run_thread(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._scan_loop())
        except Exception as exc:
            self.status_changed.emit("error", _human_ble_error(exc))
        finally:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.close()
            self._loop = None

    async def _scan_loop(self) -> None:
        try:
            from bleak import BleakScanner
        except ImportError:
            self.status_changed.emit("disabled", "bleak is not installed — Case BLE watcher disabled.")
            return

        self._stop_event = asyncio.Event()

        def _on_detection(device: Any, adv_data: Any) -> None:
            if not self._running:
                return
            svc_map = getattr(adv_data, "service_data", None) or {}
            payload = None
            for k, v in svc_map.items():
                if str(k).lower() == FASTPAIR_SERVICE_UUID:
                    payload = v
                    break
            if not payload:
                return

            addr = str(getattr(device, "address", "") or "").upper()
            local_name = str(getattr(device, "name", None) or getattr(adv_data, "local_name", None) or "").strip()
            rssi = getattr(adv_data, "rssi", None)
            if rssi is not None and rssi < self._min_rssi and not self._filter_address:
                return

            # Filter strictly by configured BLE address OR Nirvana/Lucid name so neighbor beacons
            # (e.g. 513ANC_BLE) are ignored even when the earbuds' BLE RPA rotates.
            if self._filter_address:
                if addr != self._filter_address:
                    return
            else:
                low_name = local_name.lower()
                if "nirvana" not in low_name and "lucid" not in low_name:
                    return

            reading = parse_fastpair_service_data(bytes(payload), address=addr, rssi=rssi)
            now = time.monotonic()
            hx = bytes(payload).hex(" ")
            log_key = (addr, hx)
            if log_key != self._last_log_key or (now - self._last_log_ts) > 10.0:
                self._last_log_key = log_key
                self._last_log_ts = now
                if reading is not None:
                    self.raw_advert_logged.emit(
                        f"FastPair 0xFE2C from {addr} ({local_name or 'unnamed'}, RSSI {rssi}): {hx} "
                        f"-> L={reading.left_pct} R={reading.right_pct} Case={reading.case_pct}"
                    )
                else:
                    self.raw_advert_logged.emit(
                        f"FastPair 0xFE2C from {addr} ({local_name or 'unnamed'}, RSSI {rssi}): {hx} (no battery block)"
                    )

            if reading is None:
                return
            if reading.case_pct is not None or reading.left_pct is not None or reading.right_pct is not None:
                sig = (
                    reading.left_pct,
                    reading.left_charging,
                    reading.right_pct,
                    reading.right_charging,
                    reading.case_pct,
                    reading.case_charging,
                )
                if sig != self._last_emit_sig or (now - self._last_emit_ts) >= 5.0:
                    self._last_emit_sig = sig
                    self._last_emit_ts = now
                    self.battery_detected.emit(reading)

        # Keep watcher alive across Windows Bluetooth radio off/on cycles
        while self._running:
            self._stop_event.clear()
            scanner = None
            try:
                # Do NOT pass service_uuids=[FASTPAIR_SERVICE_UUID]: Windows Fast Pair beacons
                # put 0xFE2C in Service Data while leaving Service UUIDs empty ([]).
                scanner = BleakScanner(detection_callback=_on_detection)
                await scanner.start()
                mode_note = f" (filter {self._filter_address})" if self._filter_address else " (Nirvana Lucid 0xFE2C)"
                self.status_changed.emit("scanning", f"Listening for Fast Pair lid-open ads{mode_note}")
                await self._stop_event.wait()
            except Exception as exc:
                err_msg = _human_ble_error(exc)
                state = "disabled" if "disabled" in err_msg.lower() or "permission" in err_msg.lower() else "error"
                self.status_changed.emit(state, err_msg)
            finally:
                if scanner is not None:
                    try:
                        await scanner.stop()
                    except Exception:
                        pass
            if not self._running:
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
        self.status_changed.emit("stopped", "Fast Pair watcher stopped")
