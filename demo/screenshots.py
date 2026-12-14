"""Regenerate docs/screenshots/*.png from the made-up demo folder.

    QT_QPA_PLATFORM=offscreen .venv/bin/python demo/screenshots.py
    ... demo/screenshots.py --set shell --themes light,dark --out /tmp/shots   # pages, both themes

Runs entirely in a temp folder with its own HOME, config and cache, one fake
"Demo disk" drive, and the test suite's fake TMDB server (no network). Place names
come from your downloaded places.db if there is one (read-only copy), so the
screenshots never show your own drives, folders or settings.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "docs" / "screenshots"
REAL_PLACES = Path(os.path.expanduser("~/.local/share/mediasweep/places.db"))

tmp = Path(tempfile.mkdtemp(prefix="mediasweep-shots-"))
home = tmp / "home"
home.mkdir()
os.environ.update(HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"),
                  MEDIASWEEP_CONFIG_DIR=str(tmp / "config"), MEDIASWEEP_CACHE_DIR=str(tmp / "cache"),
                  MEDIASWEEP_DATA_DIR=str(tmp / "data"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.pop("TMDB_API_KEY", None)
sys.path[:0] = [str(REPO / "src"), str(REPO / "tests"), str(REPO / "demo")]

import argparse  # noqa: E402

import make_demo  # noqa: E402
from fake_tmdb import FakeTMDB  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mediasweep.core.config import Config  # noqa: E402
from mediasweep.core.drives import Drive  # noqa: E402
from mediasweep.core.media import tmdb  # noqa: E402
from mediasweep.ui import drives_panel  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--set", choices=["readme", "shell", "wizard", "polish"], default="readme")
ap.add_argument("--themes", default="light")
ap.add_argument("--out", default=str(OUT))
args = ap.parse_args()
OUT = Path(args.out)
THEMES = args.themes.split(",")

demo = home / "mediasweep-demo"
make_demo.main(str(demo))
usb = tmp / "usb"   # a second, made-up drive: a USB stick holding a backup of the phone photos
shutil.copytree(demo / "Phone" / "DCIM", usb / "Phone backup" / "DCIM")
shutil.copytree(demo / "Downloads", usb / "Downloads")
if REAL_PLACES.exists():
    (tmp / "data").mkdir()
    shutil.copy2(REAL_PLACES, tmp / "data" / "places.db")


class DemoDrive(Drive):
    def free_bytes(self) -> int:
        return {"DEMO-0001": 318 * 10**9, "DEMO-USB": 21 * 10**9}[self.uuid]


DISK = DemoDrive(uuid="DEMO-0001", label="Demo disk", fstype="ext4", mountpoint=str(demo), size=500 * 10**9,
                 device="/dev/demo", removable=False)
USB = DemoDrive(uuid="DEMO-USB", label="Travel stick", fstype="exfat", mountpoint=str(usb), size=64 * 10**9,
                device="/dev/demo-usb", removable=True)
drives_panel.list_drives = lambda: [DISK, USB] if args.set != "readme" else [DISK]
fake = FakeTMDB(good_key="demo-key")
tmdb.client_for = lambda cfg: tmdb.TMDB(cfg.tmdb_key(), cfg.metadata_language, transport=fake.transport(),
                                        min_interval=0)

cfg = Config()
cfg.scan_roots = [f"drive:{DISK.uuid}"] + ([f"drive:{USB.uuid}"] if args.set != "readme" else [])
cfg.ui_theme = THEMES[0]
cfg.tmdb_api_key = "demo-key"
cfg.library_roots = {DISK.uuid: "Media"}
cfg.photo_library_drive, cfg.photo_library_rel = DISK.uuid, "Pictures/Sorted"
cfg.home_area = {"name": "Lisbon", "lat": make_demo.HOME[0], "lon": make_demo.HOME[1], "radius_km": 10}
cfg.save()

app = QApplication([])
from mediasweep.ui import theme  # noqa: E402
from mediasweep.ui.main_window import MainWindow  # noqa: E402

theme.install(app, THEMES[0])
w = MainWindow()
w.resize(1440, 860)
w.show()


def settle(cond=lambda: True, timeout=60.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            break
        time.sleep(0.02)
    for _ in range(30):
        app.processEvents()


def shot(name: str) -> None:
    settle()
    OUT.mkdir(parents=True, exist_ok=True)
    w.grab().save(str(OUT / name))
    print("wrote", OUT / name)


def shots(name: str) -> None:
    """The current view in every requested theme: name-light.png, name-dark.png."""
    for t in THEMES:
        theme.manager().set_mode(t)
        if w.current_page() == "home":
            w.home.refresh()
        shot(f"{name}-{t}.png" if len(THEMES) > 1 or args.set != "readme" else f"{name}.png")
    theme.manager().set_mode(THEMES[0])


def shots_of(widget, name: str) -> None:
    """A dialog or popup (its own window) in every requested theme."""
    for t in THEMES:
        theme.manager().set_mode(t)
        settle()
        OUT.mkdir(parents=True, exist_ok=True)
        widget.grab().save(str(OUT / f"{name}-{t}.png"))
        print("wrote", OUT / f"{name}-{t}.png")
    theme.manager().set_mode(THEMES[0])


settle()
if args.set == "polish":   # welcome, Quick Look, shortcuts, toast, drop highlight, main menu
    from mediasweep.ui import quick_look as ql  # noqa: E402
    from mediasweep.ui.shortcuts import ShortcutsDialog  # noqa: E402
    from mediasweep.ui.welcome import WelcomeDialog  # noqa: E402

    w.show_page("home", animate=False)
    wel = WelcomeDialog(w)
    wel.show()
    shots_of(wel, "welcome")
    wel.close()
    sc = ShortcutsDialog(w)
    sc.resize(620, 900)
    sc.show()
    shots_of(sc, "shortcuts")
    sc.close()
    w.start_scan()
    settle(lambda: w.scan_btn.isEnabled())
    w.dup_tabs.setCurrentWidget(w.similar)
    w.similar.cards.set_current(0, 0)
    w.similar.quick_look()
    look = ql._open
    look.resize(1100, 760)
    settle()
    shots_of(look, "quick-look")
    look.close()
    w.toast("Undone. Everything from that change is back where it was; History has the details.", "ok",
            ("History", lambda: None))
    shots("toast")
    for t in list(w.toaster.live()):
        t._remove()
    w.show_page("movies", animate=False)
    z = w.drop_zones["movies"]
    z.overlay.setGeometry(z.page.rect())
    z.overlay.show()
    z.overlay.raise_()
    shots("drop")
    z.overlay.hide()
    menu = w.sidebar.menu_btn.menu()
    menu.popup(w.mapToGlobal(w.rect().bottomLeft()))
    shots_of(menu, "menu")
    menu.close()
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0)
if args.set == "shell":
    w.show_page("home", animate=False)
    shots("home-empty")
    w.start_scan()
    settle(lambda: w.scan_btn.isEnabled())
    w.exact.apply_rule()
    w.show_page("home", animate=False)
    shots("home")
    w.show_page("duplicates", animate=False)
    shots("duplicates")
    w.show_page("photos", animate=False)
    w.photos.find()
    settle(lambda: w.photos.preview.model is not None and w.photos.find_btn.isEnabled())
    shots("photos")
    w.show_page("settings", animate=False)
    shots("settings")
    w.resize(1024, 760)
    w.show_page("home", animate=False)
    shots("home-narrow")
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0)
if args.set == "wizard":   # the steps of a tool: Choose, Scan (frozen mid-way), Review, Done
    from mediasweep.ui.wizard import SCAN  # noqa: E402

    w.show_page("duplicates", animate=False)
    shots("dup-1-choose")
    dw = w.dup_wizard
    dw.progress.start("Looking for duplicates", "scan-search", can_pause=True, safe="Scanning only reads your files.")
    dw.progress.bar.setRange(0, 1000)
    dw.progress.bar.setValue(420)
    dw.progress.show_text("Comparing contents", "2.1 GB of 5.0 GB read", " · about 3 min left · done around 14:32",
                          str(DISK.mountpoint) + "/Videos/Holiday 2025/GOPR0412.MP4")
    dw.go(SCAN, animate=False)
    shots("dup-2-scan")
    w.start_scan()
    settle(lambda: w.scan_btn.isEnabled())
    w.exact.apply_rule()
    w.exact.cards.set_current(0, 0)
    shots("dup-3-review")
    w.dup_tabs.setCurrentWidget(w.similar)
    w.similar.rule.setCurrentIndex(0)
    w.similar.apply_rule()
    w.similar.cards.set_current(0, 0)
    shots("dup-3-similar")
    w.dup_tabs.setCurrentWidget(w.versions)
    w.versions.apply_rule()
    w.versions.set_mode("list")
    shots("dup-3-versions-list")
    w.versions.set_mode("cards")
    w.dup_tabs.setCurrentWidget(w.exact)
    from mediasweep.ui import main_window as mw  # noqa: E402

    w.show_page("movies", animate=False)
    shots("movies-1-choose")
    w.renamer.find()
    settle(lambda: w.renamer.preview.model is not None and w.renamer.find_btn.isEnabled())
    shots("movies-3-review")
    w.renamer.show_view("tree")
    shots("movies-3-tree")
    w.renamer.show_view("matches")
    w.show_page("photos", animate=False)
    shots("photos-1-choose")
    w.photos.find()
    settle(lambda: w.photos.preview.model is not None and w.photos.find_btn.isEnabled())
    ph = w.photos
    ph.event_cards.setCurrentIndex(ph.event_cards.model().index(1, 0))
    settle(lambda: True)
    shots("photos-3-review")
    ph.tabs.setCurrentWidget(ph.before_after)
    shots("photos-3-tree")
    ph.tabs.setCurrentWidget(ph.grid)
    w.show_page("files", animate=False)
    fv = w.files
    fv.src.set_path(str(demo / "Downloads"))
    fv.dst.set_path(str(demo / "Sorted downloads"))
    shots("files-1-choose")
    fv.find()
    settle(lambda: fv.preview.model is not None and fv.find_btn.isEnabled())
    shots("files-3-review")
    w.tidy_drive(DISK)
    settle(lambda: w.scan_btn.isEnabled())
    shots("tidy-1-duplicates")
    w.tidy_stop()
    w.show_page("duplicates", animate=False)   # trash last, so the other tools still see the demo files
    mw.ConfirmTrashDialog.exec = lambda self: mw.ConfirmTrashDialog.Accepted   # demo files in the temp folder only
    w.trash_selected(w.exact)
    settle(lambda: w.scan_btn.isEnabled() and w.dup_wizard.step == 4)
    shots("dup-5-done")
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0)
w.show_page("duplicates", animate=False)
w.start_scan()
settle(lambda: w.scan_btn.isEnabled())
w.exact.apply_rule()
shot("exact-duplicates.png")
w.dup_tabs.setCurrentWidget(w.similar)
w.similar.rule.setCurrentIndex(0)
w.similar.apply_rule()
w.similar.tree.setCurrentItem(w.similar.tree.topLevelItem(0).child(0))
shot("similar-photos.png")
w.dup_tabs.setCurrentWidget(w.versions)
w.versions.apply_rule()
w.versions.tree.setCurrentItem(w.versions.tree.topLevelItem(0).child(0))
shot("movie-versions.png")

w.show_page("movies", animate=False)
w.renamer.find()
settle(lambda: w.renamer.preview.model is not None and w.renamer.find_btn.isEnabled())
shot("movies-tv.png")

w.show_page("photos", animate=False)
w.photos.find()
settle(lambda: w.photos.preview.model is not None and w.photos.find_btn.isEnabled())
shot("photos.png")
w.photos.tabs.setCurrentWidget(w.photos.map)
ev = w.photos.events
sintra = next(ev.topLevelItem(i) for i in range(ev.topLevelItemCount()) if "Sintra" in ev.topLevelItem(i).text(0))
from mediasweep.ui import map_view  # noqa: E402
map_view.FIT_MS = map_view.ANIM_MS = 0   # still pictures: no glide
ev.setCurrentItem(ev.topLevelItem(0))   # "All events": the ones around Lisbon merge into one dot
app.processEvents()
shot("photos-map-all.png")
ev.setCurrentItem(sintra)
m = w.photos.map
m.view.glide(m.view.scale_now() * 0.12, m.view.centre_now(), ms=0)   # zoom out: Cabo da Roca and Lisbon too
shot("photos-map.png")
w.close()
shutil.rmtree(tmp, ignore_errors=True)
