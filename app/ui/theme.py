"""Centralized Dark / Light / System palette and dynamic QSS stylesheet builder."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtGui import QColor, QPalette

from app.core.config_manager import BUNDLE_DIR

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

STATUS_CONNECTED = "#22C55E"
STATUS_DEMO = "#38BDF8"
STATUS_CONNECTING = "#F59E0B"
STATUS_BUSY = "#F97316"
STATUS_DISCONNECTED = "#71717A"
STATUS_DANGER = "#EF4444"

ACCENT_SWATCHES: list[tuple[str, str]] = [
    ("Monochrome", "#F4F4F5"),
    ("Emerald", "#22C55E"),
    ("boAt Crimson", "#DC2626"),
    ("Arctic", "#38BDF8"),
    ("Amber", "#F59E0B"),
    ("Violet", "#A78BFA"),
    ("Titanium", "#A1A1AA"),
]


@dataclass(frozen=True, slots=True)
class ThemePalette:
    name: str              # 'dark' | 'light'
    is_light: bool
    bg_base: str
    bg_panel: str
    bg_card: str
    bg_elevated: str
    bg_hover: str
    bg_input: str
    border_subtle: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_muted: str
    track_bg: str
    grid_line: str
    zero_line: str
    ring_inner_top: str
    ring_inner_bot: str
    ring_inner_dim: str
    info_banner_bg: str
    scrollbar_handle: str
    scrollbar_hover: str
    switch_off_bg: str
    switch_off_border: str
    switch_off_thumb: str
    disabled_fg: str
    log_tx: str
    log_rx: str
    log_ble: str
    log_sys: str


DARK_PALETTE = ThemePalette(
    name="dark",
    is_light=False,
    bg_base="#0A0A0C",        # Deep Black base
    bg_panel="#0D0D10",       # Black panel
    bg_card="#1A1D22",        # Gunmetal card surface
    bg_elevated="#242830",    # Gunmetal elevated / hover
    bg_hover="#2D323B",       # Gunmetal hover
    bg_input="#0D0D10",       # Deep Black input
    border_subtle="#323741",  # Gunmetal 1px subtle border
    border_strong="#414754",  # Gunmetal strong border
    text_primary="#F4F4F5",
    text_secondary="#A1A1AA",
    text_muted="#71717A",
    track_bg="#2A2F39",
    grid_line="#20242C",
    zero_line="#464D5B",
    ring_inner_top="#22262E",
    ring_inner_bot="#121418",
    ring_inner_dim="#181B20",
    info_banner_bg="rgba(255, 255, 255, 10)",
    scrollbar_handle="#323741",
    scrollbar_hover="#454C59",
    switch_off_bg="#1E222A",
    switch_off_border="#424856",
    switch_off_thumb="#D4D4D8",
    disabled_fg="#52525B",
    log_tx="#38BDF8",
    log_rx="#22C55E",
    log_ble="#A78BFA",
    log_sys="#F59E0B",
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    is_light=True,
    bg_base="#F2F2F5",        # Zinc White base
    bg_panel="#E8E8ED",       # Zinc White sidebar / header
    bg_card="#FFFFFF",        # Pure White primary card
    bg_elevated="#E4E4EA",    # Zinc White elevated / muted pills
    bg_hover="#DCDCE3",       # Zinc White hover
    bg_input="#FFFFFF",       # Pure White input
    border_subtle="#DCDCE3",  # Zinc White 1px subtle border
    border_strong="#C4C4CE",  # Zinc White strong border
    text_primary="#18181B",   # Crisp charcoal ink
    text_secondary="#52525B",
    text_muted="#71717A",
    track_bg="#DCDCE3",
    grid_line="#E4E4EA",
    zero_line="#A1A1AA",
    ring_inner_top="#FFFFFF",
    ring_inner_bot="#F2F2F5",
    ring_inner_dim="#EBEBF0",
    info_banner_bg="rgba(24, 24, 27, 10)",
    scrollbar_handle="#C8C8D2",
    scrollbar_hover="#A6A6B4",
    switch_off_bg="#E4E4EA",
    switch_off_border="#C4C4CE",
    switch_off_thumb="#FFFFFF",
    disabled_fg="#A1A1AA",
    log_tx="#0284C7",
    log_rx="#15803D",
    log_ble="#6D28D9",
    log_sys="#B45309",
)

# Backwards-compatible default aliases for modules importing constants
BG_BASE = DARK_PALETTE.bg_base
BG_PANEL = DARK_PALETTE.bg_panel
BG_CARD = DARK_PALETTE.bg_card
BG_ELEVATED = DARK_PALETTE.bg_elevated
BG_INPUT = DARK_PALETTE.bg_input
BORDER_SUBTLE = DARK_PALETTE.border_subtle
BORDER_STRONG = DARK_PALETTE.border_strong
TEXT_PRIMARY = DARK_PALETTE.text_primary
TEXT_SECONDARY = DARK_PALETTE.text_secondary
TEXT_MUTED = DARK_PALETTE.text_muted


def detect_windows_light_theme() -> bool:
    """Return True if Windows AppsUseLightTheme registry key is set to 1."""
    if winreg is None or sys.platform != "win32":
        return False
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(int(val) == 1)
    except OSError:
        return False


def resolve_palette(theme_mode: str = "dark") -> ThemePalette:
    mode = (theme_mode or "dark").strip().lower()
    if mode == "light":
        return LIGHT_PALETTE
    if mode == "system":
        return LIGHT_PALETTE if detect_windows_light_theme() else DARK_PALETTE
    return DARK_PALETTE


def effective_accent(accent_hex: str, palette: ThemePalette) -> str:
    """Guarantee monochrome white/ink accents stay legible in both Dark and Light themes."""
    c = QColor(accent_hex)
    if not c.isValid():
        return "#18181B" if palette.is_light else "#F4F4F5"
    norm = c.name().upper()
    lum = 0.299 * c.redF() + 0.587 * c.greenF() + 0.114 * c.blueF()
    sat = c.hsvSaturationF()
    # Low-saturation near-white on Light mode -> dark ink; near-black on Dark mode -> crisp white
    if palette.is_light and sat < 0.15 and lum > 0.85:
        return "#18181B"
    if (not palette.is_light) and sat < 0.15 and lum < 0.20:
        return "#F4F4F5"
    return norm


def contrast_text_for(hex_color: str) -> str:
    """Choose dark or light text color for crisp legibility on an accent fill."""
    c = QColor(hex_color)
    if not c.isValid():
        return "#0B0B0D"
    lum = 0.299 * c.redF() + 0.587 * c.greenF() + 0.114 * c.blueF()
    return "#0B0B0D" if lum > 0.58 else "#F8FAFC"


def accent_soft_rgba(hex_color: str, alpha: int = 34) -> str:
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#F4F4F5")
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def _chevron_svg_url(is_light: bool) -> str:
    from app.core.paths import resource_path

    name = "chevron_down_light.svg" if is_light else "chevron_down_dark.svg"
    p = resource_path(Path("assets") / "icons" / name)
    return str(p).replace("\\", "/")


def build_qpalette(pal: ThemePalette, accent_hex: str = "#F4F4F5") -> QPalette:
    """Build a synchronized Qt QPalette matching the active Black/Gunmetal or White/Zinc White theme."""
    eff = effective_accent(accent_hex, pal)
    on_acc = contrast_text_for(eff)
    qp = QPalette()
    base = QColor(pal.bg_base)
    inp = QColor(pal.bg_input)
    card = QColor(pal.bg_card)
    elev = QColor(pal.bg_elevated)
    txt = QColor(pal.text_primary)
    muted = QColor(pal.text_muted)
    acc = QColor(eff)
    on_c = QColor(on_acc)
    border = QColor(pal.border_subtle)
    strong = QColor(pal.border_strong)

    qp.setColor(QPalette.ColorRole.Window, base)
    qp.setColor(QPalette.ColorRole.WindowText, txt)
    qp.setColor(QPalette.ColorRole.Base, inp)
    qp.setColor(QPalette.ColorRole.AlternateBase, card)
    qp.setColor(QPalette.ColorRole.ToolTipBase, elev)
    qp.setColor(QPalette.ColorRole.ToolTipText, txt)
    qp.setColor(QPalette.ColorRole.Text, txt)
    qp.setColor(QPalette.ColorRole.Button, elev)
    qp.setColor(QPalette.ColorRole.ButtonText, txt)
    qp.setColor(QPalette.ColorRole.BrightText, on_c)
    qp.setColor(QPalette.ColorRole.Highlight, acc)
    qp.setColor(QPalette.ColorRole.HighlightedText, on_c)
    qp.setColor(QPalette.ColorRole.Mid, border)
    qp.setColor(QPalette.ColorRole.Dark, strong)
    qp.setColor(QPalette.ColorRole.Light, card)
    qp.setColor(QPalette.ColorRole.PlaceholderText, muted)
    return qp


def repolish_widget_tree(root, pal: ThemePalette | None = None, accent_hex: str | None = None) -> None:
    """Synchronously unpolish, re-polish, update QPalette, and repaint an entire QWidget tree (including hidden tabs & scroll viewports)."""
    if root is None:
        return
    try:
        from PyQt6.QtWidgets import QScrollArea, QStackedWidget, QWidget

        qpal = build_qpalette(pal, accent_hex or "#F4F4F5") if pal is not None else None
        visited: set[int] = set()
        stack: list[QWidget] = [root]

        while stack:
            w = stack.pop()
            wid = id(w)
            if wid in visited:
                continue
            visited.add(wid)

            if pal is not None and hasattr(w, "apply_theme") and callable(w.apply_theme):
                try:
                    w.apply_theme(pal)
                except Exception:
                    pass
            st = w.style()
            if st is not None:
                st.unpolish(w)
                st.polish(w)
            if qpal is not None:
                w.setPalette(qpal)
            w.update()

            if isinstance(w, QScrollArea):
                vp = w.viewport()
                if vp is not None:
                    stack.append(vp)
                inner = w.widget()
                if inner is not None:
                    stack.append(inner)
            if isinstance(w, QStackedWidget):
                for idx in range(w.count()):
                    pg = w.widget(idx)
                    if pg is not None:
                        stack.append(pg)
            for child in w.findChildren(QWidget):
                if id(child) not in visited:
                    stack.append(child)

        if hasattr(root, "isVisible") and root.isVisible():
            root.repaint()
    except Exception:
        pass


def build_stylesheet(accent_hex: str = "#F4F4F5", theme_mode: str = "dark") -> str:
    """Generate the complete application QSS tailored to the chosen theme and accent color."""
    pal = resolve_palette(theme_mode)
    accent = effective_accent(accent_hex, pal)
    on_accent = contrast_text_for(accent)
    accent_soft = accent_soft_rgba(accent, 28 if pal.is_light else 32)
    accent_border = accent_soft_rgba(accent, 130 if pal.is_light else 115)
    hover_primary = pal.text_primary
    chevron_url = _chevron_svg_url(pal.is_light)

    return f"""
    QWidget {{
        font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
        color: {pal.text_primary};
        background: transparent;
        outline: none;
    }}

    QFrame#WindowShell {{
        background-color: {pal.bg_base};
        border: 1px solid {pal.border_subtle};
        border-radius: 14px;
    }}

    QFrame#WindowShell[maximized="true"] {{
        border: none;
        border-radius: 0px;
    }}

    QFrame#TitleBar {{
        background-color: {pal.bg_panel};
        border-bottom: 1px solid {pal.border_subtle};
        border-top-left-radius: 14px;
        border-top-right-radius: 14px;
    }}

    QFrame#TitleBar[maximized="true"] {{
        border-top-left-radius: 0px;
        border-top-right-radius: 0px;
    }}

    QFrame#Sidebar {{
        background-color: {pal.bg_panel};
        border-right: 1px solid {pal.border_subtle};
        border-bottom-left-radius: 14px;
    }}

    QFrame#Sidebar[maximized="true"] {{
        border-bottom-left-radius: 0px;
    }}

    QFrame#Card {{
        background-color: {pal.bg_card};
        border: 1px solid {pal.border_subtle};
        border-radius: 12px;
    }}

    QFrame#CardElevated {{
        background-color: {pal.bg_elevated};
        border: 1px solid {pal.border_strong};
        border-radius: 10px;
    }}

    QFrame#Badge {{
        background-color: {pal.bg_elevated};
        border: 1px solid {pal.border_subtle};
        border-radius: 10px;
    }}

    QFrame#InfoBanner {{
        background-color: {pal.info_banner_bg};
        border: 1px solid {pal.border_subtle};
        border-radius: 10px;
    }}

    QFrame#WarnBanner {{
        background-color: rgba(245, 158, 11, {'30' if pal.is_light else '24'});
        border: 1px solid rgba(245, 158, 11, {'120' if pal.is_light else '95'});
        border-radius: 10px;
    }}

    QFrame#DangerBanner {{
        background-color: rgba(239, 68, 68, {'24' if pal.is_light else '28'});
        border: 1px solid rgba(239, 68, 68, 115);
        border-radius: 10px;
    }}

    QLabel#PageTitle {{
        font-size: 20px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#SectionTitle {{
        font-size: 13px;
        font-weight: 600;
        color: {pal.text_primary};
        letter-spacing: 0.2px;
    }}

    QLabel#Subtitle {{
        font-size: 12px;
        color: {pal.text_secondary};
    }}

    QLabel#Muted {{
        font-size: 11px;
        color: {pal.text_muted};
    }}

    QLabel#MicroHeading {{
        font-size: 10px;
        font-weight: 600;
        color: {pal.text_muted};
        letter-spacing: 0.8px;
    }}

    QLabel#MonoSmall {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 11px;
        color: {pal.text_secondary};
    }}

    QLabel#StatValue {{
        font-size: 15px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#HeroTitle {{
        font-size: 19px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#TitleBarText {{
        font-size: 12px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#SidebarConnTitle {{
        font-size: 11px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#DeviceRowTitle {{
        font-size: 12px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#GestureKey {{
        font-size: 12px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#BigValue {{
        font-size: 26px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#FlyoutTitle {{
        font-size: 13px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#FlyoutSubTitle {{
        font-size: 12px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel#HeroArtFrame {{
        background: qradialgradient(cx:0.5, cy:0.45, radius:0.58,
            stop:0 {pal.ring_inner_top}, stop:1 {pal.ring_inner_bot});
        border: 1px solid {pal.border_subtle};
        border-radius: 59px;
    }}

    QLabel#ThumbFrame {{
        background: {pal.ring_inner_bot};
        border: 1px solid {pal.border_subtle};
        border-radius: 23px;
    }}

    QLabel#PreviewFrame {{
        background: {pal.bg_panel};
        border: 1px solid {pal.border_subtle};
        border-radius: 12px;
    }}

    QPushButton#NavButton {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        color: {pal.text_secondary};
        font-size: 13px;
        font-weight: 500;
        padding: 9px 12px;
        text-align: left;
    }}

    QPushButton#NavButton:hover {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
    }}

    QPushButton#NavButton:checked {{
        background-color: {accent_soft};
        border: 1px solid {accent_border};
        color: {pal.text_primary};
        font-weight: 600;
    }}

    QPushButton#TitleIconBtn {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 6px;
        color: {pal.text_secondary};
        font-size: 11px;
        font-weight: 500;
        padding: 0px;
    }}

    QPushButton#TitleIconBtn:hover {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
    }}

    QPushButton#TitleIconBtn:checked {{
        background-color: {accent_soft};
        border: 1px solid {accent_border};
        color: {pal.text_primary};
    }}

    QPushButton#TitleCloseBtn {{
        background-color: transparent;
        border: none;
        border-radius: 6px;
        color: {pal.text_secondary};
        font-size: 12px;
    }}

    QPushButton#TitleCloseBtn:hover {{
        background-color: #DC2626;
        color: #FFFFFF;
    }}

    QPushButton#PrimaryBtn {{
        background-color: {accent};
        color: {on_accent};
        border: none;
        border-radius: 8px;
        font-size: 12px;
        font-weight: 600;
        padding: 8px 14px;
    }}

    QPushButton#PrimaryBtn:hover {{
        background-color: {accent};
        border: 1px solid {hover_primary};
    }}

    QPushButton#PrimaryBtn:disabled {{
        background-color: {pal.bg_elevated};
        color: {pal.text_muted};
        border: 1px solid {pal.border_subtle};
    }}

    QPushButton#SecondaryBtn {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
        border: 1px solid {pal.border_subtle};
        border-radius: 8px;
        font-size: 12px;
        font-weight: 500;
        padding: 7px 13px;
    }}

    QPushButton#SecondaryBtn:hover {{
        background-color: {pal.bg_hover};
        border: 1px solid {pal.border_strong};
    }}

    QPushButton#SecondaryBtn:disabled {{
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QPushButton#SegmentBtn {{
        background-color: {pal.bg_input};
        color: {pal.text_secondary};
        border: 1px solid {pal.border_subtle};
        border-radius: 8px;
        font-size: 12px;
        font-weight: 500;
        padding: 7px 14px;
    }}

    QPushButton#SegmentBtn:hover {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
    }}

    QPushButton#SegmentBtn:checked {{
        background-color: {accent};
        color: {on_accent};
        border: 1px solid {accent};
        font-weight: 600;
    }}

    QPushButton#ChipBtn {{
        background-color: {pal.bg_card};
        color: {pal.text_secondary};
        border: 1px solid {pal.border_subtle};
        border-radius: 7px;
        font-size: 11px;
        font-weight: 500;
        padding: 5px 10px;
    }}

    QPushButton#ChipBtn:hover {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
    }}

    QPushButton#ChipBtn:checked {{
        background-color: {accent_soft};
        border: 1px solid {accent_border};
        color: {pal.text_primary};
    }}

    QLineEdit {{
        background-color: {pal.bg_input};
        border: 1px solid {pal.border_subtle};
        border-radius: 8px;
        color: {pal.text_primary};
        padding: 7px 10px;
        font-size: 12px;
        selection-background-color: {accent};
        selection-color: {on_accent};
    }}

    QLineEdit:focus {{
        border: 1px solid {accent_border};
    }}

    QComboBox {{
        background-color: {pal.bg_input};
        border: 1px solid {pal.border_subtle};
        border-radius: 8px;
        color: {pal.text_primary};
        padding: 6px 28px 6px 10px;
        font-size: 12px;
        min-height: 20px;
    }}

    QComboBox:hover {{
        border: 1px solid {pal.border_strong};
    }}

    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        border: none;
        width: 24px;
        right: 4px;
    }}

    QComboBox::down-arrow {{
        image: url("{chevron_url}");
        width: 12px;
        height: 12px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {pal.bg_card};
        border: 1px solid {pal.border_strong};
        border-radius: 8px;
        color: {pal.text_primary};
        selection-background-color: {pal.bg_elevated};
        selection-color: {pal.text_primary};
        padding: 4px;
    }}

    QSlider::groove:horizontal {{
        background: {pal.track_bg};
        height: 6px;
        border-radius: 3px;
    }}

    QSlider::sub-page:horizontal {{
        background: {accent};
        height: 6px;
        border-radius: 3px;
    }}

    QSlider::handle:horizontal {{
        background: {pal.bg_card if pal.is_light else pal.text_primary};
        border: 2px solid {accent};
        width: 14px;
        height: 14px;
        margin: -6px 0;
        border-radius: 9px;
    }}

    QSlider::handle:horizontal:hover {{
        background: {pal.text_primary if not pal.is_light else '#FFFFFF'};
    }}

    QTextEdit#PacketLog {{
        background-color: {pal.bg_input};
        border: 1px solid {pal.border_subtle};
        border-radius: 10px;
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 11px;
        padding: 8px;
        color: {pal.text_primary};
    }}

    QScrollArea {{
        border: none;
        background: transparent;
    }}

    QScrollArea > QWidget > QWidget {{
        background: transparent;
    }}

    QStackedWidget {{
        background: transparent;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}

    QScrollBar::handle:vertical {{
        background: {pal.scrollbar_handle};
        border-radius: 4px;
        min-height: 28px;
    }}

    QScrollBar::handle:vertical:hover {{
        background: {pal.scrollbar_hover};
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}

    QMenu {{
        background-color: {pal.bg_card};
        border: 1px solid {pal.border_strong};
        border-radius: 10px;
        padding: 6px;
        color: {pal.text_primary};
        font-size: 12px;
    }}

    QMenu::item {{
        padding: 7px 18px 7px 12px;
        border-radius: 6px;
    }}

    QMenu::item:selected {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
    }}

    QMenu::item:disabled {{
        color: {pal.text_muted};
    }}

    QMenu::separator {{
        height: 1px;
        background-color: {pal.border_subtle};
        margin: 5px 8px;
    }}

    QToolTip {{
        background-color: {pal.bg_elevated};
        color: {pal.text_primary};
        border: 1px solid {pal.border_strong};
        border-radius: 6px;
        padding: 5px 8px;
        font-size: 11px;
    }}

    QFrame#FlyoutShell {{
        background-color: {pal.bg_base};
        border: 1px solid {pal.border_strong};
        border-radius: 14px;
    }}
    """
