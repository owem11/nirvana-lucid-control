"""Spotify-style 6-band graphic EQ definitions, profiles, presets, and Equalizer APO formatting."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

EQ_BAND_FREQS: list[int] = [60, 150, 400, 1000, 2400, 15000]
EQ_BAND_LABELS: list[str] = ["60 Hz", "150 Hz", "400 Hz", "1 kHz", "2.4 kHz", "15 kHz"]
EQ_MIN_DB = -12.0
EQ_MAX_DB = 12.0

EQ_PROFILE_NAMES: tuple[str, ...] = ("Music", "Game", "Custom")
EQ_SOUND_PRESETS: tuple[str, ...] = ("Softer", "Recommended", "Richer")

# Distinct, tasteful, audible curves for [60 Hz, 150 Hz, 400 Hz, 1 kHz, 2.4 kHz, 15 kHz]
BUILTIN_EQ_PRESETS: dict[str, list[float]] = {
    "Music":       [2.5,  1.5, -0.5,  0.5,  1.5,  2.5],
    "Game":        [-2.0, -1.0,  1.0,  3.5,  4.5,  2.0],
    "Softer":      [1.0,  1.5,  1.0,  0.0, -1.5, -2.5],
    "Recommended": [2.0,  1.5,  0.0,  0.5,  2.0,  1.5],
    "Richer":      [4.5,  3.0, -0.5,  0.5,  2.5,  3.5],
    "Flat":        [0.0,  0.0,  0.0,  0.0,  0.0,  0.0],
}


def clamp_db(val: float) -> float:
    return round(max(EQ_MIN_DB, min(EQ_MAX_DB, float(val))), 1)


def sanitize_bands(values: Any) -> list[float]:
    """Normalize a band list into the 6 Spotify-style bands (converting legacy 10-band arrays)."""
    if isinstance(values, (list, tuple)):
        if len(values) == len(EQ_BAND_FREQS):
            return [clamp_db(v) for v in values]
        if len(values) == 10:
            # Map legacy [32,64,125,250,500,1k,2k,4k,8k,16k] -> [60,150,400,1k,2.4k,15k]
            return [
                clamp_db(values[1]),
                clamp_db(values[2]),
                clamp_db(values[4]),
                clamp_db(values[5]),
                clamp_db((float(values[6]) + float(values[7])) / 2.0),
                clamp_db(values[9]),
            ]
    return [0.0] * len(EQ_BAND_FREQS)


def compute_auto_preamp(bands_db: list[float]) -> float:
    """Compute safe negative preamp headroom to prevent digital clipping on positive boosts."""
    clean = sanitize_bands(bands_db)
    peak = max(0.0, *clean)
    return round(-peak, 1) if peak > 0.0 else 0.0


def _clean_device_filter(name: str) -> str:
    txt = re.sub(r"[\r\n\"']+", " ", str(name or "")).strip()
    return txt


def format_equalizer_apo(
    bands_db: list[float],
    preamp_db: float | None = None,
    enabled: bool = True,
    preset_name: str = "Custom",
    device_name: str = "",
) -> str:
    """Generate a valid Equalizer APO include file with auto preamp headroom and optional Device match."""
    clean_bands = sanitize_bands(bands_db)
    preamp = compute_auto_preamp(clean_bands) if preamp_db is None else clamp_db(preamp_db)
    header = [
        "# Nirvana Lucid Control EQ",
        f"# Preset: {preset_name}",
        f"# Status: {'Enabled' if enabled else 'Bypassed'}",
        "",
    ]
    dev_filter = _clean_device_filter(device_name)
    if dev_filter:
        header.append(f"Device: {dev_filter}")
    if not enabled:
        header.append("Preamp: 0.0 dB")
        return "\n".join(header) + "\n"

    lines = header + [f"Preamp: {preamp:+.1f} dB"]
    pair_tokens = [f"{freq} {gain:+.1f}" for freq, gain in zip(EQ_BAND_FREQS, clean_bands)]
    lines.append("GraphicEQ: " + "; ".join(pair_tokens))
    return "\n".join(lines) + "\n"


def write_equalizer_apo_file(
    path: Path,
    bands_db: list[float],
    preamp_db: float | None = None,
    enabled: bool = True,
    preset_name: str = "Custom",
    device_name: str = "",
) -> tuple[bool, str]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            format_equalizer_apo(bands_db, preamp_db, enabled, preset_name, device_name),
            encoding="utf-8",
        )
        return True, f"Wrote Equalizer APO config to {path.name}"
    except OSError as exc:
        return False, f"Failed writing APO file: {exc}"


def export_eq_json(
    path: Path,
    bands_db: list[float],
    preamp_db: float,
    preset_name: str,
    custom_presets: dict[str, list[float]],
) -> tuple[bool, str]:
    payload = {
        "schema": "nirvana-lucid-eq-v2",
        "preset": preset_name,
        "preamp_db": clamp_db(preamp_db),
        "freqs_hz": EQ_BAND_FREQS,
        "bands_db": sanitize_bands(bands_db),
        "custom_presets": {k: sanitize_bands(v) for k, v in custom_presets.items()},
    }
    try:
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return True, f"Exported EQ JSON to {path.name}"
    except OSError as exc:
        return False, f"Failed exporting JSON: {exc}"


def import_eq_json(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, "JSON root must be an object."
        bands = sanitize_bands(data.get("bands_db"))
        preamp = clamp_db(float(data.get("preamp_db", compute_auto_preamp(bands))))
        preset = str(data.get("preset", "Custom") or "Custom")
        custom_raw = data.get("custom_presets", {})
        custom: dict[str, list[float]] = {}
        if isinstance(custom_raw, dict):
            for k, v in custom_raw.items():
                if isinstance(k, str) and isinstance(v, list):
                    custom[k] = sanitize_bands(v)
        return {
            "preset": preset,
            "preamp_db": preamp,
            "bands_db": bands,
            "custom_presets": custom,
        }, ""
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return None, f"Could not import EQ JSON: {exc}"
