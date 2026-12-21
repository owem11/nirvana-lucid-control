"""Dynamic QSystemTrayIcon controller for Nirvana Lucid."""

from __future__ import annotations

from PyQt6.QtCore import QObject, QRect, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from app.core.config_manager import ConfigManager
from app.core.image_assets import render_tray_icon
from app.protocol.constants import MODE_INFO, MODE_KEY_TO_CODE
from app.ui.theme import effective_accent, repolish_widget_tree, resolve_palette


class TrayController(QObject):
    """Owns the dynamic tray icon, tooltip, left-click flyout trigger, and context menu."""

    flyout_toggle_requested = pyqtSignal(QRect)
    open_app_requested = pyqtSignal()
    speakthru_toggle_requested = pyqtSignal()
    refresh_battery_requested = pyqtSignal()
    mode_switch_requested = pyqtSignal(str)
    demo_mode_toggled = pyqtSignal(bool)
    startup_toggled = pyqtSignal(bool)
    show_notch_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    def __init__(self, config_manager: ConfigManager, parent=None) -> None:
        super().__init__(parent)
        self._cfg = config_manager
        self._battery: int | None = None
        self._mode_key: str = "unknown"
        self._connected: bool = False
        self._status_text: str = "Disconnected"
        self._eta_text: str = ""

        self.tray = QSystemTrayIcon(self)
        self.menu = QMenu()
        self._mode_actions: dict[str, QAction] = {}
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

        self.refresh_visuals()

    def apply_theme(self) -> None:
        pal = resolve_palette(str(self._cfg.get("theme_mode", "dark")))
        accent = str(self._cfg.get("accent_color", "#F4F4F5"))
        repolish_widget_tree(self.menu, pal, accent)
        repolish_widget_tree(self.mode_menu, pal, accent)
        self.refresh_visuals()

    def _build_menu(self) -> None:
        self.act_open = QAction("Open Full App", self.menu)
        self.act_open.triggered.connect(self.open_app_requested.emit)
        self.menu.addAction(self.act_open)

        self.act_show_notch = QAction("Show Notch", self.menu)
        self.act_show_notch.triggered.connect(self.show_notch_requested.emit)
        self.menu.addAction(self.act_show_notch)

        self.menu.addSeparator()

        self.act_speakthru = QAction("Toggle SpeakThru", self.menu)
        self.act_speakthru.triggered.connect(self.speakthru_toggle_requested.emit)
        self.menu.addAction(self.act_speakthru)

        self.act_refresh = QAction("Refresh Battery", self.menu)
        self.act_refresh.triggered.connect(self.refresh_battery_requested.emit)
        self.menu.addAction(self.act_refresh)

        self.mode_menu = QMenu("Switch Mode", self.menu)
        for key, label in (
            ("normal", "Normal"),
            ("anc", "ANC"),
            ("ambient", "Ambient"),
            ("speakthru", "SpeakThru"),
        ):
            act = QAction(label, self.mode_menu)
            act.triggered.connect(lambda _=False, k=key: self.mode_switch_requested.emit(k))
            self._mode_actions[key] = act
            self.mode_menu.addAction(act)
        self.menu.addMenu(self.mode_menu)
        self.sync_mode_menu_enabled()

        self.menu.addSeparator()

        self.act_demo = QAction("Demo Mode", self.menu)
        self.act_demo.setCheckable(True)
        self.act_demo.setChecked(bool(self._cfg.get("demo_mode", False)))
        self.act_demo.toggled.connect(self.demo_mode_toggled.emit)
        self.menu.addAction(self.act_demo)

        self.act_startup = QAction("Launch on Startup", self.menu)
        self.act_startup.setCheckable(True)
        self.act_startup.setChecked(bool(self._cfg.get("launch_on_startup", False)))
        self.act_startup.toggled.connect(self.startup_toggled.emit)
        self.menu.addAction(self.act_startup)

        self.menu.addSeparator()

        self.act_quit = QAction("Quit", self.menu)
        self.act_quit.triggered.connect(self.quit_requested.emit)
        self.menu.addAction(self.act_quit)

    def set_notch_suppressed(self, suppressed: bool) -> None:
        self.act_show_notch.setText("Show Notch (Hidden 1h)" if suppressed else "Show Notch")

    def sync_mode_menu_enabled(self) -> None:
        """Enable Switch Mode submenu entries only when a valid hex command is configured."""
        for key, act in self._mode_actions.items():
            has_cmd = bool(self._cfg.get_mode_setter_hex(key))
            act.setEnabled(has_cmd)
            if not has_cmd:
                act.setToolTip("No setter hex configured in protocol_config.json")

    def show(self) -> None:
        self.tray.show()

    def hide(self) -> None:
        self.tray.hide()

    def geometry(self) -> QRect:
        return self.tray.geometry()

    def update_state(
        self,
        battery_pct: int | None,
        mode_key: str,
        connected: bool,
        status_text: str,
        eta_text: str = "",
    ) -> None:
        self._battery = battery_pct
        self._mode_key = mode_key
        self._connected = connected
        self._status_text = status_text
        self._eta_text = eta_text
        self.act_speakthru.setEnabled(connected)
        self.act_refresh.setEnabled(connected)
        self.mode_menu.setEnabled(connected)
        self.refresh_visuals()

    def apply_theme(self) -> None:
        pal = resolve_palette(str(self._cfg.get("theme_mode", "dark")))
        accent = str(self._cfg.get("accent_color", "#F4F4F5"))
        repolish_widget_tree(self.menu, pal, accent)
        repolish_widget_tree(self.mode_menu, pal, accent)
        self.refresh_visuals()

    def sync_toggles(self, demo_mode: bool, startup_enabled: bool) -> None:
        self.act_demo.blockSignals(True)
        self.act_demo.setChecked(demo_mode)
        self.act_demo.blockSignals(False)

        self.act_startup.blockSignals(True)
        self.act_startup.setChecked(startup_enabled)
        self.act_startup.blockSignals(False)

    def refresh_visuals(self) -> None:
        pal = resolve_palette(str(self._cfg.get("theme_mode", "dark")))
        accent = effective_accent(str(self._cfg.get("accent_color", "#F4F4F5")), pal)
        style = str(self._cfg.get("tray_icon_style", "ring"))
        icon = render_tray_icon(
            battery_pct=self._battery,
            mode_key=self._mode_key,
            connected=self._connected,
            accent_hex=accent,
            style=style,
            is_light=pal.is_light,
        )
        self.tray.setIcon(icon)

        name = str(self._cfg.get("device_name", "") or "Nirvana Lucid").strip()
        short_name = name or "Nirvana Lucid"
        batt_str = "--" if self._battery is None else f"{self._battery}%"
        mode_code = MODE_KEY_TO_CODE.get(self._mode_key)
        mode_str = MODE_INFO[mode_code]["name"] if mode_code in MODE_INFO else (
            "Disconnected" if not self._connected else "Synced"
        )
        if not self._connected:
            status_word = self._status_text if self._status_text in (
                "Connecting...",
                "Audio connected — controls unavailable",
                "Connection Busy",
                "Generic Device",
            ) else "Disconnected"
            tooltip = f"{short_name} — {status_word}"
        else:
            eta_part = f" | {self._eta_text}" if (self._eta_text and "left" in self._eta_text) else ""
            tooltip = f"{short_name} — {batt_str} | {mode_str}{eta_part}"
        self.tray.setToolTip(tooltip[:127])

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.flyout_toggle_requested.emit(self.tray.geometry())
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_app_requested.emit()
