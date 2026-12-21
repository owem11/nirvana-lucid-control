"""Streaming Airoha RACE frame parser with rolling buffer and relay unwrapping."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.protocol.constants import (
    BATTERY_NOTIF_PREFIX,
    CMD_AWS_GET_PARTNER,
    CMD_AWS_RELAY,
    CMD_BATTERY_GET,
    CMD_FEATURE_GET,
    CMD_FEATURE_GET_ALT,
    CMD_FEATURE_SET,
    CMD_FEATURE_TOGGLE_ALT,
    CMD_FOTA_CUSTOMER_INFO,
    CMD_FOTA_VERSION,
    CMD_MODE_POLL,
    CMD_NVKEY_READ,
    IND_FEATURE_ALT,
    MAX_RX_BUFFER_BYTES,
    MODE_INFO,
    MODE_NOTIF_PREFIX,
    MODE_POLL_RESP_PREFIX,
    RACE_HEAD_BYTE,
    RACE_TYPE_CMD_EXPECTS_RESP,
    RACE_TYPE_CMD_NO_RESP,
    RACE_TYPE_IND,
    RACE_TYPE_RESP,
    RACE_VALID_TYPES,
    format_hex,
)


@dataclass(slots=True)
class RaceEvent:
    """Decoded event produced by RaceFrameParser."""

    event_type: str  # 'mode', 'battery', 'partner_route', 'device_info', 'feature_notif', 'ack', 'unknown', 'raw_marker'
    raw: bytes
    race_type: int | None = None
    cmd_id: int | None = None
    summary: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    is_relayed: bool = False

    @property
    def raw_hex(self) -> str:
        return format_hex(self.raw)


class RaceFrameParser:
    """Incrementally parses Airoha RACE frames from a noisy/chunked RFCOMM byte stream.

    Handles:
    - Concatenated frames in a single recv() chunk
    - Split frames spanning multiple recv() calls
    - Garbage/preamble bytes before a valid 0x05 [5A|5B|5C|5D] header
    - Relayed partner frames wrapped in 0x0D01 (discovered in boat_ch3.txt #674/#675)
    - Exact marker fallback scanning on discarded resync slices
    """

    def __init__(self, max_buffer_size: int = MAX_RX_BUFFER_BYTES) -> None:
        self._buf = bytearray()
        self._max_buffer_size = max_buffer_size

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf)

    def clear(self) -> None:
        self._buf.clear()

    def feed(self, chunk: bytes | bytearray) -> list[RaceEvent]:
        """Append incoming bytes and return all complete decoded events."""
        if not chunk:
            return []

        self._buf.extend(chunk)
        events: list[RaceEvent] = []
        discarded = bytearray()

        while len(self._buf) >= 4:
            # Find next potential RACE frame start (0x05 followed by valid type byte)
            if self._buf[0] != RACE_HEAD_BYTE or self._buf[1] not in RACE_VALID_TYPES:
                discarded.append(self._buf.pop(0))
                continue

            # Sanity-check length field (little-endian uint16 at bytes 2..3)
            # Payload always includes at least the 2-byte command ID; cap implausible lengths.
            frame_len = int.from_bytes(self._buf[2:4], "little")
            if frame_len < 2 or frame_len > 1024:
                discarded.append(self._buf.pop(0))
                continue

            total_len = 4 + frame_len
            if len(self._buf) < total_len:
                # Wait for remaining bytes in next feed()
                break

            # Flush any discarded bytes before emitting the new valid frame
            if discarded:
                events.extend(self._scan_fallback_markers(bytes(discarded)))
                discarded.clear()

            frame = bytes(self._buf[:total_len])
            del self._buf[:total_len]
            events.append(self._decode_frame(frame, is_relayed=False))

        if discarded:
            events.extend(self._scan_fallback_markers(bytes(discarded)))

        # Prevent unbounded memory growth if a broken stream never forms a valid frame
        if len(self._buf) > self._max_buffer_size:
            overflow = bytes(self._buf[:-64])
            del self._buf[:-64]
            events.extend(self._scan_fallback_markers(overflow))

        return events

    def _scan_fallback_markers(self, data: bytes) -> list[RaceEvent]:
        """Scan skipped/desynced bytes for exact verified notification markers."""
        events: list[RaceEvent] = []
        # Check ModeNotif marker (10 bytes total)
        idx = 0
        while idx <= len(data) - 10:
            if data[idx : idx + 9] == MODE_NOTIF_PREFIX:
                code = data[idx + 9]
                raw = data[idx : idx + 10]
                events.append(self._make_mode_event(raw, code, RACE_TYPE_IND, CMD_MODE_POLL, source="marker"))
                idx += 10
            else:
                idx += 1

        # Check ModePoll response marker (12 bytes total)
        idx = 0
        while idx <= len(data) - 12:
            if data[idx : idx + 9] == MODE_POLL_RESP_PREFIX:
                code = data[idx + 9]
                raw = data[idx : idx + 12]
                events.append(self._make_mode_event(raw, code, RACE_TYPE_RESP, CMD_MODE_POLL, source="poll_marker"))
                idx += 12
            else:
                idx += 1

        # Check BatteryNotif marker (9 bytes total)
        idx = 0
        while idx <= len(data) - 9:
            if data[idx : idx + 8] == BATTERY_NOTIF_PREFIX:
                pct = data[idx + 8]
                raw = data[idx : idx + 9]
                if 0 <= pct <= 100:
                    events.append(
                        RaceEvent(
                            event_type="battery",
                            raw=raw,
                            race_type=RACE_TYPE_IND,
                            cmd_id=CMD_BATTERY_GET,
                            summary=f"Battery [primary] = {pct}% (fallback marker)",
                            data={"source": "primary", "percent": pct, "device_idx": 0},
                        )
                    )
                idx += 9
            else:
                idx += 1

        return events

    def _decode_frame(
        self,
        frame: bytes,
        is_relayed: bool = False,
        route_bytes: bytes | None = None,
    ) -> RaceEvent:
        race_type = frame[1]
        cmd_id = int.from_bytes(frame[4:6], "little")
        payload = frame[6:]
        source = "partner" if is_relayed else "primary"
        prefix_tag = (
            f"[Relayed {route_bytes.hex(' ')}] "
            if is_relayed and route_bytes
            else ("[Relayed] " if is_relayed else "")
        )

        # 1. Mode Notification (0x5D, 0x0901) or Mode Poll Response (0x5B, 0x0901)
        if cmd_id == CMD_MODE_POLL:
            if race_type == RACE_TYPE_IND and len(payload) >= 4 and payload[0:3] == b"\x05\x00\x00":
                return self._make_mode_event(
                    frame, payload[3], race_type, cmd_id, source="notif", is_relayed=is_relayed
                )
            if race_type == RACE_TYPE_RESP and len(payload) >= 4 and payload[0:3] == b"\x05\x00\x00":
                return self._make_mode_event(
                    frame, payload[3], race_type, cmd_id, source="poll", is_relayed=is_relayed
                )

        # 2. Battery Notification (0x5D, 0x0CD6) or ACK (0x5B, 0x0CD6)
        if cmd_id == CMD_BATTERY_GET:
            if race_type == RACE_TYPE_IND and len(payload) >= 3:
                status = payload[0]
                dev_idx = payload[1]
                pct = payload[2]
                if status == 0x00 and 0 <= pct <= 100:
                    role = "partner" if is_relayed else "primary"
                    return RaceEvent(
                        event_type="battery",
                        raw=frame,
                        race_type=race_type,
                        cmd_id=cmd_id,
                        summary=f"{prefix_tag}Battery [{role}] = {pct}%",
                        data={
                            "source": role,
                            "percent": pct,
                            "device_idx": dev_idx,
                            "route": route_bytes.hex(" ") if route_bytes else None,
                        },
                        is_relayed=is_relayed,
                    )
            if race_type == RACE_TYPE_RESP and len(payload) >= 1:
                status = payload[0]
                if len(payload) >= 3 and status == 0x00 and 0 <= payload[2] <= 100:
                    pct = payload[2]
                    role = "partner" if is_relayed else "primary"
                    return RaceEvent(
                        event_type="battery",
                        raw=frame,
                        race_type=race_type,
                        cmd_id=cmd_id,
                        summary=f"{prefix_tag}BatteryResp [{role}] = {pct}%",
                        data={"source": role, "percent": pct, "device_idx": payload[1]},
                        is_relayed=is_relayed,
                    )
                return RaceEvent(
                    event_type="ack",
                    raw=frame,
                    race_type=race_type,
                    cmd_id=cmd_id,
                    summary=f"{prefix_tag}ACK 0x0CD6 (Battery query) status=0x{status:02x}",
                    data={"status": status},
                    is_relayed=is_relayed,
                )

        # 3. AWS Partner Route Query Response (0x5B, 0x0D00)
        # Captured in boat_ch3.txt #663: 05 5b 08 00 00 0d 00 00 05 26 03 05
        if cmd_id == CMD_AWS_GET_PARTNER and race_type == RACE_TYPE_RESP:
            if len(payload) >= 4 and payload[0] == 0x00:
                route = payload[2:4]
                # Ensure route is non-zero
                if route != b"\x00\x00":
                    return RaceEvent(
                        event_type="partner_route",
                        raw=frame,
                        race_type=race_type,
                        cmd_id=cmd_id,
                        summary=f"Partner route = {route.hex(' ')}",
                        data={"route": route, "route_hex": route.hex(" "), "status": 0},
                    )
            status = payload[0] if payload else 0xFF
            return RaceEvent(
                event_type="ack",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"Partner route unavailable (status=0x{status:02x})",
                data={"status": status, "partner_unavailable": True},
            )

        # 4. AWS Relay Notification (0x5D, 0x0D01) - unwrap inner RACE frame!
        # Captured in boat_ch3.txt #675: 05 5d 0d 00 01 0d 05 26 05 5d 05 00 d6 0c 00 00 35
        if cmd_id == CMD_AWS_RELAY:
            if race_type == RACE_TYPE_IND and len(payload) >= 8 and payload[2] == RACE_HEAD_BYTE:
                route = payload[0:2]
                inner_bytes = payload[2:]
                inner_type = inner_bytes[1]
                inner_len = int.from_bytes(inner_bytes[2:4], "little")
                if inner_type in RACE_VALID_TYPES and len(inner_bytes) >= 4 + inner_len:
                    inner_frame = inner_bytes[: 4 + inner_len]
                    return self._decode_frame(inner_frame, is_relayed=True, route_bytes=route)
            if race_type == RACE_TYPE_RESP and len(payload) >= 1:
                st = payload[0]
                return RaceEvent(
                    event_type="ack",
                    raw=frame,
                    race_type=race_type,
                    cmd_id=cmd_id,
                    summary=f"ACK 0x0D01 (Relay) status=0x{st:02x}",
                    data={"status": st, "relay_failed": st != 0x00},
                )

        # 5. Feature Toggle ACK (0x5B, 0x0320) & GET (0x5B, 0x0321)
        if cmd_id == CMD_FEATURE_SET and race_type == RACE_TYPE_RESP:
            sub_id = payload[0] if len(payload) >= 1 else None
            status = payload[1] if len(payload) >= 2 else None
            label = "SpeakThru" if sub_id == 0x03 else f"sub 0x{sub_id:02x}" if sub_id is not None else "?"
            return RaceEvent(
                event_type="ack",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}ACK 0x0320 ({label}) status=0x{status:02x}" if status is not None else f"{prefix_tag}ACK 0x0320",
                data={"sub_id": sub_id, "status": status},
                is_relayed=is_relayed,
            )

        if cmd_id == CMD_FEATURE_GET and race_type == RACE_TYPE_RESP and len(payload) >= 2:
            return RaceEvent(
                event_type="ack",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}FeatureGet 0x0321 sub=0x{payload[0]:02x} val=0x{payload[1]:02x}",
                data={"sub_id": payload[0], "value": payload[1]},
                is_relayed=is_relayed,
            )

        # 6. Captured candidate feature toggle notification (0x5D, 0x0024) & 0x0100/0x0101
        if cmd_id == IND_FEATURE_ALT and race_type == RACE_TYPE_IND:
            val = payload[-1] if payload else None
            return RaceEvent(
                event_type="feature_notif",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}FeatureNotif 0x0024 payload={payload.hex(' ')}",
                data={"payload_hex": payload.hex(" "), "value": val},
                is_relayed=is_relayed,
            )

        if cmd_id == CMD_FEATURE_TOGGLE_ALT and race_type == RACE_TYPE_RESP:
            return RaceEvent(
                event_type="ack",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}ACK 0x0100 payload={payload.hex(' ')}",
                data={"payload_hex": payload.hex(" ")},
                is_relayed=is_relayed,
            )

        if cmd_id == CMD_FEATURE_GET_ALT and race_type == RACE_TYPE_RESP and len(payload) >= 2:
            return RaceEvent(
                event_type="ack",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}PropGet 0x0101 id=0x{payload[0]:02x} val={payload[1]} (0x{payload[1]:02x})",
                data={"prop_id": payload[0], "value": payload[1]},
                is_relayed=is_relayed,
            )

        # 7. FOTA Version / Device info (nice to decode when manually probed)
        if cmd_id == CMD_FOTA_VERSION and race_type == RACE_TYPE_IND and len(payload) >= 5:
            str_len = payload[3]
            ver = payload[4 : 4 + str_len].decode("ascii", errors="ignore").strip("\x00")
            if ver:
                return RaceEvent(
                    event_type="device_info",
                    raw=frame,
                    race_type=race_type,
                    cmd_id=cmd_id,
                    summary=f"{prefix_tag}Firmware version = {ver}",
                    data={"firmware": ver, "source": source},
                    is_relayed=is_relayed,
                )

        if cmd_id == CMD_FOTA_CUSTOMER_INFO and race_type == RACE_TYPE_IND and payload:
            ascii_txt = "".join(chr(b) if 32 <= b < 127 else "." for b in payload)
            return RaceEvent(
                event_type="device_info",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}Customer info = {ascii_txt}",
                data={"raw_ascii": ascii_txt},
                is_relayed=is_relayed,
            )

        if cmd_id == CMD_NVKEY_READ and race_type == RACE_TYPE_RESP and len(payload) >= 2:
            ascii_txt = payload[2:].decode("ascii", errors="ignore").strip("\x00")
            printable = ascii_txt if ascii_txt and all(32 <= ord(c) < 127 for c in ascii_txt) else payload.hex(" ")
            return RaceEvent(
                event_type="device_info",
                raw=frame,
                race_type=race_type,
                cmd_id=cmd_id,
                summary=f"{prefix_tag}NVKey resp = {printable}",
                data={"value": printable},
                is_relayed=is_relayed,
            )

        # 8. Generic ACK or Unknown Frame (never crash!)
        type_label = {
            RACE_TYPE_CMD_EXPECTS_RESP: "CMD",
            RACE_TYPE_RESP: "RESP",
            RACE_TYPE_CMD_NO_RESP: "CMD_NR",
            RACE_TYPE_IND: "IND",
        }.get(race_type, f"0x{race_type:02X}")

        return RaceEvent(
            event_type="ack" if race_type == RACE_TYPE_RESP else "unknown",
            raw=frame,
            race_type=race_type,
            cmd_id=cmd_id,
            summary=f"{prefix_tag}{type_label} 0x{cmd_id:04X} ({len(payload)}B): {payload.hex(' ')}",
            data={"source": source, "payload_hex": payload.hex(" ")},
            is_relayed=is_relayed,
        )

    @staticmethod
    def _make_mode_event(
        raw: bytes,
        code: int,
        race_type: int,
        cmd_id: int,
        source: str,
        is_relayed: bool = False,
    ) -> RaceEvent:
        info = MODE_INFO.get(code)
        mode_name = info["name"] if info else f"Unknown (0x{code:02x})"
        mode_key = info["key"] if info else "unknown"
        return RaceEvent(
            event_type="mode",
            raw=raw,
            race_type=race_type,
            cmd_id=cmd_id,
            summary=f"ModeNotif = 0x{code:02x} ({mode_name}) [{source}]",
            data={
                "code": code,
                "name": mode_name,
                "key": mode_key,
                "source": source,
            },
            is_relayed=is_relayed,
        )
