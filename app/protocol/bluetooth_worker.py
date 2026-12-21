"""Background RFCOMM Bluetooth worker thread + offline Demo simulator."""

from __future__ import annotations

import asyncio
from collections import deque
import queue
import re
import socket
import sys
import threading
import time
from datetime import datetime
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

from app.core.config_manager import ConfigManager
from app.protocol.constants import (
    BATTERY_POLL_INTERVAL_SECONDS,
    CMD_HEX_BATTERY_QUERY,
    CMD_HEX_MODE_POLL,
    CMD_HEX_PARTNER_ROUTE_QUERY,
    CMD_HEX_SPEAKTHRU_OFF,
    CMD_HEX_SPEAKTHRU_ON,
    CONNECT_TIMEOUT_SECONDS,
    MODE_AMBIENT,
    MODE_ANC,
    MODE_INFO,
    MODE_NORMAL,
    MODE_SPEAKTHRU,
    READ_TIMEOUT_SECONDS,
    RECONNECT_BACKOFF_SECONDS,
    build_relay_command,
    classify_outgoing_hex,
    format_hex,
    normalize_hex,
)
from app.protocol.race_parser import RaceEvent, RaceFrameParser


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


AIROHA_RACE_SPP_UUID = "00000000-0000-0000-0099-aabbccddeeff"
FASTPAIR_MSG_STREAM_UUID = "df21fe2c-2515-4fdb-8886-f12c4d67927c"
CONNECT_SETTLE_DELAY_SECONDS = 3.0
SINGLE_RETRY_DELAY_SECONDS = 8.0
RHO_RETRY_DELAY_SECONDS = 2.0
PARTNER_REPLY_TIMEOUT_SECONDS = 2.5


class _SessionDropError(OSError):
    """Carries exact socket operation and WinError when an active Ch. 3 session drops."""

    def __init__(self, op: str, winerror: int | None, detail: str) -> None:
        super().__init__(detail)
        self.op = op
        self.winerror = winerror
        self.detail = detail


def _parse_sdp_rfcomm_channel(proto_bytes: bytes) -> int | None:
    """Extract RFCOMM channel byte from SDP ProtocolDescriptorList (... 19 00 03 08 XX)."""
    marker = b"\x19\x00\x03\x08"
    idx = proto_bytes.rfind(marker)
    if idx >= 0 and idx + len(marker) < len(proto_bytes):
        ch = proto_bytes[idx + len(marker)]
        if 1 <= ch <= 30:
            return ch
    return None


def _probe_windows_bt_state(
    mac_str: str,
    service_uuid: str = AIROHA_RACE_SPP_UUID,
    query_uncached_sdp: bool = False,
) -> tuple[bool | None, int | None, int | None, str]:
    """Query cached WinRT BT link status; only query uncached SDP when explicitly requested."""
    if sys.platform != "win32":
        return None, None, None, "non-win32"
    compact = re.sub(r"[^0-9A-Fa-f]", "", mac_str)
    if len(compact) != 12:
        return None, None, None, f"invalid MAC '{mac_str}'"
    addr_int = int(compact, 16)

    async def _query() -> tuple[bool | None, int | None, int | None, str]:
        from winrt.windows.devices.bluetooth import BluetoothCacheMode, BluetoothDevice
        from winrt.windows.storage.streams import DataReader

        dev = await BluetoothDevice.from_bluetooth_address_async(addr_int)
        if dev is None:
            return False, None, None, "device not paired in Windows"
        win_conn = int(dev.connection_status) == 1
        race_ch: int | None = None
        fp_ch: int | None = None
        note = f"WinRT={'Connected' if win_conn else 'Disconnected'}"
        if not query_uncached_sdp:
            return win_conn, None, None, note
        try:
            res = await dev.get_rfcomm_services_async(BluetoothCacheMode.UNCACHED)
            target_race = service_uuid.lower()
            target_fp = FASTPAIR_MSG_STREAM_UUID.lower()
            for svc in res.services:
                suid = str(svc.service_id.uuid).lower()
                if suid not in (target_race, target_fp):
                    continue
                attrs = await svc.get_sdp_raw_attributes_async(BluetoothCacheMode.CACHED)
                parsed_ch: int | None = None
                if 4 in attrs:
                    reader = DataReader.from_buffer(attrs[4])
                    buf = bytearray(reader.unconsumed_buffer_length)
                    reader.read_bytes(buf)
                    parsed_ch = _parse_sdp_rfcomm_channel(bytes(buf))
                if suid == target_race:
                    race_ch = parsed_ch
                elif suid == target_fp:
                    fp_ch = parsed_ch
            note += (
                f", svcs={len(res.services)} err={res.error}, "
                f"RACE ch={race_ch if race_ch is not None else 'none'}, "
                f"FP ch={fp_ch if fp_ch is not None else 'none'}"
            )
        except Exception as sdp_exc:
            note += f", SDP skipped ({sdp_exc.__class__.__name__})"
        return win_conn, race_ch, fp_ch, note

    try:
        return asyncio.run(asyncio.wait_for(_query(), timeout=6.0 if query_uncached_sdp else 2.5))
    except Exception as exc:
        return None, None, None, f"WinRT probe unavailable ({exc.__class__.__name__})"


def _human_bt_error(
    exc: OSError,
    win_connected: bool | None = None,
    channel: int = 3,
    contention_hint: bool = False,
) -> str:
    winerror = getattr(exc, "winerror", None)
    if winerror == 10048:
        return f"Channel {channel} busy — close boAt Hearables on phone or restart Bluetooth"
    if winerror in (10050, 10051):
        return "Bluetooth adapter disabled or offline"
    if winerror in (10058, 10060, 10061, 10064):
        if win_connected is True:
            if contention_hint:
                return (
                    f"Audio Connected — Ch. {channel} closed/refused (WinError {winerror}). "
                    "Click Reconnect to retry manually."
                )
            return (
                f"Audio Connected — Ch. {channel} offline (WinError {winerror}). "
                "Click Reconnect to retry."
            )
        if win_connected is False:
            return "Earbuds not connected to Windows — open case or connect in Bluetooth settings"
        return f"Control Ch. {channel} unreachable (WinError {winerror}) — click Reconnect to retry"
    if winerror in (10053, 10054):
        return f"Bluetooth link dropped by earbuds (WinError {winerror})"
    if isinstance(exc, TimeoutError):
        if win_connected is True:
            return f"Audio Connected — Ch. {channel} handshake timed out (10s)"
        return "Bluetooth handshake timed out (10s)"
    return str(exc) or exc.__class__.__name__


class BluetoothWorker(QThread):
    """Manages Bluetooth Classic RFCOMM Channel 3 in a dedicated QThread.

    All UI interactions go strictly through Qt signals.
    """

    connection_changed = pyqtSignal(str, str)        # (state: 'connected'|'connecting'|'disconnected'|'busy'|'demo', message)
    mode_updated = pyqtSignal(int, str, str)         # (mode_code, mode_key, source)
    battery_updated = pyqtSignal(str, int)           # (source: 'primary'|'partner', percent)
    partner_status_changed = pyqtSignal(bool, str)   # (connected, reason)
    partner_route_updated = pyqtSignal(str)          # route_hex or ''
    firmware_updated = pyqtSignal(str)
    packet_logged = pyqtSignal(str, str, str, str)   # (timestamp, direction: 'TX'|'RX'|'SYS', hex_str, summary)
    command_blocked = pyqtSignal(str, str)           # (hex_str, reason)

    def __init__(self, config_manager: ConfigManager, demo_mode: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._cfg = config_manager
        self._demo_mode = demo_mode
        self._running = True
        self._tx_queue: queue.Queue[tuple[bytes, str, bool]] = queue.Queue()
        self._parser = RaceFrameParser()
        self._sock_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._connected = False
        self._partner_route: bytes | None = None
        self._partner_connected: bool | None = None
        self._partner_absent_streak: int = 0
        self._partner_route_pending_ts: float = 0.0
        self._partner_relay_pending_ts: float = 0.0
        self._force_reconnect = threading.Event()
        self._wake_event = threading.Event()
        self._recent_rx: deque[tuple[float, str, str, str]] = deque(maxlen=6)
        self._recent_tx: deque[tuple[float, str, str, str]] = deque(maxlen=4)
        self._session_start_mono = 0.0
        self._retry_used = False
        self._rho_retry_used = False
        self._contention_seen = False
        self._pending_mode_poll_at: float | None = None
        self._skip_next_settle = False

        # Demo state tracking
        self._demo_mode_code = MODE_ANC
        self._demo_prev_mode_code = MODE_ANC
        self._demo_primary_batt = 68
        self._demo_partner_batt = 64
        self._demo_last_tick = 0.0

    # --- Thread-safe public API callable from UI thread ---

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_demo_mode(self) -> bool:
        return self._demo_mode

    def set_demo_mode(self, enabled: bool) -> None:
        if self._demo_mode == enabled:
            return
        self._demo_mode = enabled
        self._clear_queue()
        self._close_socket()
        self._partner_route = None
        self.partner_route_updated.emit("")
        self._force_reconnect.set()
        self._wake_event.set()

    def request_reconnect(self, immediate: bool = False) -> None:
        self._retry_used = False
        self._rho_retry_used = False
        self._skip_next_settle = bool(immediate)
        self._close_socket()
        self._force_reconnect.set()
        self._wake_event.set()

    def _protocol_profile(self) -> str:
        return str(self._cfg.get("protocol_profile", "auto") or "auto").strip().lower()

    def _has_lucid_protocol(self) -> bool:
        if self._demo_mode:
            return True
        mac = str(self._cfg.get("mac_address", "") or "").strip()
        return bool(mac) and self._protocol_profile() != "generic"

    def request_manual_sdp_probe(self) -> None:
        """Run a one-shot uncached WinRT SDP probe on a background thread (Protocol Lab only)."""
        mac = str(self._cfg.get("mac_address", "") or "").strip()
        if not mac:
            self._log_sys("No earbuds selected — select a Nirvana Lucid device first.")
            return
        if self._protocol_profile() == "generic":
            self._log_sys("Generic device selected — skipping Airoha SDP probe.")
            return

        def _run() -> None:
            self._log_sys(f"Manual uncached SDP probe started for {mac}...")
            _win_conn, _race_ch, _fp_ch, note = _probe_windows_bt_state(mac, query_uncached_sdp=True)
            self._log_sys(f"Manual SDP probe result: {note}")

        threading.Thread(target=_run, name="LucidManualSDP", daemon=True).start()

    def stop(self) -> None:
        self._running = False
        self._wake_event.set()
        self._force_reconnect.set()
        self._close_socket()

    def send_hex(self, hex_str: str, label: str = "", allow_dangerous: bool = False) -> tuple[bool, str]:
        """Queue an outgoing hex frame after safety guard checks."""
        if not self._has_lucid_protocol():
            return False, "Airoha protocol disabled (select a Nirvana Lucid device)."
        norm = normalize_hex(hex_str)
        level, reason = classify_outgoing_hex(norm)
        if level == "invalid":
            self.packet_logged.emit(_ts(), "SYS", hex_str, f"Invalid hex: {reason}")
            return False, reason
        if level == "danger" and not allow_dangerous:
            self.packet_logged.emit(_ts(), "SYS", norm, reason)
            self.command_blocked.emit(norm, reason)
            return False, reason
        if level == "warn":
            self.packet_logged.emit(_ts(), "SYS", norm, f"Warning: {reason}")

        raw = bytes.fromhex(norm)
        self._tx_queue.put((raw, label or "Command", allow_dangerous))
        self._wake_event.set()
        return True, "Queued."

    def set_speakthru(self, enabled: bool) -> tuple[bool, str]:
        verified = self._cfg.protocol.get("verified", {})
        cmd = verified.get("speakthru_on", CMD_HEX_SPEAKTHRU_ON) if enabled else verified.get("speakthru_off", CMD_HEX_SPEAKTHRU_OFF)
        label = "SpeakThru ON" if enabled else "SpeakThru OFF"
        ok, msg = self.send_hex(cmd, label=label)
        if ok and not enabled and not self._demo_mode:
            # Read-only 0x0901 sync ~1.0s after SpeakThru OFF so Active Mode reflects ANC/Ambient/Normal
            self._pending_mode_poll_at = time.monotonic() + 1.0
        return ok, msg

    def refresh_battery(self) -> None:
        verified = self._cfg.protocol.get("verified", {})
        batt_cmd = verified.get("battery_query", CMD_HEX_BATTERY_QUERY)
        self.send_hex(batt_cmd, label="Battery Query (Primary)")

        relay_enabled = bool(
            self._cfg.protocol.get("options", {}).get("partner_battery_relay_enabled", True)
        )
        if relay_enabled:
            if self._partner_route is not None:
                inner = bytes.fromhex(normalize_hex(batt_cmd))
                relay_frame = build_relay_command(self._partner_route, inner)
                self._partner_relay_pending_ts = time.monotonic()
                self.send_hex(relay_frame.hex(), label="Battery Query (Partner Relay)")
            else:
                route_cmd = verified.get("partner_route_query", CMD_HEX_PARTNER_ROUTE_QUERY)
                self._partner_route_pending_ts = time.monotonic()
                self.send_hex(route_cmd, label="Partner Route Query (0x0D00)")

    def poll_current_mode(self) -> None:
        verified = self._cfg.protocol.get("verified", {})
        mode_cmd = verified.get("mode_poll_get", CMD_HEX_MODE_POLL)
        self.send_hex(mode_cmd, label="Mode Poll (0x0901 GET)")

    def simulate_demo_mode_tap(self, mode_code: int) -> None:
        """Let UI/diagnostics trigger a simulated earbud tap in demo mode."""
        if not self._demo_mode:
            return
        if mode_code != MODE_SPEAKTHRU:
            self._demo_prev_mode_code = mode_code
        self._demo_mode_code = mode_code
        raw = bytes.fromhex(f"055D06000109050000{mode_code:02X}")
        for ev in self._parser.feed(raw):
            self._emit_event(ev)

    # --- Internal helpers ---

    def _clear_queue(self) -> None:
        while True:
            try:
                self._tx_queue.get_nowait()
            except queue.Empty:
                break

    def _close_socket(self) -> None:
        with self._sock_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._connected = False

    def _emit_event(self, ev: RaceEvent) -> None:
        ts = _ts()
        self._recent_rx.append((time.monotonic(), ts, ev.raw_hex, ev.summary))
        self.packet_logged.emit(ts, "RX", ev.raw_hex, ev.summary)

        if ev.event_type == "mode":
            code = int(ev.data["code"])
            key = str(ev.data["key"])
            source = str(ev.data.get("source", "notif"))
            self.mode_updated.emit(code, key, source)
        elif ev.event_type == "battery":
            pct = int(ev.data["percent"])
            source = str(ev.data.get("source", "primary"))
            if source == "partner":
                self._partner_relay_pending_ts = 0.0
                self._partner_absent_streak = 0
                if self._partner_connected is not True:
                    self._partner_connected = True
                    self.partner_status_changed.emit(True, "partner_battery")
            self.battery_updated.emit(source, pct)
        elif ev.event_type == "partner_route":
            route = ev.data["route"]
            if isinstance(route, (bytes, bytearray)) and len(route) == 2:
                self._partner_route_pending_ts = 0.0
                self._partner_route = bytes(route)
                self.partner_route_updated.emit(self._partner_route.hex(" "))
                # Immediately relay battery query once route is discovered (matching boat_ch3.txt #669)
                relay_enabled = bool(
                    self._cfg.protocol.get("options", {}).get("partner_battery_relay_enabled", True)
                )
                if relay_enabled and not self._demo_mode:
                    batt_cmd = self._cfg.protocol.get("verified", {}).get("battery_query", CMD_HEX_BATTERY_QUERY)
                    relay_frame = build_relay_command(self._partner_route, bytes.fromhex(normalize_hex(batt_cmd)))
                    self._partner_relay_pending_ts = time.monotonic()
                    self._tx_queue.put((relay_frame, "Battery Query (Partner Relay)", False))
        elif ev.event_type == "ack" and ev.data.get("partner_unavailable"):
            self._mark_partner_absent("no_partner_route")
        elif ev.event_type == "ack" and ev.data.get("relay_failed"):
            self._mark_partner_absent("relay_failed")
        elif ev.event_type == "device_info" and "firmware" in ev.data:
            self.firmware_updated.emit(str(ev.data["firmware"]))

    def _mark_partner_absent(self, reason: str) -> None:
        self._partner_route_pending_ts = 0.0
        self._partner_relay_pending_ts = 0.0
        self._partner_route = None
        self._partner_absent_streak += 1
        was_conn = self._partner_connected
        self._partner_connected = False
        self.partner_route_updated.emit("")
        if was_conn is not False or self._partner_absent_streak <= 2:
            self.partner_status_changed.emit(False, reason)

    # --- QThread main loop ---

    def _log_sys(self, msg: str) -> None:
        ts = _ts()
        print(f"[{ts}] [LucidBT] {msg}", flush=True)
        self.packet_logged.emit(ts, "SYS", "", msg)

    def _summarize_pre_drop_traffic(self) -> str:
        now = time.monotonic()
        parts: list[str] = []
        if self._recent_tx:
            tx_items = [
                f"[{t}] {hx} ({lbl})"
                for m, t, hx, lbl in self._recent_tx
                if (now - m) <= 8.0
            ]
            if tx_items:
                parts.append("last_TX=" + "; ".join(tx_items[-2:]))
        if self._recent_rx:
            rx_items = []
            for m, t, hx, summ in self._recent_rx:
                if (now - m) <= 8.0:
                    tag = ""
                    low = f"{hx} {summ}".lower()
                    if "0d 00" in low or "0d 01" in low or "route" in low or "relay" in low:
                        tag = " [AWS/ROLE]"
                    elif "01 09 05" in low or "mode" in low:
                        tag = " [MODE]"
                    rx_items.append(f"[{t}] {hx} ({summ}){tag}")
            parts.append("last_RX=" + ("; ".join(rx_items[-3:]) if rx_items else "none in last 8s"))
        else:
            parts.append("last_RX=none")
        return " | ".join(parts)

    def run(self) -> None:
        last_win_connected: bool | None = None
        self._retry_used = False
        while self._running:
            self._force_reconnect.clear()

            if self._demo_mode:
                self._run_demo_loop()
                self._retry_used = False
                self._contention_seen = False
                continue

            mac = str(self._cfg.get("mac_address", "") or "").strip()
            profile = self._protocol_profile()
            if not mac:
                self._close_socket()
                self.connection_changed.emit("disconnected", "Select your Nirvana Lucid earbuds in Personalise")
                self._wake_event.wait()
                self._wake_event.clear()
                continue
            if profile == "generic":
                self._close_socket()
                self.connection_changed.emit("generic", "Generic audio device — hardware controls disabled")
                self._wake_event.wait()
                self._wake_event.clear()
                continue

            # Wait 3s on startup / Windows BT connect so A2DP/HFP & role swap settle before opening Ch. 3
            if not self._retry_used and not self._skip_next_settle:
                self.connection_changed.emit("connecting", "Waiting 3s for Bluetooth audio link to settle...")
                self._log_sys(f"Settling {CONNECT_SETTLE_DELAY_SECONDS:.0f}s before opening RFCOMM Ch. 3...")
                self._wake_event.wait(CONNECT_SETTLE_DELAY_SECONDS)
                self._wake_event.clear()
                if not self._running or self._demo_mode:
                    continue
            self._skip_next_settle = False

            mac = str(self._cfg.get("mac_address", "") or "").strip()
            channel = int(self._cfg.get("rfcomm_channel", 3))
            if not mac or self._protocol_profile() == "generic":
                continue

            if not hasattr(socket, "AF_BLUETOOTH"):
                msg = "This Python build lacks AF_BLUETOOTH support. Enable Demo Mode to inspect UI."
                self._log_sys(msg)
                self.connection_changed.emit("disconnected", msg)
                self._wake_event.wait()
                self._wake_event.clear()
                continue

            self.connection_changed.emit("connecting", f"Connecting to {mac} (Ch. {channel})...")
            self._log_sys(f"Connecting to {mac} Ch.{channel} (demo=False, retry={self._retry_used})...")

            sock: socket.socket | None = None
            session_established = False
            try:
                sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                # CRITICAL: 10.0s timeout BEFORE connect() to avoid Windows BT handshake TimeoutError
                sock.settimeout(CONNECT_TIMEOUT_SECONDS)
                sock.connect((mac, channel))
                # Lower timeout AFTER connecting for responsive shutdown and writes
                sock.settimeout(READ_TIMEOUT_SECONDS)

                with self._sock_lock:
                    if not self._running or self._demo_mode:
                        sock.close()
                        continue
                    self._sock = sock

                session_established = True
                self._connected = True
                self._parser.clear()
                self._partner_route = None
                self._partner_connected = None
                self._partner_absent_streak = 0
                self._partner_route_pending_ts = 0.0
                self._partner_relay_pending_ts = 0.0
                self._recent_rx.clear()
                self._recent_tx.clear()
                self._session_start_mono = time.monotonic()
                self._retry_used = False
                last_win_connected = True

                self.connection_changed.emit("connected", f"Connected — RFCOMM Ch. {channel}")
                self._log_sys(f"Connected to {mac} RFCOMM Ch.{channel}")

                self._run_connected_session(sock)

            except OSError as exc:
                winerror = getattr(exc, "winerror", None)
                op = getattr(exc, "op", "connect")
                win_conn, _race_ch, _fp_ch, probe_note = _probe_windows_bt_state(
                    mac, query_uncached_sdp=False
                )
                if win_conn is not None:
                    last_win_connected = win_conn

                if session_established:
                    dur = time.monotonic() - self._session_start_mono
                    traffic = self._summarize_pre_drop_traffic()
                    self._contention_seen = True
                    # Quick single clean retry on RHO / primary-bud-docking reset (WinError 10053/10054)
                    if (
                        winerror in (10053, 10054)
                        and last_win_connected is not False
                        and not self._rho_retry_used
                        and self._running
                        and not self._demo_mode
                        and not self._force_reconnect.is_set()
                    ):
                        self._rho_retry_used = True
                        self._skip_next_settle = True
                        self._log_sys(
                            f"DROP op={op} winerror={winerror} dur={dur:.1f}s — "
                            f"scheduling single quick RHO reconnect in {RHO_RETRY_DELAY_SECONDS:.1f}s"
                        )
                        self.connection_changed.emit("connecting", "Re-syncing after earbud change...")
                        self._wake_event.wait(RHO_RETRY_DELAY_SECONDS)
                        self._wake_event.clear()
                        continue
                    state = "audio_only" if last_win_connected is True else "disconnected"
                    msg = (
                        f"Audio Connected — Ch. {channel} dropped after {dur:.1f}s ({op}). "
                        "Click Reconnect to retry."
                        if last_win_connected is True
                        else f"Disconnected ({op}, WinError={winerror})"
                    )
                    self.connection_changed.emit(state, msg)
                    self._log_sys(
                        f"DROP op={op} winerror={winerror} detail='{exc}' dur={dur:.1f}s "
                        f"[{probe_note}] | {traffic}"
                    )
                else:
                    msg = _human_bt_error(
                        exc,
                        win_connected=last_win_connected,
                        channel=channel,
                        contention_hint=self._contention_seen,
                    )
                    if winerror == 10048:
                        state = "busy"
                    elif last_win_connected is True:
                        state = "audio_only"
                    else:
                        state = "disconnected"
                    self.connection_changed.emit(state, msg)
                    self._log_sys(
                        f"Connect failed op={op} winerror={winerror or exc.__class__.__name__} "
                        f"on {mac} Ch.{channel} [demo={self._demo_mode}; {probe_note}]: {msg}"
                    )
            finally:
                self._close_socket()

            if not self._running or self._demo_mode or self._force_reconnect.is_set():
                continue

            # Circuit breaker: at most ONE 8s retry on initial connect failure; never auto-retry mid-session drops.
            if not session_established and not self._retry_used and last_win_connected is True:
                self._retry_used = True
                self._log_sys(
                    f"Single Ch. {channel} retry scheduled in {SINGLE_RETRY_DELAY_SECONDS:.0f}s "
                    "(will park in audio_only standby if unsuccessful)..."
                )
                self._wake_event.wait(SINGLE_RETRY_DELAY_SECONDS)
                self._wake_event.clear()
                continue

            self._retry_used = True
            self._log_sys(
                f"RFCOMM Ch. {channel} standby ({'audio_only' if last_win_connected else 'disconnected'}) "
                "— waiting for manual Reconnect click."
            )
            self._wake_event.wait()
            self._wake_event.clear()

        self._close_socket()
        self.connection_changed.emit("disconnected", "Disconnected")

    def _run_connected_session(self, sock: socket.socket) -> None:
        # Initial safe read-only sync sequence
        verified = self._cfg.protocol.get("verified", {})
        opts = self._cfg.protocol.get("options", {})
        batt_cmd = verified.get("battery_query", CMD_HEX_BATTERY_QUERY)
        self._tx_queue.put((bytes.fromhex(normalize_hex(batt_cmd)), "Initial Battery Query", False))

        if opts.get("partner_battery_relay_enabled", True):
            route_cmd = verified.get("partner_route_query", CMD_HEX_PARTNER_ROUTE_QUERY)
            self._partner_route_pending_ts = time.monotonic()
            self._tx_queue.put((bytes.fromhex(normalize_hex(route_cmd)), "Initial Partner Route (0x0D00)", False))

        if opts.get("poll_mode_on_connect", True):
            self._pending_mode_poll_at = time.monotonic() + 0.5
        else:
            self._pending_mode_poll_at = None

        poll_interval = max(15.0, float(opts.get("battery_poll_interval_seconds", BATTERY_POLL_INTERVAL_SECONDS)))
        last_batt_poll = time.monotonic()

        while self._running and not self._demo_mode and not self._force_reconnect.is_set():
            # Drain TX queue
            while True:
                try:
                    raw, label, _allow = self._tx_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    sock.sendall(raw)
                    ts = _ts()
                    hx = format_hex(raw)
                    self._recent_tx.append((time.monotonic(), ts, hx, label))
                    self.packet_logged.emit(ts, "TX", hx, label)
                except OSError as exc:
                    raise _SessionDropError("send_err", getattr(exc, "winerror", None), str(exc)) from exc

            # Scheduled single read-only 0x0901 mode poll (~0.5s after connect or ~1.0s after SpeakThru OFF)
            now = time.monotonic()
            if self._rho_retry_used and (now - self._session_start_mono) >= 5.0:
                self._rho_retry_used = False
            if self._pending_mode_poll_at is not None and now >= self._pending_mode_poll_at:
                self._pending_mode_poll_at = None
                self.poll_current_mode()

            # Non-blocking partner route / relay timeout -> clean single-bud mode without dropping Ch. 3
            if self._partner_route_pending_ts > 0.0 and (now - self._partner_route_pending_ts) >= PARTNER_REPLY_TIMEOUT_SECONDS:
                self._mark_partner_absent("route_timeout")
            if self._partner_relay_pending_ts > 0.0 and (now - self._partner_relay_pending_ts) >= PARTNER_REPLY_TIMEOUT_SECONDS:
                self._mark_partner_absent("relay_timeout")

            # Periodic battery refresh (primary + partner if route known)
            if now - last_batt_poll >= poll_interval:
                last_batt_poll = now
                self.refresh_battery()

            # Read incoming stream chunks into rolling parser
            try:
                chunk = sock.recv(1024)
            except socket.timeout:
                continue
            except OSError as exc:
                raise _SessionDropError("recv_err", getattr(exc, "winerror", None), str(exc)) from exc
            if not chunk:
                raise _SessionDropError("recv_eof", None, "Peer sent RFCOMM DISC / clean EOF")

            events = self._parser.feed(chunk)
            for ev in events:
                self._emit_event(ev)

    def _run_demo_loop(self) -> None:
        self._connected = True
        self._parser.clear()
        self._partner_route = bytes.fromhex("0526")
        self.connection_changed.emit("demo", "Demo Mode — Simulated Nirvana Lucid")
        self.packet_logged.emit(_ts(), "SYS", "", "Entered Demo Mode (no RFCOMM connection opened)")
        self.partner_route_updated.emit("05 26")
        self.firmware_updated.emit("1.0.0.0 (Demo)")

        # Emit initial simulated notifications through the real RaceFrameParser!
        init_frames = (
            bytes.fromhex(f"055D0500D60C0000{self._demo_primary_batt:02X}")
            + bytes.fromhex(f"055D0D00010D0526055D0500D60C0000{self._demo_partner_batt:02X}")
            + bytes.fromhex(f"055D06000109050000{self._demo_mode_code:02X}")
        )
        for ev in self._parser.feed(init_frames):
            self._emit_event(ev)

        self._demo_last_tick = time.monotonic()
        pending_mode_at: float | None = None
        pending_mode_code: int | None = None

        while self._running and self._demo_mode and not self._force_reconnect.is_set():
            # Process queued TX commands realistically
            while True:
                try:
                    raw, label, _allow = self._tx_queue.get_nowait()
                except queue.Empty:
                    break
                hex_u = raw.hex().upper()
                self.packet_logged.emit(_ts(), "TX", format_hex(raw), f"[Demo] {label}")

                if hex_u == normalize_hex(CMD_HEX_SPEAKTHRU_ON):
                    if self._demo_mode_code != MODE_SPEAKTHRU:
                        self._demo_prev_mode_code = self._demo_mode_code
                    self._demo_mode_code = MODE_SPEAKTHRU
                    ack = bytes.fromhex("055B040020030300")
                    for ev in self._parser.feed(ack):
                        self._emit_event(ev)
                    # Simulate authentic 1.0s hardware lag on ModeNotif
                    pending_mode_at = time.monotonic() + 1.0
                    pending_mode_code = MODE_SPEAKTHRU
                elif hex_u == normalize_hex(CMD_HEX_SPEAKTHRU_OFF):
                    self._demo_mode_code = self._demo_prev_mode_code
                    ack = bytes.fromhex("055B040020030300")
                    for ev in self._parser.feed(ack):
                        self._emit_event(ev)
                    pending_mode_at = time.monotonic() + 1.0
                    pending_mode_code = self._demo_mode_code
                elif hex_u == normalize_hex(CMD_HEX_BATTERY_QUERY):
                    resp = (
                        bytes.fromhex("055B0300D60C00")
                        + bytes.fromhex(f"055D0500D60C0000{self._demo_primary_batt:02X}")
                    )
                    for ev in self._parser.feed(resp):
                        self._emit_event(ev)
                elif hex_u.startswith("055A0B00010D"):
                    resp = (
                        bytes.fromhex("055B0300010D00")
                        + bytes.fromhex(f"055D0D00010D0526055D0500D60C0000{self._demo_partner_batt:02X}")
                    )
                    for ev in self._parser.feed(resp):
                        self._emit_event(ev)
                elif hex_u == normalize_hex(CMD_HEX_PARTNER_ROUTE_QUERY):
                    resp = bytes.fromhex("055B0800000D000005260305")
                    for ev in self._parser.feed(resp):
                        self._emit_event(ev)
                elif hex_u == normalize_hex(CMD_HEX_MODE_POLL):
                    resp = bytes.fromhex(f"055B08000109050000{self._demo_mode_code:02X}0000")
                    for ev in self._parser.feed(resp):
                        self._emit_event(ev)
                else:
                    # Simulate unknown echo/ACK gracefully
                    if len(raw) >= 6:
                        cmd_b = raw[4:6]
                        resp = b"\x05\x5B\x03\x00" + cmd_b + b"\x00"
                        for ev in self._parser.feed(resp):
                            self._emit_event(ev)

            now = time.monotonic()
            if pending_mode_at is not None and now >= pending_mode_at and pending_mode_code is not None:
                notif = bytes.fromhex(f"055D06000109050000{pending_mode_code:02X}")
                pending_mode_at = None
                pending_mode_code = None
                for ev in self._parser.feed(notif):
                    self._emit_event(ev)

            # Gentle simulated battery tick every 45s
            if now - self._demo_last_tick >= 45.0:
                self._demo_last_tick = now
                self._demo_primary_batt = 68 if self._demo_primary_batt <= 35 else self._demo_primary_batt - 1
                self._demo_partner_batt = 64 if self._demo_partner_batt <= 31 else self._demo_partner_batt - 1
                b_frame = (
                    bytes.fromhex(f"055D0500D60C0000{self._demo_primary_batt:02X}")
                    + bytes.fromhex(f"055D0D00010D0526055D0500D60C0000{self._demo_partner_batt:02X}")
                )
                for ev in self._parser.feed(b_frame):
                    self._emit_event(ev)

            self._wake_event.wait(0.12)
            self._wake_event.clear()

        self._connected = False
