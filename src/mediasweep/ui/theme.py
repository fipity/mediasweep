"""The design system: every colour, size, radius, font size and duration the UI uses.

Nothing else in ui/ hard-codes a colour (tests/test_theme.py checks). Widgets use:

- the generated stylesheet (roles: setProperty("role", "muted" | "title" | ...), buttons with
  setProperty("kind", "primary" | "flat" | "danger"));
- colour(name) / brush(name) / span(text, name) for painted widgets, item brushes and rich text;
- manager().changed to repaint or re-colour icons when the theme switches.

The theme follows Ubuntu's light/dark setting (Qt reads it from the desktop portal) and
switches live; Settings can force Light or Dark. Text colours meet WCAG AA (4.5:1) on every
background they're used on, in both themes (checked by contrast() in the tests).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, fields

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontDatabase, QGuiApplication, QPalette


@dataclass(frozen=True)
class Colours:
    window: str          # page background
    sidebar: str
    card: str            # cards, lists, inputs
    card_hover: str
    raised: str          # buttons
    border: str
    border_strong: str
    text: str
    muted: str           # secondary text
    faint: str           # disabled text, placeholders (not for reading)
    accent: str          # teal: primary buttons, selection, progress, focus ring, active sidebar item
    accent_hover: str
    on_accent: str       # text on accent
    keep: str            # green: keep / safe
    trash: str           # red: will be trashed
    review: str          # amber: guessed / needs review
    info: str            # blue: info / will be moved
    canvas: str          # behind photos (compare, Quick Look)
    map_bg: str
    map_grid: str
    shadow_rgb: str      # card shadow colour (drawn at a few low opacities)
    # categories in charts (not text; each also has a label)
    cat_photos: str
    cat_videos: str
    cat_music: str
    cat_documents: str
    cat_archives: str
    cat_other: str
    cat_mixed: str       # a block map folder with no main kind
    cat_smaller: str     # the block map's "N smaller" block
    free: str            # free space in usage bars


LIGHT = Colours(
    window="#F6F6F8", sidebar="#EDEDF1", card="#FFFFFF", card_hover="#F3F3F6", raised="#FFFFFF",
    border="#DCDCE2", border_strong="#C4C4CC", text="#1B1B1F", muted="#5C5C66", faint="#9A9AA3",
    accent="#0D6D65", accent_hover="#0A5A53", on_accent="#FFFFFF",
    keep="#13703A", trash="#B8231A", review="#8C5200", info="#1D5FD1",
    canvas="#2A2A2E", map_bg="#EEF2F5", map_grid="#C9D3DC", shadow_rgb="#141428",
    cat_photos="#0D9488", cat_videos="#5F62F0", cat_music="#D97706", cat_documents="#2563EB",
    cat_archives="#9333EA", cat_other="#8A8A94", cat_mixed="#5B7083", cat_smaller="#C4C4CC", free="#E4E4EA",
)
DARK = Colours(
    window="#16161A", sidebar="#1D1D22", card="#24242A", card_hover="#2C2C33", raised="#2C2C33",
    border="#3A3A42", border_strong="#4A4A54", text="#EDEDF0", muted="#A3A3AD", faint="#6E6E78",
    accent="#2DD4BF", accent_hover="#5EEAD4", on_accent="#062A26",
    keep="#4ADE80", trash="#FF7A70", review="#FBBF24", info="#7DB3FF",
    canvas="#101012", map_bg="#1F2328", map_grid="#3A424B", shadow_rgb="#000000",
    cat_photos="#2DD4BF", cat_videos="#818CF8", cat_music="#FBBF24", cat_documents="#60A5FA",
    cat_archives="#C084FC", cat_other="#8A8A94", cat_mixed="#7C8EA0", cat_smaller="#4A4A54", free="#34343C",
)

SPACE = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 24, "xxl": 32, "xxxl": 48}
RADIUS = {"small": 6, "card": 10, "overlay": 12}
TYPE = {  # px, weight
    "display": (28, 600), "title": (22, 600), "heading": (16, 600), "body": (14, 400), "small": (12.5, 400),
}
MOTION_MS = {"page": 160, "expand": 180, "toast": 180}
SIDEBAR_WIDTH = {"full": 232, "compact": 60}
COMPACT_BELOW = 1100  # window width (px) under which the sidebar shows icons only
UI_FONTS = ("Ubuntu Sans", "Ubuntu", "Inter")
MONO_FONTS = ("Ubuntu Sans Mono", "Ubuntu Mono", "monospace")

# Text pairs that must reach WCAG AA (4.5:1): (foreground, background)
TEXT_PAIRS = [(fg, bg) for bg in ("window", "sidebar", "card") for fg in
              ("text", "muted", "accent", "keep", "trash", "review", "info")] + [("on_accent", "accent")]
BADGE_TINT = 0.10  # badge background = its colour at 10 % over the card


# --- colour maths --------------------------------------------------------------------------

def _rgb(hex_: str) -> tuple[int, int, int]:
    h = hex_.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix(fg: str, bg: str, amount: float) -> str:
    """fg at `amount` opacity over bg, as a hex colour."""
    a, b = _rgb(fg), _rgb(bg)
    return "#" + "".join(f"{round(x * amount + y * (1 - amount)):02X}" for x, y in zip(a, b))


def _lum(hex_: str) -> float:
    def ch(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _rgb(hex_)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# --- the live theme ----------------------------------------------------------------------------

class ThemeManager(QObject):
    """Holds the current palette, applies it to the app and follows the desktop."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.mode = "system"
        self.dark = False
        self.c: Colours = LIGHT
        self._app = None

    # which theme --------------------------------------------------------------------------
    def install(self, app, mode: str = "system") -> None:
        self._app = app
        app.setStyle("Fusion")  # draws everything from our palette, the same on every desktop
        _pick_font(app)
        app.styleHints().colorSchemeChanged.connect(self._system_changed)
        self.set_mode(mode)

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in ("system", "light", "dark") else "system"
        dark = (self.mode == "dark" or (self.mode == "system" and self._system_is_dark()))
        self._apply(dark)

    def _system_is_dark(self) -> bool:
        hints = QGuiApplication.styleHints()
        scheme = hints.colorScheme()
        if scheme == Qt.ColorScheme.Unknown:
            return False
        return scheme == Qt.ColorScheme.Dark

    def _system_changed(self, scheme) -> None:
        if self.mode == "system":
            self._apply(scheme == Qt.ColorScheme.Dark)

    def _apply(self, dark: bool) -> None:
        self.dark = dark
        self.c = DARK if dark else LIGHT
        if self._app is not None:
            self._app.setPalette(palette(self.c))
            self._app.setStyleSheet(stylesheet(self.c))
        self.changed.emit()

    # motion ----------------------------------------------------------------------------------
    def reduced_motion(self) -> bool:
        try:
            hints = QGuiApplication.styleHints()
            acc = hints.accessibility()
            if acc.motionPreference() == Qt.MotionPreference.ReducedMotion:
                return True
        except (AttributeError, RuntimeError):
            pass
        return not _gnome_animations()

    def ms(self, what: str) -> int:
        return 0 if self.reduced_motion() else MOTION_MS[what]


_gnome_anim: bool | None = None


def _gnome_animations() -> bool:
    """GNOME's 'enable-animations' (Settings › Accessibility › Reduce animation). Read once."""
    global _gnome_anim
    if _gnome_anim is None:
        try:
            r = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "enable-animations"],
                               capture_output=True, text=True, timeout=2)
            _gnome_anim = r.stdout.strip() != "false"
        except (OSError, subprocess.SubprocessError):
            _gnome_anim = True
    return _gnome_anim


def _pick_font(app) -> None:
    """Keep the desktop's UI font; only when it isn't a known UI font (e.g. offscreen) pick Ubuntu Sans."""
    font = app.font()
    if font.family() in UI_FONTS:
        return
    families = set(QFontDatabase.families())
    for fam in UI_FONTS:
        if fam in families:
            f = QFont(fam)
            f.setPointSizeF(11)
            app.setFont(f)
            return


def mono_family() -> str:
    families = set(QFontDatabase.families())
    return next((f for f in MONO_FONTS if f in families), "monospace")


_manager: ThemeManager | None = None


def manager() -> ThemeManager:
    global _manager
    if _manager is None:
        _manager = ThemeManager()
    return _manager


def install(app, mode: str = "system") -> ThemeManager:
    m = manager()
    m.install(app, mode)
    return m


def colours() -> Colours:
    return manager().c


def colour(name: str) -> QColor:
    return QColor(getattr(manager().c, name))


def hex_(name: str) -> str:
    return getattr(manager().c, name)


def brush(name: str) -> QBrush:
    return QBrush(colour(name))


def tint(name: str, amount: float = BADGE_TINT) -> QColor:
    c = manager().c
    return QColor(mix(getattr(c, name), c.card, amount))


def span(text: str, name: str, bold: bool = False) -> str:
    """Rich text in a semantic colour (only for text set when the theme can't change under it;
    otherwise use a role property so it switches live)."""
    weight = "; font-weight: 600" if bold else ""
    return f"<span style='color:{hex_(name)}{weight}'>{text}</span>"


def set_role(widget, role: str) -> None:
    """Style a label/widget by role: muted, small, title, heading, display, keep, trash, review, info, mono."""
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def set_kind(button, kind: str) -> None:
    """Button kinds: primary (teal), danger (red), flat (no frame), or "" for the normal button."""
    button.setProperty("kind", kind)
    button.style().unpolish(button)
    button.style().polish(button)


# --- palette and stylesheet --------------------------------------------------------------------

def palette(c: Colours) -> QPalette:
    p = QPalette()
    for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        p.setColor(group, QPalette.Window, QColor(c.window))
        p.setColor(group, QPalette.Base, QColor(c.card))
        p.setColor(group, QPalette.AlternateBase, QColor(c.card_hover))
        p.setColor(group, QPalette.Button, QColor(c.raised))
        p.setColor(group, QPalette.Mid, QColor(c.border))
        p.setColor(group, QPalette.Dark, QColor(c.border_strong))
        p.setColor(group, QPalette.Light, QColor(c.card))
        p.setColor(group, QPalette.Midlight, QColor(c.card_hover))
        p.setColor(group, QPalette.Shadow, QColor(c.border_strong))
        p.setColor(group, QPalette.Highlight, QColor(c.accent))
        p.setColor(group, QPalette.HighlightedText, QColor(c.on_accent))
        p.setColor(group, QPalette.Link, QColor(c.accent))
        p.setColor(group, QPalette.LinkVisited, QColor(c.accent))
        p.setColor(group, QPalette.ToolTipBase, QColor(c.card))
        p.setColor(group, QPalette.ToolTipText, QColor(c.text))
        p.setColor(group, QPalette.PlaceholderText, QColor(c.faint))
        p.setColor(group, QPalette.Accent, QColor(c.accent))
        text = c.faint if group == QPalette.Disabled else c.text
        for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.BrightText):
            p.setColor(group, role, QColor(text))
    return p


def stylesheet(c: Colours) -> str:
    r, s = RADIUS, SPACE
    t = {k: f"font-size: {v[0]}px; font-weight: {v[1]};" for k, v in TYPE.items()}
    sel_bg = mix(c.accent, c.card, 0.18)
    return f"""
QWidget {{ color: {c.text}; }}
QMainWindow, QDialog {{ background: {c.window}; }}
QToolTip {{ background: {c.card}; color: {c.text}; border: 1px solid {c.border}; border-radius: {r['small']}px;
           padding: 4px 8px; }}

/* text roles */
QLabel[role="display"] {{ {t['display']} }}
QLabel[role="title"] {{ {t['title']} }}
QLabel[role="heading"] {{ {t['heading']} }}
QLabel[role="muted"] {{ color: {c.muted}; }}
QLabel[role="small"] {{ color: {c.muted}; {t['small']} }}
QLabel[role="keep"] {{ color: {c.keep}; }}
QLabel[role="trash"] {{ color: {c.trash}; }}
QLabel[role="review"] {{ color: {c.review}; }}
QLabel[role="info"] {{ color: {c.info}; }}
QLabel[role="stat"] {{ font-size: 24px; font-weight: 600; }}

/* surfaces */
QWidget[surface="sidebar"] {{ background: {c.sidebar}; border-right: 1px solid {c.border}; }}
QWidget[surface="page"] {{ background: {c.window}; }}
QLabel[surface="well"] {{ background: {c.sidebar}; border-radius: {r['small']}px; }}
QFrame[surface="strip"] {{ background: {c.card}; border: 1px solid {c.border}; border-radius: {r['card']}px; }}

/* buttons */
QPushButton, QToolButton {{
    background: {c.raised}; color: {c.text}; border: 1px solid {c.border_strong};
    border-radius: {r['small']}px; padding: 6px 12px; min-height: 20px;
}}
QToolButton {{ padding: 5px 8px; }}
QPushButton:hover, QToolButton:hover {{ background: {c.card_hover}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {c.border}; }}
QPushButton:focus, QToolButton:focus {{ border: 2px solid {c.accent}; padding: 5px 11px; }}
QToolButton:focus {{ padding: 4px 7px; }}
QPushButton:disabled, QToolButton:disabled {{ color: {c.faint}; border-color: {c.border}; background: {c.window}; }}
QPushButton[kind="primary"] {{ background: {c.accent}; color: {c.on_accent}; border: 1px solid {c.accent};
                              font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: {c.accent_hover}; border-color: {c.accent_hover}; }}
QPushButton[kind="primary"]:focus {{ border: 2px solid {c.text}; }}
QPushButton[kind="primary"]:disabled {{ background: {c.border}; border-color: {c.border}; color: {c.faint}; }}
QToolButton[kind="flat"]::menu-indicator {{ image: none; width: 0; }}
QPushButton[kind="segment"] {{ border-radius: 0; padding: 5px 14px; background: {c.card}; margin-left: -1px; }}
QPushButton[kind="segment"][pos="first"] {{ border-top-left-radius: {r['small']}px;
    border-bottom-left-radius: {r['small']}px; margin-left: 0; }}
QPushButton[kind="segment"][pos="last"] {{ border-top-right-radius: {r['small']}px;
    border-bottom-right-radius: {r['small']}px; }}
QPushButton[kind="segment"]:checked {{ background: {mix(c.accent, c.card, BADGE_TINT * 1.6)}; color: {c.text};
    border-color: {c.accent}; font-weight: 600; }}
QPushButton[kind="danger"] {{ color: {c.trash}; border-color: {c.trash}; font-weight: 600; }}
QPushButton[kind="flat"], QToolButton[kind="flat"] {{ background: transparent; border: 1px solid transparent; }}
QPushButton[kind="flat"]:hover, QToolButton[kind="flat"]:hover {{ background: {c.card_hover}; }}
QToolButton[kind="flat"]:checked {{ background: {mix(c.accent, c.window, BADGE_TINT * 1.6)}; border: 1px solid {c.border}; }}
QPushButton[kind="flat"]:focus, QToolButton[kind="flat"]:focus {{ border: 2px solid {c.accent}; }}
QPushButton[kind="big"] {{ background: {c.accent}; color: {c.on_accent}; border: 1px solid {c.accent};
                          font-weight: 600; font-size: 15px; padding: 10px 18px; }}
QPushButton[kind="big"]:hover {{ background: {c.accent_hover}; }}
QPushButton[kind="big"]:focus {{ border: 2px solid {c.text}; }}
QPushButton[kind="big"]:disabled {{ background: {c.border}; border-color: {c.border}; color: {c.faint}; }}

/* inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background: {c.card}; border: 1px solid {c.border_strong}; border-radius: {r['small']}px;
    padding: 5px 8px; selection-background-color: {c.accent}; selection-color: {c.on_accent};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 2px solid {c.accent}; padding: 4px 7px;
}}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {c.card}; border: 1px solid {c.border}; selection-background-color: {sel_bg};
                              selection-color: {c.text}; outline: 0; }}

/* lists and tables */
QAbstractItemView {{
    background: {c.card}; alternate-background-color: {c.card_hover}; border: 1px solid {c.border};
    border-radius: {r['card']}px; selection-background-color: {sel_bg}; selection-color: {c.text};
    outline: 0;
}}
QAbstractItemView:focus {{ border: 1px solid {c.accent}; }}
QAbstractItemView::item {{ padding: 3px 4px; }}
QAbstractItemView::item:hover {{ background: {c.card_hover}; }}
QAbstractItemView::item:selected {{ background: {sel_bg}; color: {c.text}; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: {c.card}; color: {c.muted}; border: none; border-bottom: 1px solid {c.border};
                       padding: 6px 8px; font-weight: 600; }}
QTableCornerButton::section {{ background: {c.card}; border: none; }}

/* tabs: pills */
QTabWidget::pane {{ border: none; top: 0; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; color: {c.muted}; border: 1px solid transparent; border-radius: {r['small']}px;
               padding: 6px 14px; margin: 0 4px 8px 0; }}
QTabBar::tab:hover {{ background: {c.card_hover}; color: {c.text}; }}
QTabBar::tab:selected {{ background: {c.card}; color: {c.text}; border-color: {c.border}; font-weight: 600; }}
QTabBar::tab:focus {{ border: 2px solid {c.accent}; }}

/* progress, sliders, scrollbars */
QProgressBar {{ background: {c.free}; border: none; border-radius: 4px; max-height: 8px; text-align: center;
               color: transparent; }}
QProgressBar::chunk {{ background: {c.accent}; border-radius: 4px; }}
QSlider:horizontal {{ min-height: 22px; min-width: 80px; }}
QSlider::groove:horizontal {{ height: 4px; background: {c.free}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {c.accent}; border-radius: 2px; }}
QSlider::add-page:horizontal {{ background: {c.free}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {c.card}; border: 2px solid {c.accent}; width: 14px; height: 14px;
                             margin: -7px 0; border-radius: 9px; }}
QSlider:focus {{ border: 2px solid {c.accent}; border-radius: {r['small']}px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {c.border_strong}; border-radius: 3px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {c.faint}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; width: {s['s']}px; height: {s['s']}px; }}

/* menus, group boxes, check boxes */
QMenu {{ background: {c.card}; border: 1px solid {c.border}; border-radius: {r['small']}px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {sel_bg}; }}
QGroupBox {{ border: 1px solid {c.border}; border-radius: {r['card']}px; margin-top: 14px; padding: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c.muted}; font-weight: 600; }}
QCheckBox:focus, QRadioButton:focus {{ color: {c.accent}; }}
"""


def names() -> list[str]:
    return [f.name for f in fields(Colours)]
