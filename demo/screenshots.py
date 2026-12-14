"""Regenerate docs/screenshots/*.png from the made-up demo folder.

    QT_QPA_PLATFORM=offscreen .venv/bin/python demo/screenshots.py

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

import make_demo  # noqa: E402
from fake_tmdb import FakeTMDB  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mediasweep.core.config import Config  # noqa: E402
from mediasweep.core.drives import Drive  # noqa: E402
from mediasweep.core.media import tmdb  # noqa: E402
from mediasweep.ui import drives_panel  # noqa: E402

demo = home / "mediasweep-demo"
make_demo.main(str(demo))
if REAL_PLACES.exists():
    (tmp / "data").mkdir()
    shutil.copy2(REAL_PLACES, tmp / "data" / "places.db")


class DemoDrive(Drive):
    def free_bytes(self) -> int:
        return 318 * 10**9


DISK = DemoDrive(uuid="DEMO-0001", label="Demo disk", fstype="ext4", mountpoint=str(demo), size=500 * 10**9,
                 device="/dev/demo", removable=False)
drives_panel.list_drives = lambda: [DISK]
fake = FakeTMDB(good_key="demo-key")
tmdb.client_for = lambda cfg: tmdb.TMDB(cfg.tmdb_key(), cfg.metadata_language, transport=fake.transport(),
                                        min_interval=0)

cfg = Config()
cfg.scan_roots = [f"drive:{DISK.uuid}"]
cfg.tmdb_api_key = "demo-key"
cfg.library_roots = {DISK.uuid: "Media"}
cfg.photo_library_drive, cfg.photo_library_rel = DISK.uuid, "Pictures/Sorted"
cfg.home_area = {"name": "Lisbon", "lat": make_demo.HOME[0], "lon": make_demo.HOME[1], "radius_km": 10}
cfg.save()

app = QApplication([])
from mediasweep.ui.main_window import MainWindow  # noqa: E402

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


settle()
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

w.tools.setCurrentWidget(w.renamer)
w.renamer.find()
settle(lambda: w.renamer.preview.model is not None and w.renamer.find_btn.isEnabled())
shot("movies-tv.png")

w.tools.setCurrentWidget(w.photos)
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
