"""Main frameless Windows 11 desktop application window for Nirvana Lucid (Phase A)."""

from __future__ import annotations

import html
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QKeySequence, QPixmap, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.app_eq_watcher import AppEQWatcher, DEFAULT_APP_EQ_RULES
from app.core.audio_control import (
    SystemAudioController,
    SystemAudioSnapshot,
    format_output_item_label,
)
from app.core.audio_router import AudioRouterWorker, AudioState, open_sound_settings
from app.core.bt_devices import BluetoothDeviceInfo, BluetoothDevicesWorker
from app.core.config_manager import (
    ConfigManager,
    PROTOCOL_CONFIG_PATH,
    is_startup_enabled,
    set_startup_enabled,
)
from app.core.eq_apo import (
    DEFAULT_APO_CONFIG_TXT,
    detect_equalizer_apo,
    get_configurator_path,
    is_linked_in_config,
    link_into_config_txt,
    link_into_config_txt_elevated,
    open_apo_setup_or_download,
    write_lucid_eq_atomic,
)
from app.core.eq_presets import (
    BUILTIN_EQ_PRESETS,
    EQ_PROFILE_NAMES,
    EQ_SOUND_PRESETS,
    clamp_db,
    compute_auto_preamp,
    sanitize_bands,
)
from app.core.hotkeys import DEFAULT_HOTKEYS, GlobalHotkeyManager, HotkeyStatus
from app.core.image_assets import load_device_pixmap, load_header_logo_pixmap, make_app_icon, remove_alpha_artifacts
from app.core.media_session import MediaSessionController, MediaSessionSnapshot
from app.protocol.bluetooth_worker import BluetoothWorker
from app.protocol.constants import (
    CMD_HEX_BATTERY_QUERY,
    CMD_HEX_MODE_POLL,
    CMD_HEX_PARTNER_ROUTE_QUERY,
    MODE_AMBIENT,
    MODE_ANC,
    MODE_INFO,
    MODE_NORMAL,
    MODE_SPEAKTHRU,
    classify_outgoing_hex,
    normalize_hex,
)
from app.protocol.fastpair_watcher import FastPairBatteryReading, FastPairWatcher
from app.ui.flyout_widget import FlyoutWidget
from app.ui.graphic_eq import GraphicEQWidget
from app.ui.island_overlay import DynamicIslandOverlay
from app.ui.theme import (
    ACCENT_SWATCHES,
    DARK_PALETTE,
    ThemePalette,
    build_qpalette,
    build_stylesheet,
    effective_accent,
    repolish_widget_tree,
    resolve_palette,
)
from app.ui.tray import TrayController
from app.ui.widgets import (
    BatteryDrainChart,
    CircularBatteryRing,
    ConnectionDot,
    DevicePreviewCard,
    HotkeyCaptureEdit,
    ModePill,
    ModernSlider,
    NoScrollComboBox,
    TitleBarIconButton,
    ToggleSwitch,
    VolumeRocker,
)

RESIZE_MARGIN = 6


def _relative_age(ts: float) -> str:
    if ts <= 0:
        return ""
    delta = max(0, int(time.time() - ts))
    if delta < 45:
        return "just now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


@dataclass(slots=True)
class ConnectionState:
    """Canonical connection state driving Sidebar, Overview, Modes, Flyout, Notch, and Tray."""

    kind: str            # 'disconnected' | 'connecting' | 'audio_only' | 'connected' | 'demo' | 'busy' | 'generic'
    label: str
    detail: str
    control_ready: bool
    audio_ready: bool


@dataclass(slots=True)
class BatteryViewState:
    """Resolved physical Left / Right earbud battery state shared by Overview, Flyout, and Notch."""

    left_pct: int | None
    left_charging: bool
    left_connected: bool
    left_status: str   # 'live' | 'charging' | 'in_case' | 'disconnected'
    right_pct: int | None
    right_charging: bool
    right_connected: bool
    right_status: str  # 'live' | 'charging' | 'in_case' | 'disconnected'
    primary_side: str  # 'left' | 'right'
    partner_connected: bool
    reason: str
    hero_primary_pct: int | None
    hero_partner_pct: int | None
    primary_label: str
    partner_label: str


def _valid_pct(val: object) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 100:
        return val
    return None


def resolve_battery_state(
    *,
    mapping: str,
    last_primary_side: str = "left",
    live: bool,
    primary_batt: int | None,
    partner_batt: int | None,
    partner_connected: bool | None = None,
    partner_absent_streak: int = 0,
    fp_left: int | None = None,
    fp_right: int | None = None,
    fp_left_chg: bool = False,
    fp_right_chg: bool = False,
    show_fp_lr: bool = False,
    fp_recent: bool = False,
    prev_dual_left: int | None = None,
    prev_dual_right: int | None = None,
) -> BatteryViewState:
    """3-layer runtime physical-side resolver:
    1. Fast Pair 0xFE2C physical ground truth (dual-bud pct, single-bud charging/None lock, single-bud pct)
    2. Dual-to-single battery continuity fallback (when FE2C is stale/unavailable)
    3. Last confirmed active_primary_side (persisted across lid-close / reconnect)
    """
    fp_l = _valid_pct(fp_left)
    fp_r = _valid_pct(fp_right)
    p_val = _valid_pct(primary_batt)
    q_val = _valid_pct(partner_batt)
    l_chg_fresh = bool(fp_left_chg and (fp_recent or show_fp_lr))
    r_chg_fresh = bool(fp_right_chg and (fp_recent or show_fp_lr))
    base_side = "right" if last_primary_side == "right" else "left"

    if not live:
        if show_fp_lr:
            l_st = "charging" if l_chg_fresh else ("live" if fp_l is not None else "disconnected")
            r_st = "charging" if r_chg_fresh else ("live" if fp_r is not None else "disconnected")
            return BatteryViewState(
                left_pct=fp_l, left_charging=l_chg_fresh, left_connected=(fp_l is not None), left_status=l_st,
                right_pct=fp_r, right_charging=r_chg_fresh, right_connected=(fp_r is not None), right_status=r_st,
                primary_side="left", partner_connected=(fp_l is not None and fp_r is not None), reason="fe2c_offline",
                hero_primary_pct=fp_l, hero_partner_pct=fp_r, primary_label="Left", partner_label="Right",
            )
        p_lbl = "Right" if (mapping == "primary_right" or (mapping == "auto" and base_side == "right")) else "Left"
        q_lbl = "Left" if p_lbl == "Right" else "Right"
        return BatteryViewState(
            left_pct=None, left_charging=False, left_connected=False, left_status="disconnected",
            right_pct=None, right_charging=False, right_connected=False, right_status="disconnected",
            primary_side=p_lbl.lower(), partner_connected=False, reason="offline",
            hero_primary_pct=None, hero_partner_pct=None, primary_label=p_lbl, partner_label=q_lbl,
        )

    eff_partner_conn = (q_val is not None) if partner_connected is None else bool(partner_connected and q_val is not None)
    primary_side = base_side
    reason = "persisted"

    if mapping == "primary_right":
        primary_side, reason = "right", "manual_override"
    elif mapping == "primary_left":
        primary_side, reason = "left", "manual_override"
    else:
        resolved = False
        # Layer 1: Fast Pair 0xFE2C physical ground truth
        if fp_recent:
            if eff_partner_conn and p_val is not None and q_val is not None:
                if fp_l is not None and fp_r is not None and abs(fp_l - fp_r) >= 5:
                    direct_err = abs(p_val - fp_l) + abs(q_val - fp_r)
                    swapped_err = abs(p_val - fp_r) + abs(q_val - fp_l)
                    if swapped_err <= 10 and swapped_err + 3 <= direct_err:
                        primary_side, reason, resolved = "right", "fe2c_dual", True
                    elif direct_err <= 10 and direct_err + 3 <= swapped_err:
                        primary_side, reason, resolved = "left", "fe2c_dual", True
                elif l_chg_fresh != r_chg_fresh:
                    primary_side = "right" if l_chg_fresh else "left"
                    reason, resolved = "fe2c_dual_chg", True
            elif not eff_partner_conn and p_val is not None:
                left_docked = l_chg_fresh or (fp_l is None)
                right_docked = r_chg_fresh or (fp_r is None)
                left_active = (not l_chg_fresh) and (fp_l is not None)
                right_active = (not r_chg_fresh) and (fp_r is not None)
                if left_docked and right_active:
                    primary_side, reason, resolved = "right", "fe2c_single_active", True
                elif right_docked and left_active:
                    primary_side, reason, resolved = "left", "fe2c_single_active", True
                elif fp_l is not None and fp_r is not None and abs(fp_l - fp_r) >= 4:
                    dl = abs(p_val - fp_l)
                    dr = abs(p_val - fp_r)
                    if dl <= 5 and dl + 3 <= dr:
                        primary_side, reason, resolved = "left", "fe2c_single_pct", True
                    elif dr <= 5 and dr + 3 <= dl:
                        primary_side, reason, resolved = "right", "fe2c_single_pct", True

        # Layer 2: Dual-to-single battery continuity fallback
        if not resolved and not eff_partner_conn and p_val is not None:
            pl = _valid_pct(prev_dual_left)
            pr = _valid_pct(prev_dual_right)
            if pl is not None and pr is not None and abs(pl - pr) >= 5:
                dl = abs(p_val - pl)
                dr = abs(p_val - pr)
                if dl <= 3 and dr >= 5:
                    primary_side = "left"
                    reason = "continuity_flip" if base_side != "left" else "continuity_keep"
                elif dr <= 3 and dl >= 5:
                    primary_side = "right"
                    reason = "continuity_flip" if base_side != "right" else "continuity_keep"

    def _missing_partner_state(fp_side_pct: int | None, fp_side_chg: bool) -> tuple[int | None, bool, bool, str]:
        if fp_recent and fp_side_chg:
            return fp_side_pct, True, False, "charging"
        if partner_absent_streak >= 2 or (fp_recent and fp_side_pct is None):
            return None, False, False, "in_case"
        return None, False, False, "in_case" if partner_connected is False else "disconnected"

    if primary_side == "right":
        r_pct = p_val
        r_chg = r_chg_fresh if p_val is not None else False
        r_conn = p_val is not None
        r_st = "charging" if r_chg else ("live" if r_conn else "disconnected")
        if eff_partner_conn and q_val is not None:
            l_pct, l_chg, l_conn, l_st = q_val, l_chg_fresh, True, ("charging" if l_chg_fresh else "live")
        else:
            l_pct, l_chg, l_conn, l_st = _missing_partner_state(fp_l, l_chg_fresh)
        p_lbl, q_lbl = "Right", "Left"
    else:
        l_pct = p_val
        l_chg = l_chg_fresh if p_val is not None else False
        l_conn = p_val is not None
        l_st = "charging" if l_chg else ("live" if l_conn else "disconnected")
        if eff_partner_conn and q_val is not None:
            r_pct, r_chg, r_conn, r_st = q_val, r_chg_fresh, True, ("charging" if r_chg_fresh else "live")
        else:
            r_pct, r_chg, r_conn, r_st = _missing_partner_state(fp_r, r_chg_fresh)
        p_lbl, q_lbl = "Left", "Right"

    return BatteryViewState(
        left_pct=l_pct, left_charging=l_chg, left_connected=l_conn, left_status=l_st,
        right_pct=r_pct, right_charging=r_chg, right_connected=r_conn, right_status=r_st,
        primary_side=primary_side, partner_connected=eff_partner_conn, reason=reason,
        hero_primary_pct=p_val, hero_partner_pct=q_val if eff_partner_conn else None,
        primary_label=p_lbl, partner_label=q_lbl,
    )


def resolve_lr_battery(
    mapping: str,
    live: bool,
    primary_batt: int | None,
    partner_batt: int | None,
    fp_left: int | None,
    fp_right: int | None,
    fp_left_chg: bool = False,
    fp_right_chg: bool = False,
    show_fp_lr: bool = False,
    fp_recent: bool = False,
    last_primary_side: str = "left",
    partner_connected: bool | None = None,
    partner_absent_streak: int = 0,
    prev_dual_left: int | None = None,
    prev_dual_right: int | None = None,
) -> tuple[int | None, bool, int | None, bool, int | None, int | None, str, str]:
    """Single source of truth mapping RFCOMM Primary/Partner and Fast Pair L/R into Overview, Flyout, and Notch."""
    st = resolve_battery_state(
        mapping=mapping,
        last_primary_side=last_primary_side,
        live=live,
        primary_batt=primary_batt,
        partner_batt=partner_batt,
        partner_connected=partner_connected,
        partner_absent_streak=partner_absent_streak,
        fp_left=fp_left,
        fp_right=fp_right,
        fp_left_chg=fp_left_chg,
        fp_right_chg=fp_right_chg,
        show_fp_lr=show_fp_lr,
        fp_recent=fp_recent,
        prev_dual_left=prev_dual_left,
        prev_dual_right=prev_dual_right,
    )
    return (
        st.left_pct,
        st.left_charging,
        st.right_pct,
        st.right_charging,
        st.hero_primary_pct,
        st.hero_partner_pct,
        st.primary_label,
        st.partner_label,
    )


class MainWindow(QMainWindow):
    """Frameless theme-aware Windows 11 desktop window with 8-way resize & honest sync."""

    def __init__(
        self,
        config_manager: ConfigManager,
        worker: BluetoothWorker,
        flyout: FlyoutWidget,
        tray: TrayController,
        fastpair_watcher: FastPairWatcher | None = None,
        bt_devices_worker: BluetoothDevicesWorker | None = None,
        hotkey_manager: GlobalHotkeyManager | None = None,
        audio_worker: AudioRouterWorker | None = None,
        app_eq_watcher: AppEQWatcher | None = None,
        system_audio: SystemAudioController | None = None,
        media_session: MediaSessionController | None = None,
        island_overlay: DynamicIslandOverlay | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._cfg = config_manager
        self._worker = worker
        self._flyout = flyout
        self._tray = tray
        self._fastpair = fastpair_watcher
        self._bt_worker = bt_devices_worker
        self._hotkeys = hotkey_manager
        self._audio_worker = audio_worker
        self._app_eq_watcher = app_eq_watcher
        self._system_audio = system_audio
        self._media_session = media_session
        self._island = island_overlay
        self._last_fp_toast_sig: tuple[int | None, int | None, int | None] | None = None
        self._last_fp_toast_ts = 0.0
        self._hk_statuses: dict[str, HotkeyStatus] = {}
        self._audio_state: AudioState = AudioState([], [], False, "")
        self._auto_eq_override = False
        self._lucid_win_connected = False
        self._lucid_pnp_batt: int | None = None
        self._last_auto_reconnect_ts = 0.0
        self._canonical_media: MediaSessionSnapshot = MediaSessionSnapshot(False, False, "", "")
        self._canonical_cover_key: tuple | None = None
        self._canonical_cover_pm: QPixmap = QPixmap()
        self._last_img_key: tuple | None = None

        self._drag_offset: QPoint | None = None
        self._really_quit = False
        self._is_custom_maximized = False
        self._is_fullscreen = False
        self._normal_geometry: QRect | None = None
        self._pal: ThemePalette = resolve_palette(str(self._cfg.get("theme_mode", "dark")))

        # Live device state (strictly None until real packets / cache exist)
        self._conn_state = "disconnected"
        self._conn_text = "Disconnected — connect earbuds to begin"
        self._primary_batt: int | None = None
        self._partner_batt: int | None = None
        self._partner_connected: bool | None = None
        self._partner_absent_streak: int = 0
        self._prev_dual_left: int | None = None
        self._prev_dual_right: int | None = None
        self._active_primary_side: str = "right" if str(self._cfg.get("active_primary_side", "left")) == "right" else "left"
        self._last_side_log_sig: tuple | None = None
        self._partner_route: str = ""
        self._firmware: str = ""
        self._mode_code: int | None = None
        self._mode_key: str = "unknown"
        self._pending_speakthru = False

        # Fast Pair Case battery state (live vs cached "Last seen")
        cache = self._cfg.get("fastpair_case_cache", {}) or {}
        self._case_batt: int | None = _valid_pct(cache.get("percent"))
        self._case_charging: bool = bool(cache.get("charging", False))
        self._case_ts: float = float(cache.get("timestamp", 0.0) or 0.0)
        self._case_is_live: bool = False
        self._fp_left_batt: int | None = _valid_pct(cache.get("left"))
        self._fp_right_batt: int | None = _valid_pct(cache.get("right"))
        self._fp_left_charging: bool = False
        self._fp_right_charging: bool = False
        self._fp_live: bool = False
        self._ble_status_text: str = "BLE Fast Pair watcher idle"

        # Other Windows Bluetooth devices
        self._bt_devices: list[BluetoothDeviceInfo] = []
        self._bt_devices_err: str = ""
        self._bt_connected_only: bool = bool(self._cfg.get("bt_devices_connected_only", False))

        # Graphic EQ state (Spotify-style 6-band)
        geq = self._cfg.config.setdefault("graphic_eq", {})
        self._eq_bands: list[float] = sanitize_bands(geq.get("bands_db"))
        self._eq_custom_bands: list[float] = sanitize_bands(geq.get("custom_bands_db", self._eq_bands))
        self._eq_preamp: float = compute_auto_preamp(self._eq_bands)
        self._eq_enabled: bool = bool(geq.get("enabled", True))
        raw_preset = str(geq.get("active_preset", "Recommended"))
        self._eq_preset_name: str = raw_preset if raw_preset in (*EQ_PROFILE_NAMES, *EQ_SOUND_PRESETS, "Flat") else "Recommended"
        self._eq_custom_presets: dict[str, list[float]] = {
            k: sanitize_bands(v)
            for k, v in (geq.get("custom_presets") or {}).items()
            if isinstance(k, str)
        }

        # Packet log storage
        self._log_entries: list[tuple[str, str, str, str]] = []
        self._log_filter = "ALL"
        self._last_batt_refresh_ts = 0.0

        # Window chrome setup
        self.setWindowTitle("Nirvana Lucid Control")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | (
                Qt.WindowType.WindowStaysOnTopHint
                if self._cfg.get("always_on_top", False)
                else Qt.WindowType.Widget
            )
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(1040, 720)
        self.setMinimumSize(760, 520)

        self._reconnect_buttons: list[QPushButton] = []
        self._reconnect_cooldown_timer = QTimer(self)
        self._reconnect_cooldown_timer.setSingleShot(True)
        self._reconnect_cooldown_timer.timeout.connect(self._end_reconnect_cooldown)

        self._build_ui()
        self._setup_shortcuts()
        self._connect_signals()
        self._apply_theme_and_assets()
        self._sync_all_views()

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._pending_timer = QTimer(self)
        self._pending_timer.setSingleShot(True)
        self._pending_timer.timeout.connect(self._clear_pending_speakthru)

        self._age_timer = QTimer(self)
        self._age_timer.setInterval(30_000)
        self._age_timer.timeout.connect(self._sync_battery_views)
        self._age_timer.start()

        # Debounced writer for opt-in Live Equalizer APO sync (~250ms)
        self._apo_debounce = QTimer(self)
        self._apo_debounce.setSingleShot(True)
        self._apo_debounce.setInterval(250)
        self._apo_debounce.timeout.connect(self._flush_live_apo)

        if self._bt_worker is not None:
            self._bt_worker.set_phone_battery_options(
                bool(self._cfg.get("phone_ble_battery_enabled", False)),
                bool(self._cfg.get("phone_adb_battery_enabled", False)),
            )
            self._bt_worker.request_refresh(force=True)

        if self._audio_worker is not None:
            self._audio_worker.request_refresh(force=True)

        if self._hotkeys is not None:
            self._apply_hotkeys()

        self._configure_app_eq_watcher()
        self._refresh_apo_status()

    def _is_live_connected(self) -> bool:
        return self._conn_state in ("connected", "demo")

    # ------------------------------------------------------------------ 8-Direction Resize (Qt6 native startSystemResize)

    def _resize_edges_at(self, global_pos: QPoint) -> Qt.Edge:
        """Compute active window resize edges within RESIZE_MARGIN px of the frameless border."""
        if self._is_custom_maximized or self._is_fullscreen or not self.isVisible():
            return Qt.Edge(0)
        rect = self.frameGeometry()
        if not rect.adjusted(-2, -2, 2, 2).contains(global_pos):
            return Qt.Edge(0)
        lx = global_pos.x() - rect.left()
        ly = global_pos.y() - rect.top()
        w, h = rect.width(), rect.height()
        m = RESIZE_MARGIN

        edges = Qt.Edge(0)
        if lx < m:
            edges |= Qt.Edge.LeftEdge
        elif lx >= w - m:
            edges |= Qt.Edge.RightEdge
        if ly < m:
            edges |= Qt.Edge.TopEdge
        elif ly >= h - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor_for_edges(edges: Qt.Edge) -> Qt.CursorShape | None:
        if edges in (Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.Edge.BottomEdge | Qt.Edge.RightEdge):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge):
            return Qt.CursorShape.SizeBDiagCursor
        if edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            return Qt.CursorShape.SizeHorCursor
        if edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            return Qt.CursorShape.SizeVerCursor
        return None

    def eventFilter(self, obj, event) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress) and not self._is_custom_maximized and not self._is_fullscreen:
            if isinstance(obj, QWidget) and (obj is self or self.isAncestorOf(obj)):
                gpos = event.globalPosition().toPoint()
                edges = self._resize_edges_at(gpos)
                if etype == QEvent.Type.MouseMove:
                    cur = self._cursor_for_edges(edges)
                    if cur is not None:
                        self.setCursor(cur)
                    elif self.cursor().shape() in (
                        Qt.CursorShape.SizeFDiagCursor,
                        Qt.CursorShape.SizeBDiagCursor,
                        Qt.CursorShape.SizeHorCursor,
                        Qt.CursorShape.SizeVerCursor,
                    ):
                        self.unsetCursor()
                elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                    if edges != Qt.Edge(0):
                        wh = self.windowHandle()
                        if wh is not None and wh.startSystemResize(edges):
                            return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ UI Build

    def _build_ui(self) -> None:
        root = QWidget()
        root_lay = QVBoxLayout(root)
        root_lay.setContentsMargins(0, 0, 0, 0)

        self.shell = QFrame()
        self.shell.setObjectName("WindowShell")
        shell_lay = QVBoxLayout(self.shell)
        shell_lay.setContentsMargins(0, 0, 0, 0)
        shell_lay.setSpacing(0)

        self.title_bar = self._build_titlebar()
        shell_lay.addWidget(self.title_bar)

        body_lay = QHBoxLayout()
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)
        self.sidebar = self._build_sidebar()
        body_lay.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_modes_page())
        self.stack.addWidget(self._build_eq_page())
        self.stack.addWidget(self._build_personalise_page())
        self.stack.addWidget(self._build_lab_page())
        body_lay.addWidget(self.stack, 1)

        shell_lay.addLayout(body_lay, 1)
        root_lay.addWidget(self.shell)
        self.setCentralWidget(root)

    def _setup_shortcuts(self) -> None:
        fs_sc = QShortcut(QKeySequence("F11"), self)
        fs_sc.activated.connect(self.toggle_fullscreen)
        esc_sc = QShortcut(QKeySequence("Escape"), self)
        esc_sc.activated.connect(self._exit_fullscreen_if_active)

    def _build_titlebar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TitleBar")
        bar.setFixedHeight(44)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 0, 10, 0)
        lay.setSpacing(6)

        self.title_icon_lbl = QLabel()
        self.title_icon_lbl.setFixedSize(22, 22)
        self.title_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title_icon_lbl)

        self.title_lbl = QLabel("Nirvana Lucid Control")
        self.title_lbl.setObjectName("TitleBarText")
        lay.addWidget(self.title_lbl)

        self.demo_badge = QLabel("DEMO")
        self.demo_badge.setStyleSheet(
            "background: rgba(56, 189, 248, 30); color: #38BDF8; "
            "border: 1px solid rgba(56, 189, 248, 95); border-radius: 5px; "
            "font-size: 10px; font-weight: 600; padding: 2px 6px;"
        )
        self.demo_badge.setVisible(self._worker.is_demo_mode)
        lay.addWidget(self.demo_badge)

        lay.addStretch()

        self.pin_win_btn = TitleBarIconButton("pin", "Keep window on top", checkable=True)
        self.pin_win_btn.setChecked(bool(self._cfg.get("always_on_top", False)))
        self.pin_win_btn.toggled.connect(self._toggle_always_on_top)
        lay.addWidget(self.pin_win_btn)

        self.flyout_btn = QPushButton("Flyout")
        self.flyout_btn.setObjectName("TitleIconBtn")
        self.flyout_btn.setFixedSize(48, 28)
        self.flyout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.flyout_btn.setToolTip("Toggle floating taskbar flyout widget")
        self.flyout_btn.clicked.connect(lambda: self._on_tray_flyout_toggle(self._tray.geometry()))
        lay.addWidget(self.flyout_btn)

        self.min_win_btn = TitleBarIconButton("minimize", "Minimize to system tray")
        self.min_win_btn.clicked.connect(self.hide)
        lay.addWidget(self.min_win_btn)

        # Single crisp square Maximize/Fullscreen button (F11 toggles borderless Fullscreen)
        self.max_win_btn = TitleBarIconButton(
            "maximize",
            "Maximize / Restore (F11: Fullscreen, Esc: Exit)",
        )
        self.max_win_btn.clicked.connect(self.toggle_maximize_restore)
        lay.addWidget(self.max_win_btn)

        self.close_win_btn = TitleBarIconButton("close", "Close to tray (use tray Quit to exit completely)")
        self.close_win_btn.clicked.connect(self.close)
        lay.addWidget(self.close_win_btn)

        return bar

    def _build_sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(164)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(12, 16, 12, 14)
        lay.setSpacing(4)

        sec = QLabel("CONTROL")
        sec.setObjectName("MicroHeading")
        sec.setContentsMargins(8, 0, 0, 6)
        lay.addWidget(sec)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        nav_items = [
            ("Overview", 0),
            ("Modes", 1),
            ("Sound EQ", 2),
            ("Personalise", 3),
            ("Protocol Lab", 4),
        ]
        self.nav_buttons: list[QPushButton] = []
        for label, idx in nav_items:
            btn = QPushButton(label)
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if idx == 0:
                btn.setChecked(True)
            if idx == 4:
                btn.setVisible(bool(self._cfg.get("show_developer_tools", False)))
            btn.clicked.connect(lambda _=False, i=idx: self.stack.setCurrentIndex(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append(btn)
            lay.addWidget(btn)

        lay.addStretch()

        conn_card = QFrame()
        conn_card.setObjectName("Card")
        c_lay = QVBoxLayout(conn_card)
        c_lay.setContentsMargins(11, 10, 11, 10)
        c_lay.setSpacing(7)

        r1 = QHBoxLayout()
        r1.setSpacing(7)
        self.side_dot = ConnectionDot("disconnected", 9)
        r1.addWidget(self.side_dot)
        self.side_conn_title = QLabel("Disconnected")
        self.side_conn_title.setObjectName("SidebarConnTitle")
        r1.addWidget(self.side_conn_title)
        r1.addStretch()
        c_lay.addLayout(r1)

        self.side_conn_sub = QLabel("Disconnected")
        self.side_conn_sub.setObjectName("Muted")
        self.side_conn_sub.setWordWrap(True)
        c_lay.addWidget(self.side_conn_sub)

        self.side_reconnect_btn = QPushButton("Reconnect")
        self.side_reconnect_btn.setObjectName("SecondaryBtn")
        self.side_reconnect_btn.setFixedHeight(27)
        self.side_reconnect_btn.clicked.connect(self._on_manual_reconnect_clicked)
        self._reconnect_buttons.append(self.side_reconnect_btn)
        c_lay.addWidget(self.side_reconnect_btn)

        lay.addWidget(conn_card)
        return side

    # ------------------------------------------------------------------ Tab 1: Overview

    def _build_overview_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        t = QLabel("Overview")
        t.setObjectName("PageTitle")
        title_col.addWidget(t)
        s = QLabel("Battery levels, listening modes, and connected Bluetooth devices.")
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        title_col.addWidget(s)
        hdr.addLayout(title_col, 1)

        self.ov_refresh_btn = QPushButton("Refresh")
        self.ov_refresh_btn.setObjectName("SecondaryBtn")
        self.ov_refresh_btn.setToolTip("Refresh battery telemetry")
        self.ov_refresh_btn.clicked.connect(self._on_refresh_battery)
        hdr.addWidget(self.ov_refresh_btn)

        self.ov_speakthru_btn = QPushButton("SpeakThru: OFF")
        self.ov_speakthru_btn.setObjectName("PrimaryBtn")
        self.ov_speakthru_btn.setCheckable(True)
        self.ov_speakthru_btn.clicked.connect(self._on_quick_speakthru_clicked)
        hdr.addWidget(self.ov_speakthru_btn)

        lay.addLayout(hdr)

        # Disconnected reminder banner (A2)
        self.ov_disc_banner = QFrame()
        self.ov_disc_banner.setObjectName("WarnBanner")
        odb_lay = QHBoxLayout(self.ov_disc_banner)
        odb_lay.setContentsMargins(14, 9, 12, 9)
        odb_lay.setSpacing(10)
        self.ov_disc_lbl = QLabel(
            "Earbuds disconnected — connect boAt Nirvana Lucid to read live battery and switch modes."
        )
        self.ov_disc_lbl.setObjectName("Subtitle")
        self.ov_disc_lbl.setWordWrap(True)
        odb_lay.addWidget(self.ov_disc_lbl, 1)
        odb_rec_btn = QPushButton("Reconnect")
        odb_rec_btn.setObjectName("SecondaryBtn")
        odb_rec_btn.setFixedHeight(28)
        odb_rec_btn.clicked.connect(self._on_manual_reconnect_clicked)
        self._reconnect_buttons.append(odb_rec_btn)
        odb_lay.addWidget(odb_rec_btn)
        lay.addWidget(self.ov_disc_banner)

        self.device_card = DevicePreviewCard()
        lay.addWidget(self.device_card)

        batt_card = QFrame()
        batt_card.setObjectName("Card")
        bc_lay = QVBoxLayout(batt_card)
        bc_lay.setContentsMargins(20, 14, 20, 14)
        bc_lay.setSpacing(10)

        bh = QHBoxLayout()
        bl_col = QVBoxLayout()
        bl_col.setSpacing(2)
        bt = QLabel("Battery Status")
        bt.setObjectName("SectionTitle")
        bl_col.addWidget(bt)
        self.batt_source_lbl = QLabel("Earbuds disconnected — connect to read live battery.")
        self.batt_source_lbl.setObjectName("Muted")
        self.batt_source_lbl.setWordWrap(True)
        bl_col.addWidget(self.batt_source_lbl)
        bh.addLayout(bl_col, 1)

        self.layout_three_btn = QPushButton("Three Rings")
        self.layout_three_btn.setObjectName("ChipBtn")
        self.layout_three_btn.setCheckable(True)
        self.layout_three_btn.clicked.connect(lambda: self._set_battery_layout("three"))
        bh.addWidget(self.layout_three_btn)

        self.layout_hero_btn = QPushButton("Hero Ring")
        self.layout_hero_btn.setObjectName("ChipBtn")
        self.layout_hero_btn.setCheckable(True)
        self.layout_hero_btn.clicked.connect(lambda: self._set_battery_layout("primary_hero"))
        bh.addWidget(self.layout_hero_btn)
        bc_lay.addLayout(bh)

        self.battery_stack = QStackedWidget()

        three_w = QWidget()
        three_lay = QHBoxLayout(three_w)
        three_lay.setContentsMargins(4, 4, 4, 2)
        three_lay.setSpacing(12)
        self.ring_left = CircularBatteryRing("Left", "", ring_diameter=134)
        self.ring_case = CircularBatteryRing("Case", "", ring_diameter=134)
        self.ring_right = CircularBatteryRing("Right", "", ring_diameter=134)
        three_lay.addWidget(self.ring_left, 1)
        three_lay.addWidget(self.ring_case, 1)
        three_lay.addWidget(self.ring_right, 1)
        self.battery_stack.addWidget(three_w)

        hero_w = QWidget()
        hero_lay = QHBoxLayout(hero_w)
        hero_lay.setContentsMargins(16, 4, 16, 2)
        hero_lay.setSpacing(24)
        self.ring_hero = CircularBatteryRing("Left", "", ring_diameter=148)
        hero_lay.addStretch()
        hero_lay.addWidget(self.ring_hero)

        hero_meta = QVBoxLayout()
        hero_meta.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        hero_meta.setSpacing(8)
        self.hero_partner_lbl = QLabel("Partner Earbud: --")
        self.hero_partner_lbl.setObjectName("SectionTitle")
        hero_meta.addWidget(self.hero_partner_lbl)
        self.hero_case_lbl = QLabel("Charging Case: -- (Open lid to update)")
        self.hero_case_lbl.setObjectName("Subtitle")
        self.hero_case_lbl.setWordWrap(True)
        hero_meta.addWidget(self.hero_case_lbl)
        self.hero_ble_lbl = QLabel("Open the charging case lid to update case battery.")
        self.hero_ble_lbl.setObjectName("Muted")
        self.hero_ble_lbl.setWordWrap(True)
        hero_meta.addWidget(self.hero_ble_lbl)
        hero_lay.addLayout(hero_meta, 1)
        hero_lay.addStretch()
        self.battery_stack.addWidget(hero_w)

        bc_lay.addWidget(self.battery_stack)
        lay.addWidget(batt_card)

        stats = QGridLayout()
        stats.setSpacing(10)
        self.stat_mode_val = self._make_stat_tile(stats, 0, 0, "ACTIVE MODE", "--", "Listening mode")
        self.stat_speak_val = self._make_stat_tile(stats, 0, 1, "SPEAKTHRU", "OFF", "Voice transparency")
        self.stat_eq_val = self._make_stat_tile(stats, 0, 2, "EQUALIZER", "Off", "Active profile")
        lay.addLayout(stats)

        bt_card = QFrame()
        bt_card.setObjectName("Card")
        bt_lay = QVBoxLayout(bt_card)
        bt_lay.setContentsMargins(18, 14, 18, 14)
        bt_lay.setSpacing(10)

        bt_hdr = QHBoxLayout()
        bt_tcol = QVBoxLayout()
        bt_tcol.setSpacing(1)
        bt_t = QLabel("Other Bluetooth Devices (This PC)")
        bt_t.setObjectName("SectionTitle")
        bt_tcol.addWidget(bt_t)
        bt_sub = QLabel(
            "Paired and connected Bluetooth devices on this PC."
        )
        bt_sub.setObjectName("Muted")
        bt_sub.setWordWrap(True)
        bt_tcol.addWidget(bt_sub)
        bt_hdr.addLayout(bt_tcol, 1)

        self.bt_filter_btn = QPushButton("Connected only")
        self.bt_filter_btn.setObjectName("ChipBtn")
        self.bt_filter_btn.setCheckable(True)
        self.bt_filter_btn.setChecked(self._bt_connected_only)
        self.bt_filter_btn.toggled.connect(self._on_bt_filter_toggled)
        bt_hdr.addWidget(self.bt_filter_btn)

        self.bt_refresh_btn = QPushButton("Scan")
        self.bt_refresh_btn.setObjectName("SecondaryBtn")
        self.bt_refresh_btn.setFixedHeight(28)
        self.bt_refresh_btn.clicked.connect(self._on_bt_refresh_clicked)
        bt_hdr.addWidget(self.bt_refresh_btn)
        bt_lay.addLayout(bt_hdr)

        self.bt_list_container = QVBoxLayout()
        self.bt_list_container.setSpacing(6)
        bt_lay.addLayout(self.bt_list_container)

        lay.addWidget(bt_card)

        # Audio Output & HFP Alert Card (B2)
        aud_card = QFrame()
        aud_card.setObjectName("Card")
        aud_lay = QVBoxLayout(aud_card)
        aud_lay.setContentsMargins(18, 13, 18, 13)
        aud_lay.setSpacing(8)

        self.ov_hfp_banner = QFrame()
        self.ov_hfp_banner.setObjectName("WarnBanner")
        oh_lay = QHBoxLayout(self.ov_hfp_banner)
        oh_lay.setContentsMargins(12, 7, 12, 7)
        oh_lbl = QLabel("Hands-Free (HFP) active — audio quality reduced while mic is in use.")
        oh_lbl.setObjectName("Subtitle")
        oh_lbl.setWordWrap(True)
        oh_lay.addWidget(oh_lbl)
        self.ov_hfp_banner.setVisible(False)
        aud_lay.addWidget(self.ov_hfp_banner)

        arow = QHBoxLayout()
        arow.setSpacing(10)
        acol = QVBoxLayout()
        acol.setSpacing(2)
        at_lbl = QLabel("Audio Output")
        at_lbl.setObjectName("SectionTitle")
        acol.addWidget(at_lbl)
        self.audio_summary_lbl = QLabel("Scanning playback endpoints...")
        self.audio_summary_lbl.setObjectName("Muted")
        self.audio_summary_lbl.setWordWrap(True)
        acol.addWidget(self.audio_summary_lbl)
        arow.addLayout(acol, 1)

        aud_scan_btn = QPushButton("Scan")
        aud_scan_btn.setObjectName("ChipBtn")
        aud_scan_btn.clicked.connect(self._on_audio_scan_clicked)
        arow.addWidget(aud_scan_btn)

        aud_open_btn = QPushButton("Sound Settings")
        aud_open_btn.setObjectName("SecondaryBtn")
        aud_open_btn.clicked.connect(open_sound_settings)
        arow.addWidget(aud_open_btn)
        aud_lay.addLayout(arow)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(12)
        self.ov_output_combo = NoScrollComboBox()
        self.ov_output_combo.setMinimumWidth(210)
        self.ov_output_combo.setToolTip("Click to switch default Windows playback output device")
        self.ov_output_combo.currentIndexChanged.connect(self._on_ov_output_combo_changed)
        ctrl_row.addWidget(self.ov_output_combo, 1)

        self.ov_volume_rocker = VolumeRocker()
        self.ov_volume_rocker.setMinimumWidth(190)
        ctrl_row.addWidget(self.ov_volume_rocker, 1)
        aud_lay.addLayout(ctrl_row)

        lay.addWidget(aud_card)

        lay.addStretch()

        scroll.setWidget(page)
        return scroll

    def _make_stat_tile(self, parent_grid: QGridLayout, row: int, col: int, label: str, value: str, sub: str) -> QLabel:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 11, 14, 11)
        v.setSpacing(2)
        lbl = QLabel(label)
        lbl.setObjectName("MicroHeading")
        v.addWidget(lbl)
        val = QLabel(value)
        val.setObjectName("StatValue")
        v.addWidget(val)
        sl = QLabel(sub)
        sl.setObjectName("Muted")
        v.addWidget(sl)
        parent_grid.addWidget(card, row, col)
        return val

    # ------------------------------------------------------------------ Tab 2: Modes

    def _build_modes_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 18, 24, 20)
        lay.setSpacing(13)

        t = QLabel("Listening Modes")
        t.setObjectName("PageTitle")
        lay.addWidget(t)
        s = QLabel(
            "Toggle SpeakThru from your PC. Normal, ANC, and Ambient update automatically when you tap your right earbud."
        )
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        lay.addWidget(s)

        # Disconnected warning banner for Modes (A2)
        self.modes_disc_banner = QFrame()
        self.modes_disc_banner.setObjectName("WarnBanner")
        mdb_lay = QHBoxLayout(self.modes_disc_banner)
        mdb_lay.setContentsMargins(14, 9, 12, 9)
        mdb_lay.setSpacing(10)
        self.modes_disc_lbl = QLabel(
            "Modes are unavailable while disconnected. Connect your earbuds (and close boAt Hearables on your phone) to enable control."
        )
        self.modes_disc_lbl.setObjectName("Subtitle")
        self.modes_disc_lbl.setWordWrap(True)
        mdb_lay.addWidget(self.modes_disc_lbl, 1)
        mdb_rec_btn = QPushButton("Reconnect")
        mdb_rec_btn.setObjectName("SecondaryBtn")
        mdb_rec_btn.setFixedHeight(28)
        mdb_rec_btn.clicked.connect(self._on_manual_reconnect_clicked)
        self._reconnect_buttons.append(mdb_rec_btn)
        mdb_lay.addWidget(mdb_rec_btn)
        lay.addWidget(self.modes_disc_banner)

        st_card = QFrame()
        st_card.setObjectName("Card")
        st_lay = QHBoxLayout(st_card)
        st_lay.setContentsMargins(18, 15, 18, 15)
        st_lay.setSpacing(14)

        st_col = QVBoxLayout()
        st_col.setSpacing(3)
        st_t = QLabel("SpeakThru Mode")
        st_t.setObjectName("SectionTitle")
        st_col.addWidget(st_t)
        self.modes_st_sub = QLabel(
            "Lowers audio and lets outside voices in. Turning off returns to your previous mode."
        )
        self.modes_st_sub.setObjectName("Muted")
        self.modes_st_sub.setWordWrap(True)
        st_col.addWidget(self.modes_st_sub)
        st_lay.addLayout(st_col, 1)

        self.modes_st_switch = ToggleSwitch(accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")))
        self.modes_st_switch.clicked.connect(self._on_speakthru_toggled)
        st_lay.addWidget(self.modes_st_switch)
        lay.addWidget(st_card)

        self.mode_hint_banner = QFrame()
        self.mode_hint_banner.setObjectName("InfoBanner")
        mh_lay = QHBoxLayout(self.mode_hint_banner)
        mh_lay.setContentsMargins(14, 8, 12, 8)
        mh_lay.setSpacing(10)
        self.mode_hint_lbl = QLabel(
            "Switch ANC/Ambient using the earbud touch control; mode status stays synced here."
        )
        self.mode_hint_lbl.setObjectName("Subtitle")
        self.mode_hint_lbl.setWordWrap(True)
        mh_lay.addWidget(self.mode_hint_lbl, 1)

        self.test_hex_btn = QPushButton("Test Next Hex")
        self.test_hex_btn.setObjectName("ChipBtn")
        self.test_hex_btn.setToolTip("Open Protocol Lab manual command sender")
        self.test_hex_btn.setVisible(bool(self._cfg.get("show_developer_tools", False)))
        self.test_hex_btn.clicked.connect(self._open_protocol_lab)
        mh_lay.addWidget(self.test_hex_btn)
        lay.addWidget(self.mode_hint_banner)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        self.mode_pills: dict[str, ModePill] = {}
        defs = [
            ("normal", "Normal (ANC Off)", "", "Tap right earbud", 0, 0),
            ("anc", "ANC On", "", "Tap right earbud", 0, 1),
            ("ambient", "Ambient Mode", "", "Tap right earbud", 1, 0),
            ("speakthru", "SpeakThru Mode", "", "Hold left earbud or toggle above", 1, 1),
        ]
        for key, title, hx, sub, r, c in defs:
            pill = ModePill(key, title, hx, sub, accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")))
            pill.set_controllable(bool(self._cfg.get_mode_setter_hex(key)))
            pill.clicked.connect(lambda _=False, k=key: self._on_mode_clicked(k))
            self.mode_pills[key] = pill
            grid.addWidget(pill, r, c)
        lay.addLayout(grid)

        gest = QFrame()
        gest.setObjectName("Card")
        g_lay = QVBoxLayout(gest)
        g_lay.setContentsMargins(18, 14, 18, 14)
        g_lay.setSpacing(8)
        gt = QLabel("Earbud Touch Gestures")
        gt.setObjectName("SectionTitle")
        g_lay.addWidget(gt)

        g_grid = QGridLayout()
        g_grid.setHorizontalSpacing(24)
        g_grid.setVerticalSpacing(6)
        rows = [
            ("Right earbud tap cycle", "Normal, ANC, and Ambient — synced live"),
            ("Left earbud long-press", "Toggles SpeakThru — controllable from this PC"),
            ("Left earbud triple-tap", "Toggles BEAST Mode directly on the earbuds"),
        ]
        for idx, (k, v) in enumerate(rows):
            kl = QLabel(k)
            kl.setObjectName("GestureKey")
            vl = QLabel(v)
            vl.setObjectName("Muted")
            vl.setWordWrap(True)
            g_grid.addWidget(kl, idx, 0)
            g_grid.addWidget(vl, idx, 1)
        g_lay.addLayout(g_grid)
        lay.addWidget(gest)

        act_row = QHBoxLayout()
        self.modes_poll_btn = QPushButton("Refresh Mode")
        self.modes_poll_btn.setObjectName("SecondaryBtn")
        self.modes_poll_btn.clicked.connect(self._worker.poll_current_mode)
        act_row.addWidget(self.modes_poll_btn)
        act_row.addStretch()
        beast_note = QLabel("BEAST Mode is toggled directly on the earbuds.")
        beast_note.setObjectName("Muted")
        beast_note.setWordWrap(True)
        act_row.addWidget(beast_note)
        lay.addLayout(act_row)

        lay.addStretch()
        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------ Tab 3: Sound EQ

    def _build_eq_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 18, 24, 20)
        lay.setSpacing(14)

        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t = QLabel("Sound Equalizer")
        t.setObjectName("PageTitle")
        t_col.addWidget(t)
        s = QLabel("Shape how your earbuds sound with 6 simple bands.")
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        t_col.addWidget(s)
        hdr.addLayout(t_col, 1)

        self.eq_sync_badge = QLabel("Ready")
        hdr.addWidget(self.eq_sync_badge)

        self.geq_master_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=self._eq_enabled,
        )
        self.geq_master_switch.setToolTip("Turn equalizer on or off")
        self.geq_master_switch.toggled.connect(self._on_geq_enabled_toggled)
        hdr.addWidget(self.geq_master_switch)
        lay.addLayout(hdr)

        # Clean setup banner — visible ONLY when Equalizer APO is missing or not linked
        self.apo_banner = QFrame()
        self.apo_banner.setObjectName("BannerWarn")
        b_lay = QHBoxLayout(self.apo_banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        b_lay.setSpacing(10)
        self.apo_banner_lbl = QLabel("")
        self.apo_banner_lbl.setWordWrap(True)
        self.apo_banner_lbl.setObjectName("Subtitle")
        b_lay.addWidget(self.apo_banner_lbl, 1)

        self.apo_link_btn = QPushButton("Link Now")
        self.apo_link_btn.setObjectName("PrimaryBtn")
        self.apo_link_btn.clicked.connect(self._on_apo_link_clicked)
        b_lay.addWidget(self.apo_link_btn)

        self.apo_setup_btn = QPushButton("Open Setup / Download")
        self.apo_setup_btn.setObjectName("SecondaryBtn")
        self.apo_setup_btn.clicked.connect(self._on_apo_setup_clicked)
        b_lay.addWidget(self.apo_setup_btn)

        self.apo_recheck_btn = QPushButton("Re-check")
        self.apo_recheck_btn.setObjectName("ChipBtn")
        self.apo_recheck_btn.clicked.connect(self._refresh_apo_status)
        b_lay.addWidget(self.apo_recheck_btn)
        lay.addWidget(self.apo_banner)

        # Main Spotify-style 6-band EQ card
        eq_card = QFrame()
        eq_card.setObjectName("Card")
        eq_lay = QVBoxLayout(eq_card)
        eq_lay.setContentsMargins(18, 14, 18, 14)
        eq_lay.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        prof_lbl = QLabel("Profile")
        prof_lbl.setObjectName("Muted")
        top_row.addWidget(prof_lbl)

        self.eq_profile_btns: dict[str, QPushButton] = {}
        for name in EQ_PROFILE_NAMES:
            btn = QPushButton(name)
            btn.setObjectName("SegmentBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(30)
            btn.setMinimumWidth(68)
            btn.clicked.connect(lambda _=False, n=name: self._on_geq_profile_clicked(n))
            self.eq_profile_btns[name] = btn
            top_row.addWidget(btn)

        top_row.addStretch()

        preset_lbl = QLabel("Preset")
        preset_lbl.setObjectName("Muted")
        top_row.addWidget(preset_lbl)

        self.eq_preset_btns: dict[str, QPushButton] = {}
        for name in EQ_SOUND_PRESETS:
            key = name.lower()
            btn = QPushButton(name)
            btn.setObjectName("SegmentBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(30)
            btn.setMinimumWidth(98 if name == "Recommended" else 70)
            btn.clicked.connect(lambda _=False, k=key: self._on_eq_preset_selected(k))
            self.eq_preset_btns[key] = btn
            top_row.addWidget(btn)

        reset_btn = QPushButton("Reset")
        reset_btn.setObjectName("SecondaryBtn")
        reset_btn.setFixedHeight(30)
        reset_btn.clicked.connect(self._on_geq_reset_flat)
        top_row.addWidget(reset_btn)
        eq_lay.addLayout(top_row)

        self.graphic_eq = GraphicEQWidget(accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")))
        self.graphic_eq.set_bands(self._eq_bands, animate=False)
        self.graphic_eq.set_enabled_visual(self._eq_enabled)
        self.graphic_eq.band_changed.connect(self._on_geq_band_changed)
        self.graphic_eq.bands_committed.connect(self._on_geq_bands_committed)
        eq_lay.addWidget(self.graphic_eq, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.eq_headroom_lbl = QLabel("")
        self.eq_headroom_lbl.setObjectName("Muted")
        footer.addWidget(self.eq_headroom_lbl)
        footer.addStretch()
        self.apo_status_lbl = QLabel("")
        self.apo_status_lbl.setObjectName("Muted")
        footer.addWidget(self.apo_status_lbl)
        eq_lay.addLayout(footer)

        lay.addWidget(eq_card, 1)

        # Optional Per-App EQ Auto-Switching (collapsed by default)
        aeq_card = QFrame()
        aeq_card.setObjectName("Card")
        aeq_lay = QVBoxLayout(aeq_card)
        aeq_lay.setContentsMargins(16, 11, 16, 11)
        aeq_lay.setSpacing(8)

        aeq_hdr = QHBoxLayout()
        aeq_t = QLabel("Per-App Auto EQ")
        aeq_t.setObjectName("SectionTitle")
        aeq_hdr.addWidget(aeq_t)

        self.aeq_override_lbl = QLabel("")
        self.aeq_override_lbl.setObjectName("Muted")
        aeq_hdr.addWidget(self.aeq_override_lbl)

        self.aeq_resume_btn = QPushButton("Resume Auto")
        self.aeq_resume_btn.setObjectName("ChipBtn")
        self.aeq_resume_btn.setVisible(False)
        self.aeq_resume_btn.clicked.connect(self._on_aeq_resume)
        aeq_hdr.addWidget(self.aeq_resume_btn)
        aeq_hdr.addStretch()

        self.aeq_expand_btn = QPushButton("Show")
        self.aeq_expand_btn.setObjectName("ChipBtn")
        self.aeq_expand_btn.setCheckable(True)
        self.aeq_expand_btn.setChecked(False)
        self.aeq_expand_btn.toggled.connect(lambda v: (self.aeq_body.setVisible(v), self.aeq_expand_btn.setText("Hide" if v else "Show")))
        aeq_hdr.addWidget(self.aeq_expand_btn)

        aeq_cfg = self._cfg.get("auto_eq", {}) or {}
        self.aeq_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(aeq_cfg.get("enabled", False)),
        )
        self.aeq_switch.toggled.connect(self._on_aeq_enabled_toggled)
        aeq_hdr.addWidget(self.aeq_switch)
        aeq_lay.addLayout(aeq_hdr)

        self.aeq_body = QWidget()
        self.aeq_body.setVisible(False)
        ab_lay = QVBoxLayout(self.aeq_body)
        ab_lay.setContentsMargins(0, 2, 0, 0)
        ab_lay.setSpacing(6)

        opt_row = QHBoxLayout()
        self.aeq_ign_browsers_btn = QPushButton("Ignore browsers if Spotify runs")
        self.aeq_ign_browsers_btn.setObjectName("ChipBtn")
        self.aeq_ign_browsers_btn.setCheckable(True)
        self.aeq_ign_browsers_btn.setChecked(bool(aeq_cfg.get("ignore_browsers_when_preferred_running", True)))
        self.aeq_ign_browsers_btn.toggled.connect(self._on_aeq_opts_changed)
        opt_row.addWidget(self.aeq_ign_browsers_btn)

        fb_l = QLabel("Unmatched:")
        fb_l.setObjectName("Muted")
        opt_row.addWidget(fb_l)
        self.aeq_fallback_combo = NoScrollComboBox()
        self.aeq_fallback_combo.addItem("Hold last preset", "hold")
        self.aeq_fallback_combo.addItem("Restore default", "restore")
        fidx = self.aeq_fallback_combo.findData(aeq_cfg.get("fallback_mode", "hold"))
        self.aeq_fallback_combo.setCurrentIndex(max(0, fidx))
        self.aeq_fallback_combo.currentIndexChanged.connect(self._on_aeq_opts_changed)
        opt_row.addWidget(self.aeq_fallback_combo)
        opt_row.addStretch()
        ab_lay.addLayout(opt_row)

        self.aeq_rules_layout = QVBoxLayout()
        self.aeq_rules_layout.setSpacing(4)
        ab_lay.addLayout(self.aeq_rules_layout)

        add_row = QHBoxLayout()
        self.aeq_new_exe = QLineEdit()
        self.aeq_new_exe.setPlaceholderText("e.g. vlc.exe")
        add_row.addWidget(self.aeq_new_exe, 1)
        self.aeq_new_preset = NoScrollComboBox()
        for pname in (*EQ_PROFILE_NAMES[:2], *EQ_SOUND_PRESETS, "Flat"):
            self.aeq_new_preset.addItem(pname)
        add_row.addWidget(self.aeq_new_preset)
        add_r_btn = QPushButton("Add Rule")
        add_r_btn.setObjectName("SecondaryBtn")
        add_r_btn.clicked.connect(self._on_aeq_add_rule)
        add_row.addWidget(add_r_btn)
        ab_lay.addLayout(add_row)

        aeq_lay.addWidget(self.aeq_body)
        lay.addWidget(aeq_card)
        self._render_aeq_rules()

        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------ Tab 4: Personalise

    def _build_personalise_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(24, 18, 24, 24)
        lay.setSpacing(14)

        t = QLabel("Personalise")
        t.setObjectName("PageTitle")
        lay.addWidget(t)
        s = QLabel("Appearance theme, device artwork, accent color, phone battery accuracy, and Windows behavior.")
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        lay.addWidget(s)

        # 0. Appearance — Dark / Light / System (A4)
        app_card = QFrame()
        app_card.setObjectName("Card")
        app_lay = QHBoxLayout(app_card)
        app_lay.setContentsMargins(18, 14, 18, 14)
        app_lay.setSpacing(12)
        at_col = QVBoxLayout()
        at_col.setSpacing(2)
        at_t = QLabel("Appearance")
        at_t.setObjectName("SectionTitle")
        at_col.addWidget(at_t)
        at_s = QLabel("Switch live between Dark, Light, or Windows System theme.")
        at_s.setObjectName("Muted")
        at_col.addWidget(at_s)
        app_lay.addLayout(at_col, 1)

        self.theme_btns: dict[str, QPushButton] = {}
        cur_theme = str(self._cfg.get("theme_mode", "dark")).lower()
        for key, label in (("dark", "Dark"), ("light", "Light"), ("system", "System")):
            tb = QPushButton(label)
            tb.setObjectName("SegmentBtn")
            tb.setCheckable(True)
            tb.setMinimumWidth(78)
            tb.setChecked(cur_theme == key)
            tb.clicked.connect(lambda _=False, k=key: self._on_theme_mode_changed(k))
            self.theme_btns[key] = tb
            app_lay.addWidget(tb)
        lay.addWidget(app_card)

        # 1. Device Identity & Finish
        id_card = QFrame()
        id_card.setObjectName("Card")
        id_lay = QVBoxLayout(id_card)
        id_lay.setContentsMargins(18, 16, 18, 16)
        id_lay.setSpacing(12)
        it = QLabel("Device Identity & Finish")
        it.setObjectName("SectionTitle")
        id_lay.addWidget(it)

        dev_row = QHBoxLayout()
        dl = QLabel("Earbuds / Device")
        dl.setObjectName("Subtitle")
        dl.setFixedWidth(120)
        dev_row.addWidget(dl)
        self.device_picker_combo = NoScrollComboBox()
        self.device_picker_combo.setMinimumWidth(200)
        self.device_picker_combo.currentIndexChanged.connect(self._on_device_picker_changed)
        dev_row.addWidget(self.device_picker_combo, 1)
        dev_refresh_btn = QPushButton("Refresh")
        dev_refresh_btn.setObjectName("SecondaryBtn")
        dev_refresh_btn.clicked.connect(self._on_bt_refresh_clicked)
        dev_row.addWidget(dev_refresh_btn)
        id_lay.addLayout(dev_row)

        self.device_picker_note = QLabel("")
        self.device_picker_note.setObjectName("Muted")
        self.device_picker_note.setWordWrap(True)
        self.device_picker_note.setVisible(False)
        id_lay.addWidget(self.device_picker_note)

        name_row = QHBoxLayout()
        nl = QLabel("Device Name")
        nl.setObjectName("Subtitle")
        nl.setFixedWidth(120)
        name_row.addWidget(nl)
        self.name_edit = QLineEdit(str(self._cfg.get("device_name", "") or "Nirvana Lucid"))
        name_row.addWidget(self.name_edit, 1)
        save_name_btn = QPushButton("Save")
        save_name_btn.setObjectName("PrimaryBtn")
        save_name_btn.clicked.connect(self._on_save_name)
        name_row.addWidget(save_name_btn)
        id_lay.addLayout(name_row)

        fin_row = QHBoxLayout()
        fl = QLabel("Earbud Finish")
        fl.setObjectName("Subtitle")
        fl.setFixedWidth(120)
        fin_row.addWidget(fl)
        self.finish_black_btn = QPushButton("Gunmetal Black")
        self.finish_black_btn.setObjectName("SegmentBtn")
        self.finish_black_btn.setCheckable(True)
        self.finish_black_btn.setMinimumWidth(136)
        self.finish_black_btn.clicked.connect(lambda: self._on_finish_changed("black"))
        self.finish_white_btn = QPushButton("Zinc White")
        self.finish_white_btn.setObjectName("SegmentBtn")
        self.finish_white_btn.setCheckable(True)
        self.finish_white_btn.setMinimumWidth(110)
        self.finish_white_btn.clicked.connect(lambda: self._on_finish_changed("white"))
        fin_row.addWidget(self.finish_black_btn)
        fin_row.addWidget(self.finish_white_btn)
        fin_row.addStretch()
        id_lay.addLayout(fin_row)

        prev_row = QHBoxLayout()
        prev_row.setSpacing(14)
        self.pers_preview_lbl = QLabel()
        self.pers_preview_lbl.setObjectName("PreviewFrame")
        self.pers_preview_lbl.setFixedSize(108, 108)
        self.pers_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        prev_row.addWidget(self.pers_preview_lbl)

        tint_col = QVBoxLayout()
        tint_col.setSpacing(8)
        h_hdr = QHBoxLayout()
        hl = QLabel("Color Tint Hue")
        hl.setObjectName("Subtitle")
        h_hdr.addWidget(hl)
        h_hdr.addStretch()
        self.hue_val_lbl = QLabel("0 deg")
        self.hue_val_lbl.setObjectName("MonoSmall")
        h_hdr.addWidget(self.hue_val_lbl)
        tint_col.addLayout(h_hdr)
        self.hue_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.hue_slider.setRange(-180, 180)
        self.hue_slider.setValue(int(self._cfg.get("bud_tint_hue", 0)))
        self.hue_slider.valueChanged.connect(self._on_tint_changed)
        tint_col.addWidget(self.hue_slider)

        st_hdr = QHBoxLayout()
        stl = QLabel("Tint Overlay Strength")
        stl.setObjectName("Subtitle")
        st_hdr.addWidget(stl)
        st_hdr.addStretch()
        self.tint_str_lbl = QLabel("0%")
        self.tint_str_lbl.setObjectName("MonoSmall")
        st_hdr.addWidget(self.tint_str_lbl)
        tint_col.addLayout(st_hdr)
        self.tint_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.tint_slider.setRange(0, 100)
        self.tint_slider.setValue(int(self._cfg.get("bud_tint_strength", 0)))
        self.tint_slider.valueChanged.connect(self._on_tint_changed)
        tint_col.addWidget(self.tint_slider)
        prev_row.addLayout(tint_col, 1)
        id_lay.addLayout(prev_row)

        img_row = QHBoxLayout()
        img_row.setSpacing(8)
        il = QLabel("Custom PNG")
        il.setObjectName("Subtitle")
        il.setFixedWidth(120)
        img_row.addWidget(il)
        for kind, label in (("hero", "Import Hero"), ("bud_left", "Left Bud"), ("bud_right", "Right Bud"), ("case", "Case")):
            b = QPushButton(label)
            b.setObjectName("SecondaryBtn")
            b.clicked.connect(lambda _=False, k=kind: self._import_custom_image(k))
            img_row.addWidget(b)
        reset_img_btn = QPushButton("Reset")
        reset_img_btn.setObjectName("ChipBtn")
        reset_img_btn.clicked.connect(self._reset_custom_images)
        img_row.addWidget(reset_img_btn)
        img_row.addStretch()
        id_lay.addLayout(img_row)

        lay.addWidget(id_card)

        # 2. Accent Color Card
        acc_card = QFrame()
        acc_card.setObjectName("Card")
        acc_lay = QVBoxLayout(acc_card)
        acc_lay.setContentsMargins(18, 16, 18, 16)
        acc_lay.setSpacing(10)
        at = QLabel("Accent & Ring Color")
        at.setObjectName("SectionTitle")
        acc_lay.addWidget(at)

        sw_row = QHBoxLayout()
        sw_row.setSpacing(8)
        for name, hx in ACCENT_SWATCHES:
            sw = QPushButton()
            sw.setFixedSize(30, 30)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(f"{name} ({hx})")
            sw.setStyleSheet(
                f"background-color: {hx}; border: 2px solid #71717A; border-radius: 15px;"
            )
            sw.clicked.connect(lambda _=False, c=hx: self._set_accent_color(c))
            sw_row.addWidget(sw)

        pick_btn = QPushButton("Custom Picker...")
        pick_btn.setObjectName("SecondaryBtn")
        pick_btn.clicked.connect(self._open_color_picker)
        sw_row.addWidget(pick_btn)
        self.accent_hex_lbl = QLabel(str(self._cfg.get("accent_color", "#F4F4F5")).upper())
        self.accent_hex_lbl.setObjectName("MonoSmall")
        sw_row.addWidget(self.accent_hex_lbl)
        sw_row.addStretch()
        acc_lay.addLayout(sw_row)
        lay.addWidget(acc_card)

        # 3. Connected Devices — Phone Battery Precision (A5)
        cd_card = QFrame()
        cd_card.setObjectName("Card")
        cd_lay = QGridLayout(cd_card)
        cd_lay.setContentsMargins(18, 16, 18, 16)
        cd_lay.setHorizontalSpacing(18)
        cd_lay.setVerticalSpacing(10)

        cd_t = QLabel("Phone Battery Reading")
        cd_t.setObjectName("SectionTitle")
        cd_lay.addWidget(cd_t, 0, 0, 1, 2)

        cd_note = QLabel(
            "Standard Bluetooth reports phone battery in 10% steps. Enable optional readers below for exact 1% precision."
        )
        cd_note.setObjectName("Muted")
        cd_note.setWordWrap(True)
        cd_lay.addWidget(cd_note, 1, 0, 1, 2)

        cd_lay.addWidget(self._muted_lbl("Bluetooth Low Energy Battery"), 2, 0)
        self.phone_ble_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(self._cfg.get("phone_ble_battery_enabled", False)),
        )
        self.phone_ble_switch.toggled.connect(self._on_phone_battery_opts_changed)
        cd_lay.addWidget(self.phone_ble_switch, 2, 1, Qt.AlignmentFlag.AlignLeft)

        cd_lay.addWidget(self._muted_lbl("USB Debugging Battery Reader (Android)"), 3, 0)
        self.phone_adb_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(self._cfg.get("phone_adb_battery_enabled", False)),
        )
        self.phone_adb_switch.toggled.connect(self._on_phone_battery_opts_changed)
        cd_lay.addWidget(self.phone_adb_switch, 3, 1, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(cd_card)

        # 3b. Global Shortcuts Card (B1)
        hk_card = QFrame()
        hk_card.setObjectName("Card")
        hk_lay = QGridLayout(hk_card)
        hk_lay.setContentsMargins(18, 16, 18, 16)
        hk_lay.setHorizontalSpacing(14)
        hk_lay.setVerticalSpacing(10)

        hk_t = QLabel("Keyboard Shortcuts")
        hk_t.setObjectName("SectionTitle")
        hk_lay.addWidget(hk_t, 0, 0, 1, 3)

        hk_apply_btn = QPushButton("Apply")
        hk_apply_btn.setObjectName("PrimaryBtn")
        hk_apply_btn.clicked.connect(self._on_save_hotkeys)
        hk_lay.addWidget(hk_apply_btn, 0, 3, Qt.AlignmentFlag.AlignRight)

        self._hk_edits: dict[str, HotkeyCaptureEdit] = {}
        self._hk_toggles: dict[str, ToggleSwitch] = {}
        self._hk_status_lbls: dict[str, QLabel] = {}
        saved_hks = self._cfg.get("hotkeys", DEFAULT_HOTKEYS) or DEFAULT_HOTKEYS

        row_i = 1
        for aid, defaults in DEFAULT_HOTKEYS.items():
            cur = saved_hks.get(aid, defaults) if isinstance(saved_hks, dict) else defaults
            lbl = QLabel(str(cur.get("label", defaults["label"])))
            lbl.setObjectName("Subtitle")
            hk_lay.addWidget(lbl, row_i, 0)

            edit = HotkeyCaptureEdit(str(cur.get("combo", defaults["combo"])))
            self._hk_edits[aid] = edit
            hk_lay.addWidget(edit, row_i, 1)

            sw = ToggleSwitch(
                accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
                checked=bool(cur.get("enabled", True)),
            )
            self._hk_toggles[aid] = sw
            hk_lay.addWidget(sw, row_i, 2, Qt.AlignmentFlag.AlignCenter)

            st_lbl = QLabel("Ready")
            st_lbl.setObjectName("Muted")
            self._hk_status_lbls[aid] = st_lbl
            hk_lay.addWidget(st_lbl, row_i, 3)
            row_i += 1

        hk_lay.addWidget(self._muted_lbl("Overlay stays on top across apps until dismissed"), row_i, 0, 1, 2)
        self.flyout_stay_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(self._cfg.get("flyout_stay_on_top_until_dismissed", False)),
        )
        self.flyout_stay_switch.toggled.connect(self._on_flyout_stay_toggled)
        hk_lay.addWidget(self.flyout_stay_switch, row_i, 2, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(hk_card)

        # 3b. Notch / Island Personalise (Decoupled from Main App Theme)
        isl_card = QFrame()
        isl_card.setObjectName("Card")
        isl_lay = QGridLayout(isl_card)
        isl_lay.setContentsMargins(18, 16, 18, 16)
        isl_lay.setHorizontalSpacing(18)
        isl_lay.setVerticalSpacing(11)

        isl_hdr = QHBoxLayout()
        isl_title = QLabel("Notch / Island Personalise")
        isl_title.setObjectName("SectionTitle")
        isl_hdr.addWidget(isl_title)
        isl_hdr.addStretch()
        self.notch_preview_btn = QPushButton("Preview Notch")
        self.notch_preview_btn.setObjectName("SecondaryBtn")
        self.notch_preview_btn.clicked.connect(lambda: self._island.preview_notch() if self._island else None)
        isl_hdr.addWidget(self.notch_preview_btn)
        isl_lay.addLayout(isl_hdr, 0, 0, 1, 2)

        n_cfg = self._merged_notch_cfg()
        isl_lay.addWidget(self._muted_lbl("Enable top-center pill overlay (tap Media/Battery)"), 1, 0)
        self.island_enable_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(n_cfg.get("enabled", True)),
        )
        self.island_enable_switch.toggled.connect(self._on_island_options_changed)
        isl_lay.addWidget(self.island_enable_switch, 1, 1, Qt.AlignmentFlag.AlignRight)

        self.island_autohide_row_lbl = self._muted_lbl("Auto-hide when idle (pops in ~3.5s on track/event)")
        isl_lay.addWidget(self.island_autohide_row_lbl, 2, 0)
        self.island_autohide_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(n_cfg.get("auto_hide_idle", True)),
        )
        self.island_autohide_switch.toggled.connect(self._on_island_options_changed)
        isl_lay.addWidget(self.island_autohide_switch, 2, 1, Qt.AlignmentFlag.AlignRight)

        isl_lay.addWidget(self._muted_lbl("Lock notch on top continuously (stays on Media)"), 3, 0)
        self.island_lock_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(n_cfg.get("locked_on_top", False)),
        )
        self.island_lock_switch.toggled.connect(self._on_island_lock_switch_toggled)
        isl_lay.addWidget(self.island_lock_switch, 3, 1, Qt.AlignmentFlag.AlignRight)

        isl_lay.addWidget(self._muted_lbl("Backdrop Style (decoupled from app theme)"), 4, 0)
        self.island_style_combo = NoScrollComboBox()
        self.island_style_combo.addItem("Solid", "solid")
        self.island_style_combo.addItem("Transparent", "transparent")
        self.island_style_combo.addItem("Translucent (Win11 Blur)", "translucent")
        self.island_style_combo.addItem("Tint (Color Wash)", "tint")
        self.island_style_combo.addItem("Glass (Apple Frost)", "glass")
        init_style = str(n_cfg.get("backdrop_style", "glass"))
        self._active_notch_style = init_style
        s_idx = self.island_style_combo.findData(init_style)
        self.island_style_combo.setCurrentIndex(max(0, s_idx))
        self.island_style_combo.currentIndexChanged.connect(self._on_island_options_changed)
        isl_lay.addWidget(self.island_style_combo, 4, 1)

        self.notch_bg_row_lbl = self._muted_lbl("Solid Background Color")
        isl_lay.addWidget(self.notch_bg_row_lbl, 5, 0)
        nb_row = QHBoxLayout()
        nb_row.setSpacing(8)
        self.notch_bg_btn = QPushButton("Pick Color")
        self.notch_bg_btn.setObjectName("SecondaryBtn")
        self.notch_bg_btn.clicked.connect(self._on_pick_notch_color)
        nb_row.addWidget(self.notch_bg_btn)
        self.notch_bg_lbl = QLabel(str(n_cfg.get("solid_bg", "#18181F")).upper())
        self.notch_bg_lbl.setObjectName("MonoSmall")
        nb_row.addWidget(self.notch_bg_lbl)
        nb_row.addStretch()
        isl_lay.addLayout(nb_row, 5, 1)

        self.notch_opacity_row_lbl = self._muted_lbl("Glass Frost / Intensity")
        isl_lay.addWidget(self.notch_opacity_row_lbl, 6, 0)
        no_row = QHBoxLayout()
        self.notch_opacity_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.notch_opacity_slider.setRange(20, 100)
        init_val = int(n_cfg.get("glass_frost", 70) if init_style == "glass" else n_cfg.get("opacity", 82))
        self.notch_opacity_slider.setValue(init_val)
        self.notch_opacity_slider.valueChanged.connect(self._on_island_options_changed)
        no_row.addWidget(self.notch_opacity_slider, 1)
        self.notch_opacity_lbl = QLabel(f"{self.notch_opacity_slider.value()}%")
        self.notch_opacity_lbl.setObjectName("MonoSmall")
        no_row.addWidget(self.notch_opacity_lbl)
        isl_lay.addLayout(no_row, 6, 1)

        isl_lay.addWidget(self._muted_lbl("Notch Text / Icon Contrast"), 7, 0)
        self.notch_text_combo = NoScrollComboBox()
        self.notch_text_combo.addItem("Auto Contrast", "auto")
        self.notch_text_combo.addItem("Light Ink", "light")
        self.notch_text_combo.addItem("Dark Ink", "dark")
        t_idx = self.notch_text_combo.findData(str(n_cfg.get("text_mode", "auto")))
        self.notch_text_combo.setCurrentIndex(max(0, t_idx))
        self.notch_text_combo.currentIndexChanged.connect(self._on_island_options_changed)
        isl_lay.addWidget(self.notch_text_combo, 7, 1)

        isl_lay.addWidget(self._muted_lbl("Subtle 1px Specular Rim Border"), 8, 0)
        self.island_border_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(n_cfg.get("subtle_border", True)),
        )
        self.island_border_switch.toggled.connect(self._on_island_options_changed)
        isl_lay.addWidget(self.island_border_switch, 8, 1, Qt.AlignmentFlag.AlignRight)
        self._refresh_notch_personalise_controls(init_style, bool(n_cfg.get("locked_on_top", False)))
        lay.addWidget(isl_card)

        # 4. Tray, Fast Pair Filter & Windows Behavior
        sys_card = QFrame()
        sys_card.setObjectName("Card")
        sys_lay = QGridLayout(sys_card)
        sys_lay.setContentsMargins(18, 16, 18, 16)
        sys_lay.setHorizontalSpacing(18)
        sys_lay.setVerticalSpacing(12)

        st_title = QLabel("Tray Icon & App Behavior")
        st_title.setObjectName("SectionTitle")
        sys_lay.addWidget(st_title, 0, 0, 1, 2)

        sys_lay.addWidget(self._muted_lbl("Tray Icon Style"), 1, 0)
        self.tray_style_combo = NoScrollComboBox()
        self.tray_style_combo.addItem("Battery % Ring", "ring")
        self.tray_style_combo.addItem("Minimal Earbud + Battery Dot", "earbud")
        self.tray_style_combo.addItem("Mode Indicator Dot", "mode_dot")
        idx = self.tray_style_combo.findData(self._cfg.get("tray_icon_style", "ring"))
        self.tray_style_combo.setCurrentIndex(max(0, idx))
        self.tray_style_combo.currentIndexChanged.connect(self._on_tray_style_changed)
        sys_lay.addWidget(self.tray_style_combo, 1, 1)

        sys_lay.addWidget(self._muted_lbl("Earbud Side Mapping"), 2, 0)
        self.ear_map_combo = NoScrollComboBox()
        self.ear_map_combo.addItem("Auto-detect (Default: Left Primary)", "auto")
        self.ear_map_combo.addItem("Left Primary, Right Secondary", "primary_left")
        self.ear_map_combo.addItem("Right Primary, Left Secondary", "primary_right")
        idx2 = self.ear_map_combo.findData(self._cfg.get("primary_ear_mapping", "auto"))
        self.ear_map_combo.setCurrentIndex(max(0, idx2))
        self.ear_map_combo.currentIndexChanged.connect(self._on_ear_mapping_changed)
        sys_lay.addWidget(self.ear_map_combo, 2, 1)

        self.fp_filter_lbl = self._muted_lbl("Case Address Filter (Optional)")
        sys_lay.addWidget(self.fp_filter_lbl, 3, 0)
        self.fp_filter_row_w = QWidget()
        fp_row = QHBoxLayout(self.fp_filter_row_w)
        fp_row.setContentsMargins(0, 0, 0, 0)
        self.fp_filter_edit = QLineEdit(str(self._cfg.get("fastpair_filter_address", "")))
        self.fp_filter_edit.setPlaceholderText("Optional device address filter")
        fp_row.addWidget(self.fp_filter_edit, 1)
        fp_save_btn = QPushButton("Apply")
        fp_save_btn.setObjectName("SecondaryBtn")
        fp_save_btn.clicked.connect(self._on_save_fp_filter)
        fp_row.addWidget(fp_save_btn)
        sys_lay.addWidget(self.fp_filter_row_w, 3, 1)
        show_dev = bool(self._cfg.get("show_developer_tools", False))
        self.fp_filter_lbl.setVisible(show_dev)
        self.fp_filter_row_w.setVisible(show_dev)

        sys_lay.addWidget(self._muted_lbl("Flyout Widget Opacity"), 4, 0)
        op_row = QHBoxLayout()
        self.opacity_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(65, 100)
        self.opacity_slider.setValue(int(self._cfg.get("flyout_opacity", 96)))
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)
        op_row.addWidget(self.opacity_slider, 1)
        self.opacity_lbl = QLabel(f"{self.opacity_slider.value()}%")
        self.opacity_lbl.setObjectName("MonoSmall")
        op_row.addWidget(self.opacity_lbl)
        sys_lay.addLayout(op_row, 4, 1)

        sys_lay.addWidget(self._muted_lbl("Flyout Vertical Offset (px)"), 5, 0)
        oy_row = QHBoxLayout()
        self.offset_y_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.offset_y_slider.setRange(0, 64)
        self.offset_y_slider.setValue(int(self._cfg.get("flyout_offset_y", 8)))
        self.offset_y_slider.valueChanged.connect(self._on_offset_changed)
        oy_row.addWidget(self.offset_y_slider, 1)
        self.offset_y_lbl = QLabel(f"{self.offset_y_slider.value()}px")
        self.offset_y_lbl.setObjectName("MonoSmall")
        oy_row.addWidget(self.offset_y_lbl)
        sys_lay.addLayout(oy_row, 5, 1)

        sys_lay.addWidget(self._muted_lbl("Launch on Startup"), 6, 0)
        self.startup_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=is_startup_enabled(),
        )
        self.startup_switch.clicked.connect(self._on_startup_toggled)
        sys_lay.addWidget(self.startup_switch, 6, 1, Qt.AlignmentFlag.AlignLeft)

        sys_lay.addWidget(self._muted_lbl("Minimize to Tray on Close"), 7, 0)
        self.min_tray_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(self._cfg.get("minimize_to_tray_on_close", True)),
        )
        self.min_tray_switch.toggled.connect(lambda c: self._cfg.set("minimize_to_tray_on_close", c))
        sys_lay.addWidget(self.min_tray_switch, 7, 1, Qt.AlignmentFlag.AlignLeft)

        sys_lay.addWidget(self._muted_lbl("Demo / Offline Simulation Mode"), 8, 0)
        self.demo_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=self._worker.is_demo_mode,
        )
        self.demo_switch.clicked.connect(self._on_demo_toggled)
        sys_lay.addWidget(self.demo_switch, 8, 1, Qt.AlignmentFlag.AlignLeft)

        sys_lay.addWidget(self._muted_lbl("Show Developer Tools"), 9, 0)
        self.dev_tools_switch = ToggleSwitch(
            accent_hex=str(self._cfg.get("accent_color", "#F4F4F5")),
            checked=bool(self._cfg.get("show_developer_tools", False)),
        )
        self.dev_tools_switch.toggled.connect(self._on_dev_tools_toggled)
        sys_lay.addWidget(self.dev_tools_switch, 9, 1, Qt.AlignmentFlag.AlignLeft)

        lay.addWidget(sys_card)
        lay.addStretch()

        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _muted_lbl(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Subtitle")
        return lbl

    # ------------------------------------------------------------------ Tab 5: Protocol Lab

    def _build_lab_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t = QLabel("Diagnostics & Protocol Lab")
        t.setObjectName("PageTitle")
        t_col.addWidget(t)
        s = QLabel("Live Airoha RACE RX/TX log, passive Fast Pair BLE diagnostics, and safe manual hex sender.")
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        t_col.addWidget(s)
        hdr.addLayout(t_col, 1)

        sdp_btn = QPushButton("Probe SDP")
        sdp_btn.setObjectName("SecondaryBtn")
        sdp_btn.setToolTip("Run a one-shot uncached WinRT SDP query for RACE & Fast Pair channels")
        sdp_btn.clicked.connect(self._worker.request_manual_sdp_probe)
        hdr.addWidget(sdp_btn)

        rec_btn = QPushButton("Reconnect")
        rec_btn.setObjectName("SecondaryBtn")
        rec_btn.clicked.connect(self._on_manual_reconnect_clicked)
        self._reconnect_buttons.append(rec_btn)
        hdr.addWidget(rec_btn)
        lay.addLayout(hdr)

        self.demo_sim_card = QFrame()
        self.demo_sim_card.setObjectName("Card")
        ds_lay = QHBoxLayout(self.demo_sim_card)
        ds_lay.setContentsMargins(14, 9, 14, 9)
        ds_lay.setSpacing(8)
        ds_lbl = QLabel("SIMULATE EARBUD TAP:")
        ds_lbl.setStyleSheet("font-size: 10px; font-weight: 600; color: #38BDF8; letter-spacing: 0.7px;")
        ds_lay.addWidget(ds_lbl)
        for code, lbl in (
            (MODE_NORMAL, "Normal (0x00)"),
            (MODE_ANC, "ANC (0x03)"),
            (MODE_AMBIENT, "Ambient (0x0a)"),
            (MODE_SPEAKTHRU, "SpeakThru (0x0b)"),
        ):
            b = QPushButton(lbl)
            b.setObjectName("ChipBtn")
            b.clicked.connect(lambda _=False, c=code: self._worker.simulate_demo_mode_tap(c))
            ds_lay.addWidget(b)
        ds_lay.addStretch()
        self.demo_sim_card.setVisible(self._worker.is_demo_mode)
        lay.addWidget(self.demo_sim_card)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for fkey in ("ALL", "RX", "TX", "BLE", "SYS"):
            b = QPushButton(fkey)
            b.setObjectName("ChipBtn")
            b.setCheckable(True)
            b.setChecked(fkey == "ALL")
            b.clicked.connect(lambda _=False, fk=fkey: self._set_log_filter(fk))
            self._filter_btns[fkey] = b
            flt_row.addWidget(b)

        flt_row.addStretch()
        copy_btn = QPushButton("Copy Log")
        copy_btn.setObjectName("SecondaryBtn")
        copy_btn.clicked.connect(self._copy_packet_log)
        flt_row.addWidget(copy_btn)
        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("SecondaryBtn")
        clear_btn.clicked.connect(self._clear_packet_log)
        flt_row.addWidget(clear_btn)
        lay.addLayout(flt_row)

        self.packet_log = QTextEdit()
        self.packet_log.setObjectName("PacketLog")
        self.packet_log.setReadOnly(True)
        lay.addWidget(self.packet_log, 1)

        sender_card = QFrame()
        sender_card.setObjectName("Card")
        sc_lay = QVBoxLayout(sender_card)
        sc_lay.setContentsMargins(16, 12, 16, 12)
        sc_lay.setSpacing(8)

        sh = QHBoxLayout()
        st = QLabel("Safe Manual Hex Sender")
        st.setObjectName("SectionTitle")
        sh.addWidget(st)
        sh.addStretch()

        for lbl, hx in (
            ("Battery (0x0CD6)", CMD_HEX_BATTERY_QUERY),
            ("Partner Route (0x0D00)", CMD_HEX_PARTNER_ROUTE_QUERY),
            ("Mode Poll (0x0901)", CMD_HEX_MODE_POLL),
        ):
            qb = QPushButton(lbl)
            qb.setObjectName("ChipBtn")
            qb.clicked.connect(lambda _=False, h=hx: self.hex_input.setText(h))
            sh.addWidget(qb)
        sc_lay.addLayout(sh)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(8)
        self.hex_input = QLineEdit()
        self.hex_input.setPlaceholderText("e.g. 055A0300D60C00  (spaces allowed)")
        self.hex_input.setStyleSheet("font-family: 'Cascadia Mono', 'Consolas', monospace;")
        self.hex_input.textChanged.connect(self._on_hex_input_changed)
        self.hex_input.returnPressed.connect(self._on_send_manual_hex)
        inp_row.addWidget(self.hex_input, 1)

        send_btn = QPushButton("Send Hex")
        send_btn.setObjectName("PrimaryBtn")
        send_btn.clicked.connect(self._on_send_manual_hex)
        inp_row.addWidget(send_btn)
        sc_lay.addLayout(inp_row)

        self.hex_safety_lbl = QLabel("Safety guard active: 0x0900 commands are blocked unless explicitly confirmed.")
        self.hex_safety_lbl.setObjectName("Muted")
        self.hex_safety_lbl.setWordWrap(True)
        sc_lay.addWidget(self.hex_safety_lbl)

        lay.addWidget(sender_card)
        return page

    # ------------------------------------------------------------------ Signals Wiring

    def _connect_signals(self) -> None:
        self.stack.currentChanged.connect(lambda _idx: self._sync_all_views())
        self._worker.connection_changed.connect(self._on_connection_changed)
        self._worker.mode_updated.connect(self._on_mode_updated)
        self._worker.battery_updated.connect(self._on_battery_updated)
        self._worker.partner_status_changed.connect(self._on_partner_status_changed)
        self._worker.partner_route_updated.connect(self._on_partner_route_updated)
        self._worker.firmware_updated.connect(self._on_firmware_updated)
        self._worker.packet_logged.connect(self._on_packet_logged)
        self._worker.command_blocked.connect(self._on_command_blocked)

        if self._fastpair is not None:
            self._fastpair.battery_detected.connect(self._on_fastpair_battery)
            self._fastpair.status_changed.connect(self._on_fastpair_status)
            self._fastpair.raw_advert_logged.connect(self._on_fastpair_raw_log)

        if self._bt_worker is not None:
            self._bt_worker.devices_updated.connect(self._on_bt_devices_updated)

        if self._hotkeys is not None:
            self._hotkeys.hotkey_triggered.connect(self._on_global_hotkey)

        if self._audio_worker is not None:
            self._audio_worker.audio_updated.connect(self._on_audio_updated)

        if self._system_audio is not None:
            self._system_audio.state_changed.connect(self._on_system_audio_changed)
            self._system_audio.action_error.connect(self._on_system_audio_error)

        if self._media_session is not None:
            self._media_session.session_changed.connect(self._on_media_session_changed)

        if self._island is not None:
            self._island.set_appearance_config(self._merged_notch_cfg())
            self._island.prev_clicked.connect(
                lambda: self._media_session.previous_track() if self._media_session else None
            )
            self._island.play_pause_clicked.connect(
                lambda: self._media_session.toggle_play_pause() if self._media_session else None
            )
            self._island.next_clicked.connect(
                lambda: self._media_session.next_track() if self._media_session else None
            )
            self._island.next_session_clicked.connect(
                lambda: self._media_session.cycle_next_session() if self._media_session else None
            )
            self._island.shuffle_clicked.connect(
                lambda: self._media_session.toggle_shuffle() if self._media_session else None
            )
            self._island.seek_requested.connect(
                lambda sec: self._media_session.seek_to_seconds(sec) if self._media_session else None
            )
            self._island.volume_changed.connect(self._on_volume_slider_changed)
            self._island.mute_toggled.connect(self._on_mute_toggled)
            self._island.lock_toggled.connect(self._on_island_lock_from_notch)
            self._island.suppression_changed.connect(self._tray.set_notch_suppressed)
            self._island.open_app_requested.connect(self.show_and_focus)

        if self._app_eq_watcher is not None:
            self._app_eq_watcher.preset_auto_switched.connect(self._on_aeq_auto_switched)
            self._app_eq_watcher.override_changed.connect(self._on_aeq_override_changed)

        self.ov_volume_rocker.volume_changed.connect(self._on_volume_slider_changed)
        self.ov_volume_rocker.mute_toggled.connect(self._on_mute_toggled)

        self._flyout.speakthru_toggled.connect(self._on_speakthru_toggled)
        self._flyout.mode_clicked.connect(self._on_mode_clicked)
        self._flyout.eq_preset_selected.connect(self._on_eq_preset_selected)
        self._flyout.refresh_requested.connect(self._on_flyout_opened_refresh)
        self._flyout.open_app_requested.connect(self.show_and_focus)
        self._flyout.pin_toggled.connect(lambda c: self._cfg.set("flyout_pinned", c))
        self._flyout.volume_changed.connect(self._on_volume_slider_changed)
        self._flyout.mute_toggled.connect(self._on_mute_toggled)
        self._flyout.output_selected.connect(self._on_output_device_selected)
        self._flyout.media_prev_clicked.connect(
            lambda: self._media_session.previous_track() if self._media_session else None
        )
        self._flyout.media_play_pause_clicked.connect(
            lambda: self._media_session.toggle_play_pause() if self._media_session else None
        )
        self._flyout.media_next_clicked.connect(
            lambda: self._media_session.next_track() if self._media_session else None
        )
        self._flyout.media_shuffle_clicked.connect(
            lambda: self._media_session.toggle_shuffle() if self._media_session else None
        )
        self._flyout.media_next_session_clicked.connect(
            lambda: self._media_session.cycle_next_session() if self._media_session else None
        )
        self._flyout.media_seek_requested.connect(
            lambda sec: self._media_session.seek_to_seconds(sec) if self._media_session else None
        )

        self._tray.flyout_toggle_requested.connect(self._on_tray_flyout_toggle)
        self._tray.open_app_requested.connect(self.show_and_focus)
        self._tray.show_notch_requested.connect(
            lambda: self._island.cancel_suppression() if self._island else None
        )
        self._tray.speakthru_toggle_requested.connect(
            lambda: self._on_speakthru_toggled(self._mode_key != "speakthru")
        )
        self._tray.refresh_battery_requested.connect(self._on_refresh_battery)
        self._tray.mode_switch_requested.connect(self._on_mode_clicked)
        self._tray.demo_mode_toggled.connect(self._on_demo_toggled)
        self._tray.startup_toggled.connect(self._on_startup_toggled)
        self._tray.quit_requested.connect(self.quit_application)

    # ------------------------------------------------------------------ Worker / BLE / BT Slots

    def _on_connection_changed(self, state: str, message: str) -> None:
        self._conn_state = state
        self._conn_text = message
        if not self._is_live_connected():
            # Clear stale live values so disconnected state is strictly honest (A2)
            self._primary_batt = None
            self._partner_batt = None
            self._partner_connected = None
            self._partner_absent_streak = 0
            self._prev_dual_left = None
            self._prev_dual_right = None
            self._partner_route = ""
            self._mode_code = None
            self._mode_key = "unknown"
            self._case_is_live = False
            self._pending_speakthru = False
            self._pending_timer.stop()
        self._sync_all_views()

    def _on_mode_updated(self, code: int, key: str, source: str) -> None:
        self._mode_code = code
        self._mode_key = key
        self._pending_speakthru = False
        self._pending_timer.stop()
        self._sync_mode_views()
        self._update_tray()

    def _on_battery_updated(self, source: str, pct: int) -> None:
        val = _valid_pct(pct)
        if val is None:
            return
        if source == "partner":
            self._partner_batt = val
            self._partner_connected = True
            self._partner_absent_streak = 0
        else:
            self._primary_batt = val
        self._sync_battery_views()
        self._update_tray()

    def _on_partner_status_changed(self, connected: bool, _reason: str) -> None:
        if connected:
            self._partner_connected = True
            self._partner_absent_streak = 0
        else:
            self._partner_connected = False
            self._partner_absent_streak += 1
            # Invalidate stale partner reading immediately on drop/RHO so it never sticks on wrong side
            self._partner_batt = None
            self._partner_route = ""
        self._sync_battery_views()
        self._update_tray()

    def _on_partner_route_updated(self, route_hex: str) -> None:
        self._partner_route = route_hex

    def _on_firmware_updated(self, fw: str) -> None:
        self._firmware = fw
        self._sync_header_views()

    def _on_fastpair_battery(self, reading: FastPairBatteryReading) -> None:
        if (
            reading.case_pct is not None
            or reading.left_pct is not None
            or reading.right_pct is not None
            or reading.left_charging
            or reading.right_charging
            or reading.case_charging
        ):
            case_v = _valid_pct(reading.case_pct)
            left_v = _valid_pct(reading.left_pct)
            right_v = _valid_pct(reading.right_pct)
            if case_v is not None:
                self._case_batt = case_v
                self._case_charging = reading.case_charging
                self._case_is_live = True
            # Propagate None (0x7F unavailable) & charging flags honestly — never freeze stale side %
            self._fp_left_batt = left_v
            self._fp_left_charging = bool(reading.left_charging)
            self._fp_right_batt = right_v
            self._fp_right_charging = bool(reading.right_charging)
            self._case_ts = reading.timestamp or time.time()
            self._fp_live = True
            self._cfg.set(
                "fastpair_case_cache",
                {
                    "percent": self._case_batt,
                    "charging": self._case_charging,
                    "timestamp": self._case_ts,
                    "source_addr": reading.address,
                    "left": self._fp_left_batt,
                    "right": self._fp_right_batt,
                },
            )
            self._sync_battery_views()

    def _on_fastpair_status(self, state: str, msg: str) -> None:
        self._ble_status_text = msg
        self._on_packet_logged(time.strftime("%H:%M:%S"), "BLE", "", f"[{state}] {msg}")
        self._sync_battery_views()

    def _on_fastpair_raw_log(self, line: str) -> None:
        self._on_packet_logged(time.strftime("%H:%M:%S"), "BLE", "", line)

    def _on_bt_devices_updated(self, devices: list[BluetoothDeviceInfo], error: str) -> None:
        self._bt_devices = devices
        self._bt_devices_err = error
        prev_win_conn = self._lucid_win_connected

        # Auto-select on first launch if mac_address is empty and exactly one Nirvana Lucid is paired
        saved_mac = str(self._cfg.get("mac_address", "") or "").strip()
        if not saved_mac and not self._worker.is_demo_mode and devices:
            lucid_matches = [d for d in devices if "nirvana lucid" in d.name.lower()]
            if len(lucid_matches) == 1:
                picked = lucid_matches[0]
                self._apply_selected_bt_device(picked, reconnect=True)
                saved_mac = picked.formatted_mac

        self._rebuild_device_picker_combo()

        saved_compact = saved_mac.replace(":", "").upper()
        lucid_dev = next(
            (d for d in devices if (saved_compact and d.mac == saved_compact) or (not saved_compact and d.is_lucid)),
            None,
        )
        profile = str(self._cfg.get("protocol_profile", "auto") or "auto").lower()
        if lucid_dev is not None:
            self._lucid_win_connected = bool(lucid_dev.connected)
            self._lucid_pnp_batt = lucid_dev.battery
            if (
                profile != "generic"
                and bool(saved_mac)
                and self._lucid_win_connected
                and not prev_win_conn
                and not self._is_live_connected()
                and not self._worker.is_demo_mode
                and (time.monotonic() - self._last_auto_reconnect_ts) > 15.0
            ):
                self._last_auto_reconnect_ts = time.monotonic()
                self._on_packet_logged(
                    time.strftime("%H:%M:%S"),
                    "SYS",
                    "",
                    "Windows reported earbuds audio connected — settling 3s before connecting",
                )
                self._worker.request_reconnect(immediate=False)
        elif not error:
            self._lucid_win_connected = False
            self._lucid_pnp_batt = None
        self._render_bt_devices()
        self._sync_header_views()
        self._sync_battery_views()

    def _rebuild_device_picker_combo(self) -> None:
        if not hasattr(self, "device_picker_combo"):
            return
        cur_mac = str(self._cfg.get("mac_address", "") or "").replace(":", "").upper()
        self.device_picker_combo.blockSignals(True)
        self.device_picker_combo.clear()
        self.device_picker_combo.addItem("Select a paired device...", userData=None)
        sel_idx = 0
        for d in self._bt_devices:
            tag = " (Nirvana Lucid)" if "nirvana lucid" in d.name.lower() else ""
            status = " — Connected" if d.connected else ""
            self.device_picker_combo.addItem(f"{d.name}{tag}{status}", userData=d)
            if cur_mac and d.mac == cur_mac:
                sel_idx = self.device_picker_combo.count() - 1
        self.device_picker_combo.setCurrentIndex(sel_idx)
        self.device_picker_combo.blockSignals(False)

        profile = str(self._cfg.get("protocol_profile", "auto") or "auto").lower()
        if not cur_mac:
            self.device_picker_note.setText("Pick your Nirvana Lucid earbuds above to enable battery and mode controls.")
            self.device_picker_note.setVisible(True)
        elif profile == "generic":
            self.device_picker_note.setText(
                "Generic Bluetooth device selected — hardware mode controls are disabled; media, volume, Notch, Flyout, and EQ stay active."
            )
            self.device_picker_note.setVisible(True)
        else:
            self.device_picker_note.setVisible(False)

    def _apply_selected_bt_device(self, dev: BluetoothDeviceInfo | None, reconnect: bool = True) -> None:
        if dev is None:
            self._cfg.set("mac_address", "", save=False)
            self._cfg.set("device_name", "", save=False)
            self._cfg.set("protocol_profile", "auto", save=True)
            if self._bt_worker is not None:
                self._bt_worker.set_lucid_mac("")
            if self._audio_worker is not None:
                self._audio_worker.set_target_name("")
            if reconnect:
                self._worker.request_reconnect(immediate=True)
            return

        is_lucid = "nirvana lucid" in dev.name.lower()
        new_profile = "airoha_lucid" if is_lucid else "generic"
        self._cfg.set("mac_address", dev.formatted_mac, save=False)
        self._cfg.set("device_name", dev.name, save=False)
        self._cfg.set("protocol_profile", new_profile, save=True)
        self.name_edit.setText(dev.name)
        if self._bt_worker is not None:
            self._bt_worker.set_lucid_mac(dev.mac)
        if self._audio_worker is not None:
            self._audio_worker.set_target_name(dev.name)
            self._audio_worker.request_refresh(force=True)
        self._primary_batt = None
        self._partner_batt = None
        self._partner_connected = None
        self._partner_absent_streak = 0
        self._prev_dual_left = None
        self._prev_dual_right = None
        self._mode_code = None
        self._mode_key = "unknown"
        if reconnect:
            self._worker.request_reconnect(immediate=True)
        self._sync_all_views()

    def _on_device_picker_changed(self, idx: int) -> None:
        if idx < 0:
            return
        dev = self.device_picker_combo.itemData(idx)
        if dev is None or isinstance(dev, BluetoothDeviceInfo):
            self._apply_selected_bt_device(dev, reconnect=True)
            self._rebuild_device_picker_combo()

    def _on_bt_filter_toggled(self, checked: bool) -> None:
        self._bt_connected_only = checked
        self._cfg.set("bt_devices_connected_only", checked)
        self._render_bt_devices()

    def _on_bt_refresh_clicked(self) -> None:
        if self._bt_worker is not None:
            self._bt_worker.request_refresh(force=True)

    def _on_phone_battery_opts_changed(self) -> None:
        ble_on = self.phone_ble_switch.isChecked()
        adb_on = self.phone_adb_switch.isChecked()
        self._cfg.set("phone_ble_battery_enabled", ble_on, save=False)
        self._cfg.set("phone_adb_battery_enabled", adb_on, save=True)
        if self._bt_worker is not None:
            self._bt_worker.set_phone_battery_options(ble_on, adb_on)
            self._bt_worker.request_refresh(force=True)

    def _render_bt_devices(self) -> None:
        while self.bt_list_container.count():
            item = self.bt_list_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if self._bt_devices_err and not self._bt_devices:
            err_lbl = QLabel(self._bt_devices_err)
            err_lbl.setObjectName("Muted")
            self.bt_list_container.addWidget(err_lbl)
            return

        shown = [d for d in self._bt_devices if (d.connected or not self._bt_connected_only)]
        if not shown:
            empty_txt = "No other connected Bluetooth devices." if self._bt_connected_only else "No paired Bluetooth devices reported."
            lbl = QLabel(empty_txt)
            lbl.setObjectName("Muted")
            self.bt_list_container.addWidget(lbl)
            return

        for dev in shown:
            row = QFrame()
            row.setObjectName("Badge")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(12, 8, 12, 8)
            r_lay.setSpacing(10)

            dot = ConnectionDot("connected" if dev.connected else "disconnected", 8)
            r_lay.addWidget(dot)

            name_col = QVBoxLayout()
            name_col.setSpacing(1)
            nm = QLabel(dev.name)
            nm.setObjectName("DeviceRowTitle")
            name_col.addWidget(nm)
            meta = dev.category
            ml = QLabel(meta)
            ml.setObjectName("Muted")
            name_col.addWidget(ml)
            r_lay.addLayout(name_col, 1)

            if dev.is_lucid:
                tag = QLabel("Controlled by this app")
                tag.setStyleSheet(
                    "font-size: 10px; font-weight: 600; color: #22C55E; "
                    "border: 1px solid rgba(34, 197, 94, 85); border-radius: 5px; padding: 2px 6px;"
                )
                r_lay.addWidget(tag)
            else:
                st_lbl = QLabel("Connected" if dev.connected else "Paired")
                st_lbl.setObjectName("Subtitle" if dev.connected else "Muted")
                r_lay.addWidget(st_lbl)

            if not dev.is_lucid and dev.battery is not None:
                if dev.battery_source == "ADB":
                    chg = " CHG" if dev.battery_charging else ""
                    b_txt = f"{dev.battery}%{chg}"
                    b_tip = "Exact phone battery level."
                elif dev.battery_source == "BLE":
                    b_txt = f"{dev.battery}%"
                    b_tip = "Exact Bluetooth battery level."
                elif dev.battery_source == "HFP":
                    b_txt = f"~{dev.battery}%"
                    b_tip = "Approximate battery level reported in 10% steps."
                else:
                    b_txt = f"{dev.battery}%"
                    b_tip = "Reported Bluetooth battery level."
                bl = QLabel(b_txt)
                bl.setObjectName("MonoSmall")
                bl.setToolTip(b_tip)
                r_lay.addWidget(bl)

            self.bt_list_container.addWidget(row)

    def _on_packet_logged(self, ts: str, direction: str, hex_str: str, summary: str) -> None:
        entry = (ts, direction, hex_str, summary)
        self._log_entries.append(entry)
        if len(self._log_entries) > 600:
            self._log_entries = self._log_entries[-500:]
        if self._log_filter in ("ALL", direction):
            self._append_log_html(entry)

    def _on_command_blocked(self, hex_str: str, reason: str) -> None:
        self.hex_safety_lbl.setStyleSheet("font-size: 11px; color: #EF4444;")
        self.hex_safety_lbl.setText(f"Blocked {hex_str}: {reason}")

    # ------------------------------------------------------------------ Actions

    def _on_dev_tools_toggled(self, checked: bool) -> None:
        show_dev = bool(checked)
        self._cfg.set("show_developer_tools", show_dev)
        if len(self.nav_buttons) > 4:
            self.nav_buttons[4].setVisible(show_dev)
        self.test_hex_btn.setVisible(show_dev)
        self.fp_filter_lbl.setVisible(show_dev)
        self.fp_filter_row_w.setVisible(show_dev)
        if not show_dev and self.stack.currentIndex() == 4:
            self.stack.setCurrentIndex(3)
            self.nav_buttons[3].setChecked(True)

    def _open_protocol_lab(self) -> None:
        if not bool(self._cfg.get("show_developer_tools", False)):
            self.dev_tools_switch.setChecked(True)
        self.stack.setCurrentIndex(4)
        self.nav_buttons[4].setChecked(True)

    def _on_manual_reconnect_clicked(self) -> None:
        if self._reconnect_cooldown_timer.isActive():
            return
        for btn in self._reconnect_buttons:
            btn.setEnabled(False)
            btn.setText("Wait (10s)")
            btn.setToolTip("Cooling down (10s) to protect RFCOMM Ch. 3")
        self._reconnect_cooldown_timer.start(10_000)
        self._worker.request_reconnect(immediate=True)

    def _end_reconnect_cooldown(self) -> None:
        for btn in self._reconnect_buttons:
            btn.setEnabled(True)
            btn.setText("Reconnect")
            btn.setToolTip("")

    def _on_flyout_opened_refresh(self) -> None:
        # Paint latest cached state immediately (zero blocking on UI thread)
        self._sync_header_views()
        self._sync_mode_views()
        self._sync_battery_views()
        if self._system_audio is not None:
            snap_a = self._system_audio.last_snapshot
            self._flyout.update_system_audio(snap_a)
            self._system_audio.refresh_now()
        self._flyout.update_media_session(
            self._canonical_media,
            decoded_cover=(self._canonical_cover_pm if not self._canonical_cover_pm.isNull() else None),
        )
        # Debounced non-blocking RFCOMM battery + partner-route poll (2s cooldown)
        self._on_refresh_battery(from_auto=True)

    def _on_refresh_battery(self, from_auto: bool = False) -> None:
        if not self._is_live_connected():
            return
        now = time.monotonic()
        if from_auto and (now - self._last_batt_refresh_ts) < 2.0:
            return
        self._last_batt_refresh_ts = now
        self._worker.refresh_battery()

    def _on_quick_speakthru_clicked(self, checked: bool) -> None:
        self._on_speakthru_toggled(checked)

    def _on_speakthru_toggled(self, enabled: bool) -> None:
        if not self._is_live_connected():
            self._sync_mode_views()
            return
        ok, _ = self._worker.set_speakthru(enabled)
        if ok:
            self._pending_speakthru = True
            self._pending_timer.start(3500)
            self._sync_mode_views()

    def _clear_pending_speakthru(self) -> None:
        self._pending_speakthru = False
        self._sync_mode_views()

    def _on_mode_clicked(self, mode_key: str) -> None:
        if not self._is_live_connected():
            return
        if mode_key == "speakthru":
            self._on_speakthru_toggled(self._mode_key != "speakthru")
            return
        hex_cmd = self._cfg.get_mode_setter_hex(mode_key)
        if hex_cmd:
            self._worker.send_hex(hex_cmd, label=f"Mode Set: {mode_key}")
            self.mode_hint_lbl.setText(f"Sent configured command for {mode_key.upper()}: {hex_cmd}")
        else:
            self.mode_hint_lbl.setText(
                f"{mode_key.capitalize()} is read-only sync (tap right bud). "
                f"To enable PC switching, set modes.{mode_key}_set in protocol_config.json."
            )

    # --- 6-Band Spotify-Style Graphic EQ ---

    def _on_geq_enabled_toggled(self, enabled: bool) -> None:
        self._eq_enabled = bool(enabled)
        self._cfg.set_eq("enabled", self._eq_enabled)
        self.graphic_eq.set_enabled_visual(self._eq_enabled)
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()

    def _on_geq_profile_clicked(self, name: str) -> None:
        self._eq_enabled = True
        self._cfg.set_eq("enabled", True, save=False)
        self.graphic_eq.set_enabled_visual(True)
        if name == "Custom":
            self._eq_preset_name = "Custom"
            self._eq_bands = list(self._eq_custom_bands)
        elif name in BUILTIN_EQ_PRESETS:
            self._eq_preset_name = name
            self._eq_bands = list(BUILTIN_EQ_PRESETS[name])
        else:
            return
        self._eq_preamp = compute_auto_preamp(self._eq_bands)
        self.graphic_eq.set_bands(self._eq_bands, animate=True)
        self._mark_aeq_manual_override()
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()

    def _on_geq_band_changed(self, idx: int, val: float) -> None:
        if 0 <= idx < len(self._eq_bands):
            self._eq_bands[idx] = val
            self._eq_custom_bands = list(self._eq_bands)
            self._eq_preset_name = "Custom"
            self._eq_preamp = compute_auto_preamp(self._eq_bands)
            self._mark_aeq_manual_override()
            self._update_eq_headroom_label()
            self._schedule_live_apo()

    def _on_geq_bands_committed(self, bands: list[float]) -> None:
        self._eq_bands = sanitize_bands(bands)
        self._eq_custom_bands = list(self._eq_bands)
        self._eq_preset_name = "Custom"
        self._eq_preamp = compute_auto_preamp(self._eq_bands)
        self._mark_aeq_manual_override()
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()

    def _on_geq_reset_flat(self) -> None:
        self._eq_preset_name = "Custom"
        self._eq_bands = [0.0] * len(self._eq_bands)
        self._eq_custom_bands = list(self._eq_bands)
        self._eq_preamp = 0.0
        self.graphic_eq.set_bands(self._eq_bands, animate=True)
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()

    def _update_eq_headroom_label(self) -> None:
        if not self._eq_enabled:
            self.eq_headroom_lbl.setText("Equalizer bypassed")
        elif self._eq_preamp < 0.0:
            self.eq_headroom_lbl.setText(f"Auto headroom: {self._eq_preamp:+.1f} dB")
        else:
            self.eq_headroom_lbl.setText("Flat headroom: 0.0 dB")

    def _persist_and_maybe_write_apo(self) -> None:
        self._eq_preamp = compute_auto_preamp(self._eq_bands)
        geq = self._cfg.config.setdefault("graphic_eq", {})
        geq["enabled"] = self._eq_enabled
        geq["preamp_db"] = self._eq_preamp
        geq["bands_db"] = sanitize_bands(self._eq_bands)
        geq["custom_bands_db"] = sanitize_bands(self._eq_custom_bands)
        geq["active_preset"] = self._eq_preset_name
        geq["custom_presets"] = self._eq_custom_presets
        self._cfg.save_config()
        # Always write the user-writable AppData EQ file immediately (debounced during drags)
        self._flush_live_apo()

    # ------------------------------------------------------------------ Phase B: Hotkeys, Audio, APO, Auto-EQ

    def _apply_hotkeys(self) -> None:
        if self._hotkeys is None:
            return
        saved = self._cfg.get("hotkeys", DEFAULT_HOTKEYS) or {}
        bindings = {**DEFAULT_HOTKEYS, **(saved if isinstance(saved, dict) else {})}
        self._hk_statuses = self._hotkeys.apply_bindings(bindings)
        for aid, status in self._hk_statuses.items():
            lbl = self._hk_status_lbls.get(aid)
            if lbl is None:
                continue
            if not status.enabled:
                lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.text_muted};")
                lbl.setText("Disabled")
            elif status.registered:
                lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.log_rx};")
                lbl.setText("Active")
            else:
                lbl.setStyleSheet("font-size: 11px; color: #EF4444;")
                lbl.setText(status.error or "Conflict")
                lbl.setToolTip(status.error)

    def _on_save_hotkeys(self) -> None:
        new_hks: dict[str, dict[str, object]] = {}
        for aid, defaults in DEFAULT_HOTKEYS.items():
            new_hks[aid] = {
                "label": defaults["label"],
                "combo": self._hk_edits[aid].text().strip(),
                "enabled": self._hk_toggles[aid].isChecked(),
            }
        self._cfg.set("hotkeys", new_hks)
        self._apply_hotkeys()

    def _on_flyout_stay_toggled(self, checked: bool) -> None:
        self._cfg.set("flyout_stay_on_top_until_dismissed", checked)
        self._flyout.set_stay_on_top_until_dismissed(checked)

    def _on_tray_flyout_toggle(self, tray_geometry: QRect) -> None:
        self._push_canonical_media(self._canonical_media)
        self._flyout.toggle_near_tray(tray_geometry)

    def _on_global_hotkey(self, action_id: str) -> None:
        if action_id == "flyout_overlay":
            self._push_canonical_media(self._canonical_media)
            self._flyout.toggle_over_apps(self._tray.geometry())
        elif action_id == "toggle_speakthru":
            if self._is_live_connected():
                self._on_speakthru_toggled(self._mode_key != "speakthru")
        elif action_id == "toggle_main_window":
            if self.isVisible() and self.isActiveWindow():
                self.hide()
            else:
                self.show_and_focus()
        elif action_id == "lock_notch_on_top":
            if self._island is not None:
                self._island.toggle_locked_on_top()

    def _push_canonical_media(self, snap: MediaSessionSnapshot) -> None:
        self._canonical_media = snap
        tkey = snap.track_key()
        if tkey != self._canonical_cover_key:
            self._canonical_cover_key = tkey
            self._canonical_cover_pm = QPixmap()
        if snap.cover_bytes and self._canonical_cover_pm.isNull():
            img = QImage.fromData(snap.cover_bytes)
            if not img.isNull():
                self._canonical_cover_pm = QPixmap.fromImage(img)
        elif not snap.cover_bytes:
            self._canonical_cover_pm = QPixmap()

        shared_pm = self._canonical_cover_pm if not self._canonical_cover_pm.isNull() else None
        if self._island is not None:
            self._island.set_media_state(snap, decoded_cover=shared_pm)
        self._flyout.update_media_session(snap, decoded_cover=shared_pm)

    def _on_media_session_changed(self, snap: MediaSessionSnapshot) -> None:
        self._push_canonical_media(snap)

    def _merged_notch_cfg(self) -> dict:
        isl_cfg = self._cfg.get("dynamic_island", {}) or {}
        na_cfg = self._cfg.get("notch_appearance", {}) or {}
        style = str(na_cfg.get("backdrop_style", isl_cfg.get("notch_style", "glass"))).lower().strip()
        if style == "frosted":
            style = "glass"
        if style not in ("solid", "transparent", "translucent", "tint", "glass"):
            style = "glass"
        tint_bg = str(na_cfg.get("tint_bg", na_cfg.get("translucent_bg", "#24242E")))
        return {
            "enabled": bool(isl_cfg.get("enabled", True)),
            "auto_hide_idle": bool(isl_cfg.get("auto_hide_idle", True)),
            "locked_on_top": bool(isl_cfg.get("locked_on_top", False)),
            "backdrop_style": style,
            "solid_bg": str(na_cfg.get("solid_bg", "#18181F")),
            "tint_bg": tint_bg,
            "translucent_bg": tint_bg,
            "opacity": int(na_cfg.get("opacity", 82)),
            "glass_frost": int(na_cfg.get("glass_frost", 70)),
            "text_mode": str(na_cfg.get("text_mode", "auto")),
            "subtle_border": bool(na_cfg.get("subtle_border", True)),
        }

    def _refresh_notch_personalise_controls(self, style: str, locked: bool) -> None:
        na = self._cfg.get("notch_appearance", {}) or {}
        # Clarify / dim Auto-hide row when Lock overrides it
        self.island_autohide_switch.setEnabled(not locked)
        self.island_autohide_row_lbl.setText(
            "Auto-hide when idle (overridden while Lock on top is ON)"
            if locked
            else "Auto-hide when idle (pops in ~3.5s on track/event)"
        )

        if style == "solid":
            self.notch_bg_row_lbl.setText("Solid Background Color")
            self.notch_bg_btn.setEnabled(True)
            self.notch_bg_lbl.setText(str(na.get("solid_bg", "#18181F")).upper())
            self.notch_opacity_row_lbl.setText("Opacity / Frost (Opaque in Solid)")
            self.notch_opacity_slider.setEnabled(False)
            self.notch_opacity_lbl.setText("100%")
        elif style == "transparent":
            self.notch_bg_row_lbl.setText("Notch Background Color (Clear)")
            self.notch_bg_btn.setEnabled(False)
            self.notch_bg_lbl.setText("CLEAR")
            self.notch_opacity_row_lbl.setText("Opacity / Frost (Clear)")
            self.notch_opacity_slider.setEnabled(False)
            self.notch_opacity_lbl.setText("0%")
        elif style == "translucent":
            self.notch_bg_row_lbl.setText("Notch Background Color (Neutral Blur)")
            self.notch_bg_btn.setEnabled(False)
            self.notch_bg_lbl.setText("AUTO BLUR")
            self.notch_opacity_row_lbl.setText("Opacity / Frost (Win11 Blur)")
            self.notch_opacity_slider.setEnabled(False)
            self.notch_opacity_lbl.setText("Auto")
        elif style == "tint":
            tint_hex = str(na.get("tint_bg", na.get("translucent_bg", "#24242E"))).upper()
            val = max(20, min(100, int(na.get("opacity", 82))))
            self.notch_bg_row_lbl.setText("Tint Background Color")
            self.notch_bg_btn.setEnabled(True)
            self.notch_bg_lbl.setText(tint_hex)
            self.notch_opacity_row_lbl.setText("Tint Opacity")
            self.notch_opacity_slider.setEnabled(True)
            self.notch_opacity_slider.blockSignals(True)
            self.notch_opacity_slider.setValue(val)
            self.notch_opacity_slider.blockSignals(False)
            self.notch_opacity_lbl.setText(f"{val}%")
        else:  # 'glass'
            val = max(20, min(100, int(na.get("glass_frost", 70))))
            self.notch_bg_row_lbl.setText("Notch Background Color (Liquid Frost)")
            self.notch_bg_btn.setEnabled(False)
            self.notch_bg_lbl.setText("APPLE FROST")
            self.notch_opacity_row_lbl.setText("Glass Frost / Intensity")
            self.notch_opacity_slider.setEnabled(True)
            self.notch_opacity_slider.blockSignals(True)
            self.notch_opacity_slider.setValue(val)
            self.notch_opacity_slider.blockSignals(False)
            self.notch_opacity_lbl.setText(f"{val}%")

    def _on_pick_notch_color(self) -> None:
        na = self._cfg.config.setdefault("notch_appearance", {})
        style = str(self.island_style_combo.currentData() or "glass")
        key = "solid_bg" if style == "solid" else "tint_bg"
        cur = QColor(str(na.get(key, na.get("solid_bg", "#18181F"))))
        chosen = QColorDialog.getColor(cur, self, "Choose Notch Background Color")
        if chosen.isValid():
            hx = chosen.name().upper()
            na[key] = hx
            if key == "tint_bg":
                na["translucent_bg"] = hx
            self._cfg.save_config()
            self.notch_bg_lbl.setText(hx)
            if self._island is not None:
                self._island.set_appearance_config(self._merged_notch_cfg())

    def _on_island_options_changed(self) -> None:
        enabled = self.island_enable_switch.isChecked()
        auto_hide = self.island_autohide_switch.isChecked()
        locked = self.island_lock_switch.isChecked()
        style = str(self.island_style_combo.currentData() or "glass")
        text_mode = str(self.notch_text_combo.currentData() or "auto")
        subtle_border = self.island_border_switch.isChecked()

        na = self._cfg.config.setdefault("notch_appearance", {})
        na["style_version"] = 4
        if style == self._active_notch_style:
            # Slider or toggle changed inside the active style
            slider_val = int(self.notch_opacity_slider.value())
            if style == "tint":
                na["opacity"] = slider_val
            elif style == "glass":
                na["glass_frost"] = slider_val
        self._active_notch_style = style

        self._cfg.set(
            "dynamic_island",
            {
                "enabled": enabled,
                "auto_hide_idle": auto_hide,
                "notch_style": style,
                "locked_on_top": locked,
            },
            save=False,
        )
        na["backdrop_style"] = style
        na["text_mode"] = text_mode
        na["subtle_border"] = subtle_border
        self._refresh_notch_personalise_controls(style, locked)
        self._cfg.save_config()
        if self._island is not None:
            self._island.set_appearance_config(self._merged_notch_cfg())

    def _on_island_lock_switch_toggled(self, checked: bool) -> None:
        isl = self._cfg.config.setdefault("dynamic_island", {})
        isl["locked_on_top"] = bool(checked)
        self._cfg.save_config()
        style = str(self.island_style_combo.currentData() or "glass")
        self._refresh_notch_personalise_controls(style, bool(checked))
        if self._island is not None:
            self._island.set_locked_on_top(checked)

    def _on_island_lock_from_notch(self, locked: bool) -> None:
        isl = self._cfg.config.setdefault("dynamic_island", {})
        isl["locked_on_top"] = bool(locked)
        self._cfg.save_config()
        self.island_lock_switch.set_checked_silent(bool(locked))
        style = str(self.island_style_combo.currentData() or "glass")
        self._refresh_notch_personalise_controls(style, bool(locked))

    def _on_audio_scan_clicked(self) -> None:
        if self._audio_worker is not None:
            self._audio_worker.request_refresh(force=True)
        if self._system_audio is not None:
            self._system_audio.refresh_now()

    def _on_system_audio_changed(self, snap: SystemAudioSnapshot) -> None:
        self.ov_volume_rocker.set_volume_state(snap.volume_pct, snap.muted, available=snap.available)
        self.ov_output_combo.blockSignals(True)
        self.ov_output_combo.clear()
        selected_idx = 0
        for idx, dev in enumerate(snap.outputs):
            self.ov_output_combo.addItem(format_output_item_label(dev), userData=dev.device_id)
            if dev.is_default:
                selected_idx = idx
        if snap.outputs:
            self.ov_output_combo.setCurrentIndex(selected_idx)
            self.ov_output_combo.setEnabled(True)
            if snap.default_name:
                self.audio_summary_lbl.setText(f"Default output: {snap.default_name}")
        else:
            self.ov_output_combo.addItem(snap.error or "No playback outputs", userData="")
            self.ov_output_combo.setEnabled(False)
            if snap.error:
                self.audio_summary_lbl.setText(snap.error)
        self.ov_output_combo.blockSignals(False)
        self._flyout.update_system_audio(snap)
        if self._island is not None:
            self._island.update_system_audio(snap)

    def _on_system_audio_error(self, message: str) -> None:
        self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", f"Core Audio error: {message}")
        self.audio_summary_lbl.setText(f"Audio switch failed: {message}")

    def _on_volume_slider_changed(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        if self._system_audio is not None:
            self._system_audio.set_volume_pct(clamped)
            snap = self._system_audio.last_snapshot
            muted = snap.muted
            avail = snap.available
        else:
            muted = False
            avail = True
        self.ov_volume_rocker.set_volume_state(clamped, muted, available=avail)
        self._flyout.volume_rocker.set_volume_state(clamped, muted, available=avail)
        if self._island is not None:
            self._island.volume_rocker.set_volume_state(clamped, muted, available=avail)

    def _on_mute_toggled(self) -> None:
        if self._system_audio is not None:
            self._system_audio.toggle_mute()

    def _on_ov_output_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        dev_id = str(self.ov_output_combo.itemData(idx) or "").strip()
        if dev_id:
            self._on_output_device_selected(dev_id)

    def _on_output_device_selected(self, device_id: str) -> None:
        if self._system_audio is not None and device_id:
            self._system_audio.set_default_output(device_id)

    def _on_audio_updated(self, state: AudioState) -> None:
        self._audio_state = state
        self.ov_hfp_banner.setVisible(state.hfp_active)
        self._flyout.set_hfp_warning(state.hfp_active, state.hfp_detail)
        if state.error and not state.outputs:
            self.audio_summary_lbl.setText(state.error)
        elif state.outputs:
            shown = ", ".join(state.outputs[:3])
            more = f" (+{len(state.outputs) - 3} more)" if len(state.outputs) > 3 else ""
            self.audio_summary_lbl.setText(f"Active outputs: {shown}{more}")
        else:
            self.audio_summary_lbl.setText("No active audio endpoints reported.")

    def _apo_config_path(self) -> Path:
        geq = self._cfg.get("graphic_eq", {}) or {}
        raw = str(geq.get("apo_config_txt", "") or str(DEFAULT_APO_CONFIG_TXT))
        return Path(raw)

    def _refresh_apo_status(self) -> None:
        cfg_path = self._apo_config_path()
        installed, found_path = detect_equalizer_apo(cfg_path)
        if installed and found_path != cfg_path:
            self._cfg.config.setdefault("graphic_eq", {})["apo_config_txt"] = str(found_path)
            cfg_path = found_path
        linked = is_linked_in_config(cfg_path) if installed else False

        self.apo_banner.setVisible(not (installed and linked))
        self.apo_link_btn.setVisible(installed and not linked)
        self.apo_setup_btn.setText("Open Device Setup" if installed else "Open Setup / Download")

        if not installed:
            self.apo_banner_lbl.setText(
                "Equalizer APO is needed once so Windows applies your EQ changes to your earbuds. "
                "Install the free open-source helper, then click Re-check."
            )
            self.apo_status_lbl.setText("Setup needed for system EQ")
        elif not linked:
            self.apo_banner_lbl.setText(
                "Equalizer APO is installed. Click Link Now once to connect it to this app, "
                "then make sure your earbuds are checked in Device Setup."
            )
            self.apo_status_lbl.setText("Not linked yet")
        else:
            self.apo_status_lbl.setText("System EQ connected" if self._eq_enabled else "System EQ bypassed")

    def _schedule_live_apo(self) -> None:
        self._apo_debounce.start()

    def _flush_live_apo(self) -> None:
        dev_name = str(self._cfg.get("device_name", "") or "Nirvana Lucid")
        # Target substring matching Windows output endpoint reliably (avoid user first-name mismatch)
        match_name = "Nirvana Lucid" if "lucid" in dev_name.lower() else dev_name
        ok, msg = write_lucid_eq_atomic(
            self._apo_config_path(),
            self._eq_bands,
            self._eq_preamp,
            self._eq_enabled,
            self._eq_preset_name,
            device_name=match_name,
        )
        if not ok:
            self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", msg)

    def _on_apo_link_clicked(self) -> None:
        cfg_path = self._apo_config_path()
        installed, found = detect_equalizer_apo(cfg_path)
        if not installed:
            self._refresh_apo_status()
            return
        ok, msg = link_into_config_txt(found)
        if not ok and msg == "permission_required":
            ans = QMessageBox.question(
                self,
                "Link Equalizer APO",
                "Equalizer APO's config file requires Administrator permission once to back it up and add our Include line.\n\n"
                "Open the Windows permission prompt now?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                ok, msg = link_into_config_txt_elevated(found)
                self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", msg)
                QMessageBox.information(self, "Equalizer APO", msg)
            return
        self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", msg)
        self._flush_live_apo()
        self._refresh_apo_status()
        if ok:
            QMessageBox.information(self, "Equalizer APO", msg)
        else:
            QMessageBox.warning(self, "Equalizer APO", msg)

    def _on_apo_setup_clicked(self) -> None:
        ok, msg = open_apo_setup_or_download(self._apo_config_path())
        self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", msg)
        if not ok:
            QMessageBox.warning(self, "Equalizer Setup", msg)

    def _configure_app_eq_watcher(self) -> None:
        if self._app_eq_watcher is None:
            return
        aeq = self._cfg.get("auto_eq", {}) or {}
        self._app_eq_watcher.configure(
            enabled=bool(aeq.get("enabled", False)),
            rules=list(aeq.get("rules") or DEFAULT_APP_EQ_RULES),
            preferred_app=str(aeq.get("preferred_app", "Spotify.exe")),
            ignore_browsers=bool(aeq.get("ignore_browsers_when_preferred_running", True)),
            fallback_mode=str(aeq.get("fallback_mode", "hold")),
            default_preset=str(aeq.get("default_preset", "Recommended")),
        )

    def _on_aeq_enabled_toggled(self, enabled: bool) -> None:
        self._cfg.config.setdefault("auto_eq", {})["enabled"] = enabled
        self._cfg.save_config()
        self._configure_app_eq_watcher()

    def _on_aeq_opts_changed(self) -> None:
        aeq = self._cfg.config.setdefault("auto_eq", {})
        aeq["ignore_browsers_when_preferred_running"] = self.aeq_ign_browsers_btn.isChecked()
        aeq["fallback_mode"] = str(self.aeq_fallback_combo.currentData())
        self._cfg.save_config()
        self._configure_app_eq_watcher()

    def _on_aeq_add_rule(self) -> None:
        exe = self.aeq_new_exe.text().strip()
        if not exe:
            return
        if not exe.lower().endswith(".exe"):
            exe += ".exe"
        preset = self.aeq_new_preset.currentText()
        aeq = self._cfg.config.setdefault("auto_eq", {})
        rules = list(aeq.get("rules") or DEFAULT_APP_EQ_RULES)
        rules.append({"exe": exe, "preset": preset, "preferred": False, "beast_hint": False})
        aeq["rules"] = rules
        self._cfg.save_config()
        self.aeq_new_exe.clear()
        self._render_aeq_rules()
        self._configure_app_eq_watcher()

    def _on_aeq_remove_rule(self, idx: int) -> None:
        aeq = self._cfg.config.setdefault("auto_eq", {})
        rules = list(aeq.get("rules") or [])
        if 0 <= idx < len(rules):
            rules.pop(idx)
            aeq["rules"] = rules
            self._cfg.save_config()
            self._render_aeq_rules()
            self._configure_app_eq_watcher()

    def _render_aeq_rules(self) -> None:
        while self.aeq_rules_layout.count():
            item = self.aeq_rules_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        rules = list((self._cfg.get("auto_eq", {}) or {}).get("rules") or DEFAULT_APP_EQ_RULES)
        for i, rule in enumerate(rules):
            row = QFrame()
            row.setObjectName("Badge")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 5, 8, 5)
            rl.setSpacing(8)
            exe_txt = str(rule.get("exe", ""))
            tag = " [Preferred]" if rule.get("preferred") else ""
            el = QLabel(f"{exe_txt}{tag}")
            el.setObjectName("DeviceRowTitle")
            rl.addWidget(el, 1)
            pl = QLabel(str(rule.get("preset", "Flat")))
            pl.setObjectName("Muted")
            rl.addWidget(pl)
            rm = QPushButton("Remove")
            rm.setObjectName("ChipBtn")
            rm.clicked.connect(lambda _=False, idx=i: self._on_aeq_remove_rule(idx))
            rl.addWidget(rm)
            self.aeq_rules_layout.addWidget(row)

    def _mark_aeq_manual_override(self) -> None:
        if self._app_eq_watcher is not None and bool((self._cfg.get("auto_eq", {}) or {}).get("enabled", False)):
            self._app_eq_watcher.set_manual_override(True)

    def _on_aeq_override_changed(self, active: bool) -> None:
        self._auto_eq_override = active
        self.aeq_override_lbl.setText("Manual override active" if active else "")
        self.aeq_resume_btn.setVisible(active)

    def _on_aeq_resume(self) -> None:
        if self._app_eq_watcher is not None:
            self._app_eq_watcher.resume_auto()

    def _on_aeq_auto_switched(self, exe_name: str, preset_name: str, beast_hint: bool) -> None:
        if preset_name in BUILTIN_EQ_PRESETS:
            self._eq_preset_name = preset_name
            self._eq_bands = list(BUILTIN_EQ_PRESETS[preset_name])
        elif preset_name in self._eq_custom_presets:
            self._eq_preset_name = preset_name
            self._eq_bands = list(self._eq_custom_presets[preset_name])
        self._eq_preamp = compute_auto_preamp(self._eq_bands)
        self.graphic_eq.set_bands(self._eq_bands, animate=True)
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()
        self._on_packet_logged(time.strftime("%H:%M:%S"), "SYS", "", f"Auto-EQ: {exe_name} -> {preset_name}")
        if beast_hint:
            stem = Path(exe_name).stem.upper()
            self._tray.tray.showMessage(
                "Nirvana Lucid — Gaming Detected",
                f"{stem} detected — triple-tap left bud for BEAST Mode.",
                self._tray.tray.MessageIcon.Information,
                3500,
            )

    def _on_eq_preset_selected(self, preset: str) -> None:
        key = str(preset or "").strip().lower()
        title_map = {"softer": "Softer", "recommended": "Recommended", "richer": "Richer"}
        title = title_map.get(key)
        if not title:
            return
        self._eq_enabled = True
        self._eq_preset_name = title
        self._eq_bands = list(BUILTIN_EQ_PRESETS[title])
        self._eq_preamp = compute_auto_preamp(self._eq_bands)
        self._cfg.set_eq("enabled", True, save=False)
        self._cfg.set_eq("preset", key, save=False)
        self.graphic_eq.set_enabled_visual(True)
        self.graphic_eq.set_bands(self._eq_bands, animate=True)
        self._mark_aeq_manual_override()
        self._persist_and_maybe_write_apo()
        self._sync_eq_views()

    # --- Theme & Personalise ---

    def _on_theme_mode_changed(self, mode: str) -> None:
        self._cfg.set("theme_mode", mode)
        for k, b in self.theme_btns.items():
            b.setChecked(k == mode)
        self._apply_theme_and_assets()
        # Re-render packet log HTML with new theme text colors
        self._set_log_filter(self._log_filter)

    def _on_save_name(self) -> None:
        new_name = self.name_edit.text().strip() or "Nirvana Lucid"
        self._cfg.set("device_name", new_name)
        self._sync_header_views()
        self._update_tray()

    def _on_save_fp_filter(self) -> None:
        addr = self.fp_filter_edit.text().strip().upper()
        self._cfg.set("fastpair_filter_address", addr)
        if self._fastpair is not None:
            self._fastpair.set_filter_address(addr)

    def _on_finish_changed(self, finish: str) -> None:
        self._cfg.set("finish", finish)
        self._apply_theme_and_assets()

    def _on_tint_changed(self) -> None:
        hue = int(self.hue_slider.value())
        strength = int(self.tint_slider.value())
        self.hue_val_lbl.setText(f"{hue:+d} deg")
        self.tint_str_lbl.setText(f"{strength}%")
        self._cfg.set("bud_tint_hue", hue, save=False)
        self._cfg.set("bud_tint_strength", strength, save=True)
        self._refresh_device_images()

    def _import_custom_image(self, kind: str) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, f"Import Custom Image ({kind})", "", "Images (*.png *.webp *.jpg *.jpeg)"
        )
        if not file_path:
            return
        p = Path(file_path)
        if not remove_alpha_artifacts(p):
            QMessageBox.warning(self, "Invalid Image", "The selected file could not be read as a valid image.")
            return
        custom_map = dict(self._cfg.get("custom_images", {}))
        custom_map[kind] = str(p)
        self._cfg.set("custom_images", custom_map)
        self._refresh_device_images()

    def _reset_custom_images(self) -> None:
        self._cfg.set("custom_images", {"hero": "", "bud_left": "", "bud_right": "", "case": ""})
        self._cfg.set("bud_tint_hue", 0, save=False)
        self._cfg.set("bud_tint_strength", 0, save=True)
        self.hue_slider.setValue(0)
        self.tint_slider.setValue(0)
        self._refresh_device_images()

    def _set_accent_color(self, hex_color: str) -> None:
        self._cfg.set("accent_color", hex_color)
        self._apply_theme_and_assets()

    def _open_color_picker(self) -> None:
        current = QColor(str(self._cfg.get("accent_color", "#F4F4F5")))
        chosen = QColorDialog.getColor(current, self, "Choose Accent & Ring Color")
        if chosen.isValid():
            self._set_accent_color(chosen.name().upper())

    def _set_battery_layout(self, layout_mode: str) -> None:
        self._cfg.set("battery_layout", layout_mode)
        self._sync_battery_views()

    def _on_tray_style_changed(self) -> None:
        style = str(self.tray_style_combo.currentData())
        self._cfg.set("tray_icon_style", style)
        self._update_tray()

    def _on_ear_mapping_changed(self) -> None:
        mapping = str(self.ear_map_combo.currentData())
        self._cfg.set("primary_ear_mapping", mapping)
        if mapping == "primary_right":
            self._active_primary_side = "right"
            self._cfg.set("active_primary_side", "right")
        elif mapping == "primary_left":
            self._active_primary_side = "left"
            self._cfg.set("active_primary_side", "left")
        self._sync_battery_views()

    def _on_opacity_changed(self, value: int) -> None:
        self.opacity_lbl.setText(f"{value}%")
        self._cfg.set("flyout_opacity", int(value))
        self._flyout.set_appearance(int(value), int(self._cfg.get("flyout_offset_x", 0)), int(self._cfg.get("flyout_offset_y", 8)))

    def _on_offset_changed(self, value: int) -> None:
        self.offset_y_lbl.setText(f"{value}px")
        self._cfg.set("flyout_offset_y", int(value))
        self._flyout.set_appearance(int(self._cfg.get("flyout_opacity", 96)), int(self._cfg.get("flyout_offset_x", 0)), int(value))

    def _on_startup_toggled(self, enabled: bool) -> None:
        ok, msg = set_startup_enabled(enabled)
        if ok:
            self._cfg.set("launch_on_startup", enabled)
        else:
            QMessageBox.warning(self, "Windows Startup", msg)
            enabled = is_startup_enabled()
        self.startup_switch.blockSignals(True)
        self.startup_switch.setChecked(enabled)
        self.startup_switch.blockSignals(False)
        self._tray.sync_toggles(self._worker.is_demo_mode, enabled)

    def _on_demo_toggled(self, enabled: bool) -> None:
        self._cfg.set("demo_mode", enabled)
        self._primary_batt = None
        self._partner_batt = None
        self._partner_route = ""
        self._mode_code = None
        self._mode_key = "unknown"
        self._firmware = ""
        self._worker.set_demo_mode(enabled)
        if self._media_session is not None:
            self._media_session.set_demo_mode(enabled)
        self.demo_badge.setVisible(enabled)
        self.demo_sim_card.setVisible(enabled)
        self.demo_switch.blockSignals(True)
        self.demo_switch.setChecked(enabled)
        self.demo_switch.blockSignals(False)
        self._tray.sync_toggles(enabled, is_startup_enabled())
        self._sync_all_views()

    def _toggle_always_on_top(self, checked: bool) -> None:
        self._cfg.set("always_on_top", checked)
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        if was_visible:
            self.show()

    def _open_protocol_config(self) -> None:
        if sys.platform == "win32":
            os.startfile(str(PROTOCOL_CONFIG_PATH))
        else:
            subprocess.Popen(["xdg-open", str(PROTOCOL_CONFIG_PATH)])

    def _reload_protocol_config(self) -> None:
        self._cfg.reload_protocol()
        self._tray.sync_mode_menu_enabled()
        self._sync_mode_views()
        self._sync_eq_views()

    # ------------------------------------------------------------------ Maximize & Fullscreen (A1)

    def _apply_shell_maximized_style(self, full_edge: bool) -> None:
        for widget in (self.shell, self.title_bar, self.sidebar):
            widget.setProperty("maximized", full_edge)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _update_max_btn_icon(self) -> None:
        if self._is_fullscreen:
            self.max_win_btn.set_kind("exit_fullscreen")
            self.max_win_btn.setToolTip("Exit Fullscreen (F11 / Esc)")
        elif self._is_custom_maximized:
            self.max_win_btn.set_kind("restore")
            self.max_win_btn.setToolTip("Restore Window (F11: Fullscreen)")
        else:
            self.max_win_btn.set_kind("maximize")
            self.max_win_btn.setToolTip("Maximize / Restore (F11: Fullscreen)")

    def toggle_maximize_restore(self) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()
            return
        if self._is_custom_maximized:
            self._is_custom_maximized = False
            if self._normal_geometry is not None:
                self.setGeometry(self._normal_geometry)
            self._apply_shell_maximized_style(False)
        else:
            self._normal_geometry = self.geometry()
            screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
            if screen is not None:
                self.setGeometry(screen.availableGeometry())
            self._is_custom_maximized = True
            self._apply_shell_maximized_style(True)
        self._update_max_btn_icon()

    def toggle_fullscreen(self) -> None:
        if self._is_fullscreen:
            self._is_fullscreen = False
            self.showNormal()
            if self._is_custom_maximized:
                screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
                if screen is not None:
                    self.setGeometry(screen.availableGeometry())
                self._apply_shell_maximized_style(True)
            else:
                if self._normal_geometry is not None:
                    self.setGeometry(self._normal_geometry)
                self._apply_shell_maximized_style(False)
        else:
            if not self._is_custom_maximized:
                self._normal_geometry = self.geometry()
            self._is_fullscreen = True
            self._apply_shell_maximized_style(True)
            self.showFullScreen()
        self._update_max_btn_icon()

    def _exit_fullscreen_if_active(self) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()

    # ------------------------------------------------------------------ Manual Hex Lab

    def _on_hex_input_changed(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            self.hex_safety_lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.text_muted};")
            self.hex_safety_lbl.setText("Safety guard active: 0x0900 commands are blocked unless explicitly confirmed.")
            return
        level, reason = classify_outgoing_hex(stripped)
        if level == "danger":
            self.hex_safety_lbl.setStyleSheet("font-size: 11px; color: #EF4444; font-weight: 600;")
            self.hex_safety_lbl.setText(reason)
        elif level == "warn":
            self.hex_safety_lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.log_sys};")
            self.hex_safety_lbl.setText(f"Warning: {reason}")
        elif level == "invalid":
            self.hex_safety_lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.text_secondary};")
            self.hex_safety_lbl.setText(reason)
        else:
            self.hex_safety_lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.log_rx};")
            self.hex_safety_lbl.setText("Ready to send (no forbidden/dead-end signature detected).")

    def _on_send_manual_hex(self) -> None:
        raw_txt = self.hex_input.text().strip()
        level, reason = classify_outgoing_hex(raw_txt)
        allow_danger = False
        if level == "invalid":
            return
        if level == "danger":
            reply = QMessageBox.warning(
                self,
                "Dangerous Opcode (0x0900)",
                f"{reason}\n\nAre you sure you want to send:\n{normalize_hex(raw_txt)}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            allow_danger = True
        self._worker.send_hex(raw_txt, label="Manual Hex Lab", allow_dangerous=allow_danger)

    def _set_log_filter(self, filter_key: str) -> None:
        self._log_filter = filter_key
        for k, b in self._filter_btns.items():
            b.setChecked(k == filter_key)
        self.packet_log.clear()
        for entry in self._log_entries:
            if filter_key in ("ALL", entry[1]):
                self._append_log_html(entry)

    def _append_log_html(self, entry: tuple[str, str, str, str]) -> None:
        ts, direction, hex_str, summary = entry
        col = {
            "TX": self._pal.log_tx,
            "RX": self._pal.log_rx,
            "BLE": self._pal.log_ble,
            "SYS": self._pal.log_sys,
        }.get(direction, self._pal.text_secondary)
        hex_part = f" <span style='color:{self._pal.text_primary};'>{html.escape(hex_str)}</span>" if hex_str else ""
        sum_part = f" <span style='color:{self._pal.text_secondary};'>— {html.escape(summary)}</span>" if summary else ""
        line = (
            f"<span style='color:{self._pal.text_muted};'>[{html.escape(ts)}]</span> "
            f"<span style='color:{col}; font-weight:600;'>{direction:<3}</span>"
            f"{hex_part}{sum_part}"
        )
        self.packet_log.append(line)
        self.packet_log.moveCursor(QTextCursor.MoveOperation.End)

    def _copy_packet_log(self) -> None:
        QApplication.clipboard().setText(self.packet_log.toPlainText())

    def _clear_packet_log(self) -> None:
        self._log_entries.clear()
        self.packet_log.clear()

    # ------------------------------------------------------------------ Rendering / Sync

    def _apply_theme_and_assets(self) -> None:
        theme_mode = str(self._cfg.get("theme_mode", "dark"))
        raw_accent = str(self._cfg.get("accent_color", "#F4F4F5"))
        self._pal = resolve_palette(theme_mode)
        eff_accent = effective_accent(raw_accent, self._pal)

        app = QApplication.instance()
        qpal = build_qpalette(self._pal, raw_accent)
        if app is not None:
            app.setPalette(qpal)
            app.setStyleSheet(build_stylesheet(raw_accent, theme_mode))
        self.setPalette(qpal)

        app_icon = make_app_icon(eff_accent, is_light=self._pal.is_light)
        self.setWindowIcon(app_icon)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        self.title_icon_lbl.setPixmap(load_header_logo_pixmap(20, dpr=dpr))

        self.accent_hex_lbl.setText(raw_accent.upper())
        for btn in (self.pin_win_btn, self.min_win_btn, self.max_win_btn, self.close_win_btn):
            btn.set_palette_and_accent(self._pal, raw_accent)

        for sw in (
            self.modes_st_switch,
            self.geq_master_switch,
            self.aeq_switch,
            self.phone_ble_switch,
            self.phone_adb_switch,
            self.flyout_stay_switch,
            self.island_enable_switch,
            self.island_autohide_switch,
            self.island_lock_switch,
            self.island_border_switch,
            self.startup_switch,
            self.min_tray_switch,
            self.demo_switch,
            self.dev_tools_switch,
            *self._hk_toggles.values(),
        ):
            sw.set_palette(self._pal, raw_accent)

        for ring in (self.ring_left, self.ring_case, self.ring_right, self.ring_hero):
            ring.set_palette(self._pal, raw_accent)
        self.graphic_eq.set_palette(self._pal, raw_accent)
        self.ov_volume_rocker.set_palette_and_accent(self._pal, raw_accent)
        for sl in (
            self.hue_slider,
            self.tint_slider,
            self.notch_opacity_slider,
            self.opacity_slider,
            self.offset_y_slider,
        ):
            sl.set_palette_and_accent(self._pal, raw_accent)
        for pill in self.mode_pills.values():
            pill.set_palette(self._pal, raw_accent)
        self._flyout.set_palette(self._pal, raw_accent)
        if self._island is not None:
            self._island.set_palette(self._pal, raw_accent)

        finish = str(self._cfg.get("finish", "black"))
        self.finish_black_btn.setChecked(finish == "black")
        self.finish_white_btn.setChecked(finish == "white")
        for k, b in self.theme_btns.items():
            b.setChecked(k == theme_mode.lower())

        self._sync_eq_views()
        self._render_bt_devices()
        self._refresh_device_images(force=False)
        for aid, status in self._hk_statuses.items():
            lbl = self._hk_status_lbls.get(aid)
            if lbl is None:
                continue
            if not status.enabled:
                lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.text_muted};")
            elif status.registered:
                lbl.setStyleSheet(f"font-size: 11px; color: {self._pal.log_rx};")
        self._on_hex_input_changed(self.hex_input.text())
        repolish_widget_tree(self, self._pal, raw_accent)
        if app is not None:
            for top_w in app.topLevelWidgets():
                if top_w not in (self, self._flyout, self._island) and top_w.isVisible():
                    repolish_widget_tree(top_w, self._pal, raw_accent)
        self._tray.apply_theme()
        self._update_tray()
        if self.isVisible():
            self.repaint()

    def _refresh_device_images(self, force: bool = True) -> None:
        finish = str(self._cfg.get("finish", "black"))
        custom = self._cfg.get("custom_images", {}) or {}
        hue = int(self._cfg.get("bud_tint_hue", 0))
        strength = int(self._cfg.get("bud_tint_strength", 0))
        img_key = (
            finish,
            str(custom.get("hero", "")),
            str(custom.get("bud_left", "")),
            str(custom.get("bud_right", "")),
            str(custom.get("case", "")),
            hue,
            strength,
        )
        if not force and img_key == self._last_img_key:
            return
        self._last_img_key = img_key

        hero_pm = load_device_pixmap("hero", finish, 256, str(custom.get("hero", "")), hue, strength)
        left_pm = load_device_pixmap("bud_left", finish, 192, str(custom.get("bud_left", "")), hue, strength)
        right_pm = load_device_pixmap("bud_right", finish, 192, str(custom.get("bud_right", "")), hue, strength)
        case_pm = load_device_pixmap("case", finish, 192, str(custom.get("case", "")), hue, strength)

        self.device_card.set_hero_pixmap(hero_pm)
        self._flyout.set_thumbnail(hero_pm)
        self._flyout.update_device_images(left_pm, case_pm, right_pm)
        self.pers_preview_lbl.setPixmap(
            hero_pm.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )
        self.ring_left.set_pixmap(left_pm)
        self.ring_right.set_pixmap(right_pm)
        self.ring_case.set_pixmap(case_pm)
        self.ring_hero.set_pixmap(hero_pm)
        if self._island is not None:
            self._island.update_device_images(left_pm, case_pm, right_pm)

    def _sync_all_views(self) -> None:
        self._sync_header_views()
        self._sync_battery_views()
        self._sync_mode_views()
        self._sync_eq_views()
        self._render_bt_devices()
        self._flyout.set_pinned(bool(self._cfg.get("flyout_pinned", False)))
        self._flyout.set_stay_on_top_until_dismissed(bool(self._cfg.get("flyout_stay_on_top_until_dismissed", False)))
        self._flyout.set_appearance(
            int(self._cfg.get("flyout_opacity", 96)),
            int(self._cfg.get("flyout_offset_x", 0)),
            int(self._cfg.get("flyout_offset_y", 8)),
        )
        self._update_tray()

    def _canonical_connection_state(self) -> ConnectionState:
        if self._worker.is_demo_mode or self._conn_state == "demo":
            return ConnectionState("demo", "Demo Mode", "Simulated earbuds active", control_ready=True, audio_ready=True)
        mac = str(self._cfg.get("mac_address", "") or "").strip()
        profile = str(self._cfg.get("protocol_profile", "auto") or "auto").lower()
        if not mac:
            return ConnectionState(
                "disconnected",
                "Disconnected",
                "Select your Nirvana Lucid earbuds in Personalise",
                control_ready=False,
                audio_ready=False,
            )
        if profile == "generic" or self._conn_state == "generic":
            return ConnectionState(
                "generic",
                "Generic Device",
                "Media, volume & EQ active",
                control_ready=False,
                audio_ready=bool(self._lucid_win_connected),
            )
        if self._conn_state == "connected":
            return ConnectionState("connected", "Connected", "Connected", control_ready=True, audio_ready=True)
        if self._conn_state == "connecting":
            return ConnectionState(
                "connecting",
                "Connecting...",
                "Connecting to your earbuds...",
                control_ready=False,
                audio_ready=bool(self._lucid_win_connected),
            )
        if self._conn_state == "busy":
            return ConnectionState(
                "busy",
                "Connection Busy",
                "Connection busy — close boAt Hearables on another device and click Reconnect.",
                control_ready=False,
                audio_ready=bool(self._lucid_win_connected),
            )
        if self._conn_state == "audio_only" or self._lucid_win_connected:
            return ConnectionState(
                "audio_only",
                "Audio connected — controls unavailable",
                "Audio connected — controls unavailable. Click Reconnect to retry.",
                control_ready=False,
                audio_ready=True,
            )
        return ConnectionState(
            "disconnected",
            "Disconnected",
            "Earbuds disconnected — connect your Nirvana Lucid to view battery and switch modes.",
            control_ready=False,
            audio_ready=False,
        )

    def _sync_header_views(self) -> None:
        cs = self._canonical_connection_state()
        mac = str(self._cfg.get("mac_address", "") or "").strip()
        name = str(self._cfg.get("device_name", "") or "").strip() or (
            "Select your Nirvana Lucid earbuds" if not mac and not self._worker.is_demo_mode else "Nirvana Lucid"
        )
        self.device_card.set_device_info(name, cs.kind, cs.label, firmware=self._firmware)
        self.side_dot.set_state(cs.kind)
        self.side_conn_title.setText(cs.label)
        self.side_conn_sub.setText(cs.label if cs.kind in ("connected", "demo", "connecting", "disconnected") else cs.detail)
        self._flyout.update_device_header(name, cs.kind, cs.label)

    def _sync_battery_views(self) -> None:
        cs = self._canonical_connection_state()
        live = cs.control_ready
        self.ov_disc_banner.setVisible(not live)
        if not live:
            self.ov_disc_lbl.setText(cs.detail)
        self.ov_refresh_btn.setEnabled(live)
        self.ov_speakthru_btn.setEnabled(live)
        self.ov_refresh_btn.setToolTip("" if live else "Connect earbuds to refresh live battery.")
        self.ov_speakthru_btn.setToolTip("" if live else "Connect earbuds to control SpeakThru.")

        layout_mode = str(self._cfg.get("battery_layout", "three"))
        self.layout_three_btn.setChecked(layout_mode == "three")
        self.layout_hero_btn.setChecked(layout_mode == "primary_hero")
        self.battery_stack.setCurrentIndex(0 if layout_mode == "three" else 1)

        mapping = str(self._cfg.get("primary_ear_mapping", "auto"))
        fp_recent = self._fp_live and self._case_ts > 0 and (time.time() - self._case_ts) < 180.0
        fp_age = _relative_age(self._case_ts)
        fp_sub = f"Updated {fp_age}" if fp_age else "Case update"
        show_fp_lr = (not live) and (self._lucid_win_connected or self._conn_state == "audio_only" or self._fp_live) and (
            self._fp_left_batt is not None or self._fp_right_batt is not None
        )
        bstate = resolve_battery_state(
            mapping=mapping,
            last_primary_side=self._active_primary_side,
            live=live,
            primary_batt=self._primary_batt,
            partner_batt=self._partner_batt,
            partner_connected=self._partner_connected,
            partner_absent_streak=self._partner_absent_streak,
            fp_left=self._fp_left_batt,
            fp_right=self._fp_right_batt,
            fp_left_chg=self._fp_left_charging,
            fp_right_chg=self._fp_right_charging,
            show_fp_lr=show_fp_lr,
            fp_recent=fp_recent,
            prev_dual_left=self._prev_dual_left,
            prev_dual_right=self._prev_dual_right,
        )
        if live and mapping == "auto" and bstate.primary_side != self._active_primary_side:
            self._active_primary_side = bstate.primary_side
            self._cfg.set("active_primary_side", bstate.primary_side)
        if live and bstate.partner_connected and bstate.left_pct is not None and bstate.right_pct is not None:
            self._prev_dual_left = bstate.left_pct
            self._prev_dual_right = bstate.right_pct

        log_sig = (
            bstate.primary_side,
            bstate.reason,
            self._primary_batt,
            self._partner_batt,
            self._fp_left_batt,
            self._fp_right_batt,
            self._case_batt,
            bstate.left_status,
            bstate.right_status,
        )
        if live and log_sig != self._last_side_log_sig:
            self._last_side_log_sig = log_sig
            print(
                f"[Battery] primary_side={bstate.primary_side} reason={bstate.reason} "
                f"primary={self._primary_batt} partner={self._partner_batt} "
                f"fp=({self._fp_left_batt},{self._fp_right_batt},{self._case_batt})",
                flush=True,
            )

        left_val, left_chg = bstate.left_pct, bstate.left_charging
        right_val, right_chg = bstate.right_pct, bstate.right_charging
        p_lbl, q_lbl = bstate.primary_label, bstate.partner_label

        def _side_ui(side_name: str, val: int | None, chg: bool, status: str) -> tuple[str, str, bool]:
            if status == "charging":
                return "Charging", "Charging in case", False
            if status == "in_case":
                return "In case", f"{side_name} earbud docked in case", True
            if status == "live" and val is not None:
                return "", f"{side_name} earbud", False
            lbl_off = "Audio Connected" if (self._lucid_win_connected or self._conn_state == "audio_only") else "Disconnected"
            return "", (fp_sub if show_fp_lr else (lbl_off if not live else "Waiting for earbud...")), True

        l_sub, l_tip, l_dim = _side_ui("Left", left_val, left_chg, bstate.left_status)
        r_sub, r_tip, r_dim = _side_ui("Right", right_val, right_chg, bstate.right_status)

        if live or show_fp_lr:
            self.ring_left.set_labels("Left", l_sub)
            self.ring_left.setToolTip(l_tip)
            self.ring_left.set_battery(left_val, dimmed=l_dim, charging=left_chg)

            self.ring_right.set_labels("Right", r_sub)
            self.ring_right.setToolTip(r_tip)
            self.ring_right.set_battery(right_val, dimmed=r_dim, charging=right_chg)
        else:
            lbl_off = "Audio Connected" if (self._lucid_win_connected or self._conn_state == "audio_only") else "Disconnected"
            self.ring_left.set_labels("Left", "")
            self.ring_left.setToolTip(lbl_off)
            self.ring_left.set_battery(None, dimmed=True)
            self.ring_right.set_labels("Right", "")
            self.ring_right.setToolTip(lbl_off)
            self.ring_right.set_battery(None, dimmed=True)

        # Case battery from Fast Pair 0xFE2C (no "Live" subtitle; "Last seen" only when stale)
        is_fresh_live = False
        case_age = ""
        if self._case_batt is not None:
            case_age = _relative_age(self._case_ts)
            is_fresh_live = (
                self._case_is_live
                and self._case_ts > 0
                and (time.time() - self._case_ts) < 180.0
            )
            case_sub = "" if is_fresh_live else (f"Last seen {case_age}" if case_age else "Last seen")
            case_tip = f"Updated {case_age}" if case_age else "Charging case battery"
            self.ring_case.set_labels("Case", case_sub)
            self.ring_case.setToolTip(case_tip)
            self.ring_case.set_battery(
                self._case_batt,
                dimmed=not is_fresh_live,
                charging=(self._case_charging and is_fresh_live),
            )
            chg_txt = " (charging)" if (self._case_charging and is_fresh_live) else ""
            self.hero_case_lbl.setText(f"Charging Case: {self._case_batt}%{chg_txt}")
        else:
            self.ring_case.set_labels("Case", "")
            self.ring_case.setToolTip("Open lid to update case battery")
            self.ring_case.set_battery(None, dimmed=True, charging=False)
            self.hero_case_lbl.setText("Charging Case: \u2014 (Open lid to update)")

        self.hero_ble_lbl.setText("Open the charging case lid to update case battery.")
        hero_main = self._primary_batt if live else (left_val if show_fp_lr else None)
        self.ring_hero.set_labels(f"{p_lbl}", "")
        self.ring_hero.setToolTip("Primary earbud" if live else fp_sub)
        self.ring_hero.set_battery(hero_main, dimmed=(hero_main is None), charging=(left_chg if show_fp_lr else right_chg if mapping == "primary_right" else False))
        hero_partner = self._partner_batt if live else (right_val if show_fp_lr else None)
        self.hero_partner_lbl.setText(
            f"{q_lbl} Earbud: {hero_partner}%" if hero_partner is not None else f"{q_lbl} Earbud: --"
        )

        if not live:
            if show_fp_lr:
                self.batt_source_lbl.setText(f"Last updated {fp_age}." if fp_age else "Waiting for live earbud connection.")
            elif self._lucid_win_connected or self._conn_state == "audio_only":
                self.batt_source_lbl.setText("Audio connected — click Reconnect for live battery.")
            else:
                self.batt_source_lbl.setText("Disconnected — connect earbuds to view live battery.")
        elif self._primary_batt is not None and bstate.partner_connected:
            self.batt_source_lbl.setText("Left and right earbuds update live. Charging case updates when the lid opens.")
        elif self._primary_batt is not None and self._partner_connected is False:
            self.batt_source_lbl.setText("Single earbud mode. Take the other earbud out to view both levels.")
        elif self._primary_batt is not None:
            self.batt_source_lbl.setText("Checking second earbud...")
        else:
            self.batt_source_lbl.setText("Waiting for battery update...")

        self._flyout.update_battery(
            left_val,
            right_val,
            left_charging=left_chg,
            right_charging=right_chg,
            case_pct=self._case_batt,
            case_charging=(self._case_charging and is_fresh_live),
            case_is_live=is_fresh_live,
            case_age=case_age,
            connected=(live or show_fp_lr),
            left_tip=self.ring_left.toolTip(),
            right_tip=self.ring_right.toolTip(),
            case_tip=self.ring_case.toolTip(),
            left_sub=l_sub,
            right_sub=r_sub,
            left_dimmed=l_dim,
            right_dimmed=r_dim,
        )
        if self._island is not None:
            self._island.update_battery_state(
                connected=(live or show_fp_lr),
                left=left_val,
                left_chg=left_chg,
                right=right_val,
                right_chg=right_chg,
                case=self._case_batt,
                case_chg=(self._case_charging and is_fresh_live),
                case_is_live=is_fresh_live,
                case_age=case_age,
                eta_text="",
                left_sub=l_sub,
                right_sub=r_sub,
                left_dimmed=l_dim,
                right_dimmed=r_dim,
                left_tip=self.ring_left.toolTip(),
                right_tip=self.ring_right.toolTip(),
            )

    def _sync_mode_views(self) -> None:
        cs = self._canonical_connection_state()
        live = cs.control_ready
        is_generic = cs.kind == "generic"
        active_is_st = live and self._mode_key == "speakthru"

        self.modes_disc_banner.setVisible(not live)
        if not live:
            self.modes_disc_lbl.setText(cs.detail)
        self.modes_st_switch.setEnabled(live and not is_generic)
        self.modes_poll_btn.setEnabled(live and not is_generic)
        if is_generic:
            self.modes_st_switch.setToolTip("Unavailable for generic Bluetooth devices.")
            self.mode_hint_lbl.setText(
                "Hardware mode controls are disabled for generic Bluetooth devices. Media, volume, Notch, Flyout, and EQ stay active."
            )
        else:
            self.modes_st_switch.setToolTip("" if live else "Connect earbuds to toggle SpeakThru.")
            self.mode_hint_lbl.setText(
                "Switch ANC/Ambient using the earbud touch control; mode status stays synced here."
            )

        for k, pill in self.mode_pills.items():
            pill.setEnabled(live)
            pill.setToolTip("" if live else "Connect earbuds to view and control modes.")
            has_setter = bool(self._cfg.get_mode_setter_hex(k))
            if k == "speakthru":
                pill.set_controllable(True, "Hold left earbud or toggle above")
            elif has_setter:
                pill.set_controllable(True, "Tap to switch")
            else:
                pill.set_controllable(False, "Tap right earbud")
            pill.set_active(live and k == self._mode_key, pending=(live and self._pending_speakthru and k == "speakthru"))

        self.modes_st_switch.blockSignals(True)
        self.modes_st_switch.setChecked(active_is_st)
        self.modes_st_switch.blockSignals(False)

        self.ov_speakthru_btn.blockSignals(True)
        self.ov_speakthru_btn.setChecked(active_is_st)
        if not live:
            self.ov_speakthru_btn.setText("SpeakThru: --")
        elif self._pending_speakthru:
            self.ov_speakthru_btn.setText("SpeakThru: ...")
        else:
            self.ov_speakthru_btn.setText("SpeakThru: ON" if active_is_st else "SpeakThru: OFF")
        self.ov_speakthru_btn.blockSignals(False)

        mode_name = MODE_INFO[self._mode_code]["name"] if (live and self._mode_code in MODE_INFO) else "--"
        self.stat_mode_val.setText(mode_name)
        self.stat_speak_val.setText("--" if not live else ("Pending..." if self._pending_speakthru else ("ON" if active_is_st else "OFF")))

        self._flyout.set_controls_enabled(live)
        self._flyout.update_mode(self._mode_key if live else "unknown", pending_speakthru=(live and self._pending_speakthru))

    def _sync_eq_views(self) -> None:
        self.geq_master_switch.blockSignals(True)
        self.geq_master_switch.setChecked(self._eq_enabled)
        self.geq_master_switch.blockSignals(False)
        self.graphic_eq.set_enabled_visual(self._eq_enabled)

        for name, btn in self.eq_profile_btns.items():
            btn.setChecked(self._eq_preset_name == name)
        preset_key = self._eq_preset_name.lower()
        for k, btn in self.eq_preset_btns.items():
            btn.setChecked(preset_key == k)

        self._update_eq_headroom_label()
        self._refresh_apo_status()
        self._flyout.update_eq_preset(preset_key if preset_key in ("softer", "recommended", "richer") else "")

        installed, cfg_path = detect_equalizer_apo(self._apo_config_path())
        linked = is_linked_in_config(cfg_path) if installed else False
        if not self._eq_enabled:
            self.eq_sync_badge.setText("Off")
            self.eq_sync_badge.setStyleSheet(
                f"background: {self._pal.bg_elevated}; border: 1px solid {self._pal.border_strong}; "
                f"border-radius: 8px; padding: 5px 10px; font-size: 11px; font-weight: 600; color: {self._pal.text_secondary};"
            )
            self.stat_eq_val.setText("Off")
        elif installed and linked:
            self.eq_sync_badge.setText("Live")
            self.eq_sync_badge.setStyleSheet(
                "background: rgba(34, 197, 94, 24); border: 1px solid rgba(34, 197, 94, 95); "
                "border-radius: 8px; padding: 5px 10px; font-size: 11px; font-weight: 600; color: #22C55E;"
            )
            self.stat_eq_val.setText(self._eq_preset_name)
        else:
            self.eq_sync_badge.setText("Setup needed")
            self.eq_sync_badge.setStyleSheet(
                f"background: {self._pal.bg_elevated}; border: 1px solid {self._pal.border_strong}; "
                f"border-radius: 8px; padding: 5px 10px; font-size: 11px; font-weight: 600; color: {self._pal.text_secondary};"
            )
            self.stat_eq_val.setText(self._eq_preset_name)

    def _update_tray(self) -> None:
        cs = self._canonical_connection_state()
        is_up = cs.control_ready
        self._tray.update_state(
            self._primary_batt if is_up else None,
            self._mode_key if is_up else "unknown",
            is_up,
            cs.label,
            eta_text="",
        )

    # ------------------------------------------------------------------ Window Events

    def show_and_focus(self) -> None:
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        self._really_quit = True
        self._flyout.hide_instant()
        if self._island is not None:
            self._island.shutdown()
        self._tray.hide()
        if self._hotkeys is not None:
            self._hotkeys.shutdown()
        if self._app_eq_watcher is not None:
            self._app_eq_watcher.stop()
        if self._system_audio is not None:
            self._system_audio.stop()
        if self._media_session is not None:
            self._media_session.stop()
        if self._audio_worker is not None:
            self._audio_worker.wait(1200)
        if self._fastpair is not None:
            self._fastpair.stop()
        if self._bt_worker is not None:
            self._bt_worker.wait(1500)
        self._worker.stop()
        self._worker.wait(2500)
        QApplication.quit()

    def closeEvent(self, event) -> None:
        if not self._really_quit and bool(self._cfg.get("minimize_to_tray_on_close", True)):
            event.ignore()
            self.hide()
            return
        self._flyout.hide_instant()
        if self._island is not None:
            self._island.shutdown()
        self._tray.hide()
        if self._hotkeys is not None:
            self._hotkeys.shutdown()
        if self._app_eq_watcher is not None:
            self._app_eq_watcher.stop()
        if self._system_audio is not None:
            self._system_audio.stop()
        if self._media_session is not None:
            self._media_session.stop()
        if self._audio_worker is not None:
            self._audio_worker.wait(1200)
        if self._fastpair is not None:
            self._fastpair.stop()
        if self._bt_worker is not None:
            self._bt_worker.wait(1500)
        self._worker.stop()
        self._worker.wait(2500)
        super().closeEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 44:
            self.toggle_maximize_restore()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() <= 44
            and not self._is_fullscreen
            and not self._is_custom_maximized
        ):
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
