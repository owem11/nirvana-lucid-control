"""Cached Windows Shell app icon resolver for SMTC source_app_user_model_id."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import shutil
import sys
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap

_ICON_CACHE: dict[tuple[str, int, str], QPixmap] = {}

_KNOWN_APP_NAMES = {
    "spotify": "Spotify",
    "chrome": "Google Chrome",
    "msedge": "Microsoft Edge",
    "firefox": "Firefox",
    "vlc": "VLC",
    "foobar2000": "foobar2000",
    "musicbee": "MusicBee",
    "applemusic": "Apple Music",
    "itunes": "iTunes",
    "tidal": "TIDAL",
    "brave": "Brave",
    "opera": "Opera",
}


def friendly_app_name(aumid: str, title: str = "", artist: str = "", subtitle: str = "") -> str:
    raw = (aumid or "").strip()
    meta = f"{title} {artist} {subtitle}".lower()
    low = raw.lower()
    if "youtube" in low or "youtu.be" in low:
        return "YouTube"
    if any(b in low for b in ("chrome", "msedge", "edge", "firefox", "brave", "opera")) and (
        "youtube" in meta or "youtu.be" in meta
    ):
        return "YouTube"
    if not raw:
        return "YouTube" if "youtube" in meta else "Media"
    for key, label in _KNOWN_APP_NAMES.items():
        if key in low:
            return label
    if "!" in raw:
        tail = raw.split("!")[-1].strip()
        if tail:
            return tail
    stem = Path(raw).stem
    return stem or raw


def detect_app_icon_kind(aumid: str, title: str = "", artist: str = "", subtitle: str = "") -> str:
    low = (aumid or "").strip().lower()
    meta = f"{title} {artist} {subtitle}".lower()
    if "spotify" in low:
        return "spotify"
    if "youtube" in low or "youtu.be" in low:
        return "youtube"
    if any(b in low for b in ("chrome", "msedge", "edge", "firefox", "brave", "opera")):
        if "youtube" in meta or "youtu.be" in meta:
            return "youtube"
        if "chrome" in low:
            return "chrome"
        if "edge" in low:
            return "edge"
        if "firefox" in low:
            return "firefox"
    if "vlc" in low:
        return "vlc"
    if "youtube" in meta:
        return "youtube"
    return "generic"


def make_source_app_icon(kind: str, size: int = 20, color_hex: str = "#F4F4F5") -> QPixmap | None:
    """Render crisp vector/QPainter source app badges (Spotify, YouTube, Chrome, Edge, Firefox, VLC)."""
    k = (kind or "").lower()
    if k not in ("spotify", "youtube", "chrome", "edge", "firefox", "vlc"):
        return None
    # Supersample 2x for razor-sharp edges at any Windows DPI scale
    ss = max(24, size * 2)
    pm = QPixmap(ss, ss)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = float(ss)

    if k == "spotify":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1DB954"))
        p.drawEllipse(QRectF(1.0, 1.0, s - 2.0, s - 2.0))
        arc_pen = QPen(QColor("#0B0B0D"), max(2.2, s * 0.085), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(arc_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for y_off, w_span, h_arc in ((0.38, 0.56, 0.14), (0.51, 0.46, 0.12), (0.64, 0.36, 0.10)):
            arc = QPainterPath()
            x_l = s * (0.5 - w_span / 2.0)
            x_r = s * (0.5 + w_span / 2.0)
            y_b = s * y_off
            arc.moveTo(x_l, y_b)
            arc.quadTo(s * 0.51, y_b - s * h_arc, x_r, y_b + s * 0.03)
            p.drawPath(arc)
    elif k == "youtube":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FF0000"))
        p.drawRoundedRect(QRectF(1.0, s * 0.14, s - 2.0, s * 0.72), s * 0.20, s * 0.20)
        p.setBrush(QColor("#FFFFFF"))
        tri = QPainterPath()
        tri.moveTo(s * 0.40, s * 0.33)
        tri.lineTo(s * 0.68, s * 0.50)
        tri.lineTo(s * 0.40, s * 0.67)
        tri.closeSubpath()
        p.drawPath(tri)
    elif k == "chrome":
        cx, cy = s * 0.5, s * 0.5
        r_out = s * 0.46
        clip = QPainterPath()
        clip.addEllipse(QRectF(cx - r_out, cy - r_out, r_out * 2, r_out * 2))
        p.setClipPath(clip)
        p.setPen(Qt.PenStyle.NoPen)
        # 3 outer sectors: red top, yellow right, green left
        p.setBrush(QColor("#EA4335"))
        p.drawPie(QRectF(cx - r_out, cy - r_out, r_out * 2, r_out * 2), 30 * 16, 120 * 16)
        p.setBrush(QColor("#FBBC05"))
        p.drawPie(QRectF(cx - r_out, cy - r_out, r_out * 2, r_out * 2), -90 * 16, 120 * 16)
        p.setBrush(QColor("#34A853"))
        p.drawPie(QRectF(cx - r_out, cy - r_out, r_out * 2, r_out * 2), 150 * 16, 120 * 16)
        p.setClipping(False)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(cx - s * 0.22, cy - s * 0.22, s * 0.44, s * 0.44))
        p.setBrush(QColor("#1A73E8"))
        p.drawEllipse(QRectF(cx - s * 0.16, cy - s * 0.16, s * 0.32, s * 0.32))
    elif k == "edge":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0078D4"))
        p.drawEllipse(QRectF(1.5, 1.5, s - 3.0, s - 3.0))
        p.setBrush(QColor("#38BDF8"))
        p.drawEllipse(QRectF(s * 0.18, s * 0.16, s * 0.62, s * 0.48))
        p.setBrush(QColor("#0EA5E9"))
        p.drawEllipse(QRectF(s * 0.28, s * 0.34, s * 0.34, s * 0.34))
    elif k == "firefox":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FF7139"))
        p.drawEllipse(QRectF(1.5, 1.5, s - 3.0, s - 3.0))
        p.setBrush(QColor("#7C3AED"))
        p.drawEllipse(QRectF(s * 0.28, s * 0.28, s * 0.48, s * 0.48))
    elif k == "vlc":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#F97316"))
        base = QPainterPath()
        base.addRoundedRect(QRectF(s * 0.12, s * 0.72, s * 0.76, s * 0.18), s * 0.06, s * 0.06)
        p.drawPath(base)
        cone = QPainterPath()
        cone.moveTo(s * 0.42, s * 0.12)
        cone.lineTo(s * 0.58, s * 0.12)
        cone.lineTo(s * 0.76, s * 0.74)
        cone.lineTo(s * 0.24, s * 0.74)
        cone.closeSubpath()
        p.drawPath(cone)
        p.setBrush(QColor("#FFFFFF"))
        stripe = QPainterPath()
        stripe.moveTo(s * 0.35, s * 0.38)
        stripe.lineTo(s * 0.65, s * 0.38)
        stripe.lineTo(s * 0.69, s * 0.52)
        stripe.lineTo(s * 0.31, s * 0.52)
        stripe.closeSubpath()
        p.drawPath(stripe)

    p.end()
    return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def make_fallback_music_icon(size: int = 20, color_hex: str = "#F4F4F5") -> QPixmap:
    """Render a crisp vector eighth-note fallback icon when Shell lookup is unavailable."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    col = QColor(color_hex)
    p.setPen(QPen(col, max(1.3, size * 0.085), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(col)

    s = float(size)
    # Two note heads + stem/beam
    p.drawEllipse(QRectF(s * 0.16, s * 0.62, s * 0.24, s * 0.20))
    p.drawEllipse(QRectF(s * 0.56, s * 0.54, s * 0.24, s * 0.20))
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    path.moveTo(s * 0.39, s * 0.70)
    path.lineTo(s * 0.39, s * 0.24)
    path.lineTo(s * 0.79, s * 0.18)
    path.lineTo(s * 0.79, s * 0.62)
    p.drawPath(path)
    p.end()
    return pm


def _hbitmap_to_qpixmap(hbm: int, size: int) -> QPixmap | None:
    if not hbm:
        return None
    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    class BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wt.LONG),
            ("bmWidth", wt.LONG),
            ("bmHeight", wt.LONG),
            ("bmWidthBytes", wt.LONG),
            ("bmPlanes", wt.WORD),
            ("bmBitsPixel", wt.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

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

    bm = BITMAP()
    if not gdi32.GetObjectW(wt.HBITMAP(hbm), ctypes.sizeof(bm), ctypes.byref(bm)):
        return None
    w, h = int(bm.bmWidth), int(bm.bmHeight)
    if w <= 0 or h <= 0:
        return None

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h  # top-down DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0  # BI_RGB

    buf = (ctypes.c_ubyte * (w * h * 4))()
    hdc = user32.GetDC(None)
    try:
        rows = gdi32.GetDIBits(hdc, wt.HBITMAP(hbm), 0, h, ctypes.byref(buf), ctypes.byref(bmi), 0)
    finally:
        user32.ReleaseDC(None, hdc)
    if rows == 0:
        return None

    img = QImage(bytes(buf), w, h, w * 4, QImage.Format.Format_ARGB32).copy()
    if img.isNull():
        return None
    pm = QPixmap.fromImage(img)
    if w != size or h != size:
        pm = pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return pm


def _extract_shell_item_pixmap(parsing_name: str, size: int) -> QPixmap | None:
    if sys.platform != "win32" or not parsing_name:
        return None
    try:
        from comtypes import COMMETHOD, GUID, IUnknown

        class IShellItemImageFactory(IUnknown):
            _iid_ = GUID("{bcc18b79-ba16-442f-80c4-8a59c30c463b}")
            _methods_ = [
                COMMETHOD(
                    [],
                    ctypes.HRESULT,
                    "GetImage",
                    (["in"], ctypes.c_uint64, "size"),
                    (["in"], ctypes.c_int, "flags"),
                    (["out"], ctypes.POINTER(wt.HBITMAP), "phbm"),
                ),
            ]

        shell32 = ctypes.windll.shell32
        gdi32 = ctypes.windll.gdi32
        ptr = ctypes.POINTER(IShellItemImageFactory)()
        hr = shell32.SHCreateItemFromParsingName(
            parsing_name,
            None,
            ctypes.byref(IShellItemImageFactory._iid_),
            ctypes.byref(ptr),
        )
        if hr != 0 or not ptr:
            return None
        packed_size = (size & 0xFFFFFFFF) | ((size & 0xFFFFFFFF) << 32)
        hbm = ptr.GetImage(packed_size, 0x0)  # SIIGBF_RESIZETOFIT
        if not hbm:
            return None
        try:
            return _hbitmap_to_qpixmap(int(hbm), size)
        finally:
            gdi32.DeleteObject(wt.HBITMAP(hbm))
    except Exception:
        return None


def resolve_app_icon_pixmap(
    aumid: str,
    size: int = 20,
    fallback_color: str = "#F4F4F5",
    *,
    title: str = "",
    artist: str = "",
    subtitle: str = "",
    app_kind: str = "",
) -> QPixmap:
    """Resolve and cache a crisp QPixmap for an SMTC source app (vector badges + Shell fallback)."""
    kind = app_kind or detect_app_icon_kind(aumid, title=title, artist=artist, subtitle=subtitle)
    key = ((aumid or "").strip().lower(), kind, int(size), fallback_color)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    pm: QPixmap | None = make_source_app_icon(kind, size=size, color_hex=fallback_color)
    if pm is None:
        raw = (aumid or "").strip()
        if raw and sys.platform == "win32":
            pm = _extract_shell_item_pixmap(f"shell:AppsFolder\\{raw}", size)
            if pm is None and raw.lower().endswith(".exe"):
                exe_path = shutil.which(raw)
                if exe_path:
                    pm = _extract_shell_item_pixmap(exe_path, size)
    if pm is None or pm.isNull():
        pm = make_fallback_music_icon(size=size, color_hex=fallback_color)

    _ICON_CACHE[key] = pm
    return pm
