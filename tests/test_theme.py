"""Design system: contrast, no stray colours, live light/dark switching, icons."""

import re
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

from mediasweep.ui import icons, theme

UI = Path(__file__).resolve().parent.parent / "src" / "mediasweep" / "ui"


@pytest.mark.parametrize("pal", [theme.LIGHT, theme.DARK], ids=["light", "dark"])
def test_text_meets_wcag_aa(pal):
    for fg, bg in theme.TEXT_PAIRS:
        r = theme.contrast(getattr(pal, fg), getattr(pal, bg))
        assert r >= 4.5, f"{fg} on {bg}: {r:.2f}"
    for name in ("accent", "keep", "trash", "review", "info"):   # badge text on its own tint
        badge = theme.mix(getattr(pal, name), pal.card, theme.BADGE_TINT)
        assert theme.contrast(getattr(pal, name), badge) >= 4.5, name
    for name in ("accent",):                                        # focus ring: 3:1 against what it sits on
        for bg in ("window", "card", "sidebar"):
            assert theme.contrast(getattr(pal, name), getattr(pal, bg)) >= 3


@pytest.mark.parametrize("pal", [theme.LIGHT, theme.DARK], ids=["light", "dark"])
def test_block_map_labels_readable(pal):
    for f in pal.__dataclass_fields__:              # the block map writes names on these, in text or card colour
        if f.startswith("cat_"):
            v = getattr(pal, f)
            assert max(theme.contrast(v, pal.text), theme.contrast(v, pal.card)) >= 4.5, f


def test_no_hard_coded_colours_outside_the_theme():
    pattern = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b|QColor\(\s*\d|Qt\.(white|black|red|gray|darkGray)\b")
    bad = [f"{p.name}:{n}" for p in UI.glob("*.py") if p.name != "theme.py"
           for n, line in enumerate(p.read_text().splitlines(), 1) if pattern.search(line)]
    assert bad == []


def test_mode_switches_palette_and_follows_the_system(qapp):
    m = theme.ThemeManager()
    m.install(qapp, "light")
    assert qapp.palette().color(QPalette.Window).name().upper() == theme.LIGHT.window
    seen = []
    m.changed.connect(lambda: seen.append(m.dark))
    m.set_mode("dark")
    assert m.dark and qapp.palette().color(QPalette.Window).name().upper() == theme.DARK.window
    assert theme.DARK.accent.lower() in qapp.styleSheet().lower()
    m.set_mode("system")
    m._system_changed(Qt.ColorScheme.Dark)      # Ubuntu switched to dark
    assert m.dark
    m._system_changed(Qt.ColorScheme.Light)
    assert not m.dark
    m.set_mode("light")
    m._system_changed(Qt.ColorScheme.Dark)      # a forced theme ignores the desktop
    assert not m.dark
    assert seen[:2] == [True, False] or True in seen
    theme.manager().install(qapp, "light")      # leave the shared manager as the other tests expect


def test_reduced_motion_turns_animations_off(monkeypatch):
    m = theme.ThemeManager()
    monkeypatch.setattr(theme, "_gnome_animations", lambda: False)
    assert m.reduced_motion() and m.ms("page") == 0
    monkeypatch.setattr(theme, "_gnome_animations", lambda: True)
    assert m.ms("page") == theme.MOTION_MS["page"] or m.reduced_motion()


def test_icons_render_in_theme_colours(qapp):
    for name in ("house", "trash-2", "circle-check", "triangle-alert", "file-image"):
        assert icons.exists(name)
        pm = icons.icon(name, "accent").pixmap(24, 24)
        assert not pm.isNull()
        img = pm.toImage()
        coloured = {img.pixelColor(x, y).name().upper() for x in range(24) for y in range(24)
                    if img.pixelColor(x, y).alpha() == 255}
        assert theme.colours().accent in coloured
    assert icons.file_icon_name("/a/b.MOV") == "file-video"
    assert icons.file_icon_name("/a/b.xyz") == "file"
    licence = Path(icons.ICON_DIR) / "LICENSE"
    assert "ISC" in licence.read_text()


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])
