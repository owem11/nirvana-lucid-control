"""Entry point for boAt Nirvana Lucid Control (Windows 11 Desktop, Flyout & System Tray)."""

from __future__ import annotations

import argparse
import atexit
import signal
import sys
import tempfile
from pathlib import Path

from PyQt6.QtCore import QLockFile, QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

# Ensure project root is importable when launched from any cwd
ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.app_eq_watcher import AppEQWatcher
from app.core.audio_control import SystemAudioController
from app.core.audio_router import AudioRouterWorker
from app.core.bt_devices import BluetoothDevicesWorker
from app.core.config_manager import ConfigManager
from app.core.hotkeys import GlobalHotkeyManager
from app.core.image_assets import make_app_icon
from app.core.media_session import MediaSessionController
from app.protocol.bluetooth_worker import BluetoothWorker
from app.protocol.fastpair_watcher import FastPairWatcher
from app.ui.flyout_widget import FlyoutWidget
from app.ui.island_overlay import DynamicIslandOverlay
from app.ui.main_window import MainWindow
from app.ui.theme import build_stylesheet, resolve_palette
from app.ui.tray import TrayController

SINGLE_INSTANCE_KEY = "LucidControlDesktop_IPC"


def _notify_existing_instance(key: str) -> bool:
    """Return True if another instance is already listening and was asked to focus."""
    sock = QLocalSocket()
    sock.connectToServer(key)
    if sock.waitForConnected(250):
        sock.write(b"SHOW\n")
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def _create_instance_server(key: str, on_activate) -> QLocalServer | None:
    """Create a local IPC server for single-instance enforcement + window raising."""
    QLocalServer.removeServer(key)
    server = QLocalServer()
    if not server.listen(key):
        return None

    def _handle_conn() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.readyRead.connect(lambda: (conn.readAll(), on_activate(), conn.close()))

    server.newConnection.connect(_handle_conn)
    return server


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="boAt Nirvana Lucid Windows 11 Controller")
    parser.add_argument("--demo", action="store_true", help="Run in offline Demo Mode (no RFCOMM connection)")
    parser.add_argument("--minimized", action="store_true", help="Start minimized to the system tray")
    parser.add_argument("--flyout", action="store_true", help="Open the floating taskbar flyout on launch")
    parser.add_argument(
        "--auto-quit-ms",
        type=int,
        default=0,
        help="Optional automated verification timer to quit cleanly after N ms",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    app = QApplication(sys.argv)
    app.setApplicationName("Nirvana Lucid Control")
    app.setQuitOnLastWindowClosed(False)

    # Single-instance guard via QLockFile + IPC (never allow two python/pythonw processes on Ch. 3)
    lock_path = str(Path(tempfile.gettempdir()) / "nirvana_lucid_control.lock")
    lock_file = QLockFile(lock_path)
    lock_file.setStaleLockTime(0)
    if not lock_file.tryLock(100):
        _notify_existing_instance(SINGLE_INSTANCE_KEY)
        print("Nirvana Lucid Control is already running (QLockFile active) — exiting cleanly.")
        return 0

    cfg = ConfigManager()
    demo_mode = bool(args.demo or cfg.get("demo_mode", False))
    print(f"[LucidApp] Startup demo_mode={demo_mode} (arg={args.demo}, cfg={cfg.get('demo_mode', False)})", flush=True)

    accent = str(cfg.get("accent_color", "#F4F4F5"))
    theme_mode = str(cfg.get("theme_mode", "dark"))
    app.setStyleSheet(build_stylesheet(accent, theme_mode))
    app.setWindowIcon(make_app_icon(accent, is_light=resolve_palette(theme_mode).is_light))

    worker = BluetoothWorker(cfg, demo_mode=demo_mode)
    fastpair_watcher = None if demo_mode else FastPairWatcher(
        filter_address=str(cfg.get("fastpair_filter_address", "")),
    )
    bt_devices_worker = BluetoothDevicesWorker(
        lucid_mac=str(cfg.get("mac_address", "") or "").replace(":", ""),
    )
    hotkey_manager = GlobalHotkeyManager()
    audio_worker = AudioRouterWorker(target_name=str(cfg.get("device_name", "") or ""))
    system_audio = SystemAudioController()
    media_session = MediaSessionController(demo_mode=demo_mode)
    app_eq_watcher = AppEQWatcher()
    flyout = FlyoutWidget(accent_hex=accent)
    island_overlay = DynamicIslandOverlay(accent_hex=accent)
    tray = TrayController(cfg)
    window = MainWindow(
        cfg,
        worker,
        flyout,
        tray,
        fastpair_watcher=fastpair_watcher,
        bt_devices_worker=bt_devices_worker,
        hotkey_manager=hotkey_manager,
        audio_worker=audio_worker,
        app_eq_watcher=app_eq_watcher,
        system_audio=system_audio,
        media_session=media_session,
        island_overlay=island_overlay,
    )

    ipc_server = _create_instance_server(SINGLE_INSTANCE_KEY, window.show_and_focus)

    # Clean signal shutdown (SIGINT / SIGTERM)
    def _handle_signal(_sig, _frame) -> None:
        window.quit_application()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    # Keep Python signal handlers responsive inside Qt event loop
    sig_timer = QTimer()
    sig_timer.setInterval(250)
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start()

    tray.show()
    worker.start()
    system_audio.start()
    media_session.start()
    if fastpair_watcher is not None:
        fastpair_watcher.start()

    if not args.minimized:
        window.show_and_focus()
    if args.flyout:
        QTimer.singleShot(450, lambda: flyout.show_near_tray(tray.geometry()))

    if args.auto_quit_ms > 0:
        QTimer.singleShot(args.auto_quit_ms, window.quit_application)

    cleaned = {"done": False}

    def _cleanup() -> None:
        if cleaned["done"]:
            return
        cleaned["done"] = True
        hotkey_manager.shutdown()
        app_eq_watcher.stop()
        system_audio.stop()
        media_session.stop()
        island_overlay.hide_instant()
        if fastpair_watcher is not None:
            fastpair_watcher.stop()
        audio_worker.stop()
        bt_devices_worker.stop()
        worker.stop()
        worker.wait(2500)
        tray.hide()
        if ipc_server is not None:
            ipc_server.close()
        try:
            lock_file.unlock()
        except Exception:
            pass

    atexit.register(_cleanup)
    app.aboutToQuit.connect(_cleanup)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
