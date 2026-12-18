"""Regenerate docs/screenshots/*.png from the made-up demo folder.

    QT_QPA_PLATFORM=offscreen .venv/bin/python demo/screenshots.py
    ... demo/screenshots.py --set shell --themes light,dark --out /tmp/shots   # pages, both themes
    ... demo/screenshots.py --set gif          # docs/demo.gif: Tidy this drive, start to finish (needs Pillow)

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
ap.add_argument("--set", choices=["readme", "shell", "wizard", "polish", "gif"], default="readme")
ap.add_argument("--themes", default="light")
ap.add_argument("--out", default=str(OUT))
ap.add_argument("--size", default="1440x860", help="window size, e.g. 1024x700 to check a small screen")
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
w.resize(*(int(n) for n in args.size.split("x")))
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
    end = time.time() + 0.45      # let a page fade (wizard step change) finish
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)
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
if args.set == "gif":   # docs/demo.gif: one walk through the app with captions
    from PIL import Image  # noqa: E402
    from PySide6.QtCore import QRectF, Qt  # noqa: E402
    from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402

    from mediasweep.ui.trash_dialog import ConfirmTrashDialog  # noqa: E402
    from mediasweep.ui import quick_look as ql  # noqa: E402

    WIDTH = 960
    frames: list[tuple[QImage, int]] = []

    def wait(sec: float = 0.45) -> None:
        settle()
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    def caption(img: QImage, text: str, top: bool = False) -> QImage:
        c = theme.colours()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        f = p.font()
        f.setPixelSize(26)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(text) + 56
        r = QRectF((img.width() - tw) / 2, img.height() - (170 if top else 92), tw, 58)   # top: above a toast
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c.text))
        p.drawRoundedRect(r, 29, 29)
        p.setPen(QColor(c.window))
        p.drawText(r, Qt.AlignCenter, text)
        p.end()
        return img

    def rec(text: str, ms: int = 2000, over=None, top: bool = False) -> None:
        wait()
        img = w.grab().toImage().convertToFormat(QImage.Format_RGB32)
        if over is not None:   # a dialog: on top of the dimmed window
            p = QPainter(img)
            p.fillRect(img.rect(), QColor(0, 0, 0, 110))
            d = over.grab().toImage()
            p.drawImage((img.width() - d.width()) // 2, max(20, (img.height() - d.height()) // 2 - 30), d)
            p.end()
        frames.append((caption(img, text, top), ms))
        print("frame", len(frames), text)

    def to_pil(img: QImage) -> Image.Image:
        img = img.convertToFormat(QImage.Format_RGB888)
        im = Image.frombuffer("RGB", (img.width(), img.height()), bytes(img.constBits()), "raw", "RGB",
                              img.bytesPerLine(), 1)
        return im.resize((WIDTH, round(img.height() * WIDTH / img.width())), Image.LANCZOS)

    w.start_scan()                                   # so Home has numbers to show
    settle(lambda: w.scan_btn.isEnabled())
    w.show_page("home", animate=False)
    w.home.refresh()
    rec("Your drives at a glance", 2400)
    w.tidy_drive(DISK)
    settle(lambda: w.scan_btn.isEnabled())
    w.exact.cards.set_current(0, 0)
    rec("Tidy this drive: duplicates first", 2200)
    w.exact.apply_rule()
    rec("One click marks the extra copies", 2200)
    w.dup_tabs.setCurrentWidget(w.similar)
    w.similar.rule.setCurrentIndex(0)
    w.similar.apply_rule()
    w.similar.cards.set_current(0, 0)
    rec("Similar photos: the best one is kept", 2000)
    w.similar.quick_look()
    ql._open.resize(980, 640)
    rec("Space: Quick Look", 1800, over=ql._open)
    ql._open.close()
    ql._open = None
    w.dup_tabs.setCurrentWidget(w.exact)

    def confirm(dlg):
        dlg.resize(900, 560)
        dlg.show()
        rec("Nothing is deleted: each drive's own Trash", 2600, over=dlg)
        dlg.close()
        return ConfirmTrashDialog.Accepted

    ConfirmTrashDialog.exec = confirm   # demo files in the temp folder only
    w.trash_selected(w.exact)
    settle(lambda: w.scan_btn.isEnabled() and w.dup_wizard.step == 4)
    rec("Done, with Undo one click away", 2000)
    w.tidy_next()
    settle(lambda: w.renamer.preview.model is not None and w.renamer.find_btn.isEnabled())
    rec("Next: movies & TV, matched on TMDB", 2400)
    w.renamer.show_view("tree")
    rec("Before & after: where every file goes", 2400)
    w.renamer.show_view("matches")
    w.tidy_next()
    settle(lambda: w.photos.preview.model is not None and w.photos.find_btn.isEnabled())
    cards = w.photos.event_cards
    sintra = next((r for r in range(cards.model().rowCount())
                   if "Sintra" in (cards.model().index(r, 0).data(Qt.UserRole + 2) or {}).get("title", "")), 1)
    cards.setCurrentIndex(cards.model().index(sintra, 0))
    rec("Then photos: events by time and place", 2600)
    w.tidy_next()
    rec("Every change is in History, and undoable", 2400, top=True)
    theme.manager().set_mode("dark")
    w.home.refresh()
    rec("Light or dark, like Ubuntu", 2000, top=True)
    theme.manager().set_mode("light")

    out = (REPO / "docs" if args.out == str(REPO / "docs" / "screenshots") else Path(args.out)) / "demo.gif"
    out.parent.mkdir(parents=True, exist_ok=True)
    pil = [to_pil(img) for img, _ms in frames]
    seq, durs = [], []
    for i, (im, (_img, ms)) in enumerate(zip(pil, frames)):
        if i:   # a quick cross-fade from the previous frame
            for a in (0.33, 0.66):
                seq.append(Image.blend(pil[i - 1], im, a))
                durs.append(70)
        seq.append(im)
        durs.append(ms)
    pal = [im.quantize(colors=160, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for im in seq]
    pal[0].save(out, save_all=True, append_images=pal[1:], duration=durs, loop=0, optimize=True, disposal=1)
    print("wrote", out, f"{out.stat().st_size / 1e6:.1f} MB,", len(seq), "frames,", sum(durs) / 1000, "s")
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0)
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
    from mediasweep.ui.trash_dialog import ConfirmTrashDialog  # noqa: E402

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
    ConfirmTrashDialog.exec = lambda self: ConfirmTrashDialog.Accepted   # demo files in the temp folder only
    w.trash_selected(w.exact)
    settle(lambda: w.scan_btn.isEnabled() and w.dup_wizard.step == 4)
    shots("dup-5-done")
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0)
w.show_page("duplicates", animate=False)
w.start_scan()
settle(lambda: w.scan_btn.isEnabled())
w.show_page("home", animate=False)
w.home.refresh()
shot("home.png")
theme.manager().set_mode("dark")
w.home.refresh()
shot("home-dark.png")
theme.manager().set_mode("light")
w.show_page("duplicates", animate=False)
w.exact.apply_rule()
w.exact.cards.set_current(0, 0)
shot("exact-duplicates.png")
w.dup_tabs.setCurrentWidget(w.similar)
w.similar.rule.setCurrentIndex(0)
w.similar.apply_rule()
w.similar.cards.set_current(0, 0)
shot("similar-photos.png")
w.similar.quick_look()
from mediasweep.ui import quick_look as ql  # noqa: E402
ql._open.resize(1100, 740)
settle()
ql._open.grab().save(str(OUT / "quick-look.png"))
print("wrote", OUT / "quick-look.png")
ql._open.close()
w.dup_tabs.setCurrentWidget(w.versions)
w.versions.apply_rule()
w.versions.cards.set_current(0, 0)
shot("movie-versions.png")

w.show_page("movies", animate=False)
w.renamer.find()
settle(lambda: w.renamer.preview.model is not None and w.renamer.find_btn.isEnabled())
shot("movies-tv.png")
w.renamer.show_view("tree")
shot("movies-before-after.png")
w.renamer.show_view("matches")

w.show_page("photos", animate=False)
w.photos.find()
settle(lambda: w.photos.preview.model is not None and w.photos.find_btn.isEnabled())
w.photos.event_cards.setCurrentIndex(w.photos.event_cards.model().index(1, 0))
shot("photos.png")
w.photos.tabs.setCurrentWidget(w.photos.map)
ev = w.photos.events
from mediasweep.ui import map_view  # noqa: E402
map_view.FIT_MS = map_view.ANIM_MS = 0   # still pictures: no glide
ev.setCurrentItem(ev.topLevelItem(0))   # "All events": the ones around Lisbon merge into one dot
app.processEvents()
shot("photos-map-all.png")
w.close()
shutil.rmtree(tmp, ignore_errors=True)
