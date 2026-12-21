# Nirvana Lucid Control (Windows 11)

Dark & Zinc White Windows 11 desktop application, floating taskbar flyout widget, Dynamic Island / Notch overlay, and system tray utility for **boAt Nirvana Lucid** earbuds over Bluetooth Classic RFCOMM Channel 3 (Airoha `AB1562EU` RACE protocol) and passive Google Fast Pair BLE (`0xFE2C`).

## Features

- **Synchronized Battery Telemetry**: Unified Left / Case / Right rings with 12 o'clock status badges, RFCOMM Primary (`0x0CD6`) + Partner relay (`0x0D01`) polling, passive Fast Pair `0xFE2C` case & charging detection, and runtime ETA estimation.
- **Official Nirvana Lucid Themes**: Black & Gunmetal dark palette and Pure White & Zinc White light palette (plus automatic Windows `System` theme matching) applied synchronously across the main window, tray menu, and flyout.
- **Floating Taskbar Flyout**: Tray-anchored quick panel with live SpeakThru toggle, mode status indicators, Windows master volume & output switcher, and full-bleed Spotify-style Now Playing card with seek & SMTC Shuffle.
- **Decoupled Dynamic Island / Notch Overlay**: Compact media pill with app icon, playback controls, swipe-outside-to-collapse, 3-ring battery popover, multi-session switcher `[>]`, and five independent backdrop styles (`Solid`, `Transparent`, `Translucent`, `Tint`, `Glass`).
- **10-Band Equalizer & Auto-EQ**: Graphic EQ with built-in/custom presets, optional Equalizer APO export/sync, and per-app preset rules.

## Screenshots

### Desktop App
| Overview (Dark — Black & Gunmetal) | Overview (Light — White & Zinc White) |
| --- | --- |
| ![Overview Dark](docs/screenshots/overview_dark.png) | ![Overview Light](docs/screenshots/overview_light.png) |

| Modes | Sound EQ |
| --- | --- |
| ![Modes](docs/screenshots/modes_dark.png) | ![Sound EQ](docs/screenshots/sound_eq_dark.png) |

| Personalise | Protocol Lab |
| --- | --- |
| ![Personalise](docs/screenshots/personalise_dark.png) | ![Protocol Lab](docs/screenshots/protocol_lab_dark.png) |

### Taskbar Flyout
| Flyout (Dark — Black & Gunmetal) | Flyout (Light — White & Zinc White) |
| --- | --- |
| ![Flyout Dark](docs/screenshots/flyout_dark.png) | ![Flyout Light](docs/screenshots/flyout_light.png) |

### Dynamic Island / Notch
| Collapsed | Opened Media |
| --- | --- |
| ![Notch Collapsed](docs/screenshots/notch_collapsed.png) | ![Notch Opened](docs/screenshots/notch_opened.png) |

| Battery Popover | Backdrop Styles Comparison |
| --- | --- |
| ![Notch Battery](docs/screenshots/notch_battery.png) | ![Notch Styles](docs/screenshots/notch_styles.png) |

## Quick Start

```powershell
# Launch using the project virtual environment (Python 3.12)
.\.venv\Scripts\python.exe main.py

# Run UI, Flyout, and Notch overlay in offline demo mode (no hardware required)
.\.venv\Scripts\python.exe main.py --demo

# Start minimized directly to the system tray
.\.venv\Scripts\python.exe main.py --minimized
```

## Configuration & Privacy

- Device preferences, Bluetooth MAC address, theme settings, and cached Fast Pair state are stored locally in `config.json` (git-ignored for privacy).
- On first run, open **Personalise** (or edit `config.json` in the repository root) and set your earbuds' Bluetooth MAC address (`XX:XX:XX:XX:XX:XX`) and RFCOMM channel (`3`).
- Additional verified EQ or mode setter opcodes can be mapped in `protocol_config.json`. Unsafe `0x0900` commands remain blocked by default.

## Bluetooth Notes

- Only one host/app can hold RFCOMM Channel 3 at a time. Close the mobile companion app if `WinError 10048` occurs.
- A single-instance `QLockFile` guard prevents duplicate desktop instances from competing for Channel 3.
