"""Reusable custom-painted, theme-aware PyQt6 widgets for Nirvana Lucid UI."""

from __future__ import annotations

import math
import time

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.ui.theme import (
    DARK_PALETTE,
    STATUS_BUSY,
    STATUS_CONNECTED,
    STATUS_CONNECTING,
    STATUS_DANGER,
    STATUS_DEMO,
    STATUS_DISCONNECTED,
    ThemePalette,
    effective_accent,
)


class TitleBarIconButton(QPushButton):
    """Crisp monochromatic QPainter vector button for custom Windows 11 title bar."""

    def __init__(self, kind: str, tooltip: str = "", checkable: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self.setCheckable(checkable)
        self.setFixedSize(36, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("TitleCloseBtn" if kind == "close" else "TitleIconBtn")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        if tooltip:
            self.setToolTip(tooltip)

    def set_kind(self, kind: str) -> None:
        if self._kind != kind:
            self._kind = kind
            self.update()

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        hovered = self.underMouse()
        checked = self.isChecked()
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        if self._kind == "close":
            if hovered:
                p.setBrush(QColor("#DC2626"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, 6.0, 6.0)
                fg = QColor("#FFFFFF")
            else:
                fg = QColor(self._pal.text_secondary)
        else:
            if checked:
                bg = QColor(self._accent)
                bg.setAlpha(30)
                bd = QColor(self._accent)
                bd.setAlpha(125)
                p.setBrush(bg)
                p.setPen(QPen(bd, 1.0))
                p.drawRoundedRect(rect, 6.0, 6.0)
                fg = self._accent
            elif hovered:
                p.setBrush(QColor(self._pal.bg_elevated))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, 6.0, 6.0)
                fg = QColor(self._pal.text_primary)
            else:
                fg = QColor(self._pal.text_secondary)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        pen = QPen(fg, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        if self._kind == "minimize":
            p.drawLine(QPointF(cx - 5.0, cy + 0.5), QPointF(cx + 5.0, cy + 0.5))

        elif self._kind == "close":
            d = 4.6
            p.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
            p.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))

        elif self._kind == "maximize":
            p.drawRoundedRect(QRectF(cx - 5.0, cy - 5.0, 10.0, 10.0), 1.4, 1.4)

        elif self._kind == "restore":
            # Back overlapping square
            back = QPainterPath()
            back.moveTo(cx - 2.5, cy - 3.2)
            back.lineTo(cx - 2.5, cy - 5.2)
            back.lineTo(cx + 5.2, cy - 5.2)
            back.lineTo(cx + 5.2, cy + 2.5)
            back.lineTo(cx + 3.2, cy + 2.5)
            p.drawPath(back)
            # Front square
            p.drawRoundedRect(QRectF(cx - 5.2, cy - 2.6, 8.0, 8.0), 1.2, 1.2)

        elif self._kind == "exit_fullscreen":
            # Four inward corner arrows/brackets
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                p.drawLine(QPointF(cx + sx * 2.2, cy + sy * 5.2), QPointF(cx + sx * 2.2, cy + sy * 2.2))
                p.drawLine(QPointF(cx + sx * 5.2, cy + sy * 2.2), QPointF(cx + sx * 2.2, cy + sy * 2.2))

        elif self._kind == "pin":
            p.save()
            p.translate(cx, cy)
            if checked:
                # Filled upright pushpin in accent color
                p.setBrush(fg)
                p.setPen(QPen(fg, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                head = QPainterPath()
                head.moveTo(-3.2, -5.8)
                head.lineTo(3.2, -5.8)
                head.lineTo(2.4, -1.6)
                head.lineTo(4.6, 0.8)
                head.lineTo(-4.6, 0.8)
                head.lineTo(-2.4, -1.6)
                head.closeSubpath()
                p.drawPath(head)
                p.drawLine(QPointF(0.0, 0.8), QPointF(0.0, 6.2))
            else:
                # Outlined angled pushpin
                p.rotate(35.0)
                head = QPainterPath()
                head.moveTo(-3.0, -5.6)
                head.lineTo(3.0, -5.6)
                head.lineTo(2.2, -1.5)
                head.lineTo(4.4, 0.8)
                head.lineTo(-4.4, 0.8)
                head.lineTo(-2.2, -1.5)
                head.closeSubpath()
                p.drawPath(head)
                p.drawLine(QPointF(0.0, 0.8), QPointF(0.0, 5.8))
            p.restore()

        p.end()


class ConnectionDot(QWidget):
    """Crisp connection state indicator dot."""

    def __init__(self, state: str = "disconnected", size: int = 10, parent=None) -> None:
        super().__init__(parent)
        self._state = state
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    def set_state(self, state: str) -> None:
        if self._state != state:
            self._state = state
            self.update()

    def paintEvent(self, _event) -> None:
        color_map = {
            "connected": STATUS_CONNECTED,
            "demo": STATUS_DEMO,
            "connecting": STATUS_CONNECTING,
            "audio_only": STATUS_CONNECTING,
            "busy": STATUS_BUSY,
            "generic": STATUS_DISCONNECTED,
            "disconnected": STATUS_DISCONNECTED,
        }
        col = QColor(color_map.get(self._state, STATUS_DISCONNECTED))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._state in ("connected", "demo", "audio_only"):
            glow = QColor(col)
            glow.setAlpha(60)
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(self.rect())
        inset = self.width() * 0.18
        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(inset, inset, self.width() - 2 * inset, self.height() - 2 * inset))
        p.end()


class ToggleSwitch(QAbstractButton):
    """Windows 11 pill toggle switch with smooth animated thumb."""

    def __init__(self, accent_hex: str = "#F4F4F5", checked: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 26)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor(accent_hex)
        self._pos = 1.0 if checked else 0.0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(14)
        self._anim_timer.timeout.connect(self._step_anim)
        self.toggled.connect(self._start_anim)

    def set_accent(self, accent_hex: str) -> None:
        self._accent = QColor(effective_accent(accent_hex, self._pal))
        self.update()

    def set_palette(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(bool(checked))
        # Always keep thumb position aligned even when signalsBlocked() is True
        if self.signalsBlocked():
            self._anim_timer.stop()
            self._pos = 1.0 if self.isChecked() else 0.0
            self.update()

    def set_checked_silent(self, checked: bool) -> None:
        self.blockSignals(True)
        self.setChecked(bool(checked))
        self.blockSignals(False)

    def _start_anim(self, _checked: bool) -> None:
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _step_anim(self) -> None:
        target = 1.0 if self.isChecked() else 0.0
        diff = target - self._pos
        if abs(diff) < 0.03:
            self._pos = target
            self._anim_timer.stop()
        else:
            self._pos += diff * 0.34
        self.update()

    def sizeHint(self):
        return self.size()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        r = h / 2.0
        enabled = self.isEnabled()

        track_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        if self.isChecked() and enabled:
            p.setBrush(self._accent)
            p.setPen(QPen(self._accent, 1.0))
        else:
            p.setBrush(QColor(self._pal.switch_off_bg if enabled else self._pal.bg_elevated))
            p.setPen(QPen(QColor(self._pal.switch_off_border if enabled else self._pal.border_subtle), 1.2))
        p.drawRoundedRect(track_rect, r - 1.0, r - 1.0)

        thumb_d = h - 8.0
        x_off = 4.0 + self._pos * (w - thumb_d - 8.0)
        if self.isChecked() and enabled:
            lum = 0.299 * self._accent.redF() + 0.587 * self._accent.greenF() + 0.114 * self._accent.blueF()
            thumb_col = QColor("#0B0B0D") if lum > 0.58 else QColor("#FFFFFF")
        else:
            thumb_col = QColor(self._pal.switch_off_thumb if enabled else self._pal.disabled_fg)

        p.setBrush(thumb_col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(x_off, 4.0, thumb_d, thumb_d))
        p.end()


class CircularBatteryRing(QWidget):
    """Google Device Details style circular battery ring with centered PNG and 12 o'clock badge."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        accent_hex: str = "#F4F4F5",
        ring_diameter: int = 134,
        compact: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._subtitle = subtitle
        self._compact = bool(compact)
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor(effective_accent(accent_hex, DARK_PALETTE))
        self._target_pct: int | None = None
        self._display_pct: float = 0.0
        self._pixmap: QPixmap | None = None
        self._scaled_pixmap: QPixmap | None = None
        self._diameter = ring_diameter
        self._dimmed = False
        self._charging = False
        self._ink_override: QColor | None = None

        self.setMinimumWidth(ring_diameter + 10 if self._compact else 110)
        extra_h = 44 if self._compact else 58
        self.setFixedHeight(ring_diameter + extra_h)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    def set_accent(self, accent_hex: str) -> None:
        self._accent = QColor(effective_accent(accent_hex, self._pal))
        self.update()

    def set_palette(self, pal: ThemePalette, accent_hex: str, ink_override: QColor | None = None) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self._ink_override = ink_override
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def set_labels(self, title: str, subtitle: str = "") -> None:
        if self._title != title or self._subtitle != subtitle:
            self._title = title
            self._subtitle = subtitle
            self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        if pixmap is not None and not pixmap.isNull():
            art_size = max(18, int(round(self._diameter * 0.50)))
            self._scaled_pixmap = pixmap.scaled(
                art_size,
                art_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        else:
            self._scaled_pixmap = None
        self.update()

    def set_battery(self, pct: int | None, dimmed: bool = False, charging: bool = False) -> None:
        target = None if pct is None else max(0, min(100, int(pct)))
        chg = bool(charging and pct is not None)
        if target == self._target_pct and bool(dimmed) == self._dimmed and chg == self._charging:
            return
        self._target_pct = target
        self._dimmed = bool(dimmed)
        self._charging = chg
        self._display_pct = 0.0 if target is None else float(target)
        self.update()

    def _status_color(self) -> QColor:
        if self._charging:
            return QColor(STATUS_CONNECTED)
        if self._target_pct is None or self._dimmed:
            return QColor(self._pal.disabled_fg)
        if self._target_pct >= 50:
            return QColor(STATUS_CONNECTED)
        if self._target_pct >= 20:
            return QColor(STATUS_CONNECTING)
        return QColor(STATUS_DANGER)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        w = float(self.width())
        pad_top = max(7.0, self._diameter * 0.10)
        d = float(min(self._diameter, max(28.0, w - 12.0)))
        x0 = (w - d) / 2.0
        y0 = pad_top
        stroke = max(4.2, d * (0.072 if self._compact else 0.056))
        arc_rect = QRectF(x0 + stroke, y0 + stroke, d - 2 * stroke, d - 2 * stroke)
        cx, cy = x0 + d / 2.0, y0 + d / 2.0

        # Track ring
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(self._pal.track_bg), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(arc_rect)

        ring_col = self._status_color()
        if self._target_pct is not None and self._display_pct > 0.2:
            p.setPen(QPen(ring_col, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = int(round(-360.0 * 16.0 * (self._display_pct / 100.0)))
            p.drawArc(arc_rect, 90 * 16, span)

        # Pre-scaled centered studio PNG (zero box/border behind PNG)
        if self._scaled_pixmap is not None and not self._scaled_pixmap.isNull():
            pw, ph = float(self._scaled_pixmap.width()), float(self._scaled_pixmap.height())
            px = cx - pw / 2.0
            py = cy - ph / 2.0 + (1.5 if self._compact else 2.5)
            if self._target_pct is None or self._dimmed:
                p.setOpacity(0.38)
            p.drawPixmap(QPointF(px, py), self._scaled_pixmap)
            p.setOpacity(1.0)

        # 12 o'clock top-center circular status badge sitting directly on top arc
        badge_d = max(15.0, min(26.0, d * (0.24 if self._compact else 0.20)))
        bcx, bcy = cx, y0 + stroke
        badge_r = QRectF(bcx - badge_d / 2.0, bcy - badge_d / 2.0, badge_d, badge_d)
        p.setBrush(ring_col)
        p.setPen(QPen(QColor(self._pal.bg_card if not self._pal.is_light else "#FFFFFF"), max(1.4, badge_d * 0.10)))
        p.drawEllipse(badge_r)

        glyph_col = QColor("#0B0B0D") if (self._charging or (self._target_pct is not None and not self._dimmed)) else QColor("#FFFFFF")
        if self._charging:
            # Crisp vector lightning bolt
            s = badge_d * 0.30
            bolt = QPainterPath()
            bolt.moveTo(bcx + s * 0.25, bcy - s * 1.05)
            bolt.lineTo(bcx - s * 0.65, bcy + s * 0.08)
            bolt.lineTo(bcx + s * 0.02, bcy + s * 0.08)
            bolt.lineTo(bcx - s * 0.25, bcy + s * 1.05)
            bolt.lineTo(bcx + s * 0.68, bcy - s * 0.08)
            bolt.lineTo(bcx - s * 0.02, bcy - s * 0.08)
            bolt.closeSubpath()
            p.setBrush(glyph_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(bolt)
        else:
            # Crisp vector mini vertical battery glyph inside 12 o'clock badge
            bw = badge_d * 0.34
            bh = badge_d * 0.48
            bx0 = bcx - bw / 2.0
            by0 = bcy - bh / 2.0 + 0.5
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(glyph_col, max(1.1, badge_d * 0.075)))
            p.drawRoundedRect(QRectF(bx0, by0, bw, bh), 1.3, 1.3)
            p.setBrush(glyph_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRect(QRectF(bcx - bw * 0.26, by0 - max(1.4, badge_d * 0.08), bw * 0.52, max(1.2, badge_d * 0.07)))
            if self._target_pct is not None and self._target_pct > 10:
                fill_frac = max(0.25, min(1.0, self._target_pct / 100.0))
                fh = max(1.5, (bh - 2.4) * fill_frac)
                p.drawRect(QRectF(bx0 + 1.2, by0 + bh - 1.2 - fh, max(1.5, bw - 2.4), fh))

        # Centered readout beneath ring: "Left: 88%" / "Case: 77%" / "Right: 48%"
        ink_main = self._ink_override or QColor(self._pal.text_primary if self._target_pct is not None else self._pal.text_secondary)
        ink_sub = self._ink_override or QColor(self._pal.text_muted)
        val_txt = "--" if self._target_pct is None else f"{self._target_pct}%"
        readout = f"{self._title}: {val_txt}" if self._title else val_txt

        tf = QFont("Segoe UI Variable Text", -1, QFont.Weight.DemiBold)
        tf.setPixelSize(11 if self._compact else 13)
        p.setFont(tf)
        p.setPen(ink_main)
        text_y = y0 + d + (3.0 if self._compact else 6.0)
        p.drawText(QRectF(0, text_y, w, 17 if self._compact else 20), Qt.AlignmentFlag.AlignCenter, readout)

        if self._subtitle:
            sf = QFont("Segoe UI Variable Text", -1, QFont.Weight.Normal)
            sf.setPixelSize(10 if self._compact else 11)
            p.setFont(sf)
            p.setPen(ink_sub)
            p.drawText(QRectF(0, text_y + (14.0 if self._compact else 18.0), w, 15), Qt.AlignmentFlag.AlignCenter, self._subtitle)

        p.end()


class EQVisualizer(QWidget):
    """Subtle animated 10-bar acoustic visualizer."""

    PRESET_CURVES: dict[str, list[float]] = {
        "softer":      [0.38, 0.44, 0.50, 0.54, 0.52, 0.48, 0.42, 0.38, 0.32, 0.28],
        "recommended": [0.56, 0.64, 0.58, 0.48, 0.52, 0.60, 0.68, 0.62, 0.54, 0.48],
        "richer":      [0.78, 0.84, 0.72, 0.54, 0.50, 0.58, 0.72, 0.82, 0.76, 0.64],
    }

    FREQ_LABELS = ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"]

    def __init__(self, accent_hex: str = "#F4F4F5", parent=None) -> None:
        super().__init__(parent)
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor(accent_hex)
        self._enabled = False
        self._preset = "recommended"
        self._intensity = 60
        self._phase = 0.0
        self._bars = [0.16] * 10
        self.setFixedHeight(156)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_palette(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def set_accent(self, accent_hex: str) -> None:
        self._accent = QColor(effective_accent(accent_hex, self._pal))
        self.update()

    def set_state(self, enabled: bool, preset: str, intensity: int) -> None:
        self._enabled = enabled
        self._preset = preset if preset in self.PRESET_CURVES else "recommended"
        self._intensity = max(0, min(100, int(intensity)))
        self.update()

    def _tick(self) -> None:
        self._phase += 0.08 if self._enabled else 0.02
        curve = self.PRESET_CURVES[self._preset]
        scale = 0.25 + 0.75 * (self._intensity / 100.0)
        changed = False
        for i in range(10):
            if self._enabled:
                ripple = 0.055 * math.sin(self._phase + i * 0.65)
                target = max(0.14, min(0.96, curve[i] * scale + ripple))
            else:
                target = 0.14 + 0.06 * curve[i]
            nxt = self._bars[i] + (target - self._bars[i]) * 0.22
            if abs(nxt - self._bars[i]) > 0.002:
                self._bars[i] = nxt
                changed = True
        if changed:
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        pad_x, top, bottom = 18.0, 12.0, 34.0
        chart_h = max(40.0, h - top - bottom)
        count = len(self._bars)
        gap = max(6.0, (w - 2 * pad_x) * 0.032)
        bar_w = max(8.0, (w - 2 * pad_x - gap * (count - 1)) / count)

        p.setPen(QPen(QColor(self._pal.grid_line), 1.0, Qt.PenStyle.DashLine))
        for frac in (0.25, 0.5, 0.75):
            y = top + chart_h * frac
            p.drawLine(QPointF(pad_x, y), QPointF(w - pad_x, y))

        label_font = QFont("Cascadia Mono", -1)
        label_font.setPixelSize(10)
        p.setFont(label_font)
        for i, val in enumerate(self._bars):
            x = pad_x + i * (bar_w + gap)
            bh = max(8.0, chart_h * val)
            y = top + (chart_h - bh)
            if self._enabled:
                grad = QLinearGradient(x, y, x, top + chart_h)
                top_c = QColor(self._accent)
                top_c.setAlpha(245)
                bot_c = QColor(self._accent)
                bot_c.setAlpha(75)
                grad.setColorAt(0.0, top_c)
                grad.setColorAt(1.0, bot_c)
                p.setBrush(grad)
            else:
                p.setBrush(QColor(self._pal.track_bg))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x, y, bar_w, bh), min(6.0, bar_w / 2.0), min(6.0, bar_w / 2.0))
            p.setPen(QColor(self._pal.text_muted))
            p.drawText(QRectF(x - 4, h - 22, bar_w + 8, 16), Qt.AlignmentFlag.AlignCenter, self.FREQ_LABELS[i])
        p.end()


class ModePill(QPushButton):
    """Selectable/live-synced listening mode card with custom vector icon (no emojis)."""

    def __init__(
        self,
        mode_key: str,
        title: str,
        code_hex: str,
        subtitle: str,
        accent_hex: str = "#F4F4F5",
        compact: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.mode_key = mode_key
        self._title = title
        self._code_hex = code_hex
        self._subtitle = subtitle
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor(accent_hex)
        self._active = False
        self._pending = False
        self._controllable = False
        self._compact = compact
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44 if compact else 86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    def set_accent(self, accent_hex: str) -> None:
        self._accent = QColor(effective_accent(accent_hex, self._pal))
        self.update()

    def set_palette(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def set_active(self, active: bool, pending: bool = False) -> None:
        if self._active != active or self._pending != pending:
            self._active = active
            self._pending = pending
            self.update()

    def set_controllable(self, controllable: bool, subtitle: str | None = None) -> None:
        self._controllable = controllable
        if subtitle is not None:
            self._subtitle = subtitle
        self.update()

    def _draw_glyph(self, p: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        p.save()
        p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.mode_key == "normal":
            p.drawEllipse(QPointF(cx, cy), r * 0.72, r * 0.72)
            p.drawLine(QPointF(cx - r * 0.4, cy), QPointF(cx + r * 0.4, cy))
        elif self.mode_key == "anc":
            p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 35 * 16, 110 * 16)
            p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 215 * 16, 110 * 16)
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), r * 0.3, r * 0.3)
        elif self.mode_key == "ambient":
            p.drawEllipse(QPointF(cx, cy), r * 0.28, r * 0.28)
            p.drawArc(QRectF(cx - r * 0.7, cy - r * 0.7, r * 1.4, r * 1.4), -40 * 16, 80 * 16)
            p.drawArc(QRectF(cx - r * 0.7, cy - r * 0.7, r * 1.4, r * 1.4), 140 * 16, 80 * 16)
            p.drawArc(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), -35 * 16, 70 * 16)
            p.drawArc(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), 145 * 16, 70 * 16)
        elif self.mode_key == "speakthru":
            for dx, hh in ((-0.55, 0.36), (-0.18, 0.72), (0.18, 0.9), (0.55, 0.46)):
                p.drawLine(QPointF(cx + dx * r, cy - hh * r * 0.65), QPointF(cx + dx * r, cy + hh * r * 0.65))
        p.restore()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)

        enabled = self.isEnabled()
        hovered = enabled and self.underMouse()
        if not enabled:
            p.setOpacity(0.50)

        if enabled and self._active:
            bg = QColor(self._accent)
            bg.setAlpha(28 if self._pal.is_light else 32)
            border = QColor(self._accent)
            border.setAlpha(190)
        elif hovered:
            bg = QColor(self._pal.bg_elevated)
            border = QColor(self._pal.border_strong)
        else:
            bg = QColor(self._pal.bg_card)
            border = QColor(self._pal.border_subtle)

        p.setBrush(bg)
        p.setPen(QPen(border, 1.3 if (enabled and self._active) else 1.0))
        p.drawRoundedRect(rect, 10.0, 10.0)

        icon_col = self._accent if (enabled and self._active) else QColor(self._pal.text_secondary)
        if self._compact:
            self._draw_glyph(p, 18.0, self.height() / 2.0, 7.0, icon_col)
            font = QFont("Segoe UI Variable Text", -1, QFont.Weight.DemiBold if (enabled and self._active) else QFont.Weight.Normal)
            font.setPixelSize(11)
            p.setFont(font)
            p.setPen(QColor(self._pal.text_primary if (enabled and self._active) else self._pal.text_secondary))
            p.drawText(QRectF(30, 0, self.width() - 36, self.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._title)
            if enabled and self._pending:
                p.setBrush(QColor(STATUS_CONNECTING))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(self.width() - 10, 10), 3.0, 3.0)
        else:
            circle_bg = QColor(self._pal.bg_elevated if not self._active else self._pal.bg_hover)
            p.setBrush(circle_bg)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(14, 15, 34, 34))
            self._draw_glyph(p, 31.0, 32.0, 8.5, icon_col)

            badge_txt = "OFFLINE" if not enabled else ("ACTIVE" if self._active else ("PENDING" if self._pending else ("PC" if self._controllable else "SYNC")))
            badge_col = QColor(self._pal.text_muted) if not enabled else (self._accent if self._active else (QColor(STATUS_CONNECTING) if self._pending else QColor(self._pal.text_muted)))
            bf = QFont("Cascadia Mono", -1, QFont.Weight.DemiBold)
            bf.setPixelSize(9)
            p.setFont(bf)
            p.setPen(badge_col)
            p.drawText(QRectF(self.width() - 74, 15, 60, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, badge_txt)

            if self._code_hex:
                hf = QFont("Cascadia Mono", -1)
                hf.setPixelSize(10)
                p.setFont(hf)
                p.setPen(QColor(self._pal.text_muted))
                p.drawText(QRectF(self.width() - 74, 31, 60, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._code_hex)

            tf = QFont("Segoe UI Variable Text", -1, QFont.Weight.DemiBold)
            tf.setPixelSize(13)
            p.setFont(tf)
            p.setPen(QColor(self._pal.text_primary))
            p.drawText(QRectF(15, 50, self.width() - 28, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

            sf = QFont("Segoe UI Variable Text", -1)
            sf.setPixelSize(11)
            p.setFont(sf)
            p.setPen(QColor(self._pal.text_secondary))
            p.drawText(QRectF(15, 66, self.width() - 28, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._subtitle)

        p.end()


class DevicePreviewCard(QFrame):
    """Theme-aware studio card displaying the floating Nirvana Lucid hero render."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(18)

        self.image_label = QLabel()
        self.image_label.setObjectName("HeroArtFrame")
        self.image_label.setFixedSize(118, 118)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.image_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        info_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.name_label = QLabel("Nirvana Lucid")
        self.name_label.setObjectName("HeroTitle")
        info_col.addWidget(self.name_label)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.dot = ConnectionDot("disconnected", 10)
        status_row.addWidget(self.dot)
        self.status_label = QLabel("Disconnected")
        self.status_label.setObjectName("Subtitle")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        info_col.addLayout(status_row)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("MonoSmall")
        self.meta_label.setVisible(False)
        info_col.addWidget(self.meta_label)

        layout.addLayout(info_col, 1)

    def set_hero_pixmap(self, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(
            106,
            106,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setPixmap(scaled)

    def set_device_info(self, name: str, state: str, status_text: str, mac: str = "", channel: int = 0, firmware: str = "") -> None:
        self.name_label.setText(name)
        self.dot.set_state(state)
        self.status_label.setText(status_text)
        if firmware:
            self.meta_label.setText(f"Firmware {firmware}")
            self.meta_label.setVisible(True)
        else:
            self.meta_label.setText("")
            self.meta_label.setVisible(False)


class HotkeyCaptureEdit(QLineEdit):
    """Click-to-record hotkey input that captures modifier+key combos cleanly."""

    def __init__(self, combo: str = "", parent=None) -> None:
        super().__init__(combo, parent)
        self.setReadOnly(True)
        self.setPlaceholderText("Click and press shortcut (e.g. Ctrl+Alt+L)")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedWidth(160)

    def keyPressEvent(self, event) -> None:
        from app.core.hotkeys import format_hotkey_from_qt

        key = event.key()
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.setText("")
            event.accept()
            return
        if key in (
            Qt.Key.Key_Control,
            Qt.Key.Key_Alt,
            Qt.Key.Key_Shift,
            Qt.Key.Key_Meta,
        ):
            event.accept()
            return
        formatted = format_hotkey_from_qt(int(event.modifiers().value), int(key))
        if formatted:
            self.setText(formatted)
        event.accept()


class SpeakerIconButton(QPushButton):
    """Crisp monochromatic QPainter speaker / mute vector button (no emojis)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._volume = 50
        self._muted = False
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("TitleIconBtn")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setToolTip("Toggle mute")

    def set_volume_state(self, pct: int, muted: bool) -> None:
        self._volume = max(0, min(100, int(pct)))
        self._muted = bool(muted)
        self.setToolTip("Unmute audio" if self._muted else "Mute audio")
        self.update()

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse():
            p.setBrush(QColor(self._pal.bg_elevated))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 6.0, 6.0)

        fg = QColor(STATUS_DANGER if self._muted else self._pal.text_primary)
        p.setPen(QPen(fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(fg)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        # Speaker cone polygon shifted slightly left
        cone = QPainterPath()
        cone.moveTo(cx - 7.5, cy - 2.6)
        cone.lineTo(cx - 4.3, cy - 2.6)
        cone.lineTo(cx - 0.8, cy - 5.8)
        cone.lineTo(cx - 0.8, cy + 5.8)
        cone.lineTo(cx - 4.3, cy + 2.6)
        cone.lineTo(cx - 7.5, cy + 2.6)
        cone.closeSubpath()
        p.drawPath(cone)

        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._muted or self._volume == 0:
            p.drawLine(QPointF(cx + 2.2, cy - 2.8), QPointF(cx + 7.2, cy + 2.8))
            p.drawLine(QPointF(cx + 7.2, cy - 2.8), QPointF(cx + 2.2, cy + 2.8))
        else:
            p.drawArc(QRectF(cx - 1.0, cy - 3.6, 5.2, 7.2), -55 * 16, 110 * 16)
            if self._volume >= 45:
                p.drawArc(QRectF(cx - 1.5, cy - 6.2, 9.0, 12.4), -55 * 16, 110 * 16)
        p.end()


class VolumeRocker(QWidget):
    """Synced Windows master volume slider + mute button + numeric % label (exact 1% drag & wheel)."""

    volume_changed = pyqtSignal(int)
    mute_toggled = pyqtSignal()

    def __init__(self, compact: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._dragging = False
        self._release_block_until = 0.0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8 if not compact else 6)

        self.mute_btn = SpeakerIconButton()
        self.mute_btn.clicked.connect(self.mute_toggled.emit)
        lay.addWidget(self.mute_btn)

        self.slider = ModernSlider(Qt.Orientation.Horizontal, allow_wheel_step=True, wheel_step=1)
        self.slider.setRange(0, 100)
        self.slider.setValue(0)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(1)
        self.slider.sliderPressed.connect(self._on_press)
        self.slider.sliderReleased.connect(self._on_release)
        self.slider.wheelStepped.connect(self._on_wheel_step)
        self.slider.valueChanged.connect(self._on_slider_value)
        lay.addWidget(self.slider, 1)

        self.value_lbl = QLabel("--%")
        self.value_lbl.setObjectName("MonoSmall")
        self.value_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.value_lbl.setFixedWidth(36)
        self.value_lbl.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.value_lbl.setAutoFillBackground(False)
        lay.addWidget(self.value_lbl)

        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

        self.mute_btn.installEventFilter(self)
        self.value_lbl.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj in (self.mute_btn, self.value_lbl) and event.type() == QEvent.Type.Wheel:
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event) -> None:
        if not self.isEnabled():
            event.ignore()
            return
        self.slider.wheelEvent(event)

    def _on_press(self) -> None:
        self._dragging = True

    def _on_release(self) -> None:
        self._dragging = False
        self._release_block_until = time.monotonic() + 0.45
        self.volume_changed.emit(self.slider.value())

    def _on_wheel_step(self, _val: int) -> None:
        self._release_block_until = time.monotonic() + 0.45

    def _on_slider_value(self, val: int) -> None:
        self.value_lbl.setText(f"{val}%")
        self.mute_btn.set_volume_state(val, self.mute_btn._muted)
        self.volume_changed.emit(val)

    def set_volume_state(self, pct: int, muted: bool, available: bool = True) -> None:
        self.setEnabled(available)
        if not available:
            self.value_lbl.setText("--%")
            self.mute_btn.set_volume_state(0, False)
            return
        clamped = max(0, min(100, int(pct)))
        self.mute_btn.set_volume_state(clamped, muted)
        if not self._dragging and not self.slider.isSliderDown() and time.monotonic() >= self._release_block_until:
            self.slider.blockSignals(True)
            self.slider.setValue(clamped)
            self.slider.blockSignals(False)
            self.value_lbl.setText("MUTE" if muted else f"{clamped}%")
        elif muted:
            self.value_lbl.setText("MUTE")
        elif self.value_lbl.text() == "MUTE":
            self.value_lbl.setText(f"{self.slider.value()}%")

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str) -> None:
        self.mute_btn.set_palette_and_accent(pal, accent_hex)
        self.slider.set_palette_and_accent(pal, accent_hex)
        self.value_lbl.update()
        self.update()


class ModernSlider(QSlider):
    """Unified antialiased slider: thin 3.5px groove + crisp unclipped 14px circular rocker."""

    wheelStepped = pyqtSignal(int)

    HANDLE_RADIUS = 7.0
    HOVER_RADIUS = 8.0
    PAD_END = 10.0  # >= HOVER_RADIUS + 2px margin so circle never clips at ends

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
        allow_wheel_step: bool = False,
        wheel_step: int = 1,
        parent=None,
    ) -> None:
        super().__init__(orientation, parent)
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self._hovered = False
        self._allow_wheel_step = bool(allow_wheel_step)
        self._wheel_step = max(1, int(wheel_step))
        self._wheel_accum = 0.0
        self.setSingleStep(1)
        self.setPageStep(1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        if orientation == Qt.Orientation.Horizontal:
            self.setMinimumHeight(26)
        else:
            self.setMinimumWidth(26)

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def _ratio(self) -> float:
        span = self.maximum() - self.minimum()
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (self.value() - self.minimum()) / float(span)))

    def _value_from_pos(self, pos: QPointF) -> int:
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()
        if self.orientation() == Qt.Orientation.Horizontal:
            usable = max(1.0, self.width() - 2.0 * self.PAD_END)
            ratio = (pos.x() - self.PAD_END) / usable
        else:
            usable = max(1.0, self.height() - 2.0 * self.PAD_END)
            ratio = 1.0 - (pos.y() - self.PAD_END) / usable
        ratio = max(0.0, min(1.0, ratio))
        return int(round(self.minimum() + ratio * span))

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:
        if not self._allow_wheel_step:
            # Scroll-safe: Settings/EQ sliders inside QScrollArea ignore wheel unless explicitly focused
            if not self.hasFocus():
                event.ignore()
                return
            super().wheelEvent(event)
            return

        if not self.isEnabled():
            event.ignore()
            return
        dy = float(event.angleDelta().y())
        if dy == 0.0:
            dy = float(event.pixelDelta().y()) * 2.0
        if dy == 0.0:
            event.ignore()
            return
        if (dy > 0 and self._wheel_accum < 0) or (dy < 0 and self._wheel_accum > 0):
            self._wheel_accum = 0.0
        self._wheel_accum += dy
        moved = False
        while abs(self._wheel_accum) >= 120.0:
            direction = 1 if self._wheel_accum > 0 else -1
            self._wheel_accum -= 120.0 * direction
            new_val = max(self.minimum(), min(self.maximum(), self.value() + direction * self._wheel_step))
            if new_val != self.value():
                self.setValue(new_val)
                self.sliderMoved.emit(new_val)
                moved = True
            self.wheelStepped.emit(self.value())
        if moved or abs(self._wheel_accum) > 0.0:
            event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.setSliderDown(True)
            self.sliderPressed.emit()
            val = self._value_from_pos(event.position())
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown() and self.isEnabled():
            val = self._value_from_pos(event.position())
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        enabled = self.isEnabled()
        ratio = self._ratio()
        track_t = 3.5
        r = self.HOVER_RADIUS if (self._hovered or self.isSliderDown()) else self.HANDLE_RADIUS

        track_col = QColor(self._pal.track_bg)
        fill_col = QColor(self._accent if enabled else self._pal.disabled_fg)

        if self.orientation() == Qt.Orientation.Horizontal:
            cy = self.height() / 2.0
            x0 = self.PAD_END
            x1 = max(x0 + 1.0, self.width() - self.PAD_END)
            hx = x0 + ratio * (x1 - x0)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(track_col)
            p.drawRoundedRect(QRectF(x0, cy - track_t / 2.0, x1 - x0, track_t), track_t / 2.0, track_t / 2.0)

            if hx > x0:
                p.setBrush(fill_col)
                p.drawRoundedRect(QRectF(x0, cy - track_t / 2.0, hx - x0, track_t), track_t / 2.0, track_t / 2.0)

            center = QPointF(hx, cy)
        else:
            cx = self.width() / 2.0
            y0 = self.PAD_END
            y1 = max(y0 + 1.0, self.height() - self.PAD_END)
            hy = y1 - ratio * (y1 - y0)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(track_col)
            p.drawRoundedRect(QRectF(cx - track_t / 2.0, y0, track_t, y1 - y0), track_t / 2.0, track_t / 2.0)

            if hy < y1:
                p.setBrush(fill_col)
                p.drawRoundedRect(QRectF(cx - track_t / 2.0, hy, track_t, y1 - hy), track_t / 2.0, track_t / 2.0)

            center = QPointF(cx, hy)

        # Crisp unclipped full-circle rocker
        if self._hovered or self.isSliderDown():
            halo = QColor(fill_col)
            halo.setAlpha(46)
            p.setBrush(halo)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(center, r + 3.0, r + 3.0)

        thumb_fill = QColor("#FFFFFF" if not self._pal.is_light else "#FFFFFF")
        if not enabled:
            thumb_fill = QColor(self._pal.bg_elevated)
        p.setBrush(thumb_fill)
        p.setPen(QPen(fill_col, 2.0))
        p.drawEllipse(center, r, r)
        p.end()


class NoScrollComboBox(QComboBox):
    """QComboBox that ignores mouse wheel scrolling when closed so users never switch outputs by accident."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event) -> None:
        if self.view() is not None and self.view().isVisible():
            super().wheelEvent(event)
            return
        event.ignore()


NoWheelComboBox = NoScrollComboBox


class DynamicBatteryIcon(QWidget):
    """Crisp QPainter battery icon with proportional 0-100% fill, low-level tint & charging bolt."""

    def __init__(self, width: int = 26, height: int = 14, parent=None) -> None:
        super().__init__(parent)
        self._percent: int | None = None
        self._charging = False
        self._connected = False
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self._ink_override: QColor | None = None
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    def set_battery(
        self,
        percent: int | None,
        charging: bool = False,
        connected: bool = True,
    ) -> None:
        self._percent = max(0, min(100, int(percent))) if percent is not None else None
        self._charging = bool(charging)
        self._connected = bool(connected)
        self.update()

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str, ink_override: QColor | None = None) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self._ink_override = ink_override
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        nub_w = 2.4
        body = QRectF(1.0, 1.5, w - nub_w - 2.5, h - 3.0)
        ink = self._ink_override or QColor(self._pal.text_primary if self._connected else self._pal.text_muted)

        p.setPen(QPen(ink, 1.3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body, 3.0, 3.0)

        # Positive terminal nub
        p.setBrush(ink)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(body.right() + 0.8, h / 2.0 - 2.5, nub_w, 5.0), 1.0, 1.0)

        if self._percent is not None:
            inner = body.adjusted(2.2, 2.2, -2.2, -2.2)
            fill_w = max(1.5, inner.width() * (self._percent / 100.0)) if self._percent > 0 else 0.0
            if self._charging:
                fill_col = QColor(STATUS_CONNECTED)
            elif self._percent <= 20:
                fill_col = QColor(STATUS_DANGER)
            elif self._percent <= 30:
                fill_col = QColor(STATUS_CONNECTING)
            else:
                fill_col = self._ink_override or QColor(STATUS_CONNECTED if self._accent.name().upper() in ("#F4F4F5", "#18181B") else self._accent)
            if fill_w > 0:
                p.setBrush(fill_col)
                p.drawRoundedRect(QRectF(inner.left(), inner.top(), fill_w, inner.height()), 1.5, 1.5)

        if self._charging:
            cx, cy = body.center().x(), body.center().y()
            bolt = QPainterPath()
            bolt.moveTo(cx + 0.8, cy - 4.0)
            bolt.lineTo(cx - 2.2, cy + 0.2)
            bolt.lineTo(cx + 0.1, cy + 0.2)
            bolt.lineTo(cx - 0.8, cy + 4.0)
            bolt.lineTo(cx + 2.4, cy - 0.2)
            bolt.lineTo(cx + 0.0, cy - 0.2)
            bolt.closeSubpath()
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#0B0B0D"), 0.7))
            p.drawPath(bolt)
        p.end()


class BatteryDrainChart(QWidget):
    """Compact QPainter battery drain line chart (Agent & Partner over time)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._samples: list = []
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self.setFixedHeight(112)

    def set_samples(self, samples: list) -> None:
        self._samples = list(samples)
        self.update()

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self.update()

    def apply_theme(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(self._accent.name(), pal))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(QColor(self._pal.bg_input))
        p.setPen(QPen(QColor(self._pal.border_subtle), 1.0))
        p.drawRoundedRect(rect, 10.0, 10.0)

        left, top, right, bot = 34.0, 12.0, float(self.width()) - 14.0, float(self.height()) - 18.0
        cw = max(10.0, right - left)
        ch = max(10.0, bot - top)

        # Horizontal 0%, 50%, 100% grid
        p.setFont(QFont("Segoe UI", 8))
        for pct in (100, 50, 0):
            y = bot - (pct / 100.0) * ch
            p.setPen(QPen(QColor(self._pal.grid_line), 1.0))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor(self._pal.text_muted))
            p.drawText(QRectF(2.0, y - 7.0, 28.0, 14.0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{pct}%")

        if len(self._samples) < 2:
            p.setPen(QColor(self._pal.text_muted))
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(QRectF(left, top, cw, ch), Qt.AlignmentFlag.AlignCenter, "Collecting drain samples...")
            p.end()
            return

        t_min = self._samples[0].ts
        t_max = max(t_min + 1.0, self._samples[-1].ts)

        def _plot(attr: str, color: QColor, width: float) -> None:
            pts = [(s.ts, getattr(s, attr)) for s in self._samples if getattr(s, attr) is not None]
            if len(pts) < 2:
                return
            path = QPainterPath()
            for idx, (ts, val) in enumerate(pts):
                x = left + ((ts - t_min) / (t_max - t_min)) * cw
                y = bot - (max(0, min(100, int(val))) / 100.0) * ch
                if idx == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        _plot("partner_pct", QColor(self._pal.log_tx), 1.6)
        _plot("agent_pct", self._accent, 2.2)
        p.end()


class MediaIconButton(QPushButton):
    """Crisp monochromatic QPainter media control icon button (prev / play / pause / next / chevron_right / refresh / shuffle)."""

    def __init__(self, kind: str, tooltip: str = "", size: int = 28, bordered: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._bordered = bool(bordered)
        self._active_ind = False
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor("#F4F4F5")
        self._ink_override: QColor | None = None
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("TitleIconBtn")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        if tooltip:
            self.setToolTip(tooltip)

    def set_kind(self, kind: str) -> None:
        if self._kind != kind:
            self._kind = kind
            self.update()

    def set_active_indicator(self, active: bool) -> None:
        active = bool(active)
        if self._active_ind != active:
            self._active_ind = active
            self.update()

    def set_palette_and_accent(self, pal: ThemePalette, accent_hex: str, ink_override: QColor | None = None) -> None:
        self._pal = pal
        self._accent = QColor(effective_accent(accent_hex, pal))
        self._ink_override = ink_override
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._bordered:
            if self.isEnabled() and self.underMouse():
                p.setBrush(QColor(self._pal.bg_elevated))
            else:
                bg = QColor(self._pal.bg_elevated)
                bg.setAlpha(120 if self.isEnabled() else 55)
                p.setBrush(bg)
            bd = QColor(self._pal.text_secondary if self.isEnabled() else self._pal.disabled_fg)
            bd.setAlpha(90 if self.isEnabled() else 45)
            p.setPen(QPen(bd, 1.0))
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 6.5, 6.5)
        elif self.isEnabled() and self.underMouse():
            hover_bg = QColor(255, 255, 255, 36) if self._ink_override else QColor(self._pal.bg_elevated)
            p.setBrush(hover_bg)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 7.0, 7.0)

        if self._active_ind and self.isEnabled():
            fg = QColor(STATUS_CONNECTED if self._accent.name().upper() in ("#F4F4F5", "#18181B") else self._accent)
        elif self.isEnabled():
            fg = QColor(self._ink_override or self._pal.text_primary)
        else:
            fg = QColor(self._pal.disabled_fg)
        p.setPen(QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(fg)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self._kind == "play":
            tri = QPainterPath()
            tri.moveTo(cx - 3.6, cy - 5.2)
            tri.lineTo(cx + 5.2, cy)
            tri.lineTo(cx - 3.6, cy + 5.2)
            tri.closeSubpath()
            p.drawPath(tri)
        elif self._kind == "pause":
            p.drawRoundedRect(QRectF(cx - 4.4, cy - 5.0, 3.0, 10.0), 0.8, 0.8)
            p.drawRoundedRect(QRectF(cx + 1.4, cy - 5.0, 3.0, 10.0), 0.8, 0.8)
        elif self._kind == "prev":
            p.drawRect(QRectF(cx - 5.4, cy - 4.6, 1.6, 9.2))
            tri = QPainterPath()
            tri.moveTo(cx + 4.8, cy - 4.8)
            tri.lineTo(cx - 2.2, cy)
            tri.lineTo(cx + 4.8, cy + 4.8)
            tri.closeSubpath()
            p.drawPath(tri)
        elif self._kind == "next":
            p.drawRect(QRectF(cx + 3.8, cy - 4.6, 1.6, 9.2))
            tri = QPainterPath()
            tri.moveTo(cx - 4.8, cy - 4.8)
            tri.lineTo(cx + 2.2, cy)
            tri.lineTo(cx - 4.8, cy + 4.8)
            tri.closeSubpath()
            p.drawPath(tri)
        elif self._kind == "chevron_right":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(fg, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            chev = QPainterPath()
            chev.moveTo(cx - 2.1, cy - 4.2)
            chev.lineTo(cx + 2.5, cy)
            chev.lineTo(cx - 2.1, cy + 4.2)
            p.drawPath(chev)
        elif self._kind == "refresh":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(fg, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            r = min(self.width(), self.height()) * 0.27
            p.drawArc(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), 35 * 16, 290 * 16)
            ax, ay = cx + r * 0.82, cy - r * 0.56
            p.setBrush(fg)
            p.setPen(Qt.PenStyle.NoPen)
            arrow = QPainterPath()
            arrow.moveTo(ax + 1.4, ay - 3.6)
            arrow.lineTo(ax + 2.4, ay + 1.8)
            arrow.lineTo(ax - 2.8, ay + 0.6)
            arrow.closeSubpath()
            p.drawPath(arrow)
        elif self._kind == "shuffle":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            # Crossing paths
            p1 = QPainterPath()
            p1.moveTo(cx - 5.8, cy - 3.2)
            p1.lineTo(cx - 2.2, cy - 3.2)
            p1.lineTo(cx + 2.2, cy + 3.2)
            p1.lineTo(cx + 5.2, cy + 3.2)
            p.drawPath(p1)
            p2 = QPainterPath()
            p2.moveTo(cx - 5.8, cy + 3.2)
            p2.lineTo(cx - 2.2, cy + 3.2)
            p2.lineTo(cx + 2.2, cy - 3.2)
            p2.lineTo(cx + 5.2, cy - 3.2)
            p.drawPath(p2)
            # Arrowheads on right ends
            for ay in (cy - 3.2, cy + 3.2):
                arr = QPainterPath()
                arr.moveTo(cx + 3.6, ay - 2.0)
                arr.lineTo(cx + 5.8, ay)
                arr.lineTo(cx + 3.6, ay + 2.0)
                p.drawPath(arr)
            if self._active_ind and self.isEnabled():
                p.setBrush(fg)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(cx, self.height() - 3.0), 1.6, 1.6)
        p.end()


class PlayPillButton(QPushButton):
    """Android Spotify-notification style rounded-rectangle Play/Pause pill button."""

    def __init__(self, tooltip: str = "Play / Pause", width: int = 40, height: int = 34, parent=None) -> None:
        super().__init__(parent)
        self._kind = "play"
        self._pal: ThemePalette = DARK_PALETTE
        self._pill_bg = QColor("#E2E8F0")
        self._glyph_col = QColor("#0B0B0D")
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)

    def set_kind(self, kind: str) -> None:
        if self._kind != kind:
            self._kind = kind
            self.update()

    def set_palette_and_tint(self, pal: ThemePalette, pill_color: QColor | None = None) -> None:
        self._pal = pal
        self._pill_bg = QColor(pill_color) if (pill_color is not None and pill_color.isValid()) else QColor("#E2E8F0")
        self._glyph_col = QColor("#0B0B0D")
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(self._pill_bg)
        if not self.isEnabled():
            bg.setAlpha(90)
        elif self.underMouse():
            bg = bg.lighter(108)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 11.0, 11.0)

        fg = QColor(self._glyph_col)
        if not self.isEnabled():
            fg.setAlpha(130)
        p.setBrush(fg)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self._kind == "pause":
            p.drawRoundedRect(QRectF(cx - 4.6, cy - 5.6, 3.2, 11.2), 1.0, 1.0)
            p.drawRoundedRect(QRectF(cx + 1.4, cy - 5.6, 3.2, 11.2), 1.0, 1.0)
        else:
            tri = QPainterPath()
            tri.moveTo(cx - 3.8, cy - 5.8)
            tri.lineTo(cx + 5.6, cy)
            tri.lineTo(cx - 3.8, cy + 5.8)
            tri.closeSubpath()
            p.drawPath(tri)
        p.end()


class SpotifyMediaBackgroundCard(QFrame):
    """Unblurred center-cropped full-bleed album cover card with scrim gradient (cached per track)."""

    def __init__(self, card_w: int = 328, card_h: int = 128, radius: float = 14.0, parent=None) -> None:
        super().__init__(parent)
        self._card_w = card_w
        self._card_h = card_h
        self._radius = radius
        self._pal: ThemePalette = DARK_PALETTE
        self._bg_cover: QPixmap = QPixmap()
        self._border_col = QColor(255, 255, 255, 36)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._border_col = QColor(self._pal.border_subtle)
        self.update()

    def set_background_cover(self, raw_pm: QPixmap) -> None:
        if raw_pm.isNull():
            self._bg_cover = QPixmap()
        else:
            w, h = max(120, self._card_w), max(80, self._card_h)
            scaled = raw_pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            x = max(0, (scaled.width() - w) // 2)
            y = max(0, (scaled.height() - h) // 2)
            self._bg_cover = scaled.copy(x, y, w, h)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        p.save()
        p.setClipPath(path)

        if not self._bg_cover.isNull():
            p.drawPixmap(rect, self._bg_cover, QRectF(self._bg_cover.rect()))
            scrim = QLinearGradient(0.0, 0.0, 0.0, float(self.height()))
            scrim.setColorAt(0.0, QColor(10, 10, 14, 122))   # ~48% scrim top
            scrim.setColorAt(0.55, QColor(10, 10, 14, 148))  # ~58% scrim mid
            scrim.setColorAt(1.0, QColor(8, 8, 12, 178))     # ~70% scrim bottom for controls
            p.fillRect(rect, scrim)
        else:
            fallback = QLinearGradient(0.0, 0.0, float(self.width()), float(self.height()))
            fallback.setColorAt(0.0, QColor("#1D1E24"))
            fallback.setColorAt(1.0, QColor("#121318"))
            p.fillRect(rect, fallback)

        p.restore()
        p.setPen(QPen(self._border_col, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()
