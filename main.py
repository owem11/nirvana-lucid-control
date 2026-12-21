"""Entry point for boAt Nirvana Lucid Control (Windows 11 Desktop, Flyout & System Tray)."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import signal
import sys
import tempfile
import threading
import traceback
from pathlib import Path

from PyQt6.QtCore import QLockFile, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QMessageBox

# Ensure project root is importable when launched from any cwd
ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.paths import get_appdata_dir, is_frozen, resource_path
from app.version import APP_AUMID, APP_NAME, APP_VERSION


class _LogStream:
    """Minimal file-like adapter directing print()/stdout/stderr into a RotatingFileHandler."""

    def __init__(self, logger: logging.Logger, level: int = logging.INFO) -> None:
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.rstrip("\r")
            if line:
                self._logger.log(self._level, line)
        return len(data)

    def flush(self) -> None:
        if self._buf:
            line = self._buf.rstrip("\r\n")
            self._buf = ""
            if line:
                self._logger.log(self._level, line)


def _install_frozen_logging_and_crash_hooks() -> tuple[Path, Path]:
    """Redirect None stdout/stderr to rotating app.log and log uncaught tracebacks to crash.log."""
    data_dir = get_appdata_dir(ensure=True)
    app_log = data_dir / "app.log"
    crash_log = data_dir / "crash.log"

    if is_frozen():
        logger = logging.getLogger("lucid")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = RotatingFileHandler(
                str(app_log),
                maxBytes=1_000_000,
                backupCount=2,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            logger.addHandler(handler)
        if sys.stdout is None:
            sys.stdout = _LogStream(logger, logging.INFO)  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = _LogStream(logger, logging.ERROR)  # type: ignore[assignment]

        def _append_crash(header: str, exc_type, exc_val, exc_tb) -> None:
            tb_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            try:
                with crash_log.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n=== {header} ===\n{tb_text}\n")
            except OSError:
                pass
            try:
                logger.error("%s: %s", header, tb_text.strip())
            except Exception:
                pass

        def _sys_excepthook(exc_type, exc_val, exc_tb) -> None:
            _append_crash("Uncaught Exception", exc_type, exc_val, exc_tb)
            try:
                if QApplication.instance() is not None:
                    QMessageBox.critical(
                        None,
                        APP_NAME,
                        f"A fatal error occurred while running {APP_NAME}.\n\nDetails were saved to:\n{crash_log}",
                    )
            except Exception:
                pass

        def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
            tname = args.thread.name if args.thread is not None else "unknown"
            _append_crash(f"Thread Exception ({tname})", args.exc_type, args.exc_value, args.exc_traceback)

        sys.excepthook = _sys_excepthook
        threading.excepthook = _thread_excepthook

    return app_log, crash_log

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
    _app_log, _crash_log = _install_frozen_logging_and_crash_hooks()
    args = parse_args(argv if argv is not None else sys.argv[1:])

    # Set Windows AppUserModelID BEFORE instantiating QApplication so taskbar uses earbuds icon
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_AUMID)
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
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
    ico_path = resource_path("assets/app_icon.ico")
    if ico_path.exists():
        app.setWindowIcon(QIcon(str(ico_path)))
    else:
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
