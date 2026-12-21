"""Decoupled Apple-style Dynamic Island / Notch overlay + matching NotchContextMenu."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import replace
import queue
import random
import sys
import threading
import time

from PIL import Image, ImageFilter
from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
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
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.app_icons import friendly_app_name, resolve_app_icon_pixmap
from app.core.audio_control import SystemAudioSnapshot
from app.core.image_assets import load_device_pixmap
from app.core.media_session import MediaSessionSnapshot
from app.ui.theme import DARK_PALETTE, STATUS_CONNECTED, ThemePalette
from app.ui.widgets import (
    CircularBatteryRing,
    DynamicBatteryIcon,
    MediaIconButton,
    ModernSlider,
    PlayPillButton,
    SpotifyMediaBackgroundCard,
    VolumeRocker,
)

_FROST_GRAIN_TILE: QPixmap | None = None
_WALLPAPER_CACHE: tuple[str, int, int, Image.Image] | None = None


def _get_frost_grain_tile() -> QPixmap:
    """Generate and cache a subtle ~2.5% neutral micro-frost grain tile once (zero per-frame CPU)."""
    global _FROST_GRAIN_TILE
    if _FROST_GRAIN_TILE is not None and not _FROST_GRAIN_TILE.isNull():
        return _FROST_GRAIN_TILE
    size = 64
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    rng = random.Random(42)
    for y in range(size):
        for x in range(size):
            v = rng.randint(215, 255)
            a = rng.randint(3, 8)
            img.setPixelColor(x, y, QColor(v, v, v, a))
    _FROST_GRAIN_TILE = QPixmap.fromImage(img)
    return _FROST_GRAIN_TILE


def _get_wallpaper_base(scr_w: int, scr_h: int) -> Image.Image:
    """Load and cache the primary desktop wallpaper scaled to physical screen dimensions."""
    global _WALLPAPER_CACHE
    wp_path = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as k:
                val, _ = winreg.QueryValueEx(k, "WallPaper")
                wp_path = str(val or "").strip()
        except Exception:
            wp_path = ""

    if (
        _WALLPAPER_CACHE is not None
        and _WALLPAPER_CACHE[0] == wp_path
        and _WALLPAPER_CACHE[1] == scr_w
        and _WALLPAPER_CACHE[2] == scr_h
    ):
        return _WALLPAPER_CACHE[3]

    base: Image.Image | None = None
    if wp_path:
        try:
            with Image.open(wp_path) as im:
                rgb = im.convert("RGB")
                base = rgb.resize((max(1, scr_w), max(1, scr_h)), Image.Resampling.BILINEAR)
        except Exception:
            base = None
    if base is None:
        bg_rgb = (24, 26, 32)
        if sys.platform == "win32":
            try:
                c = int(ctypes.windll.user32.GetSysColor(1))
                bg_rgb = (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF)
            except Exception:
                pass
        base = Image.new("RGB", (max(1, scr_w), max(1, scr_h)), bg_rgb)

    _WALLPAPER_CACHE = (wp_path, scr_w, scr_h, base)
    return base


def _capture_behind_rect_blurred_qimage(
    own_hwnd: int,
    exclude_hwnds: tuple[int, ...],
    phys_rect: tuple[int, int, int, int],
    blur_radius: float,
) -> QImage | None:
    """Capture desktop + live behind-window content strictly below own_hwnd off the UI thread."""
    if sys.platform != "win32":
        return None
    nx, ny, nw, nh = phys_rect
    if nw <= 4 or nh <= 4:
        return None
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        dwmapi = ctypes.windll.dwmapi

        scr_w = int(user32.GetSystemMetrics(0)) or 1920
        scr_h = int(user32.GetSystemMetrics(1)) or 1080
        wp = _get_wallpaper_base(scr_w, scr_h)
        cx0 = max(0, min(scr_w - 1, nx))
        cy0 = max(0, min(scr_h - 1, ny))
        cx1 = max(cx0 + 1, min(scr_w, nx + nw))
        cy1 = max(cy0 + 1, min(scr_h, ny + nh))
        canvas = Image.new("RGBA", (nw, nh), (24, 26, 32, 255))
        wp_crop = wp.crop((cx0, cy0, cx1, cy1)).convert("RGBA")
        canvas.paste(wp_crop, (cx0 - nx, cy0 - ny))

        GW_HWNDNEXT = 2
        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        DWMWA_CLOAKED = 14
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        skip_set = {own_hwnd, *(h for h in exclude_hwnds if h)}

        hits: list[tuple[int, wt.RECT, wt.RECT]] = []
        cur = user32.GetWindow(wt.HWND(own_hwnd), GW_HWNDNEXT) if own_hwnd else user32.GetTopWindow(None)
        steps = 0
        while cur and steps < 140 and len(hits) < 6:
            steps += 1
            hwnd_val = int(cur)
            cur = user32.GetWindow(wt.HWND(hwnd_val), GW_HWNDNEXT)
            if hwnd_val in skip_set:
                continue
            if not user32.IsWindowVisible(wt.HWND(hwnd_val)) or user32.IsIconic(wt.HWND(hwnd_val)):
                continue
            cloaked = ctypes.c_int(0)
            dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd_val), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if cloaked.value != 0:
                continue
            ex_style = int(user32.GetWindowLongW(wt.HWND(hwnd_val), GWL_EXSTYLE))
            if ex_style & WS_EX_TRANSPARENT:
                continue
            win_rc = wt.RECT()
            if not user32.GetWindowRect(wt.HWND(hwnd_val), ctypes.byref(win_rc)):
                continue
            ext_rc = wt.RECT()
            hr_ext = dwmapi.DwmGetWindowAttribute(
                wt.HWND(hwnd_val), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(ext_rc), ctypes.sizeof(ext_rc)
            )
            vis_rc = ext_rc if hr_ext == 0 else win_rc
            ix0 = max(nx, vis_rc.left)
            iy0 = max(ny, vis_rc.top)
            ix1 = min(nx + nw, vis_rc.right)
            iy1 = min(ny + nh, vis_rc.bottom)
            if ix1 <= ix0 + 2 or iy1 <= iy0 + 2:
                continue
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(wt.HWND(hwnd_val), cls_buf, 64)
            if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
                continue
            hits.append((hwnd_val, win_rc, vis_rc))

        if hits:
            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", wt.DWORD),
                    ("biWidth", wt.LONG),
                    ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD),
                ]

            hdc_scr = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(hdc_scr)
            try:
                for hwnd_val, win_rc, vis_rc in reversed(hits):
                    ww = max(1, win_rc.right - win_rc.left)
                    wh = max(1, win_rc.bottom - win_rc.top)
                    cap_w = max(nw, min(ww, (nx + nw) - win_rc.left + 4))
                    cap_h = max(nh, min(wh, (ny + nh) - win_rc.top + 4))
                    cap_w = min(cap_w, 2560)
                    cap_h = min(cap_h, 720)

                    hb = gdi32.CreateCompatibleBitmap(hdc_scr, cap_w, cap_h)
                    if not hb:
                        continue
                    old_bmp = gdi32.SelectObject(mem_dc, hb)
                    try:
                        gdi32.PatBlt(mem_dc, 0, 0, cap_w, cap_h, 0x00000042)
                        ok = user32.PrintWindow(wt.HWND(hwnd_val), mem_dc, 2)
                        if not ok:
                            continue
                        bmi = BITMAPINFOHEADER()
                        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                        bmi.biWidth = cap_w
                        bmi.biHeight = -cap_h
                        bmi.biPlanes = 1
                        bmi.biBitCount = 32
                        bmi.biCompression = 0
                        buf = (ctypes.c_ubyte * (cap_w * cap_h * 4))()
                        rows = gdi32.GetDIBits(mem_dc, hb, 0, cap_h, ctypes.byref(buf), ctypes.byref(bmi), 0)
                        if rows <= 0:
                            continue
                        win_img = Image.frombytes("RGBA", (cap_w, cap_h), bytes(buf), "raw", "BGRA")
                    finally:
                        gdi32.SelectObject(mem_dc, old_bmp)
                        gdi32.DeleteObject(hb)

                    vx0 = max(nx, vis_rc.left)
                    vy0 = max(ny, vis_rc.top)
                    vx1 = min(nx + nw, vis_rc.right)
                    vy1 = min(ny + nh, vis_rc.bottom)
                    bx0 = vx0 - win_rc.left
                    by0 = vy0 - win_rc.top
                    bx1 = min(cap_w, vx1 - win_rc.left)
                    by1 = min(cap_h, vy1 - win_rc.top)
                    if bx1 > bx0 and by1 > by0 and bx0 >= 0 and by0 >= 0:
                        sub = win_img.crop((bx0, by0, bx1, by1))
                        ext = sub.getextrema()
                        if ext[3][1] == 0:
                            if max(ext[0][1], ext[1][1], ext[2][1]) == 0:
                                continue
                            r_c, g_c, b_c, _ = sub.split()
                            sub = Image.merge("RGBA", (r_c, g_c, b_c, Image.new("L", sub.size, 255)))
                        canvas.alpha_composite(sub, (vx0 - nx, vy0 - ny))
            finally:
                gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(None, hdc_scr)

        dw = max(16, nw // 3)
        dh = max(12, nh // 3)
        small = canvas.convert("RGB").resize((dw, dh), Image.Resampling.BILINEAR)
        blurred = small.filter(ImageFilter.GaussianBlur(radius=max(1.0, float(blur_radius))))
        raw = blurred.convert("RGBA").tobytes("raw", "RGBA")
        return QImage(raw, blurred.width, blurred.height, blurred.width * 4, QImage.Format.Format_RGBA8888).copy()
    except Exception:
        return None


class _BehindCaptureWorker(QObject):
    """Single reusable background worker thread performing off-UI PrintWindow + Pillow blur."""

    frame_ready = pyqtSignal(int, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._req_queue: queue.Queue[tuple[int, int, tuple[int, ...], tuple[int, int, int, int], float] | None] = queue.Queue()
        self._running = True
        self._latest_seq = 0
        self._thread = threading.Thread(target=self._loop, name="LucidNotchBlur", daemon=True)
        self._thread.start()

    def request_capture(
        self,
        own_hwnd: int,
        exclude_hwnds: tuple[int, ...],
        phys_rect: tuple[int, int, int, int],
        blur_radius: float,
    ) -> int:
        self._latest_seq += 1
        seq = self._latest_seq
        while not self._req_queue.empty():
            try:
                self._req_queue.get_nowait()
            except queue.Empty:
                break
        self._req_queue.put((seq, own_hwnd, exclude_hwnds, phys_rect, blur_radius))
        return seq

    def stop(self) -> None:
        self._running = False
        self._req_queue.put(None)
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _loop(self) -> None:
        while self._running:
            try:
                item = self._req_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None or not self._running:
                break
            seq, own_hwnd, excl, phys_rect, rad = item
            if seq != self._latest_seq:
                continue
            qimg = _capture_behind_rect_blurred_qimage(own_hwnd, excl, phys_rect, rad)
            if qimg is not None and not qimg.isNull() and seq == self._latest_seq and self._running:
                try:
                    self.frame_ready.emit(seq, qimg)
                except RuntimeError:
                    break


def _paint_notch_backdrop(
    painter: QPainter,
    rect_full: QRect,
    path: QPainterPath,
    radius: float,
    style: str,
    solid_bg: str,
    tint_bg: str,
    opacity_pct: int,
    glass_frost_pct: int,
    subtle_border: bool,
    fg_color: QColor,
    blurred_bg: QPixmap | None,
) -> None:
    """Shared QPainterPath-clipped backdrop renderer used identically by Notch & NotchContextMenu."""
    rect = QRectF(0.5, 0.5, max(1.0, rect_full.width() - 1.0), max(1.0, rect_full.height() - 1.0))
    if style == "solid":
        painter.fillPath(path, QColor(solid_bg))
        if subtle_border:
            painter.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
            painter.drawPath(path)
    elif style == "transparent":
        painter.fillPath(path, QColor(0, 0, 0, 0))
        if subtle_border:
            bd = QColor(fg_color)
            bd.setAlpha(44)
            painter.setPen(QPen(bd, 1.0))
            painter.drawPath(path)
    elif style == "translucent":
        painter.save()
        painter.setClipPath(path)
        if blurred_bg is not None and not blurred_bg.isNull():
            painter.drawPixmap(rect_full, blurred_bg)
        # Keep volume bar backdrop free of coarse behind-window artifacts
        painter.fillPath(path, QColor(246, 247, 250, 38))
        painter.restore()
        if subtle_border:
            painter.setPen(QPen(QColor(255, 255, 255, 76), 1.0))
            painter.drawPath(path)
    elif style == "tint":
        col = QColor(tint_bg)
        col.setAlpha(int(round(255 * (opacity_pct / 100.0))))
        painter.fillPath(path, col)
        if subtle_border:
            painter.setPen(QPen(QColor(255, 255, 255, 52), 1.0))
            painter.drawPath(path)
    else:
        f = max(0.2, min(1.0, glass_frost_pct / 100.0))
        painter.save()
        painter.setClipPath(path)
        if blurred_bg is not None and not blurred_bg.isNull():
            painter.drawPixmap(rect_full, blurred_bg)
        painter.fillPath(path, QColor(244, 247, 252, int(round(14 + 26 * f))))

        sheen = QLinearGradient(0.0, 0.0, rect_full.width() * 0.65, float(rect_full.height()))
        sheen.setColorAt(0.0, QColor(255, 255, 255, int(round(32 + 24 * f))))
        sheen.setColorAt(0.42, QColor(255, 255, 255, int(round(8 + 6 * f))))
        sheen.setColorAt(0.80, QColor(255, 255, 255, int(round(5 + 5 * f))))
        sheen.setColorAt(1.0, QColor(255, 255, 255, int(round(15 + 10 * f))))
        painter.fillPath(path, sheen)
        painter.drawTiledPixmap(rect_full, _get_frost_grain_tile())

        inner_rect = rect.adjusted(1.0, 1.0, -1.0, -1.0)
        inner_rad = max(1.0, radius - 1.0)
        inner_path = QPainterPath()
        inner_path.addRoundedRect(inner_rect, inner_rad, inner_rad)
        rim_grad = QLinearGradient(0.0, 0.0, float(rect_full.width()), float(rect_full.height()))
        rim_grad.setColorAt(0.0, QColor(255, 255, 255, int(round(72 + 26 * f))))
        rim_grad.setColorAt(0.55, QColor(255, 255, 255, int(round(30 + 12 * f))))
        rim_grad.setColorAt(1.0, QColor(255, 255, 255, int(round(18 + 10 * f))))
        painter.setPen(QPen(rim_grad, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(inner_path)
        painter.restore()

        outer_alpha = int(round(78 + 20 * f)) if subtle_border else 42
        painter.setPen(QPen(QColor(255, 255, 255, outer_alpha), 0.85))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class _NotchMenuRow(QPushButton):
    """Custom row button inside NotchContextMenu with hover highlight and vector checkmark."""

    def __init__(self, text: str, fg: QColor, hover_bg: QColor, checkable: bool = False, checked: bool = False, parent=None) -> None:
        super().__init__(text, parent)
        self._fg = fg
        self._hover_bg = hover_bg
        self._checkable = checkable
        self._is_checked = checked
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setMouseTracking(True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._hover_bg)
            p.drawRoundedRect(QRectF(2.0, 1.0, self.width() - 4.0, self.height() - 2.0), 8.0, 8.0)

        text_x = 26
        if self._checkable and self._is_checked:
            p.setPen(QPen(self._fg, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            cy = self.height() / 2.0
            chk = QPainterPath()
            chk.moveTo(10.0, cy + 0.5)
            chk.lineTo(13.5, cy + 4.0)
            chk.lineTo(20.0, cy - 3.5)
            p.drawPath(chk)

        f = p.font()
        f.setPointSize(9)
        f.setWeight(500)
        p.setFont(f)
        p.setPen(self._fg)
        p.drawText(QRect(text_x, 0, self.width() - text_x - 10, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text())
        p.end()


class NotchContextMenu(QWidget):
    """Custom rounded frameless popup menu matching all 5 Notch backdrop styles cleanly."""

    closed_signal = pyqtSignal()

    def __init__(
        self,
        backdrop_style: str,
        solid_bg: str,
        tint_bg: str,
        opacity_pct: int,
        glass_frost_pct: int,
        subtle_border: bool,
        fg_color: QColor,
        sub_color: QColor,
        locked: bool,
        on_hide_hour,
        on_toggle_lock,
        on_open_app,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._backdrop_style = backdrop_style
        self._solid_bg = solid_bg
        self._tint_bg = tint_bg
        self._opacity_pct = opacity_pct
        self._glass_frost_pct = glass_frost_pct
        self._subtle_border = subtle_border
        self._fg = fg_color
        self._sub = sub_color
        self._blurred_bg: QPixmap | None = None

        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

        is_dark_ink = (0.299 * fg_color.redF() + 0.587 * fg_color.greenF() + 0.114 * fg_color.blueF()) < 0.5
        hover_bg = QColor(24, 24, 27, 26) if is_dark_ink else QColor(255, 255, 255, 34)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(7, 7, 7, 7)
        lay.setSpacing(2)

        self.btn_hide = _NotchMenuRow("Hide for 1 hour", fg_color, hover_bg)
        self.btn_hide.clicked.connect(lambda: (self.close(), on_hide_hour()))
        lay.addWidget(self.btn_hide)

        self.btn_lock = _NotchMenuRow("Lock on top", fg_color, hover_bg, checkable=True, checked=locked)
        self.btn_lock.clicked.connect(lambda: (on_toggle_lock(not locked), self.close()))
        lay.addWidget(self.btn_lock)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep_col = QColor(fg_color)
        sep.setStyleSheet(f"background-color: rgba({sep_col.red()},{sep_col.green()},{sep_col.blue()},40);")
        lay.addWidget(sep)

        self.btn_open = _NotchMenuRow("Open Nirvana Lucid Control", fg_color, hover_bg)
        self.btn_open.clicked.connect(lambda: (self.close(), on_open_app()))
        lay.addWidget(self.btn_open)

        self.setFixedWidth(220)
        self.adjustSize()

    def set_blurred_background(self, pm: QPixmap | None) -> None:
        self._blurred_bg = pm
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        rect = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        rad = 14.0
        path = QPainterPath()
        path.addRoundedRect(rect, rad, rad)
        _paint_notch_backdrop(
            p,
            self.rect(),
            path,
            rad,
            self._backdrop_style,
            self._solid_bg,
            self._tint_bg,
            self._opacity_pct,
            self._glass_frost_pct,
            self._subtle_border,
            self._fg,
            self._blurred_bg,
        )
        p.end()

    def closeEvent(self, event) -> None:
        self.closed_signal.emit()
        super().closeEvent(event)


class DynamicIslandOverlay(QWidget):
    """Top-center non-activating Notch/Island (<1ms open) decoupled from main app theme."""

    prev_clicked = pyqtSignal()
    play_pause_clicked = pyqtSignal()
    next_clicked = pyqtSignal()
    shuffle_clicked = pyqtSignal()
    next_session_clicked = pyqtSignal()
    seek_requested = pyqtSignal(float)
    volume_changed = pyqtSignal(int)
    mute_toggled = pyqtSignal()
    lock_toggled = pyqtSignal(bool)
    suppression_changed = pyqtSignal(bool)
    open_app_requested = pyqtSignal()

    COMPACT_W = 368
    COMPACT_H = 44
    MEDIA_EXPANDED_W = 436
    MEDIA_EXPANDED_H = 200
    BATT_EXPANDED_W = 436
    BATT_EXPANDED_H = 172

    def __init__(self, accent_hex: str = "#F4F4F5", parent=None) -> None:
        super().__init__(parent)
        self._app_pal: ThemePalette = DARK_PALETTE
        self._accent = accent_hex

        self._enabled = True
        self._auto_hide_idle = True
        self._backdrop_style = "glass"
        self._solid_bg = "#18181F"
        self._tint_bg = "#24242E"
        self._opacity_pct = 82
        self._glass_frost_pct = 70
        self._text_mode = "auto"
        self._subtle_border = True
        self._locked_on_top = False
        self._suppressed_until = 0.0

        self._blurred_bg_pm: QPixmap | None = None
        self._last_bg_capture_ts = 0.0
        self._capture_worker = _BehindCaptureWorker(self)
        self._capture_worker.frame_ready.connect(self._on_capture_frame_ready)
        self._active_menu: NotchContextMenu | None = None

        # Pre-cached state & fast diff keys (zero click-path pixmap scaling or stylesheet thrash)
        self._media = MediaSessionSnapshot(False, False, "", "")
        self._last_track_key: tuple | None = None
        self._last_cover_bytes = b""
        self._raw_cover_pm = QPixmap()
        self._last_app_icon_key: tuple[str, str, str] | None = None
        self._last_dot_key: tuple[bool, str] | None = None
        self._raw_header_title = "Nirvana Lucid"
        self._seeking = False

        self._mode_connected = False
        self._batt_left: int | None = None
        self._batt_left_chg = False
        self._batt_right: int | None = None
        self._batt_right_chg = False
        self._batt_case: int | None = None
        self._batt_case_chg = False
        self._case_is_live = False
        self._case_age = ""
        self._eta_text = "Collecting drain data..."

        self._media_expanded = False
        self._battery_open = False
        self._hovered = False
        self._menu_open = False
        self._popup_active = False
        self._transient_active = False
        self._transient_title = ""
        self._transient_sub = ""
        self._anim_group: QParallelAnimationGroup | None = None
        self._anim_mode = "none"
        self._anim_target = QRect()
        self._anim_seq = 0
        self._prev_mouse_down = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 7, 14, 9)
        root.setSpacing(7)

        # --- Top Row ---
        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        self.media_header_btn = QFrame()
        self.media_header_btn.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.media_header_btn.setAutoFillBackground(False)
        self.media_header_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.media_header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mh_lay = QHBoxLayout(self.media_header_btn)
        mh_lay.setContentsMargins(0, 0, 0, 0)
        mh_lay.setSpacing(7)

        self.mini_poster_lbl = QLabel()
        self.mini_poster_lbl.setFixedSize(20, 20)
        self.mini_poster_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mh_lay.addWidget(self.mini_poster_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.play_dot = QFrame()
        self.play_dot.setFixedSize(7, 7)
        mh_lay.addWidget(self.play_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title_lbl = QLabel("Nirvana Lucid")
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title_lbl.setMinimumWidth(40)
        self.title_lbl.installEventFilter(self)
        mh_lay.addWidget(self.title_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        top_row.addWidget(self.media_header_btn, 1)

        self.compact_controls_box = QWidget()
        self.compact_controls_box.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.compact_controls_box.setAutoFillBackground(False)
        self.compact_controls_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        cc_lay = QHBoxLayout(self.compact_controls_box)
        cc_lay.setContentsMargins(0, 0, 0, 0)
        cc_lay.setSpacing(2)

        self.compact_prev_btn = MediaIconButton("prev", "Previous track", size=24)
        self.compact_prev_btn.clicked.connect(self.prev_clicked.emit)
        cc_lay.addWidget(self.compact_prev_btn)

        self.compact_play_btn = MediaIconButton("play", "Play / Pause", size=26)
        self.compact_play_btn.clicked.connect(self.play_pause_clicked.emit)
        cc_lay.addWidget(self.compact_play_btn)

        self.compact_next_btn = MediaIconButton("next", "Next track", size=24)
        self.compact_next_btn.clicked.connect(self.next_clicked.emit)
        cc_lay.addWidget(self.compact_next_btn)
        top_row.addWidget(self.compact_controls_box, 0, Qt.AlignmentFlag.AlignVCenter)

        self.batt_btn = QPushButton()
        self.batt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batt_btn.setToolTip("Click for Left / Case / Right battery rings")
        self.batt_btn.setFixedSize(74, 26)
        bb_lay = QHBoxLayout(self.batt_btn)
        bb_lay.setContentsMargins(7, 2, 7, 2)
        bb_lay.setSpacing(5)
        self.primary_batt_icon = DynamicBatteryIcon(22, 12)
        bb_lay.addWidget(self.primary_batt_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.primary_batt_lbl = QLabel("\u2014")
        self.primary_batt_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bb_lay.addWidget(self.primary_batt_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        self.batt_btn.clicked.connect(self._on_battery_btn_clicked)
        self.batt_btn.setVisible(False)
        top_row.addWidget(self.batt_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.next_session_btn = MediaIconButton("chevron_right", tooltip="1 active media source", size=26, bordered=True)
        self.next_session_btn.clicked.connect(self.next_session_clicked.emit)
        self.next_session_btn.setVisible(False)
        top_row.addWidget(self.next_session_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addLayout(top_row)

        # --- Pre-built Expanded Media Panel (fixed target width avoids child relayout thrash mid-morph) ---
        self.media_panel = QWidget()
        self.media_panel.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.media_panel.setAutoFillBackground(False)
        self.media_panel.setFixedWidth(self.MEDIA_EXPANDED_W - 28)
        mp_lay = QVBoxLayout(self.media_panel)
        mp_lay.setContentsMargins(0, 0, 0, 0)
        mp_lay.setSpacing(6)

        # Unblurred Android Spotify-Notification Card (strictly bounded height so art cannot bleed onto volume row)
        self.media_card = SpotifyMediaBackgroundCard(card_w=self.MEDIA_EXPANDED_W - 28, card_h=106, radius=13.0)
        self.media_card.setFixedHeight(106)
        mc_lay = QVBoxLayout(self.media_card)
        mc_lay.setContentsMargins(12, 9, 12, 9)
        mc_lay.setSpacing(5)

        mc_mid = QHBoxLayout()
        mc_mid.setSpacing(10)
        mc_meta = QVBoxLayout()
        mc_meta.setSpacing(1)
        self.exp_source_lbl = QLabel("NOW PLAYING")
        self.exp_source_lbl.setStyleSheet("font-size: 9.5px; font-weight: 700; letter-spacing: 0.7px; color: rgba(255,255,255,215); background: transparent;")
        mc_meta.addWidget(self.exp_source_lbl)

        self.exp_title_lbl = QLabel("Nothing playing")
        self.exp_title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #FFFFFF; background: transparent;")
        mc_meta.addWidget(self.exp_title_lbl)

        self.exp_artist_lbl = QLabel("No active media session")
        self.exp_artist_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,195); background: transparent;")
        mc_meta.addWidget(self.exp_artist_lbl)
        mc_mid.addLayout(mc_meta, 1)

        self.play_btn = PlayPillButton("Play / Pause", width=40, height=34)
        self.play_btn.clicked.connect(self.play_pause_clicked.emit)
        mc_mid.addWidget(self.play_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        mc_lay.addLayout(mc_mid)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(5)
        self.prev_btn = MediaIconButton("prev", "Previous track", size=24)
        self.prev_btn.clicked.connect(self.prev_clicked.emit)
        seek_row.addWidget(self.prev_btn)

        self.elapsed_lbl = QLabel("0:00")
        self.elapsed_lbl.setStyleSheet("font-family: 'Cascadia Mono','Consolas',monospace; font-size: 9.5px; color: rgba(255,255,255,195); background: transparent;")
        seek_row.addWidget(self.elapsed_lbl)

        self.seek_slider = ModernSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 100)
        self.seek_slider.setValue(0)
        self.seek_slider.setEnabled(False)
        self.seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)
        self.seek_slider.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self.seek_slider, 1)

        self.total_lbl = QLabel("0:00")
        self.total_lbl.setStyleSheet("font-family: 'Cascadia Mono','Consolas',monospace; font-size: 9.5px; color: rgba(255,255,255,195); background: transparent;")
        seek_row.addWidget(self.total_lbl)

        self.next_btn = MediaIconButton("next", "Next track", size=24)
        self.next_btn.clicked.connect(self.next_clicked.emit)
        seek_row.addWidget(self.next_btn)

        self.shuffle_btn = MediaIconButton("shuffle", "Shuffle", size=24)
        self.shuffle_btn.clicked.connect(self.shuffle_clicked.emit)
        seek_row.addWidget(self.shuffle_btn)
        mc_lay.addLayout(seek_row)
        mp_lay.addWidget(self.media_card)

        self.volume_rocker = VolumeRocker(compact=True)
        self.volume_rocker.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.volume_rocker.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.volume_rocker.setAutoFillBackground(False)
        self.volume_rocker.volume_changed.connect(self.volume_changed.emit)
        self.volume_rocker.mute_toggled.connect(self.mute_toggled.emit)
        mp_lay.addWidget(self.volume_rocker)

        self.media_panel.setVisible(False)
        root.addWidget(self.media_panel)

        # --- Pre-built 3-Ring Google Device Details Battery Popover ---
        self.batt_panel = QWidget()
        self.batt_panel.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.batt_panel.setAutoFillBackground(False)
        self.batt_panel.setFixedWidth(self.BATT_EXPANDED_W - 28)
        bp_lay = QVBoxLayout(self.batt_panel)
        bp_lay.setContentsMargins(2, 0, 2, 0)
        bp_lay.setSpacing(4)

        bp_row = QHBoxLayout()
        bp_row.setSpacing(8)
        self.bp_ring_left = CircularBatteryRing("Left", "", accent_hex=accent_hex, ring_diameter=62, compact=True)
        self.bp_ring_case = CircularBatteryRing("Case", "", accent_hex=accent_hex, ring_diameter=62, compact=True)
        self.bp_ring_right = CircularBatteryRing("Right", "", accent_hex=accent_hex, ring_diameter=62, compact=True)
        bp_row.addWidget(self.bp_ring_left, 1)
        bp_row.addWidget(self.bp_ring_case, 1)
        bp_row.addWidget(self.bp_ring_right, 1)
        bp_lay.addLayout(bp_row)

        self.batt_panel.setVisible(False)
        root.addWidget(self.batt_panel)

        self.update_device_images(
            load_device_pixmap("bud_left", "black", 128),
            load_device_pixmap("case", "black", 128),
            load_device_pixmap("bud_right", "black", 128),
        )

        self._seek_tick_timer = QTimer(self)
        self._seek_tick_timer.setInterval(500)
        self._seek_tick_timer.timeout.connect(self._refresh_seek_tick)

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(260)
        self._leave_timer.timeout.connect(self._on_leave_timeout)

        self._popup_timer = QTimer(self)
        self._popup_timer.setSingleShot(True)
        self._popup_timer.timeout.connect(self._on_popup_timeout)

        self._outside_poll_timer = QTimer(self)
        self._outside_poll_timer.setInterval(45)
        self._outside_poll_timer.timeout.connect(self._on_outside_click_poll)

        self._bg_refresh_timer = QTimer(self)
        self._bg_refresh_timer.setInterval(260)
        self._bg_refresh_timer.timeout.connect(self._on_bg_refresh_tick)

        self._apply_notch_styles()
        # Pre-warm hidden child panels while overlay is still hidden so first expand click is < 1ms
        for panel in (self.media_panel, self.batt_panel):
            panel.setVisible(True)
            panel.ensurePolished()
            if panel.layout() is not None:
                panel.layout().activate()
            panel.setVisible(False)
        for child in self.findChildren(QWidget):
            child.ensurePolished()
        self._sync_view(animate=False)

    # --- Public configuration & state ---

    @property
    def is_suppressed(self) -> bool:
        return time.monotonic() < self._suppressed_until

    @property
    def is_locked_on_top(self) -> bool:
        return self._locked_on_top

    def update_device_images(self, left_pm: QPixmap, case_pm: QPixmap, right_pm: QPixmap) -> None:
        self.bp_ring_left.set_pixmap(left_pm)
        self.bp_ring_case.set_pixmap(case_pm)
        self.bp_ring_right.set_pixmap(right_pm)

    def set_palette(self, pal: ThemePalette, accent_hex: str) -> None:
        self._app_pal = pal
        self._accent = accent_hex
        self._apply_notch_styles()
        self.update()

    @staticmethod
    def _normalize_style(raw: str) -> str:
        s = (raw or "glass").lower().strip()
        if s == "frosted":
            return "glass"
        if s in ("solid", "transparent", "translucent", "tint", "glass"):
            return s
        return "glass"

    def set_appearance_config(self, cfg: dict) -> None:
        self._enabled = bool(cfg.get("enabled", True))
        self._auto_hide_idle = bool(cfg.get("auto_hide_idle", True))
        self._backdrop_style = self._normalize_style(str(cfg.get("backdrop_style", "glass")))
        self._solid_bg = str(cfg.get("solid_bg", "#18181F"))
        self._tint_bg = str(cfg.get("tint_bg", cfg.get("translucent_bg", "#24242E")))
        self._opacity_pct = max(20, min(100, int(cfg.get("opacity", 82))))
        self._glass_frost_pct = max(20, min(100, int(cfg.get("glass_frost", 70))))
        tm = str(cfg.get("text_mode", "auto")).lower()
        self._text_mode = tm if tm in ("auto", "light", "dark") else "auto"
        self._subtle_border = bool(cfg.get("subtle_border", True))
        if "locked_on_top" in cfg:
            self._locked_on_top = bool(cfg["locked_on_top"])
        self._apply_notch_styles()
        if not self._enabled:
            self._popup_timer.stop()
            self._popup_active = False
            self._transient_active = False
            self.hide_instant()
            return
        self._sync_bg_timer()
        self._refresh_behind_blur(force=True)
        self._sync_view(animate=False)
        self.update()

    def set_locked_on_top(self, locked: bool) -> None:
        self._locked_on_top = bool(locked)
        if self._locked_on_top:
            self._transient_active = False
            if self.is_suppressed:
                self._suppressed_until = 0.0
                self.suppression_changed.emit(False)
        self._sync_view(animate=True)

    def toggle_locked_on_top(self) -> bool:
        self.set_locked_on_top(not self._locked_on_top)
        self.lock_toggled.emit(self._locked_on_top)
        return self._locked_on_top

    def preview_notch(self) -> None:
        if not self._enabled:
            return
        self._suppressed_until = 0.0
        self.suppression_changed.emit(False)
        self._trigger_popup(duration_ms=3500)

    def cancel_suppression(self) -> None:
        was = self.is_suppressed
        self._suppressed_until = 0.0
        if was:
            self.suppression_changed.emit(False)
        self._trigger_popup(duration_ms=3500)

    def hide_for_one_hour(self) -> None:
        self._suppressed_until = time.monotonic() + 3600.0
        self._popup_timer.stop()
        self._popup_active = False
        self._transient_active = False
        self._media_expanded = False
        self._battery_open = False
        self.suppression_changed.emit(True)
        self.hide_instant()

    def update_battery_state(
        self,
        connected: bool,
        left: int | None,
        left_chg: bool,
        right: int | None,
        right_chg: bool,
        case: int | None,
        case_chg: bool,
        case_sub: str = "",
        eta_text: str = "Collecting drain data...",
        *,
        case_is_live: bool = False,
        case_age: str = "",
        left_sub: str = "",
        right_sub: str = "",
        left_dimmed: bool | None = None,
        right_dimmed: bool | None = None,
        left_tip: str = "",
        right_tip: str = "",
    ) -> None:
        self._mode_connected = bool(connected)
        self._batt_left, self._batt_left_chg = left, left_chg
        self._batt_right, self._batt_right_chg = right, right_chg
        self._batt_left_sub, self._batt_right_sub = left_sub, right_sub
        self._batt_left_dimmed, self._batt_right_dimmed = left_dimmed, right_dimmed
        self._batt_left_tip, self._batt_right_tip = left_tip, right_tip
        self._batt_case, self._batt_case_chg = case, case_chg
        self._case_is_live = bool(case_is_live or (case_sub.startswith("Live")))
        self._case_age = case_age or (case_sub.replace("Last seen ", "").strip() if case_sub.startswith("Last seen ") else "")
        self._eta_text = eta_text
        self._refresh_battery_widgets()

    def update_system_audio(self, snap: SystemAudioSnapshot) -> None:
        self.volume_rocker.set_volume_state(snap.volume_pct, snap.muted, available=snap.available)

    def set_media_state(self, snap: MediaSessionSnapshot, decoded_cover: QPixmap | None = None) -> None:
        prev = self._media
        self._media = snap
        self._sync_media_contents(decoded_cover=decoded_cover)
        # Only pop in on playback start or active playing track change (never on paused ticks/metadata)
        playback_started = snap.active and snap.is_playing and not prev.is_playing
        track_changed_playing = snap.active and snap.is_playing and (snap.track_key() != prev.track_key())
        if (playback_started or track_changed_playing) and not self.is_suppressed:
            if not self._locked_on_top:
                self._transient_active = False
                self._trigger_popup(duration_ms=3500)
                return
        self._apply_expansion_layout(animate=True)

    def show_transient(self, title: str, subtitle: str = "", duration_ms: int = 3500) -> None:
        if not self._enabled or self.is_suppressed or self._locked_on_top:
            return
        self._transient_title = title.strip()
        self._transient_sub = subtitle.strip()
        self._transient_active = True
        self._media_expanded = False
        self._battery_open = False
        self._trigger_popup(duration_ms=max(1500, int(duration_ms)))

    def hide_instant(self) -> None:
        self._stop_anim()
        self._popup_timer.stop()
        self._leave_timer.stop()
        self._seek_tick_timer.stop()
        self._outside_poll_timer.stop()
        self._bg_refresh_timer.stop()
        self._hovered = False
        self._popup_active = False
        self._transient_active = False
        self._media_expanded = False
        self._battery_open = False
        self._anim_mode = "none"
        super().hide()

    def shutdown(self) -> None:
        self.hide_instant()
        self._capture_worker.stop()

    # --- Asynchronous behind-window blurred backdrop capture ---

    def _on_capture_frame_ready(self, _seq: int, qimg: object) -> None:
        if self._anim_mode != "none":
            return
        if isinstance(qimg, QImage) and not qimg.isNull():
            self._blurred_bg_pm = QPixmap.fromImage(qimg)
            if self.isVisible():
                self.update()

    def _sync_bg_timer(self) -> None:
        want = self.isVisible() and self._backdrop_style in ("glass", "translucent")
        if want and not self._bg_refresh_timer.isActive():
            self._bg_refresh_timer.start()
        elif not want and self._bg_refresh_timer.isActive():
            self._bg_refresh_timer.stop()

    def _on_bg_refresh_tick(self) -> None:
        if self._anim_mode != "none":
            return
        self._refresh_behind_blur(force=False)

    def _refresh_behind_blur(
        self,
        force: bool = False,
        target_rect: QRect | None = None,
        synchronous: bool = False,
    ) -> None:
        if self._backdrop_style not in ("glass", "translucent"):
            self._blurred_bg_pm = None
            return
        now = time.monotonic()
        if not force and (now - self._last_bg_capture_ts) < 0.16:
            return
        rect = target_rect if target_rect is not None else self.geometry()
        if rect.width() <= 4 or rect.height() <= 4:
            return
        dpr = max(1.0, float(self.devicePixelRatioF()))
        phys_rect = (
            int(round(rect.x() * dpr)),
            int(round(rect.y() * dpr)),
            int(round(rect.width() * dpr)),
            int(round(rect.height() * dpr)),
        )
        f = max(0.2, min(1.0, self._glass_frost_pct / 100.0))
        blur_r = (3.6 + 3.8 * f) if self._backdrop_style == "glass" else 6.8
        hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
        excl = (int(self._active_menu.winId()),) if (self._active_menu is not None and self._active_menu.isVisible()) else ()
        self._last_bg_capture_ts = now
        if synchronous:
            qimg = _capture_behind_rect_blurred_qimage(hwnd, excl, phys_rect, blur_r)
            if qimg is not None and not qimg.isNull():
                self._blurred_bg_pm = QPixmap.fromImage(qimg)
        else:
            self._capture_worker.request_capture(hwnd, excl, phys_rect, blur_r)

    # --- Outside click-to-collapse monitor (strictly when expanded / popover open) ---

    @staticmethod
    def _is_mouse_down() -> bool:
        if sys.platform != "win32":
            return False
        try:
            u32 = ctypes.windll.user32
            return bool((u32.GetAsyncKeyState(0x01) & 0x8000) or (u32.GetAsyncKeyState(0x02) & 0x8000))
        except Exception:
            return False

    def _sync_outside_poll_timer(self) -> None:
        need = self.isVisible() and (self._media_expanded or self._battery_open)
        if need:
            if not self._outside_poll_timer.isActive():
                self._prev_mouse_down = self._is_mouse_down()
                self._outside_poll_timer.start()
        else:
            if self._outside_poll_timer.isActive():
                self._outside_poll_timer.stop()
            self._prev_mouse_down = False

    def _on_outside_click_poll(self) -> None:
        if not (self._media_expanded or self._battery_open) or not self.isVisible():
            self._outside_poll_timer.stop()
            return
        down = self._is_mouse_down()
        pressed_now = down and not self._prev_mouse_down
        self._prev_mouse_down = down
        if not pressed_now:
            return
        if self._menu_open or self._seeking or self.volume_rocker._dragging:
            return
        self.handle_global_click(QCursor.pos())

    def handle_global_click(self, global_pos: QPoint) -> bool:
        if not (self._media_expanded or self._battery_open):
            return False
        if self.frameGeometry().contains(global_pos):
            return False
        self._media_expanded = False
        self._battery_open = False
        self._transient_active = False
        self._outside_poll_timer.stop()
        self._apply_expansion_layout(animate=True)
        return True

    # --- Decoupled Styling & Painting ---

    def _effective_ink(self) -> tuple[QColor, QColor]:
        if self._text_mode == "light":
            return QColor("#F8FAFC"), QColor("#CBD5E1")
        if self._text_mode == "dark":
            return QColor("#18181B"), QColor("#52525B")
        if self._backdrop_style in ("solid", "tint"):
            bg = QColor(self._solid_bg if self._backdrop_style == "solid" else self._tint_bg)
            lum = 0.299 * bg.redF() + 0.587 * bg.greenF() + 0.114 * bg.blueF()
            if lum > 0.58:
                return QColor("#18181B"), QColor("#52525B")
        return QColor("#F8FAFC"), QColor("#CBD5E1")

    def _apply_notch_styles(self) -> None:
        fg, sub_fg = self._effective_ink()
        fg_s, sub_s = fg.name(), sub_fg.name()
        is_dark_ink = (0.299 * fg.redF() + 0.587 * fg.greenF() + 0.114 * fg.blueF()) < 0.5
        notch_pal = replace(
            DARK_PALETTE,
            is_light=is_dark_ink,
            text_primary=fg_s,
            text_secondary=sub_s,
            text_muted=sub_s,
            bg_elevated="#1C1C22" if not is_dark_ink else "#D8DCE4",
            track_bg="#3A3A44" if not is_dark_ink else "#AEB5C2",
            border_subtle="#34343E" if not is_dark_ink else "#A1A8B5",
        )

        self.title_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {fg_s}; background: transparent;")
        self.primary_batt_lbl.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {fg_s}; background: transparent;")

        pill_btn_bg = "rgba(24, 24, 27, 24)" if is_dark_ink else "rgba(255, 255, 255, 24)"
        pill_bd = "rgba(24, 24, 27, 45)" if is_dark_ink else "rgba(255, 255, 255, 42)"
        pill_hover = "rgba(24, 24, 27, 38)" if is_dark_ink else "rgba(255, 255, 255, 44)"
        self.batt_btn.setStyleSheet(
            f"QPushButton {{ background: {pill_btn_bg}; border: 1px solid {pill_bd}; border-radius: 12px; }}"
            f"QPushButton:hover {{ background: {pill_hover}; }}"
        )

        for ring in (self.bp_ring_left, self.bp_ring_case, self.bp_ring_right):
            ring.set_palette(notch_pal, self._accent, ink_override=fg)

        self.primary_batt_icon.set_palette_and_accent(notch_pal, self._accent, ink_override=fg)
        for btn in (self.compact_prev_btn, self.compact_play_btn, self.compact_next_btn, self.next_session_btn):
            btn.set_palette_and_accent(notch_pal, self._accent)

        light_ink = QColor("#F8FAFC")
        self.media_card.set_palette(DARK_PALETTE)
        self.play_btn.set_palette_and_tint(DARK_PALETTE, QColor("#E2E8F0"))
        for btn in (self.prev_btn, self.next_btn, self.shuffle_btn):
            btn.set_palette_and_accent(DARK_PALETTE, self._accent, ink_override=light_ink)
        self.seek_slider.set_palette_and_accent(DARK_PALETTE, self._accent)
        self.volume_rocker.set_palette_and_accent(notch_pal, self._accent)
        self._last_dot_key = None
        self._last_app_icon_key = None
        self._refresh_playing_dot()
        self._refresh_battery_widgets()

    def _refresh_playing_dot(self) -> None:
        _, sub_fg = self._effective_ink()
        key = (bool(self._media.is_playing), sub_fg.name())
        if key == self._last_dot_key:
            return
        self._last_dot_key = key
        col = STATUS_CONNECTED if self._media.is_playing else sub_fg.name()
        self.play_dot.setStyleSheet(f"background-color: {col}; border-radius: 3px;")

    def _refresh_battery_widgets(self) -> None:
        l_dim = (not self._mode_connected or self._batt_left is None) if getattr(self, "_batt_left_dimmed", None) is None else bool(self._batt_left_dimmed)
        r_dim = (not self._mode_connected or self._batt_right is None) if getattr(self, "_batt_right_dimmed", None) is None else bool(self._batt_right_dimmed)
        l_active = (self._batt_left is not None and not l_dim and not self._batt_left_chg)
        r_active = (self._batt_right is not None and not r_dim and not self._batt_right_chg)
        if l_active or (self._batt_left is not None and not r_active):
            main_pct, main_chg = self._batt_left, self._batt_left_chg
        else:
            main_pct, main_chg = self._batt_right, self._batt_right_chg
        self.primary_batt_icon.set_battery(main_pct, charging=main_chg, connected=self._mode_connected)
        self.primary_batt_lbl.setText("\u2014" if (not self._mode_connected or main_pct is None) else f"{main_pct}%")

        l_sub = getattr(self, "_batt_left_sub", "")
        r_sub = getattr(self, "_batt_right_sub", "")
        l_tip = getattr(self, "_batt_left_tip", "")
        r_tip = getattr(self, "_batt_right_tip", "")
        self.bp_ring_left.set_labels("Left", l_sub)
        self.bp_ring_left.set_battery(self._batt_left, dimmed=l_dim, charging=self._batt_left_chg)
        self.bp_ring_left.setToolTip(l_tip or ("Charging in case" if self._batt_left_chg else "Left earbud"))

        stale_sub = f"Last seen {self._case_age}" if (self._batt_case is not None and not self._case_is_live and self._case_age) else ""
        self.bp_ring_case.set_labels("Case", stale_sub)
        self.bp_ring_case.set_battery(self._batt_case, dimmed=(self._batt_case is None or not self._case_is_live), charging=(self._batt_case_chg and self._case_is_live))
        self.bp_ring_case.setToolTip("Charging Case" if self._batt_case is not None else "Open lid to update")

        self.bp_ring_right.set_labels("Right", r_sub)
        self.bp_ring_right.set_battery(self._batt_right, dimmed=r_dim, charging=self._batt_right_chg)
        self.bp_ring_right.setToolTip(r_tip or ("Charging in case" if self._batt_right_chg else "Right earbud"))

    def _pill_radius(self, h: float) -> float:
        return min(22.0, h / 2.0)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        rect = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        radius = self._pill_radius(rect.height())
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        fg, _ = self._effective_ink()
        _paint_notch_backdrop(
            p,
            self.rect(),
            path,
            radius,
            self._backdrop_style,
            self._solid_bg,
            self._tint_bg,
            self._opacity_pct,
            self._glass_frost_pct,
            self._subtle_border,
            fg,
            self._blurred_bg_pm,
        )
        p.end()

    def _update_header_title_elide(self) -> None:
        opened = self._media_expanded or self._battery_open
        live_w = self.title_lbl.width()
        if live_w <= 20:
            base_w = self._target_rect().width()
            right_w = 120 if opened else 94
            live_w = max(80, base_w - 28 - 20 - 7 - 24 - right_w)
        avail_px = max(32, live_w - 2)
        fm = QFontMetrics(self.title_lbl.font())
        elided = fm.elidedText(self._raw_header_title, Qt.TextElideMode.ElideRight, avail_px)
        if self.title_lbl.text() != elided:
            self.title_lbl.setText(elided)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.title_lbl and event.type() == QEvent.Type.Resize:
            self._update_header_title_elide()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_header_title_elide()

    def _trigger_popup(self, duration_ms: int = 3500) -> None:
        if not self._enabled or self.is_suppressed:
            return
        self._popup_active = True
        self._popup_timer.start(max(1200, int(duration_ms)))
        self._sync_view(animate=True)

    def _should_be_visible(self) -> bool:
        if not self._enabled or self.is_suppressed:
            return False
        if (
            self._locked_on_top
            or self._hovered
            or self._menu_open
            or self._popup_active
            or self._transient_active
            or self._media_expanded
            or self._battery_open
        ):
            return True
        return not self._auto_hide_idle

    def _target_rect(self) -> QRect:
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        if self._battery_open:
            w, h = self.BATT_EXPANDED_W, self.BATT_EXPANDED_H
        elif self._media_expanded:
            w, h = self.MEDIA_EXPANDED_W, self.MEDIA_EXPANDED_H
        else:
            w, h = self.COMPACT_W, self.COMPACT_H
        w = min(w, max(240, avail.width() - 16))
        x = avail.center().x() - w // 2
        x = max(avail.left() + 8, min(x, avail.right() - w - 8))
        y = avail.top() + 10
        return QRect(x, y, w, h)

    def _stop_anim(self) -> None:
        self._anim_seq += 1
        if self._anim_group is not None:
            try:
                self._anim_group.stop()
                self._anim_group.deleteLater()
            except Exception:
                pass
            self._anim_group = None
        self._anim_mode = "none"

    @staticmethod
    def _fmt_mmss(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60}:{s % 60:02d}"

    def _apply_expansion_layout(self, animate: bool = True) -> None:
        """Ultra-fast (<1ms) expand/collapse path: no disk/PIL/scaling/stylesheet churn."""
        if not self._should_be_visible():
            self._outside_poll_timer.stop()
            if self.isVisible():
                if animate and self._anim_mode != "pop_out":
                    self._animate_pop_out()
                elif not animate:
                    self.hide_instant()
            return

        opened = self._media_expanded or self._battery_open
        want_media = self._media_expanded and not self._battery_open
        want_batt = bool(self._battery_open)
        self.setUpdatesEnabled(False)
        try:
            for w, want in (
                (self.compact_controls_box, not opened),
                (self.batt_btn, opened),
                (self.next_session_btn, opened),
                (self.media_panel, want_media),
                (self.batt_panel, want_batt),
            ):
                if w.isHidden() == want:
                    w.setVisible(want)
        finally:
            self.setUpdatesEnabled(True)

        target = self._target_rect()
        if not self.isVisible() or self._anim_mode == "pop_out":
            if animate:
                self._animate_pop_in(target)
            else:
                self._stop_anim()
                self.setGeometry(target)
                self.setWindowOpacity(1.0)
                self.show()
                self.raise_()
                self._update_header_title_elide()
            self._sync_bg_timer()
            self._sync_outside_poll_timer()
            return

        if self._anim_mode in ("pop_in", "morph") and self._anim_target == target and animate:
            self._sync_outside_poll_timer()
            return
        if animate and self.geometry() != target:
            self._animate_morph(target)
        else:
            self._stop_anim()
            self.setGeometry(target)
            self.setWindowOpacity(1.0)
            self._update_header_title_elide()
        self._sync_bg_timer()
        self._sync_outside_poll_timer()

    def _sync_media_contents(self, decoded_cover: QPixmap | None = None) -> None:
        """Always update track title, artist, duration, seek, and cover artwork even while hidden/suppressed."""
        self._refresh_playing_dot()
        fg, _ = self._effective_ink()

        tkey = self._media.track_key()
        if tkey != self._last_track_key:
            self._last_track_key = tkey
            self._last_cover_bytes = b""
            self._raw_cover_pm = QPixmap()
            self.media_card.set_background_cover(QPixmap())

        if decoded_cover is not None and not decoded_cover.isNull():
            if self._media.cover_bytes != self._last_cover_bytes or self._raw_cover_pm.isNull():
                self._last_cover_bytes = self._media.cover_bytes
                self._raw_cover_pm = decoded_cover
                self.media_card.set_background_cover(self._raw_cover_pm)
        elif self._media.cover_bytes != self._last_cover_bytes:
            self._last_cover_bytes = self._media.cover_bytes
            if self._media.cover_bytes:
                img = QImage.fromData(self._media.cover_bytes)
                self._raw_cover_pm = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
            else:
                self._raw_cover_pm = QPixmap()
            self.media_card.set_background_cover(self._raw_cover_pm)

        icon_key = (self._media.source_app, self._media.app_kind if self._media.active else "", fg.name())
        if icon_key != self._last_app_icon_key:
            self._last_app_icon_key = icon_key
            app_pm = resolve_app_icon_pixmap(
                self._media.source_app,
                20,
                fg.name(),
                title=self._media.title,
                artist=self._media.artist,
                subtitle=self._media.subtitle,
                app_kind=icon_key[1],
            )
            self.mini_poster_lbl.setPixmap(app_pm)

        if self._transient_active and not self._locked_on_top:
            self._raw_header_title = self._transient_title
        elif self._media.active:
            track = f"{self._media.title} — {self._media.artist}" if self._media.artist else self._media.title
            app_lbl = friendly_app_name(
                self._media.source_app,
                title=self._media.title,
                artist=self._media.artist,
                subtitle=self._media.subtitle,
            )
            self._raw_header_title = track or app_lbl
        else:
            self._raw_header_title = "Nirvana Lucid"

        if self._media.active:
            app_lbl = friendly_app_name(
                self._media.source_app,
                title=self._media.title,
                artist=self._media.artist,
                subtitle=self._media.subtitle,
            )
            self.exp_source_lbl.setText(app_lbl.upper())
            fm_t = QFontMetrics(self.exp_title_lbl.font())
            self.exp_title_lbl.setText(fm_t.elidedText(self._media.title or app_lbl, Qt.TextElideMode.ElideRight, 310))
            fm_a = QFontMetrics(self.exp_artist_lbl.font())
            self.exp_artist_lbl.setText(
                fm_a.elidedText(self._media.artist or ("Playing" if self._media.is_playing else "Paused"), Qt.TextElideMode.ElideRight, 310)
            )
            for b in (self.prev_btn, self.play_btn, self.next_btn, self.compact_prev_btn, self.compact_play_btn, self.compact_next_btn):
                b.setEnabled(True)
            self.play_btn.set_kind("pause" if self._media.is_playing else "play")
            self.compact_play_btn.set_kind("pause" if self._media.is_playing else "play")
            self.shuffle_btn.setEnabled(bool(self._media.can_shuffle))
            self.shuffle_btn.set_active_indicator(bool(self._media.can_shuffle and self._media.is_shuffle_active))
            self.shuffle_btn.setToolTip(
                ("Shuffle on" if self._media.is_shuffle_active else "Shuffle off")
                if self._media.can_shuffle
                else "Shuffle unavailable for this player over Windows SMTC"
            )
            dur = max(0, int(self._media.duration_sec))
            self.total_lbl.setText(self._fmt_mmss(dur))
            self.seek_slider.setEnabled(bool(self._media.can_seek and dur > 1))
            if not self._seeking:
                self.seek_slider.blockSignals(True)
                self.seek_slider.setRange(0, max(1, dur))
                pos = int(self._media.current_position_sec()) if dur > 0 else 0
                self.seek_slider.setValue(min(pos, max(1, dur)))
                self.seek_slider.blockSignals(False)
                self.elapsed_lbl.setText(self._fmt_mmss(pos))
            if self._media.is_playing and dur > 0 and self._media_expanded:
                if not self._seek_tick_timer.isActive():
                    self._seek_tick_timer.start()
            else:
                self._seek_tick_timer.stop()
        else:
            self.exp_source_lbl.setText("NOW PLAYING")
            self.exp_title_lbl.setText("Nothing playing")
            self.exp_artist_lbl.setText("No active media session")
            self.play_btn.set_kind("play")
            self.compact_play_btn.set_kind("play")
            for b in (self.prev_btn, self.play_btn, self.next_btn, self.shuffle_btn, self.compact_prev_btn, self.compact_play_btn, self.compact_next_btn):
                b.setEnabled(False)
            self.shuffle_btn.set_active_indicator(False)
            self.seek_slider.setEnabled(False)
            self.elapsed_lbl.setText("0:00")
            self.total_lbl.setText("0:00")
            self._seek_tick_timer.stop()

        if self._media.session_count >= 2:
            nxt = self._media.next_session_label or "Next"
            idx_1 = self._media.session_index + 1
            self.next_session_btn.setEnabled(True)
            self.next_session_btn.setToolTip(f"Next media: {nxt} ({idx_1}/{self._media.session_count})")
        else:
            self.next_session_btn.setEnabled(False)
            self.next_session_btn.setToolTip(
                "1 active media source" if self._media.session_count == 1 else "No active media sources"
            )
        self._update_header_title_elide()

    def _sync_view(self, animate: bool = True) -> None:
        self._sync_media_contents()
        self._apply_expansion_layout(animate=animate)

    def _animate_pop_in(self, target: QRect) -> None:
        was_visible = self.isVisible()
        cur_geom = self.geometry() if was_visible else None
        cur_op = float(self.windowOpacity()) if was_visible else 0.0
        self._stop_anim()

        if cur_geom is not None:
            start_rect = cur_geom
            start_op = cur_op
        else:
            sw = max(200, int(round(target.width() * 0.90)))
            sh = max(32, int(round(target.height() * 0.88)))
            sx = target.center().x() - sw // 2
            sy = target.y() - 16
            start_rect = QRect(sx, sy, sw, sh)
            start_op = 0.0
            self.setGeometry(start_rect)
            self.setWindowOpacity(0.0)
            self.show()
        self.raise_()

        self._anim_mode = "pop_in"
        self._anim_target = QRect(target)
        seq = self._anim_seq
        grp = QParallelAnimationGroup(self)

        g_anim = QPropertyAnimation(self, b"geometry", grp)
        g_anim.setDuration(280)
        g_anim.setStartValue(start_rect)
        g_anim.setEndValue(target)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(1.20)
        g_anim.setEasingCurve(curve)

        o_anim = QPropertyAnimation(self, b"windowOpacity", grp)
        o_anim.setDuration(280)
        o_anim.setKeyValueAt(0.0, start_op)
        o_anim.setKeyValueAt(0.35, 1.0)
        o_anim.setKeyValueAt(1.0, 1.0)

        grp.addAnimation(g_anim)
        grp.addAnimation(o_anim)
        grp.finished.connect(lambda s=seq: self._on_anim_finished(s, "pop_in"))
        self._anim_group = grp
        grp.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)

    def _animate_morph(self, target: QRect) -> None:
        cur_geom = self.geometry()
        self._stop_anim()
        self._anim_mode = "morph"
        self._anim_target = QRect(target)
        seq = self._anim_seq

        g_anim = QPropertyAnimation(self, b"geometry", self)
        g_anim.setDuration(190)
        g_anim.setStartValue(cur_geom)
        g_anim.setEndValue(target)
        g_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        g_anim.finished.connect(lambda s=seq: self._on_anim_finished(s, "morph"))
        self._anim_group = g_anim
        g_anim.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)

    def _animate_pop_out(self) -> None:
        cur_geom = self.geometry()
        cur_op = float(self.windowOpacity())
        self._stop_anim()
        self._outside_poll_timer.stop()
        self._bg_refresh_timer.stop()
        self._media_expanded = False
        self._battery_open = False
        self._seek_tick_timer.stop()
        self.media_panel.setVisible(False)
        self.batt_panel.setVisible(False)

        resting = self._target_rect()
        ew = max(200, int(round(resting.width() * 0.90)))
        eh = max(32, int(round(resting.height() * 0.88)))
        ex = resting.center().x() - ew // 2
        ey = resting.y() - 16
        end_rect = QRect(ex, ey, ew, eh)

        self._anim_mode = "pop_out"
        seq = self._anim_seq
        grp = QParallelAnimationGroup(self)

        g_anim = QPropertyAnimation(self, b"geometry", grp)
        g_anim.setDuration(200)
        g_anim.setStartValue(cur_geom)
        g_anim.setEndValue(end_rect)
        curve = QEasingCurve(QEasingCurve.Type.InBack)
        curve.setOvershoot(1.05)
        g_anim.setEasingCurve(curve)

        o_anim = QPropertyAnimation(self, b"windowOpacity", grp)
        o_anim.setDuration(200)
        o_anim.setKeyValueAt(0.0, cur_op)
        o_anim.setKeyValueAt(0.55, cur_op * 0.7)
        o_anim.setKeyValueAt(1.0, 0.0)

        grp.addAnimation(g_anim)
        grp.addAnimation(o_anim)
        grp.finished.connect(lambda s=seq: self._on_anim_finished(s, "pop_out"))
        self._anim_group = grp
        grp.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)

    def _on_anim_finished(self, seq: int, kind: str) -> None:
        if seq != self._anim_seq:
            return
        if self._anim_group is not None:
            self._anim_group.deleteLater()
            self._anim_group = None
        self._anim_mode = "none"
        if kind == "pop_out":
            super().hide()
            self.setWindowOpacity(1.0)
            self._bg_refresh_timer.stop()
            return
        self._update_header_title_elide()
        self._refresh_behind_blur(force=True)
        self._sync_bg_timer()
        self._sync_outside_poll_timer()

    def _refresh_seek_tick(self) -> None:
        if self._seeking or not self._media.active or not self._media.is_playing:
            return
        dur = max(1, int(self._media.duration_sec))
        pos = min(dur, int(self._media.current_position_sec()))
        self.elapsed_lbl.setText(self._fmt_mmss(pos))
        self.seek_slider.blockSignals(True)
        self.seek_slider.setValue(pos)
        self.seek_slider.blockSignals(False)

    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, val: int) -> None:
        self.elapsed_lbl.setText(self._fmt_mmss(val))

    def _on_seek_released(self) -> None:
        self._seeking = False
        val = float(self.seek_slider.value())
        self.elapsed_lbl.setText(self._fmt_mmss(val))
        self.seek_requested.emit(val)

    # --- Mouse, Hover, Battery Tap & Custom Context Menu ---

    def _on_battery_btn_clicked(self) -> None:
        self._battery_open = not self._battery_open
        if self._battery_open:
            self._media_expanded = False
            self._transient_active = False
            self._prev_mouse_down = self._is_mouse_down()
            if not self._locked_on_top:
                self._popup_active = True
                self._popup_timer.start(6000)
        self._apply_expansion_layout(animate=True)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.media_header_btn.geometry().contains(event.position().toPoint()):
                self._battery_open = False
                self._transient_active = False
                self._media_expanded = not self._media_expanded
                if self._media_expanded:
                    self._prev_mouse_down = True
                    if not self._locked_on_top:
                        self._popup_active = True
                        self._popup_timer.start(6000)
                    if self._media.active and self._media.is_playing and self._media.duration_sec > 0:
                        if not self._seek_tick_timer.isActive():
                            self._seek_tick_timer.start()
                else:
                    self._seek_tick_timer.stop()
                self._apply_expansion_layout(animate=True)
                event.accept()
                return
        super().mousePressEvent(event)

    def build_context_menu(self, global_pos: QPoint | None = None) -> NotchContextMenu:
        fg, sub = self._effective_ink()
        menu = NotchContextMenu(
            backdrop_style=self._backdrop_style,
            solid_bg=self._solid_bg,
            tint_bg=self._tint_bg,
            opacity_pct=self._opacity_pct,
            glass_frost_pct=self._glass_frost_pct,
            subtle_border=self._subtle_border,
            fg_color=fg,
            sub_color=sub,
            locked=self._locked_on_top,
            on_hide_hour=self.hide_for_one_hour,
            on_toggle_lock=lambda c: (self.set_locked_on_top(c), self.lock_toggled.emit(c)),
            on_open_app=self.open_app_requested.emit,
        )
        if global_pos is not None:
            screen = QGuiApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
            mx = max(avail.left() + 8, min(global_pos.x(), avail.right() - menu.width() - 8))
            my = max(avail.top() + 8, min(global_pos.y(), avail.bottom() - menu.height() - 8))
            menu.move(mx, my)
        if self._backdrop_style in ("glass", "translucent"):
            dpr = max(1.0, float(self.devicePixelRatioF()))
            mg = menu.frameGeometry()
            phys = (
                int(round(mg.x() * dpr)),
                int(round(mg.y() * dpr)),
                int(round(mg.width() * dpr)),
                int(round(mg.height() * dpr)),
            )
            f = max(0.2, min(1.0, self._glass_frost_pct / 100.0))
            rad = (3.0 + 3.2 * f) if self._backdrop_style == "glass" else 2.8
            own_hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
            qimg = _capture_behind_rect_blurred_qimage(own_hwnd, (), phys, rad)
            if qimg is not None and not qimg.isNull():
                menu.set_blurred_background(QPixmap.fromImage(qimg))
        menu.closed_signal.connect(self._on_context_menu_closed)
        return menu

    def _on_context_menu_closed(self) -> None:
        self._menu_open = False
        self._active_menu = None
        self._prev_mouse_down = self._is_mouse_down()
        if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._hovered = False
        self._sync_view(animate=True)

    def contextMenuEvent(self, event) -> None:
        self._menu_open = True
        self._leave_timer.stop()
        menu = self.build_context_menu(event.globalPos())
        self._active_menu = menu
        menu.show()
        menu.raise_()

    def enterEvent(self, event) -> None:
        self._leave_timer.stop()
        if not self._hovered:
            self._hovered = True
            self._sync_view(animate=True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._menu_open:
            self._leave_timer.start()
        super().leaveEvent(event)

    def _on_leave_timeout(self) -> None:
        if self._menu_open or self._seeking or self.volume_rocker._dragging:
            return
        if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._hovered = False
            self._sync_view(animate=True)

    def _on_popup_timeout(self) -> None:
        self._popup_active = False
        self._transient_active = False
        if not self._hovered and not self._menu_open:
            self._media_expanded = False
            self._battery_open = False
        self._sync_view(animate=True)
