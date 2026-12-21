"""Interactive Spotify-style 6-band graphic equalizer canvas with smooth spline curve."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QSizePolicy, QWidget

from app.core.eq_presets import EQ_BAND_FREQS, EQ_BAND_LABELS, EQ_MAX_DB, EQ_MIN_DB, clamp_db, sanitize_bands
from app.ui.theme import DARK_PALETTE, ThemePalette, effective_accent

NUM_BANDS = len(EQ_BAND_FREQS)


class GraphicEQWidget(QWidget):
    """Custom-painted 6-band Spotify-style vertical fader console with smooth spline curve."""

    band_changed = pyqtSignal(int, float)   # (band_index, db_value) while dragging
    bands_committed = pyqtSignal(list)      # full list[float] after mouse release

    def __init__(self, accent_hex: str = "#F4F4F5", parent=None) -> None:
        super().__init__(parent)
        self._pal: ThemePalette = DARK_PALETTE
        self._accent = QColor(accent_hex)
        self._enabled = True
        self._targets: list[float] = [0.0] * NUM_BANDS
        self._display: list[float] = [0.0] * NUM_BANDS
        self._active_band: int = -1
        self._hover_band: int = -1

        self.setMouseTracking(True)
        self.setMinimumHeight(230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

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

    def set_enabled_visual(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.update()

    def get_bands(self) -> list[float]:
        return [round(v, 1) for v in self._targets]

    def set_bands(self, bands: list[float], animate: bool = True) -> None:
        clean = sanitize_bands(bands)
        self._targets = clean
        if not animate:
            self._display = list(self._targets)
            self._anim.stop()
        elif not self._anim.isActive():
            self._anim.start()
        self.update()

    def _tick(self) -> None:
        moving = False
        for i in range(NUM_BANDS):
            diff = self._targets[i] - self._display[i]
            if abs(diff) < 0.05:
                self._display[i] = self._targets[i]
            else:
                self._display[i] += diff * 0.28
                moving = True
        if not moving:
            self._anim.stop()
        self.update()

    # --- Geometry helpers ---

    def _plot_rect(self) -> QRectF:
        return QRectF(56.0, 30.0, max(180.0, self.width() - 92.0), max(110.0, self.height() - 78.0))

    def _band_x(self, idx: int, plot: QRectF) -> float:
        step = plot.width() / max(1, NUM_BANDS - 1)
        return plot.left() + idx * step

    def _db_to_y(self, db: float, plot: QRectF) -> float:
        frac = (EQ_MAX_DB - db) / (EQ_MAX_DB - EQ_MIN_DB)
        return plot.top() + frac * plot.height()

    def _y_to_db(self, y: float, plot: QRectF) -> float:
        frac = (y - plot.top()) / max(1.0, plot.height())
        db = EQ_MAX_DB - frac * (EQ_MAX_DB - EQ_MIN_DB)
        if abs(db) < 0.35:
            db = 0.0
        return clamp_db(db)

    def _nearest_band(self, x: float, plot: QRectF) -> int:
        best_i = 0
        best_d = 1e9
        for i in range(NUM_BANDS):
            d = abs(x - self._band_x(i, plot))
            if d < best_d:
                best_d = d
                best_i = i
        return best_i

    # --- Mouse & wheel interaction (scroll-safe inside QScrollArea) ---

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            plot = self._plot_rect()
            idx = self._nearest_band(event.position().x(), plot)
            self._active_band = idx
            val = self._y_to_db(event.position().y(), plot)
            self._targets[idx] = val
            self._display[idx] = val
            self.band_changed.emit(idx, val)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        plot = self._plot_rect()
        if self._active_band >= 0:
            val = self._y_to_db(event.position().y(), plot)
            self._targets[self._active_band] = val
            self._display[self._active_band] = val
            self.band_changed.emit(self._active_band, val)
            self.update()
            event.accept()
            return
        hover = self._nearest_band(event.position().x(), plot) if plot.adjusted(-26, -16, 26, 28).contains(event.position()) else -1
        if hover != self._hover_band:
            self._hover_band = hover
            self.setCursor(Qt.CursorShape.PointingHandCursor if hover >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._active_band >= 0:
            self._active_band = -1
            self.bands_committed.emit(self.get_bands())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        """Double-clicking a band resets just that band cleanly to 0.0 dB."""
        if event.button() == Qt.MouseButton.LeftButton:
            plot = self._plot_rect()
            idx = self._nearest_band(event.position().x(), plot)
            self._targets[idx] = 0.0
            self._display[idx] = 0.0
            self.band_changed.emit(idx, 0.0)
            self.bands_committed.emit(self.get_bands())
            self.update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:
        # Scroll-safe: let the parent QScrollArea scroll without accidentally nudging EQ bands
        event.ignore()

    def leaveEvent(self, event) -> None:
        self._hover_band = -1
        self.update()
        super().leaveEvent(event)

    # --- Spline builder (Catmull-Rom -> cubic Bezier) ---

    @staticmethod
    def _build_spline(pts: list[QPointF]) -> QPainterPath:
        path = QPainterPath(pts[0])
        n = len(pts)
        for i in range(n - 1):
            p0 = pts[i - 1] if i > 0 else pts[i]
            p1 = pts[i]
            p2 = pts[i + 1]
            p3 = pts[i + 2] if i + 2 < n else p2
            c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6.0, p1.y() + (p2.y() - p0.y()) / 6.0)
            c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6.0, p2.y() - (p3.y() - p1.y()) / 6.0)
            path.cubicTo(c1, c2, p2)
        return path

    # --- Painting ---

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        plot = self._plot_rect()
        zero_y = self._db_to_y(0.0, plot)
        accent = QColor(self._accent if self._enabled else self._pal.disabled_fg)

        # Horizontal dB grid + scale labels
        scale_font = QFont("Segoe UI Variable Text", -1, QFont.Weight.Normal)
        scale_font.setPixelSize(10)
        p.setFont(scale_font)
        for db in (12, 6, 0, -6, -12):
            y = self._db_to_y(float(db), plot)
            if db == 0:
                p.setPen(QPen(QColor(self._pal.zero_line), 1.3))
            else:
                p.setPen(QPen(QColor(self._pal.grid_line), 1.0, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(plot.left() - 8, y), QPointF(plot.right() + 8, y))
            lbl = f"{db:+d} dB" if db != 0 else "0 dB"
            p.setPen(QColor(self._pal.text_secondary if db == 0 else self._pal.text_muted))
            p.drawText(QRectF(0, y - 9, 44, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)

        pts = [QPointF(self._band_x(i, plot), self._db_to_y(self._display[i], plot)) for i in range(NUM_BANDS)]
        curve = self._build_spline(pts)

        # Translucent area fill between curve and 0 dB line
        fill_path = QPainterPath(curve)
        fill_path.lineTo(QPointF(pts[-1].x(), zero_y))
        fill_path.lineTo(QPointF(pts[0].x(), zero_y))
        fill_path.closeSubpath()

        fill_grad = QLinearGradient(0, plot.top(), 0, plot.bottom())
        top_c = QColor(accent)
        top_c.setAlpha(62 if self._enabled else 22)
        mid_c = QColor(accent)
        mid_c.setAlpha(16 if self._enabled else 8)
        bot_c = QColor(accent)
        bot_c.setAlpha(42 if self._enabled else 16)
        fill_grad.setColorAt(0.0, top_c)
        fill_grad.setColorAt(0.5, mid_c)
        fill_grad.setColorAt(1.0, bot_c)
        p.fillPath(fill_path, fill_grad)

        # Vertical fader tracks & active segments
        for i, pt in enumerate(pts):
            is_hi = i in (self._active_band, self._hover_band)
            p.setPen(QPen(QColor(self._pal.track_bg if not is_hi else self._pal.border_strong), 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(pt.x(), plot.top()), QPointF(pt.x(), plot.bottom()))

            active_col = QColor(accent)
            active_col.setAlpha(215 if self._enabled else 110)
            p.setPen(QPen(active_col, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(pt.x(), zero_y), pt)

        # Smooth response curve stroke
        glow_col = QColor(accent)
        glow_col.setAlpha(48 if self._enabled else 18)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(glow_col, 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(curve)

        line_col = QColor(accent)
        line_col.setAlpha(235 if self._enabled else 125)
        p.setPen(QPen(line_col, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(curve)

        # Handles + per-band dB readouts + frequency labels
        val_font = QFont("Segoe UI Variable Text", -1, QFont.Weight.DemiBold)
        val_font.setPixelSize(11)
        freq_font = QFont("Segoe UI Variable Text", -1, QFont.Weight.DemiBold)
        freq_font.setPixelSize(12)

        for i, pt in enumerate(pts):
            is_active = i == self._active_band
            is_hover = i == self._hover_band
            r = 10.0 if is_active else (8.8 if is_hover else 7.6)

            if is_active or is_hover:
                halo = QColor(accent)
                halo.setAlpha(55)
                p.setBrush(halo)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(pt, r + 5.5, r + 5.5)

            p.setBrush(QColor(self._pal.bg_card if self._pal.is_light else "#F4F4F5"))
            p.setPen(QPen(accent, 2.4))
            p.drawEllipse(pt, r, r)

            db_val = self._display[i]
            db_txt = f"{db_val:+.1f}" if abs(db_val) >= 0.05 else "0.0"
            p.setFont(val_font)
            p.setPen(QColor(self._pal.text_primary if (is_active or is_hover or abs(db_val) >= 0.1) else self._pal.text_muted))
            p.drawText(QRectF(pt.x() - 28, 4, 56, 18), Qt.AlignmentFlag.AlignCenter, db_txt)

            p.setFont(freq_font)
            p.setPen(QColor(self._pal.text_primary if (is_active or is_hover) else self._pal.text_secondary))
            p.drawText(QRectF(pt.x() - 32, self.height() - 30, 64, 22), Qt.AlignmentFlag.AlignCenter, EQ_BAND_LABELS[i])

        p.end()
