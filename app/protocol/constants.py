"""Verified Airoha RACE protocol constants for boAt Nirvana Lucid (AB1562EU)."""

from __future__ import annotations

DEVICE_MAC_DEFAULT = ""
RFCOMM_CHANNEL_DEFAULT = 3
DEFAULT_DEVICE_NAME = "Nirvana Lucid"

# Airoha RACE framing bytes
RACE_HEAD_BYTE = 0x05
RACE_TYPE_CMD_EXPECTS_RESP = 0x5A
RACE_TYPE_RESP = 0x5B
RACE_TYPE_CMD_NO_RESP = 0x5C
RACE_TYPE_IND = 0x5D
RACE_VALID_TYPES = (
    RACE_TYPE_CMD_EXPECTS_RESP,
    RACE_TYPE_RESP,
    RACE_TYPE_CMD_NO_RESP,
    RACE_TYPE_IND,
)

# RACE Command IDs (little-endian 16-bit on the wire at bytes 4..5)
CMD_FEATURE_TOGGLE_ALT = 0x0100   # Captured in boat_ch3.txt (#777/#817), unconfirmed feature
CMD_FEATURE_GET_ALT = 0x0101      # Captured in boat_ch3.txt (#684/#688/#701), sub 0x02 returned 0x64
CMD_FEATURE_SET = 0x0320          # 20 03 <sub_id> <val> -> 03 01 = SpeakThru ON, 03 00 = OFF
CMD_FEATURE_GET = 0x0321          # 21 03 <sub_id>
CMD_MODE_POLL = 0x0901            # 01 09 05 00 00 00 GET candidate; 05 5D ... 01 09 05 00 00 XX NOTIF
CMD_NVKEY_READ = 0x0A00
CMD_BATTERY_GET = 0x0CD6          # d6 0c 00
CMD_AWS_GET_PARTNER = 0x0D00      # 00 0d -> partner route bytes (e.g. 05 26)
CMD_AWS_RELAY = 0x0D01            # 01 0d <dst_type> <dst_id> <inner_race_frame>
CMD_FOTA_VERSION = 0x1C07
CMD_FOTA_CUSTOMER_INFO = 0x1C09
IND_FEATURE_ALT = 0x0024          # 24 00 02 01 01 XX notification paired with 0x0100

# Dead-end / forbidden command IDs
CMD_FORBIDDEN_0900 = 0x0900       # Stub/echo ACK handler; can stall 0x2003 until case power-cycle!
CMD_DEAD_END_0902 = 0x0902        # Returns 0xff unsupported
CMD_DEAD_END_0906 = 0x0906        # Returns 0xff unsupported

# Verified outgoing commands (hex strings without spaces)
CMD_HEX_SPEAKTHRU_ON = "055A040020030301"
CMD_HEX_SPEAKTHRU_OFF = "055A040020030300"
CMD_HEX_BATTERY_QUERY = "055A0300D60C00"
CMD_HEX_MODE_POLL = "055A0600010905000000"
CMD_HEX_PARTNER_ROUTE_QUERY = "055A0200000D"

# Exact notification marker prefixes (used for fallback scanning)
MODE_NOTIF_PREFIX = bytes.fromhex("055D06000109050000")
MODE_POLL_RESP_PREFIX = bytes.fromhex("055B08000109050000")
BATTERY_NOTIF_PREFIX = bytes.fromhex("055D0500D60C0000")

# Verified Listening Mode codes
MODE_NORMAL = 0x00
MODE_ANC = 0x03
MODE_AMBIENT = 0x0A
MODE_SPEAKTHRU = 0x0B

MODE_INFO: dict[int, dict[str, str]] = {
    MODE_NORMAL: {
        "key": "normal",
        "name": "Normal",
        "short": "Normal",
        "desc": "ANC Off (Balanced passive isolation)",
    },
    MODE_ANC: {
        "key": "anc",
        "name": "ANC",
        "short": "ANC",
        "desc": "Active Noise Cancellation On",
    },
    MODE_AMBIENT: {
        "key": "ambient",
        "name": "Ambient",
        "short": "Ambient",
        "desc": "Ambient transparency pass-through",
    },
    MODE_SPEAKTHRU: {
        "key": "speakthru",
        "name": "SpeakThru",
        "short": "SpeakThru",
        "desc": "Voice-aware SpeakThru mode (PC controllable)",
    },
}

MODE_KEY_TO_CODE: dict[str, int] = {
    info["key"]: code for code, info in MODE_INFO.items()
}

# Known non-working / warned hex patterns for Diagnostics safety checks
FORBIDDEN_CMD_IDS = {CMD_FORBIDDEN_0900}
DEAD_END_CMD_IDS = {CMD_DEAD_END_0902, CMD_DEAD_END_0906}
WARNED_HEX_PREFIXES: dict[str, str] = {
    "055A040020030302": "Behaves identically to 0301 (1-bit SpeakThru toggle).",
    "055A040020030303": "Behaves identically to 0301 (1-bit SpeakThru toggle).",
    "055A040020030304": "Behaves identically to 0301 (1-bit SpeakThru toggle).",
    "055A0400200300": "Tested sub-ID 0x00: zero mode change.",
    "055A0400200301": "Tested sub-ID 0x01: zero mode change.",
    "055A0400200302": "Tested sub-ID 0x02: zero mode change.",
    "055A0400200304": "Tested sub-ID 0x04: zero mode change.",
    "055A0400200305": "Tested sub-ID 0x05: zero mode change.",
    "055A0400200306": "Tested sub-ID 0x06: zero mode change.",
    "055A0400200307": "Tested sub-ID 0x07: zero mode change.",
    "055A0400200308": "Tested sub-ID 0x08: zero mode change.",
    "055A0400000101": (
        "Confirmed zero mode change (candidate toggle from boat_ch3.txt #777/#817; "
        "emits 0x0024 notif, NOT ANC/Ambient/BEAST mode)."
    ),
}

# Reconnect exponential backoff schedule (seconds)
RECONNECT_BACKOFF_SECONDS = (4.0, 8.0, 15.0)
CONNECT_TIMEOUT_SECONDS = 10.0
READ_TIMEOUT_SECONDS = 0.5
BATTERY_POLL_INTERVAL_SECONDS = 60.0

# Safety limit for rolling RX buffer
MAX_RX_BUFFER_BYTES = 16384


def normalize_hex(hex_str: str) -> str:
    """Strip whitespace/0x markers and return uppercase compact hex string."""
    cleaned = hex_str.replace("0x", "").replace("0X", "")
    return "".join(cleaned.split()).upper()


def format_hex(data: bytes) -> str:
    """Format bytes as spaced lowercase hex."""
    return data.hex(" ")


def build_relay_command(route_bytes: bytes, inner_frame: bytes) -> bytes:
    """Wrap an inner RACE frame inside an Airoha 0x0D01 partner relay command.

    Matches captured packet #669 in boat_ch3.txt:
    05 5a 0b 00 01 0d [05 26] [05 5a 03 00 d6 0c 00]
    """
    if len(route_bytes) != 2:
        raise ValueError("Partner route bytes must be exactly 2 bytes (dst_type, dst_id).")
    body = bytes((0x01, 0x0D)) + route_bytes + inner_frame
    length_le = len(body).to_bytes(2, "little")
    return bytes((RACE_HEAD_BYTE, RACE_TYPE_CMD_EXPECTS_RESP)) + length_le + body


def classify_outgoing_hex(hex_str: str) -> tuple[str, str]:
    """Return (level, reason) where level is 'ok', 'warn', 'danger', or 'invalid'."""
    norm = normalize_hex(hex_str)
    if not norm:
        return "invalid", "Empty hex command."
    if len(norm) % 2 != 0:
        return "invalid", "Hex string must have an even number of characters."
    try:
        raw = bytes.fromhex(norm)
    except ValueError:
        return "invalid", "Invalid hexadecimal characters."

    if len(raw) >= 6 and raw[0] == RACE_HEAD_BYTE:
        cmd_id = int.from_bytes(raw[4:6], "little")
        if cmd_id in FORBIDDEN_CMD_IDS:
            return (
                "danger",
                "BLOCKED BY DEFAULT (0x0900): Stub/echo handler that does NOT change modes "
                "and previously stalled 0x2003 until the earbuds were power-cycled in the case.",
            )
        if cmd_id in DEAD_END_CMD_IDS:
            return (
                "warn",
                f"Dead-end opcode 0x{cmd_id:04X}: previously returned 0xFF (unsupported).",
            )

    for prefix, reason in WARNED_HEX_PREFIXES.items():
        if norm.startswith(prefix):
            return "warn", reason

    return "ok", ""
