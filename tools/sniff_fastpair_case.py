r"""Live Google Fast Pair BLE (0xFE2C) sniffer for confirming Nirvana Lucid Case battery bytes.

Usage:
    .\.venv\Scripts\python.exe tools\sniff_fastpair_case.py
    .\.venv\Scripts\python.exe tools\sniff_fastpair_case.py --seconds 45
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.protocol.fastpair_watcher import FASTPAIR_SERVICE_UUID, parse_fastpair_service_data


async def sniff(duration: int, show_all: bool) -> int:
    try:
        from bleak import BleakScanner
    except ImportError:
        print("bleak is not installed. Run: .\\.venv\\Scripts\\python.exe -m pip install bleak", file=sys.stderr)
        return 1

    print(f"Scanning for Google Fast Pair BLE 0xFE2C advertisements for {duration}s...")
    print("Open and close your boAt Nirvana Lucid charging case lid while watching below.\n")
    seen_count = 0
    seen_by_addr: dict[str, set[str]] = {}

    def _cb(device, adv_data) -> None:
        nonlocal seen_count
        svc = getattr(adv_data, "service_data", None) or {}
        payload = svc.get(FASTPAIR_SERVICE_UUID)
        if not payload:
            return
        addr = str(getattr(device, "address", "") or "").upper()
        name = str(getattr(device, "name", "") or getattr(adv_data, "local_name", "") or "")
        rssi = getattr(adv_data, "rssi", None)
        hx = bytes(payload).hex(" ")
        prev = seen_by_addr.setdefault(addr, set())
        if not show_all and hx in prev:
            return
        prev.add(hx)
        seen_count += 1
        reading = parse_fastpair_service_data(bytes(payload), address=addr, rssi=rssi)
        ts = time.strftime("%H:%M:%S")
        name_tag = f" ({name})" if name else ""
        if reading is not None:
            chg_c = " [CHG]" if reading.case_charging else ""
            chg_l = " [CHG]" if reading.left_charging else ""
            chg_r = " [CHG]" if reading.right_charging else ""
            print(
                f"[{ts}] {addr}{name_tag}  RSSI={rssi}  raw={hx}\n"
                f"           -> L={reading.left_pct}%{chg_l}  R={reading.right_pct}%{chg_r}  "
                f"Case={reading.case_pct}%{chg_c}  show={reading.show_ui}"
            )
        else:
            print(f"[{ts}] {addr}{name_tag}  RSSI={rssi}  raw={hx}  (no battery TLV block)")

    try:
        scanner = BleakScanner(detection_callback=_cb, service_uuids=[FASTPAIR_SERVICE_UUID])
        await scanner.start()
        try:
            await asyncio.sleep(duration)
        finally:
            await scanner.stop()
    except Exception as exc:
        print(f"BLE scan error: {exc}", file=sys.stderr)
        return 2

    print(f"\nDone. Captured {seen_count} unique 0xFE2C payload(s) across {len(seen_by_addr)} BLE address(es).")
    if seen_by_addr:
        print("Tip: Copy the confirmed Nirvana Lucid BLE address into config.json -> fastpair_filter_address")
        print("     so the desktop app ignores neighboring Fast Pair earbuds.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sniff nearby Google Fast Pair 0xFE2C BLE case battery ads.")
    parser.add_argument("--seconds", type=int, default=30, help="Scan duration in seconds (default: 30)")
    parser.add_argument("--all", action="store_true", help="Print repeated identical payloads too")
    args = parser.parse_args()
    return asyncio.run(sniff(max(5, args.seconds), args.all))


if __name__ == "__main__":
    raise SystemExit(main())
