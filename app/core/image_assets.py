"""Product asset loader, hue/tint renderer, fallback silhouettes, and tray icon generator."""

from __future__ import annotations

import colorsys
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

from app.core.paths import resource_path


def _resolve_assets_dir() -> Path:
    return resource_path("assets")


ASSETS_DIR = _resolve_assets_dir()


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Convert a Pillow RGBA image to a crisp QPixmap."""
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    # Copy so QImage owns its buffer after Python GC
    return QPixmap.fromImage(qimg.copy())


def _apply_tint(img: Image.Image, hue_deg: int, strength_pct: int) -> Image.Image:
    """Apply optional subtle hue shift + color overlay tint while preserving alpha and highlights."""
    if strength_pct <= 0:
        return img
    rgba = img.convert("RGBA")
    w, h = rgba.size
    alpha = rgba.split()[3]
    # Normalize hue from -180..180 into 0..1
    hue_norm = ((hue_deg % 360) + 360) % 360 / 360.0
    r_t, g_t, b_t = colorsys.hsv_to_rgb(hue_norm, 0.72, 1.0)
    tr, tg, tb = int(r_t * 255), int(g_t * 255), int(b_t * 255)
    blend = max(0.0, min(0.75, strength_pct / 100.0 * 0.65))

    # Fast soft-tint blend preserving luminance shading
    gray = rgba.convert("L")
    tint_layer = Image.new("RGB", (w, h), (tr, tg, tb))
    rgb = rgba.convert("RGB")
    tinted = Image.blend(rgb, Image.composite(tint_layer, rgb, gray), blend)
    out = tinted.convert("RGBA")
    out.putalpha(alpha)
    return out


def _draw_fallback_earbud(size: int = 384, side: str = "left", finish: str = "black") -> Image.Image:
    """Clean studio vector-like fallback earbud silhouette if PNG assets are missing."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (38, 38, 44, 255) if finish == "black" else (225, 228, 234, 255)
    rim = (110, 110, 122, 255) if finish == "black" else (160, 165, 175, 255)
    tip = (22, 22, 26, 255) if finish == "black" else (196, 200, 208, 255)
    s = size / 384.0
    flip = -1 if side == "right" else 1

    def px(x: float) -> float:
        return (size / 2) + (x - 192) * s * flip

    def py(y: float) -> float:
        return y * s

    # Stem
    stem_pts = [
        (px(166), py(162)),
        (px(212), py(172)),
        (px(248), py(304)),
        (px(208), py(318)),
    ]
    d.polygon(stem_pts, fill=body, outline=rim)
    # Head
    hx0, hx1 = sorted([px(116), px(236)])
    d.ellipse([hx0, py(90), hx1, py(210)], fill=body, outline=rim, width=max(2, int(4 * s)))
    # Silicone tip
    tx0, tx1 = sorted([px(80), px(136)])
    d.ellipse([tx0, py(112), tx1, py(190)], fill=tip, outline=rim, width=max(1, int(3 * s)))
    # Subtle touch pad accent
    cx0, cx1 = sorted([px(166), px(214)])
    d.ellipse([cx0, py(122), cx1, py(170)], outline=rim, width=max(1, int(3 * s)))
    return img


def _draw_fallback_case(size: int = 384, finish: str = "black") -> Image.Image:
    """Clean fallback charging case silhouette if PNG assets are missing."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (34, 34, 40, 255) if finish == "black" else (228, 231, 237, 255)
    lid = (48, 48, 56, 255) if finish == "black" else (206, 210, 218, 255)
    rim = (102, 102, 114, 255) if finish == "black" else (160, 165, 174, 255)
    s = size / 384.0
    d.rounded_rectangle([64 * s, 96 * s, 320 * s, 296 * s], radius=int(64 * s), fill=body, outline=rim, width=max(2, int(4 * s)))
    d.line([70 * s, 160 * s, 314 * s, 160 * s], fill=lid, width=max(2, int(5 * s)))
    d.rounded_rectangle([162 * s, 152 * s, 222 * s, 168 * s], radius=int(8 * s), fill=lid, outline=rim)
    # Tiny LED
    d.rounded_rectangle([176 * s, 238 * s, 208 * s, 250 * s], radius=int(6 * s), fill=(224, 242, 254, 230))
    return img


def _draw_fallback_hero(size: int = 512, finish: str = "black") -> Image.Image:
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    left = _draw_fallback_earbud(int(size * 0.56), "left", finish)
    right = _draw_fallback_earbud(int(size * 0.56), "right", finish)
    case = _draw_fallback_case(int(size * 0.62), finish)
    canvas.alpha_composite(right, (int(size * 0.02), int(size * 0.08)))
    canvas.alpha_composite(left, (int(size * 0.36), int(size * 0.02)))
    canvas.alpha_composite(case, (int(size * 0.24), int(size * 0.36)))
    return canvas


def load_device_pixmap(
    kind: str,
    finish: str = "black",
    size: int = 256,
    custom_path: str = "",
    hue_deg: int = 0,
    tint_strength: int = 0,
) -> QPixmap:
    """Load 'hero', 'bud_left', 'bud_right', or 'case' pixmap with caching/fallback and tinting."""
    norm_finish = "white" if finish == "white" else "black"
    source_path: Path | None = None

    if custom_path:
        cp = Path(custom_path)
        if cp.exists() and cp.is_file():
            source_path = cp

    if source_path is None:
        filename = {
            "hero": f"buds_{norm_finish}.png",
            "bud_left": f"bud_left_{norm_finish}.png",
            "bud_right": f"bud_right_{norm_finish}.png",
            "case": f"case_{norm_finish}.png",
        }.get(kind, f"buds_{norm_finish}.png")
        candidate = ASSETS_DIR / filename
        if candidate.exists():
            source_path = candidate

    img: Image.Image | None = None
    if source_path is not None:
        try:
            loaded = Image.open(source_path).convert("RGBA")
            # Fit cleanly preserving aspect ratio
            bbox = loaded.getbbox()
            if bbox:
                loaded = loaded.crop(bbox)
            scale = min(size / loaded.width, size / loaded.height) * 0.94
            nw = max(1, int(round(loaded.width * scale)))
            nh = max(1, int(round(loaded.height * scale)))
            resized = loaded.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2), resized)
            img = canvas
        except OSError:
            img = None

    if img is None:
        if kind == "bud_left":
            img = _draw_fallback_earbud(size, "left", norm_finish)
        elif kind == "bud_right":
            img = _draw_fallback_earbud(size, "right", norm_finish)
        elif kind == "case":
            img = _draw_fallback_case(size, norm_finish)
        else:
            img = _draw_fallback_hero(size, norm_finish)

    if tint_strength > 0:
        img = _apply_tint(img, hue_deg, tint_strength)

    return pil_to_qpixmap(img)


def load_header_logo_pixmap(size: int = 20, dpr: float = 1.0) -> QPixmap:
    """Return crisp high-DPI earbuds app icon pixmap for the main window titlebar."""
    px = max(16, int(round(size * max(1.0, dpr))))
    ico_png = ASSETS_DIR / "app_icon.png"
    if ico_png.exists():
        raw = QPixmap(str(ico_png))
        if not raw.isNull():
            scaled = raw.scaled(
                px,
                px,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(max(1.0, dpr))
            return scaled
    return make_app_icon().pixmap(size, size)


def make_app_icon(accent_hex: str = "#F4F4F5", is_light: bool = False) -> QIcon:
    """Load bundled earbuds app icon (.ico/.png), falling back to vector ring if missing."""
    ico_path = ASSETS_DIR / "app_icon.ico"
    if ico_path.exists():
        loaded = QIcon(str(ico_path))
        if not loaded.isNull():
            return loaded
    png_path = ASSETS_DIR / "app_icon.png"
    if png_path.exists():
        loaded = QIcon(str(png_path))
        if not loaded.isNull():
            return loaded

    icon = QIcon()
    bg = QColor("#FFFFFF" if is_light else "#141417")
    border = QColor("#C4C4CE" if is_light else "#2E2E36")
    accent = QColor(accent_hex)
    if not accent.isValid():
        accent = QColor("#18181B" if is_light else "#F4F4F5")
    # Ensure ring never disappears into the icon tile background
    lum = 0.299 * accent.redF() + 0.587 * accent.greenF() + 0.114 * accent.blueF()
    if is_light and lum > 0.85:
        accent = QColor("#18181B")
    elif (not is_light) and lum < 0.20:
        accent = QColor("#F4F4F5")

    for sz in (32, 64, 128, 256):
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        margin = sz * 0.06
        p.setBrush(bg)
        p.setPen(QPen(border, max(1.0, sz * 0.04)))
        p.drawRoundedRect(
            QRectF(margin, margin, sz - 2 * margin, sz - 2 * margin),
            sz * 0.24,
            sz * 0.24,
        )

        # Minimal acoustic ring + earbud glyph
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(accent, max(2.0, sz * 0.08), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        inset = sz * 0.24
        p.drawArc(int(inset), int(inset), int(sz - 2 * inset), int(sz - 2 * inset), 40 * 16, 280 * 16)

        p.setBrush(accent)
        p.setPen(Qt.PenStyle.NoPen)
        r = sz * 0.11
        p.drawEllipse(int(sz / 2 - r), int(sz / 2 - r), int(r * 2), int(r * 2))
        p.end()
        icon.addPixmap(pm)
    return icon


def render_tray_icon(
    battery_pct: int | None,
    mode_key: str,
    connected: bool,
    accent_hex: str = "#F4F4F5",
    style: str = "ring",
    is_light: bool = False,
) -> QIcon:
    """Render a sharp High-DPI dynamic QSystemTrayIcon using QPainter."""
    icon = QIcon()
    backing = QColor("#F4F4F7" if is_light else "#0F0F12")
    backing_border = QColor("#C4C4CE" if is_light else "#27272E")
    track_col = QColor("#D4D4DC" if is_light else "#2C2C35")
    text_col = (QColor("#18181B") if is_light else QColor("#F4F4F5")) if connected else QColor("#71717A")
    disconnected_ring = QColor("#9CA3AF" if is_light else "#52525B")
    accent = QColor(accent_hex if connected else disconnected_ring.name())
    mode_colors = {
        "anc": QColor("#0284C7" if is_light else "#38BDF8"),
        "ambient": QColor("#16A34A" if is_light else "#22C55E"),
        "speakthru": QColor("#D97706" if is_light else "#F59E0B"),
        "normal": QColor("#71717A" if is_light else "#A1A1AA"),
    }
    mode_color = mode_colors.get(mode_key, accent) if connected else disconnected_ring

    for sz in (32, 64, 128):
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        s = sz / 64.0

        # Circular backing with subtle edge improves readability on both light & dark taskbars
        p.setBrush(backing)
        p.setPen(QPen(backing_border, max(1.0, 2.0 * s)))
        p.drawEllipse(int(2 * s), int(2 * s), int(60 * s), int(60 * s))

        if style == "earbud":
            # Minimal stem earbud glyph + bottom-right battery/status dot
            bud_col = (QColor("#18181B") if is_light else QColor("#F4F4F5")) if connected else QColor("#71717A")
            p.setBrush(bud_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(int(12 * s), int(12 * s), int(23 * s), int(21 * s))
            stem = QPainterPath()
            stem.moveTo(22 * s, 25 * s)
            stem.lineTo(31 * s, 25 * s)
            stem.lineTo(33 * s, 50 * s)
            stem.lineTo(25 * s, 51 * s)
            stem.closeSubpath()
            p.drawPath(stem)
            # Battery / mode dot
            dot_col = QColor("#EF4444") if (battery_pct is not None and battery_pct <= 20) else accent
            p.setBrush(dot_col)
            p.setPen(QPen(backing, max(1.5, 3 * s)))
            p.drawEllipse(int(36 * s), int(35 * s), int(18 * s), int(18 * s))

        elif style == "mode_dot":
            # Outer ring colored by active listening mode + inner center dot
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(track_col, max(2.0, 5.5 * s)))
            p.drawEllipse(int(8 * s), int(8 * s), int(48 * s), int(48 * s))
            p.setPen(QPen(mode_color, max(2.0, 5.5 * s), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = int(360 * 16) if battery_pct is None else int(360 * 16 * max(0.05, battery_pct / 100.0))
            p.drawArc(int(8 * s), int(8 * s), int(48 * s), int(48 * s), 90 * 16, -span)
            p.setBrush(mode_color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(int(21 * s), int(21 * s), int(22 * s), int(22 * s))

        else:
            # Default: Crisp Battery % Ring
            track_pen = QPen(track_col, max(2.0, 6.0 * s))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(track_pen)
            p.drawEllipse(int(7 * s), int(7 * s), int(50 * s), int(50 * s))

            ring_color = QColor("#EF4444") if (connected and battery_pct is not None and battery_pct <= 20) else accent
            if battery_pct is not None and battery_pct > 0:
                arc_pen = QPen(ring_color, max(2.0, 6.0 * s), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                p.setPen(arc_pen)
                span = int(360 * 16 * (max(0, min(100, battery_pct)) / 100.0))
                p.drawArc(int(7 * s), int(7 * s), int(50 * s), int(50 * s), 90 * 16, -span)

            label = "--" if battery_pct is None else ("100" if battery_pct >= 100 else str(battery_pct))
            font_px = int((18 if len(label) >= 3 else 24) * s)
            font = p.font()
            font.setFamily("Segoe UI")
            font.setBold(True)
            font.setPixelSize(max(8, font_px))
            p.setFont(font)
            p.setPen(text_col)
            p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, label)

        p.end()
        icon.addPixmap(pm)

    return icon


def remove_alpha_artifacts(path: Path) -> bool:
    """Validate an imported PNG/WebP/JPG image before copying/saving."""
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


def get_tray_asset_summary() -> dict[str, Any]:
    """Return status of local studio PNG assets for reporting/UI."""
    files = (
        "buds_black.png",
        "buds_white.png",
        "bud_left_black.png",
        "bud_right_black.png",
        "case_black.png",
        "bud_left_white.png",
        "bud_right_white.png",
        "case_white.png",
    )
    present = [f for f in files if (ASSETS_DIR / f).exists()]
    return {"assets_dir": str(ASSETS_DIR), "present": present, "complete": len(present) == len(files)}
