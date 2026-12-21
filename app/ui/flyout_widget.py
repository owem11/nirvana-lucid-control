"""Compact Windows 11 tray-anchored floating flyout widget with Win+A slide & Spotify poster."""

from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPainter,
    QPixmap,
    QRegion,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.app_icons import friendly_app_name, resolve_app_icon_pixmap
from app.core.audio_control import SystemAudioSnapshot, format_output_item_label
from app.core.audio_router import open_sound_settings
from app.core.hotkeys import bring_window_topmost
from app.core.image_assets import load_device_pixmap
from app.core.media_session import MediaSessionSnapshot
from app.ui.theme import DARK_PALETTE, ThemePalette, repolish_widget_tree
from app.ui.widgets import (
    CircularBatteryRing,
    ConnectionDot,
    MediaIconButton,
    ModernSlider,
    NoScrollComboBox,
    PlayPillButton,
    SpotifyMediaBackgroundCard,
    TitleBarIconButton,
    ToggleSwitch,
    VolumeRocker,
)


class FlyoutWidget(QWidget):
    """Floating taskbar popup anchored above the system tray with Win+A slide."""

    speakthru_toggled = pyqtSignal(bool)
    mode_clicked = pyqtSignal(str)
    eq_preset_selected = pyqtSignal(str)
    refresh_requested = pyqtSignal()
    open_app_requested = pyqtSignal()
    pin_toggled = pyqtSignal(bool)
    volume_changed = pyqtSignal(int)
    mute_toggled = pyqtSignal()
    output_selected = pyqtSignal(str)
    media_prev_clicked = pyqtSignal()
    media_play_pause_clicked = pyqtSignal()
    media_next_clicked = pyqtSignal()
    media_seek_requested = pyqtSignal(float)
    media_shuffle_clicked = pyqtSignal()
    media_next_session_clicked = pyqtSignal()

    def __init__(self, accent_hex: str = "#F4F4F5", parent=None) -> None:
        super().__init__(parent)
        self._accent = accent_hex
        self._pal: ThemePalette = DARK_PALETTE
        self._pinned = False
        self._stay_on_top_until_dismissed = False
        self._opacity_pct = 100
        self._offset_x = 0
        self._offset_y = 8
        self._pos_anim: QPropertyAnimation | None = None
        self._animating_hide = False
        self._slide_edge_y = 720
        self._slide_from_bottom = True
        self._media = MediaSessionSnapshot(False, False, "", "")
        self._media_latched = False
        self._seeking = False
        self._suppress_next_show_refresh = False
        self._last_track_key: tuple | None = None
        self._last_cover_bytes: bytes = b""
        self._raw_cover_pm = QPixmap()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFixedWidth(356)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.shell = QFrame()
        self.shell.setObjectName("FlyoutShell")
        outer.addWidget(self.shell)

        layout = QVBoxLayout(self.shell)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        # Header row: thumbnail, name, connection status, pin
        header = QHBoxLayout()
        header.setSpacing(10)

        self.thumb = QLabel()
        self.thumb.setFixedSize(44, 44)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setStyleSheet("background: transparent; border: none;")
        header.addWidget(self.thumb)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.name_label = QLabel("Nirvana Lucid")
        self.name_label.setObjectName("FlyoutTitle")
        title_col.addWidget(self.name_label)

        conn_row = QHBoxLayout()
        conn_row.setSpacing(6)
        self.conn_dot = ConnectionDot("disconnected", 8)
        conn_row.addWidget(self.conn_dot)
        self.conn_label = QLabel("Disconnected")
        self.conn_label.setObjectName("Muted")
        conn_row.addWidget(self.conn_label)
        conn_row.addStretch()
        title_col.addLayout(conn_row)

        header.addLayout(title_col, 1)

        self.pin_btn = TitleBarIconButton("pin", "Keep flyout open when clicking outside", checkable=True)
        self.pin_btn.setFixedSize(30, 26)
        self.pin_btn.toggled.connect(self._on_pin_toggled)
        header.addWidget(self.pin_btn, 0, Qt.AlignmentFlag.AlignTop)

        layout.addLayout(header)

        # 3-Column Symmetrical Google Device Details Style Battery Card (Left | Case | Right)
        batt_card = QFrame()
        batt_card.setObjectName("Card")
        batt_layout = QHBoxLayout(batt_card)
        batt_layout.setContentsMargins(10, 10, 10, 10)
        batt_layout.setSpacing(6)

        self.ring_left = CircularBatteryRing("Left", "", ring_diameter=76, accent_hex=accent_hex, compact=True)
        self.ring_case = CircularBatteryRing("Case", "", ring_diameter=76, accent_hex=accent_hex, compact=True)
        self.ring_right = CircularBatteryRing("Right", "", ring_diameter=76, accent_hex=accent_hex, compact=True)
        for ring in (self.ring_left, self.ring_case, self.ring_right):
            batt_layout.addWidget(ring, 1, Qt.AlignmentFlag.AlignCenter)

        self.update_device_images(
            load_device_pixmap("bud_left", "black", 128),
            load_device_pixmap("case", "black", 128),
            load_device_pixmap("bud_right", "black", 128),
        )

        layout.addWidget(batt_card)

        # Unblurred Android Spotify-Notification Style Now Playing Card
        self.media_card = SpotifyMediaBackgroundCard(card_w=328, card_h=142, radius=12.0)
        self.media_card.setMinimumHeight(138)
        m_lay = QVBoxLayout(self.media_card)
        m_lay.setContentsMargins(13, 11, 13, 11)
        m_lay.setSpacing(9)

        # Top row: Source app icon + name on left; session switcher [>] on right
        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        self.media_app_icon = QLabel()
        self.media_app_icon.setFixedSize(16, 16)
        self.media_app_icon.setStyleSheet("background: transparent; border: none;")
        src_row.addWidget(self.media_app_icon)
        self.media_source_lbl = QLabel("NOW PLAYING")
        self.media_source_lbl.setStyleSheet(
            "color: rgba(255, 255, 255, 225); font-size: 10px; font-weight: 700; letter-spacing: 0.7px; background: transparent;"
        )
        src_row.addWidget(self.media_source_lbl)
        src_row.addStretch(1)
        self.media_next_session_btn = MediaIconButton("chevron_right", "Switch active media source", size=24, bordered=True)
        self.media_next_session_btn.setEnabled(False)
        self.media_next_session_btn.clicked.connect(self.media_next_session_clicked.emit)
        src_row.addWidget(self.media_next_session_btn)
        m_lay.addLayout(src_row)

        # Middle row: bold track title + artist on left, rounded-rect Play/Pause pill on right
        mid_row = QHBoxLayout()
        mid_row.setSpacing(10)
        m_meta = QVBoxLayout()
        m_meta.setSpacing(2)
        self.media_title_lbl = QLabel("Nothing playing")
        self.media_title_lbl.setStyleSheet(
            "color: #FFFFFF; font-size: 14px; font-weight: 700; background: transparent;"
        )
        m_meta.addWidget(self.media_title_lbl)

        self.media_sub_lbl = QLabel("No active media session")
        self.media_sub_lbl.setStyleSheet(
            "color: rgba(255, 255, 255, 200); font-size: 11px; font-weight: 500; background: transparent;"
        )
        m_meta.addWidget(self.media_sub_lbl)
        mid_row.addLayout(m_meta, 1)

        self.media_play_btn = PlayPillButton("Play / Pause", width=42, height=34)
        self.media_play_btn.clicked.connect(self.media_play_pause_clicked.emit)
        mid_row.addWidget(self.media_play_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        m_lay.addLayout(mid_row)

        # Bottom transport row: [|<] [Elapsed] [Seek] [Total] [>|] [Shuffle]
        seek_row = QHBoxLayout()
        seek_row.setSpacing(6)
        self.media_prev_btn = MediaIconButton("prev", "Previous track", size=24)
        self.media_prev_btn.clicked.connect(self.media_prev_clicked.emit)
        seek_row.addWidget(self.media_prev_btn)

        self.media_elapsed_lbl = QLabel("0:00")
        self.media_elapsed_lbl.setFixedWidth(30)
        self.media_elapsed_lbl.setStyleSheet(
            "color: rgba(255, 255, 255, 190); font-size: 10px; font-weight: 600; background: transparent;"
        )
        seek_row.addWidget(self.media_elapsed_lbl)

        self.media_seek_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.media_seek_slider.setRange(0, 100)
        self.media_seek_slider.setValue(0)
        self.media_seek_slider.setEnabled(False)
        self.media_seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.media_seek_slider.sliderMoved.connect(self._on_seek_moved)
        self.media_seek_slider.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self.media_seek_slider, 1)

        self.media_total_lbl = QLabel("0:00")
        self.media_total_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.media_total_lbl.setFixedWidth(30)
        self.media_total_lbl.setStyleSheet(
            "color: rgba(255, 255, 255, 190); font-size: 10px; font-weight: 600; background: transparent;"
        )
        seek_row.addWidget(self.media_total_lbl)

        self.media_next_btn = MediaIconButton("next", "Next track", size=24)
        self.media_next_btn.clicked.connect(self.media_next_clicked.emit)
        seek_row.addWidget(self.media_next_btn)

        self.media_shuffle_btn = MediaIconButton("shuffle", "Shuffle", size=24)
        self.media_shuffle_btn.clicked.connect(self.media_shuffle_clicked.emit)
        seek_row.addWidget(self.media_shuffle_btn)
        m_lay.addLayout(seek_row)
        self.media_card.setVisible(False)
        layout.addWidget(self.media_card)

        self._seek_tick_timer = QTimer(self)
        self._seek_tick_timer.setInterval(500)
        self._seek_tick_timer.timeout.connect(self._refresh_seek_tick)

        self._auto_refresh_timer = QTimer(self)
        self._auto_refresh_timer.setInterval(12_000)
        self._auto_refresh_timer.timeout.connect(self.refresh_requested.emit)

        # SpeakThru single control row + Read-only Mode Status Strip
        st_card = QFrame()
        st_card.setObjectName("Card")
        st_layout = QHBoxLayout(st_card)
        st_layout.setContentsMargins(12, 8, 12, 8)
        st_text = QVBoxLayout()
        st_text.setSpacing(1)
        st_title = QLabel("SpeakThru")
        st_title.setObjectName("FlyoutSubTitle")
        st_text.addWidget(st_title)
        self.st_sub = QLabel("Off returns to previous mode")
        self.st_sub.setObjectName("Muted")
        st_text.addWidget(self.st_sub)
        st_layout.addLayout(st_text, 1)

        self.speakthru_switch = ToggleSwitch(accent_hex=accent_hex, checked=False)
        self.speakthru_switch.clicked.connect(self.speakthru_toggled.emit)
        st_layout.addWidget(self.speakthru_switch)
        layout.addWidget(st_card)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self.mode_status_chips: dict[str, QPushButton] = {}
        for key, title in (("normal", "Normal"), ("anc", "ANC"), ("ambient", "Ambient")):
            chip = QPushButton(title)
            chip.setObjectName("ChipBtn")
            chip.setCheckable(True)
            chip.setEnabled(False)
            chip.setFixedHeight(26)
            chip.setToolTip("Switch ANC/Ambient using the earbud touch control; mode status stays synced here")
            self.mode_status_chips[key] = chip
            mode_row.addWidget(chip, 1)
        layout.addLayout(mode_row)

        # EQ preset quick selector
        eq_row = QHBoxLayout()
        eq_row.setSpacing(6)
        self.eq_btns: dict[str, QPushButton] = {}
        for key, text in (("softer", "Softer"), ("recommended", "Recommended"), ("richer", "Richer")):
            btn = QPushButton(text)
            btn.setObjectName("SegmentBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setMinimumWidth(124 if key == "recommended" else 76)
            btn.clicked.connect(lambda _=False, k=key: self.eq_preset_selected.emit(k))
            self.eq_btns[key] = btn
            eq_row.addWidget(btn)
        layout.addLayout(eq_row)

        # Volume & Playback Output quick card
        vol_card = QFrame()
        vol_card.setObjectName("Card")
        vol_lay = QVBoxLayout(vol_card)
        vol_lay.setContentsMargins(12, 7, 12, 8)
        vol_lay.setSpacing(6)

        self.volume_rocker = VolumeRocker(compact=True)
        self.volume_rocker.volume_changed.connect(self.volume_changed.emit)
        self.volume_rocker.mute_toggled.connect(self.mute_toggled.emit)
        vol_lay.addWidget(self.volume_rocker)

        self.output_combo = NoScrollComboBox()
        self.output_combo.setToolTip("Click to switch default Windows playback output device")
        self.output_combo.currentIndexChanged.connect(self._on_output_combo_changed)
        vol_lay.addWidget(self.output_combo)
        layout.addWidget(vol_card)

        # Footer row: Sound Settings + Open Full App
        foot_row = QHBoxLayout()
        foot_row.setSpacing(6)
        self.output_btn = QPushButton("Sound Settings")
        self.output_btn.setObjectName("SecondaryBtn")
        self.output_btn.setFixedHeight(32)
        self.output_btn.setToolTip("Open Windows Sound Output Switcher (ms-settings:sound)")
        self.output_btn.clicked.connect(open_sound_settings)
        foot_row.addWidget(self.output_btn)

        self.open_btn = QPushButton("Open Full App")
        self.open_btn.setObjectName("PrimaryBtn")
        self.open_btn.setFixedHeight(32)
        self.open_btn.clicked.connect(self._on_open_app)
        foot_row.addWidget(self.open_btn, 1)
        layout.addLayout(foot_row)

        self.adjustSize()

    # --- Public state sync methods ---

    def set_accent(self, accent_hex: str) -> None:
        self._accent = accent_hex
        self.speakthru_switch.set_accent(accent_hex)
        self.media_seek_slider.set_palette_and_accent(self._pal, accent_hex)
        self.volume_rocker.set_palette_and_accent(self._pal, accent_hex)
        for ring in (self.ring_left, self.ring_case, self.ring_right):
            ring.set_accent(accent_hex)
        self.media_shuffle_btn.set_palette_and_accent(DARK_PALETTE, accent_hex)

    def set_palette(self, pal: ThemePalette, accent_hex: str) -> None:
        self._accent = accent_hex
        self._pal = pal
        self.pin_btn.set_palette_and_accent(pal, accent_hex)
        self.speakthru_switch.set_palette(pal, accent_hex)
        self.volume_rocker.set_palette_and_accent(pal, accent_hex)
        self.media_seek_slider.set_palette_and_accent(DARK_PALETTE, accent_hex)
        self.media_card.set_palette(pal)
        for ring in (self.ring_left, self.ring_case, self.ring_right):
            ring.set_palette(pal, accent_hex)
        for btn in (self.media_prev_btn, self.media_next_btn, self.media_shuffle_btn, self.media_next_session_btn):
            btn.set_palette_and_accent(DARK_PALETTE, accent_hex)
        self.media_play_btn.set_palette_and_tint(pal)
        repolish_widget_tree(self, pal, accent_hex)

    def update_device_images(self, left_pm: QPixmap, case_pm: QPixmap, right_pm: QPixmap) -> None:
        self.ring_left.set_pixmap(left_pm)
        self.ring_case.set_pixmap(case_pm)
        self.ring_right.set_pixmap(right_pm)

    def update_system_audio(self, snap: SystemAudioSnapshot) -> None:
        self.volume_rocker.set_volume_state(snap.volume_pct, snap.muted, available=snap.available)
        self.output_combo.blockSignals(True)
        self.output_combo.clear()
        selected_idx = 0
        for idx, dev in enumerate(snap.outputs):
            self.output_combo.addItem(format_output_item_label(dev), userData=dev.device_id)
            if dev.is_default:
                selected_idx = idx
        if snap.outputs:
            self.output_combo.setCurrentIndex(selected_idx)
            self.output_combo.setEnabled(True)
        else:
            self.output_combo.addItem(snap.error or "No playback outputs", userData="")
            self.output_combo.setEnabled(False)
        self.output_combo.blockSignals(False)

    def _on_output_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        dev_id = str(self.output_combo.itemData(idx) or "").strip()
        if dev_id:
            self.output_selected.emit(dev_id)

    def set_controls_enabled(self, enabled: bool) -> None:
        self.speakthru_switch.setEnabled(enabled)

    def set_stay_on_top_until_dismissed(self, stay: bool) -> None:
        self._stay_on_top_until_dismissed = bool(stay)

    def set_hfp_warning(self, _active: bool, _detail: str = "") -> None:
        # HFP warning removed from Flyout to reclaim space for enlarged Spotify poster card
        return

    @staticmethod
    def _fmt_mmss(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60}:{s % 60:02d}"

    def _set_media_card_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if (not self.media_card.isHidden()) == visible:
            return
        old_bottom = self.y() + self.height()
        self.media_card.setVisible(visible)
        if self.shell.layout() is not None:
            self.shell.layout().activate()
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()
        if self.isVisible() and self._pos_anim is None:
            screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
            if self._slide_from_bottom:
                new_y = old_bottom - self.height()
                new_y = max(avail.top() + 8, min(avail.bottom() - self.height() - self._offset_y, new_y))
                self.move(self.x(), new_y)

    def update_media_session(self, snap: MediaSessionSnapshot, decoded_cover: QPixmap | None = None) -> None:
        self._media = snap
        pm = resolve_app_icon_pixmap(
            snap.source_app,
            size=16,
            fallback_color="#FFFFFF",
            title=snap.title,
            artist=snap.artist,
            subtitle=snap.subtitle,
            app_kind=snap.app_kind if snap.active else "",
        )
        self.media_app_icon.setPixmap(pm)

        tkey = snap.track_key()
        if tkey != self._last_track_key:
            self._last_track_key = tkey
            self._last_cover_bytes = b""
            self._raw_cover_pm = QPixmap()
            self.media_card.set_background_cover(QPixmap())

        if decoded_cover is not None and not decoded_cover.isNull():
            if snap.cover_bytes != self._last_cover_bytes or self._raw_cover_pm.isNull():
                self._last_cover_bytes = snap.cover_bytes
                self._raw_cover_pm = decoded_cover
                self.media_card.set_background_cover(self._raw_cover_pm)
        elif snap.cover_bytes != self._last_cover_bytes:
            self._last_cover_bytes = snap.cover_bytes
            if snap.cover_bytes:
                img = QImage.fromData(snap.cover_bytes)
                self._raw_cover_pm = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
            else:
                self._raw_cover_pm = QPixmap()
            self.media_card.set_background_cover(self._raw_cover_pm)

        multi = getattr(snap, "session_count", 0) > 1
        self.media_next_session_btn.setEnabled(multi)
        if multi:
            idx = getattr(snap, "session_index", 0) + 1
            cnt = getattr(snap, "session_count", 1)
            nxt = getattr(snap, "next_session_label", "") or getattr(snap, "next_app_name", "") or "next source"
            self.media_next_session_btn.setToolTip(f"Next media: {nxt} ({idx}/{cnt})")
        else:
            self.media_next_session_btn.setToolTip(
                "1 active media source" if snap.active else "No active media sources"
            )

        if not snap.active:
            self._media_latched = False
            self.media_source_lbl.setText("NOW PLAYING")
            self.media_title_lbl.setText("Nothing playing")
            self.media_sub_lbl.setText("No active media session")
            self.media_play_btn.set_kind("play")
            for btn in (self.media_prev_btn, self.media_play_btn, self.media_next_btn, self.media_shuffle_btn):
                btn.setEnabled(False)
            self.media_shuffle_btn.set_active_indicator(False)
            self.media_seek_slider.setEnabled(False)
            self.media_seek_slider.setValue(0)
            self.media_elapsed_lbl.setText("0:00")
            self.media_total_lbl.setText("0:00")
            self._seek_tick_timer.stop()
            self._set_media_card_visible(False)
            return

        if snap.is_playing:
            self._media_latched = True
        self._set_media_card_visible(self._media_latched)

        for btn in (self.media_prev_btn, self.media_play_btn, self.media_next_btn):
            btn.setEnabled(True)
        self.media_play_btn.set_kind("pause" if snap.is_playing else "play")
        self.media_play_btn.setToolTip("Pause" if snap.is_playing else "Play")

        # Shuffle state (honest SMTC capability gating)
        can_shuf = bool(getattr(snap, "can_shuffle", False))
        shuf_on = bool(getattr(snap, "is_shuffle_active", False))
        self.media_shuffle_btn.setEnabled(can_shuf)
        self.media_shuffle_btn.set_active_indicator(can_shuf and shuf_on)
        if can_shuf:
            self.media_shuffle_btn.setToolTip("Shuffle: On" if shuf_on else "Shuffle: Off")
        else:
            self.media_shuffle_btn.setToolTip("Shuffle unavailable for this player over Windows SMTC")

        app_lbl = friendly_app_name(snap.source_app, title=snap.title, artist=snap.artist, subtitle=snap.subtitle)
        self.media_source_lbl.setText(app_lbl.upper())

        avail_w = max(140, self.media_title_lbl.width() if self.media_title_lbl.width() > 40 else 235)
        fm_t = QFontMetrics(self.media_title_lbl.font())
        self.media_title_lbl.setText(fm_t.elidedText(snap.title or app_lbl, Qt.TextElideMode.ElideRight, avail_w))
        fm_s = QFontMetrics(self.media_sub_lbl.font())
        sub_txt = snap.artist or ("Playing" if snap.is_playing else "Paused")
        self.media_sub_lbl.setText(fm_s.elidedText(sub_txt, Qt.TextElideMode.ElideRight, avail_w))

        dur = max(0, int(snap.duration_sec))
        self.media_total_lbl.setText(self._fmt_mmss(dur))
        self.media_seek_slider.setEnabled(bool(snap.can_seek and dur > 0))
        if not self._seeking:
            self.media_seek_slider.blockSignals(True)
            self.media_seek_slider.setRange(0, max(1, dur))
            pos = int(snap.current_position_sec())
            self.media_seek_slider.setValue(min(max(0, pos), max(1, dur)))
            self.media_seek_slider.blockSignals(False)
            self.media_elapsed_lbl.setText(self._fmt_mmss(pos))

        if snap.is_playing and dur > 0:
            if not self._seek_tick_timer.isActive():
                self._seek_tick_timer.start()
        else:
            self._seek_tick_timer.stop()

    def _refresh_seek_tick(self) -> None:
        if self._seeking or not self._media.active or not self._media.is_playing:
            return
        pos = int(self._media.current_position_sec())
        dur = max(1, int(self._media.duration_sec))
        self.media_elapsed_lbl.setText(self._fmt_mmss(pos))
        self.media_seek_slider.blockSignals(True)
        self.media_seek_slider.setValue(min(pos, dur))
        self.media_seek_slider.blockSignals(False)

    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, val: int) -> None:
        self.media_elapsed_lbl.setText(self._fmt_mmss(val))

    def _on_seek_released(self) -> None:
        self._seeking = False
        val = float(self.media_seek_slider.value())
        self.media_elapsed_lbl.setText(self._fmt_mmss(val))
        self.media_seek_requested.emit(val)

    def pop_over_apps(self, tray_geometry: QRect | None = None) -> None:
        self.show_near_tray(tray_geometry, bring_to_front=True)

    def toggle_over_apps(self, tray_geometry: QRect | None = None) -> None:
        if self.isVisible() and not self._animating_hide:
            self.animated_hide()
        else:
            self.pop_over_apps(tray_geometry)

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = pinned
        self.pin_btn.blockSignals(True)
        self.pin_btn.setChecked(pinned)
        self.pin_btn.blockSignals(False)

    def set_appearance(self, opacity_pct: int, offset_x: int = 0, offset_y: int = 8) -> None:
        self._opacity_pct = max(65, min(100, int(opacity_pct)))
        self._offset_x = int(offset_x)
        self._offset_y = int(offset_y)

    def set_thumbnail(self, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(
            36,
            36,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.thumb.setPixmap(scaled)

    def update_device_header(self, name: str, conn_state: str, conn_text: str) -> None:
        self.name_label.setText(name)
        self.conn_dot.set_state(conn_state)
        short = conn_text if len(conn_text) <= 44 else conn_text[:43] + "..."
        self.conn_label.setText(short)
        self.conn_label.setToolTip(conn_text)

    def update_battery(
        self,
        left: int | None,
        right: int | None,
        *,
        left_charging: bool = False,
        right_charging: bool = False,
        case_pct: int | None = None,
        case_charging: bool = False,
        case_is_live: bool = False,
        case_age: str = "",
        connected: bool = True,
        left_tip: str = "",
        right_tip: str = "",
        case_tip: str = "",
        left_sub: str = "",
        right_sub: str = "",
        left_dimmed: bool | None = None,
        right_dimmed: bool | None = None,
    ) -> None:
        l_dim = (left is None or not connected) if left_dimmed is None else bool(left_dimmed)
        r_dim = (right is None or not connected) if right_dimmed is None else bool(right_dimmed)
        self.ring_left.set_labels("Left", left_sub)
        self.ring_left.set_battery(left, dimmed=l_dim, charging=left_charging)
        self.ring_left.setToolTip(left_tip or ("Left earbud connected" if left is not None else "Left earbud disconnected"))

        case_sub = ""
        if case_pct is not None and not case_is_live and case_age:
            case_sub = f"Last seen {case_age}"
        elif case_pct is None:
            case_sub = "Open lid"
        self.ring_case.set_labels("Case", case_sub)
        self.ring_case.set_battery(case_pct, dimmed=(case_pct is None or not case_is_live), charging=case_charging)
        self.ring_case.setToolTip(case_tip or ("Case battery" if case_pct is not None else "Open lid to read Case battery"))

        self.ring_right.set_labels("Right", right_sub)
        self.ring_right.set_battery(right, dimmed=r_dim, charging=right_charging)
        self.ring_right.setToolTip(right_tip or ("Right earbud connected" if right is not None else "Right earbud disconnected"))

    def update_mode(self, mode_key: str, pending_speakthru: bool = False) -> None:
        for k, chip in self.mode_status_chips.items():
            chip.setChecked(k == mode_key)
        self.speakthru_switch.set_checked_silent(mode_key == "speakthru")
        self.st_sub.setText(
            "Awaiting earbud confirmation..." if pending_speakthru else (
                "Active — toggle off to restore mode" if mode_key == "speakthru" else "Off returns to previous mode"
            )
        )

    def update_eq_preset(self, preset: str) -> None:
        for k, btn in self.eq_btns.items():
            btn.setChecked(k == preset)

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = checked
        self.pin_toggled.emit(checked)

    def _on_open_app(self) -> None:
        if not self._pinned:
            self.animated_hide()
        self.open_app_requested.emit()

    # --- Win11 Quick Settings Bottom-Edge Clipped Vertical Slide (Zero Fade) ---

    def _stop_animation(self) -> None:
        if self._pos_anim is not None:
            self._pos_anim.stop()
            self._pos_anim.deleteLater()
            self._pos_anim = None

    def _apply_edge_clip(self) -> None:
        w, h = self.width(), self.height()
        if self._slide_from_bottom:
            visible_h = max(1, min(h, self._slide_edge_y - self.y()))
            self.setMask(QRegion(0, 0, w, visible_h))
        else:
            clip_top = max(0, self._slide_edge_y - self.y())
            visible_h = max(1, h - clip_top)
            self.setMask(QRegion(0, clip_top, w, visible_h))

    def hide_instant(self) -> None:
        self._auto_refresh_timer.stop()
        self._stop_animation()
        self._animating_hide = False
        self.clearMask()
        self.setWindowOpacity(1.0)
        super().hide()

    def animated_hide(self) -> None:
        self._auto_refresh_timer.stop()
        if not self.isVisible() or self._animating_hide:
            return
        self._stop_animation()
        self._animating_hide = True
        self.setWindowOpacity(1.0)

        start_pos = self.pos()
        end_y = self._slide_edge_y if self._slide_from_bottom else (self._slide_edge_y - self.height())
        end_pos = QPoint(start_pos.x(), end_y)

        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(180)
        anim.setStartValue(start_pos)
        anim.setEndValue(end_pos)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.valueChanged.connect(lambda _v: self._apply_edge_clip())

        def _on_finished() -> None:
            if self._animating_hide:
                self._animating_hide = False
                self.clearMask()
                super(FlyoutWidget, self).hide()
            self._pos_anim = None

        anim.finished.connect(_on_finished)
        self._pos_anim = anim
        anim.start()

    def show_near_tray(self, tray_geometry: QRect | None = None, bring_to_front: bool = False) -> None:
        self._stop_animation()
        self._animating_hide = False
        self.adjustSize()

        cursor_pos = QCursor.pos()
        screen = (
            QGuiApplication.screenAt(tray_geometry.center())
            if tray_geometry and tray_geometry.isValid()
            else QGuiApplication.screenAt(cursor_pos)
        )
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)

        w, h = self.width(), self.height()
        if tray_geometry and tray_geometry.isValid():
            anchor_x = tray_geometry.center().x()
            x = anchor_x - w // 2 + self._offset_x
            if tray_geometry.center().y() >= avail.center().y():
                self._slide_from_bottom = True
                self._slide_edge_y = avail.bottom() + 1
                y = avail.bottom() - h - self._offset_y
            else:
                self._slide_from_bottom = False
                self._slide_edge_y = avail.top()
                y = avail.top() + self._offset_y
        else:
            self._slide_from_bottom = True
            self._slide_edge_y = avail.bottom() + 1
            x = avail.right() - w - 12 + self._offset_x
            y = avail.bottom() - h - self._offset_y

        x = max(avail.left() + 8, min(avail.right() - w - 8, x))
        y = max(avail.top() + 8, min(avail.bottom() - h - 8, y))

        target_pos = QPoint(x, y)
        start_y = self._slide_edge_y if self._slide_from_bottom else (self._slide_edge_y - h)
        start_pos = QPoint(x, start_y)

        # Keep windowOpacity == 1.0 throughout the entire slide (no fade!)
        self.setWindowOpacity(1.0)
        self.move(start_pos)
        self._apply_edge_clip()
        self._suppress_next_show_refresh = True
        self.show()
        self._suppress_next_show_refresh = False
        self.raise_()
        self.activateWindow()
        if bring_to_front:
            try:
                bring_window_topmost(int(self.winId()))
            except Exception:
                pass

        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(220)
        anim.setStartValue(start_pos)
        anim.setEndValue(target_pos)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda _v: self._apply_edge_clip())

        def _on_open_done() -> None:
            self.clearMask()
            self._pos_anim = None

        anim.finished.connect(_on_open_done)
        self._pos_anim = anim
        anim.start()
        self._trigger_open_refresh()

    def _trigger_open_refresh(self) -> None:
        # Reset the 12s visible-only timer on every open so it never fires right after opening
        self._auto_refresh_timer.start(12_000)
        self.refresh_requested.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._suppress_next_show_refresh:
            self._trigger_open_refresh()

    def hideEvent(self, event) -> None:
        self._auto_refresh_timer.stop()
        super().hideEvent(event)

    def toggle_near_tray(self, tray_geometry: QRect | None = None) -> None:
        if self.isVisible() and not self._animating_hide:
            self.animated_hide()
        else:
            self.show_near_tray(tray_geometry)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            combo_open = self.output_combo.view().isVisible()
            dragging = self.volume_rocker._dragging or self._seeking
            if (
                not self._pinned
                and not self._stay_on_top_until_dismissed
                and not combo_open
                and not dragging
                and self.isVisible()
                and not self._animating_hide
            ):
                self.animated_hide()
        super().changeEvent(event)
