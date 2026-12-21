r"""Parse Wireshark RFCOMM Ch.3 text dumps or Android btsnoop_hci.log for Airoha RACE EQ opcodes.

Usage:
    .\.venv\Scripts\python.exe tools\parse_eq_capture.py path\to\capture.txt
    .\.venv\Scripts\python.exe tools\parse_eq_capture.py path\to\btsnoop_hci.log
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path

KNOWN_CMD_NAMES: dict[int, str] = {
    0x0024: "IND_FEATURE_ALT (paired w/ 0x0100)",
    0x0100: "FEATURE_TOGGLE_ALT (candidate EQ/toggle)",
    0x0101: "FEATURE_GET_ALT (sub 0x02 often 0x64=100)",
    0x0320: "FEATURE_SET (sub 0x03 = SpeakThru)",
    0x0321: "FEATURE_GET",
    0x0900: "FORBIDDEN_STUB_0900",
    0x0901: "MODE_POLL / MODE_NOTIF",
    0x0A00: "NVKEY_READ",
    0x0A0B: "CMD_0A0B",
    0x0CD6: "BATTERY_GET / NOTIF",
    0x0D00: "AWS_GET_PARTNER_ROUTE",
    0x0D01: "AWS_RELAY",
    0x1C07: "FOTA_GET_VERSION",
    0x1C09: "FOTA_CUSTOMER_INFO",
}

NOISY_CMDS = {0x0CD6, 0x0A00, 0x0A0B, 0x0D00, 0x1C07, 0x1C09}
RACE_VALID_TYPES = (0x5A, 0x5B, 0x5C, 0x5D)


def extract_race_frames(raw: bytes) -> list[tuple[int, int, bytes, bool]]:
    """Return list of (race_type, cmd_id, full_frame, is_relayed)."""
    found: list[tuple[int, int, bytes, bool]] = []
    pos = 0
    while pos <= len(raw) - 6:
        if raw[pos] == 0x05 and raw[pos + 1] in RACE_VALID_TYPES:
            rtype = raw[pos + 1]
            rlen = int.from_bytes(raw[pos + 2 : pos + 4], "little")
            end = pos + 4 + rlen
            if 2 <= rlen <= 512 and end <= len(raw):
                frame = raw[pos:end]
                cmd_id = int.from_bytes(frame[4:6], "little")
                found.append((rtype, cmd_id, frame, False))
                # Unwrap 0x0D01 relay frame
                payload = frame[6:]
                if cmd_id == 0x0D01 and len(payload) >= 8 and payload[2] == 0x05 and payload[3] in RACE_VALID_TYPES:
                    ilen = int.from_bytes(payload[4:6], "little")
                    iend = 2 + 4 + ilen
                    if 2 <= ilen <= 512 and iend <= len(payload):
                        iframe = payload[2:iend]
                        icmd = int.from_bytes(iframe[4:6], "little")
                        found.append((iframe[1], icmd, iframe, True))
                pos = end
                continue
        pos += 1
    return found


def parse_wireshark_text(path: Path, ignore_noise: bool = False) -> list[tuple[str, str, int, int, bytes, bool]]:
    """Parse Wireshark exported text packet dump."""
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\r?\n(?=No\.\s+Time)", text)
    results: list[tuple[str, str, int, int, bytes, bool]] = []

    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        hdr = lines[1].strip()
        parts = hdr.split()
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pkt_no = parts[0]
        ts = parts[1]
        if "Sent " in hdr:
            direction = "TX"
        elif "Rcvd " in hdr:
            direction = "RX"
        else:
            direction = "??"

        hex_bytes: list[str] = []
        for ln in lines[2:]:
            m = re.match(r"^[0-9a-fA-F]{4}\s+((?:[0-9a-fA-F]{2}\s+)+)", ln)
            if m:
                hex_bytes.extend(m.group(1).split())
        if not hex_bytes:
            continue
        raw = bytes.fromhex("".join(hex_bytes))
        for rtype, cmd_id, frame, is_relayed in extract_race_frames(raw):
            if ignore_noise and cmd_id in NOISY_CMDS:
                continue
            results.append((f"#{pkt_no:>4} t={ts:>9}", direction, rtype, cmd_id, frame, is_relayed))
    return results


def parse_btsnoop(path: Path, ignore_noise: bool = False) -> list[tuple[str, str, int, int, bytes, bool]]:
    """Parse Android btsnoop_hci.log (RFC 1761) binary capture."""
    data = path.read_bytes()
    if len(data) < 16 or data[:8] != b"btsnoop\x00":
        raise ValueError("Not a valid btsnoop_hci.log file (missing 'btsnoop\\0' header).")

    offset = 16
    pkt_idx = 0
    results: list[tuple[str, str, int, int, bytes, bool]] = []
    t0_us: int | None = None

    while offset + 24 <= len(data):
        _orig_len, incl_len, flags, _drops, ts_us = struct.unpack(">IIIIQ", data[offset : offset + 24])
        offset += 24
        pkt = data[offset : offset + incl_len]
        offset += incl_len
        pkt_idx += 1
        if t0_us is None:
            t0_us = ts_us
        rel_s = (ts_us - t0_us) / 1_000_000.0
        direction = "RX" if (flags & 0x01) else "TX"
        # Filter to HCI ACL Data packets (H4 type 0x02)
        if not pkt or pkt[0] != 0x02:
            continue
        for rtype, cmd_id, frame, is_relayed in extract_race_frames(pkt):
            if ignore_noise and cmd_id in NOISY_CMDS:
                continue
            results.append((f"#{pkt_idx:>5} t={rel_s:8.3f}s", direction, rtype, cmd_id, frame, is_relayed))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract Airoha RACE 05 5A / 05 5B / 05 5D frames (for EQ / Sound Personalisation discovery)."
    )
    parser.add_argument("capture", type=Path, help="Path to Wireshark .txt dump or btsnoop_hci.log")
    parser.add_argument(
        "--hide-noise",
        action="store_true",
        help="Hide repetitive battery (0x0CD6), NVKey (0x0A00), and FOTA frames",
    )
    args = parser.parse_args(argv)

    path: Path = args.capture
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        return 1

    header = path.read_bytes()[:8]
    if header == b"btsnoop\x00":
        print(f"Parsing btsnoop_hci.log: {path}")
        frames = parse_btsnoop(path, ignore_noise=args.hide_noise)
    else:
        print(f"Parsing Wireshark text dump: {path}")
        frames = parse_wireshark_text(path, ignore_noise=args.hide_noise)

    print(f"Found {len(frames)} RACE frames.\n")
    print("=== TIMELINE ===")
    unique_tx: dict[str, str] = {}
    eq_candidates: list[str] = []

    for stamp, direction, rtype, cmd_id, frame, is_relayed in frames:
        rtag = " (RELAY)" if is_relayed else ""
        label = KNOWN_CMD_NAMES.get(cmd_id, f"UNKNOWN_0x{cmd_id:04X}")
        hx = frame.hex(" ")
        print(f"{stamp}  {direction}{rtag:<8} 0x{rtype:02X} cmd=0x{cmd_id:04X}  {hx:<44}  {label}")
        if direction == "TX" and not is_relayed and rtype == 0x5A:
            compact = frame.hex().upper()
            unique_tx.setdefault(compact, f"0x{cmd_id:04X} ({label})")
            if cmd_id not in NOISY_CMDS and cmd_id not in (0x0901, 0x0D01):
                if compact not in eq_candidates:
                    eq_candidates.append(compact)

    print("\n=== UNIQUE OUTGOING (05 5A) COMMANDS ===")
    for compact, desc in unique_tx.items():
        print(f"  {compact:<28}  {desc}")

    print("\n=== EQ / FEATURE CANDIDATES (for protocol_config.json) ===")
    if eq_candidates:
        for compact in eq_candidates:
            print(f"  {compact}")
    else:
        print("  (none beyond handshake/battery/mode poll)")

    print("\n=== SUGGESTED CAPTURE STEPS (if EQ opcodes are still missing) ===")
    print("  1. Connect Pixel 9a -> boAt Hearables -> Nirvana Lucid.")
    print("  2. Start HCI snoop log (or Wireshark live capture on RFCOMM Ch. 3).")
    print("  3. Wait 5s, then perform with 3s pauses between each action:")
    print("     - Toggle Sound Personalisation OFF -> ON")
    print("     - Select Softer -> Recommended -> Richer")
    print("     - Drag Intensity slider: 100% -> 50% -> 0% -> 75%")
    print("  4. Re-run this script with --hide-noise on the saved capture.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
