"""Phase 6a: photo & video sorter. All GPS coordinates here are made up."""

import io
import os
import time
import zipfile
from datetime import datetime

import pytest
from conftest import make_drive, write

from mediasweep.core.executor import apply_plan, undo_batch
from mediasweep.core.history import History
from mediasweep.core.photos import sorter
from mediasweep.core.photos.events import (EventEdits, Home, Item, Member, km, make_item, pair_files,
                                           split_events)
from mediasweep.core.photos.metadata import (EXIF, FILENAME, MTIME, VIDEO, Meta, MetaReader, choose_date,
                                             date_from_name, meta_from_exiftool)
from mediasweep.core.photos.places import Places

# Made-up coordinates (open ocean / nowhere in particular)
HOME = (-40.0, 150.0)
TRIP = (-41.0, 151.5)     # ~170 km from HOME
TRIP_B = (-41.02, 151.52)  # ~3 km from TRIP


@pytest.mark.parametrize("name,expected", [
    ("IMG_20240105_101112.jpg", (datetime(2024, 1, 5, 10, 11, 12), True)),
    ("PXL_20240105_101112345.mp4", (datetime(2024, 1, 5, 10, 11, 12), True)),
    ("2024-01-05 10.11.12.jpg", (datetime(2024, 1, 5, 10, 11, 12), True)),
    ("Screenshot_2024-01-05-10-11-12.png", (datetime(2024, 1, 5, 10, 11, 12), True)),
    ("IMG-20240105-WA0001.jpg", (datetime(2024, 1, 5), False)),
    ("signal-2024-01-05-101112.jpg", (datetime(2024, 1, 5, 10, 11, 12), True)),
    ("IMG_1234.JPG", None),
    ("DSC_20991231_000000.jpg", None),  # in the future: not a date
])
def test_dates_from_names(name, expected):
    assert date_from_name(name, now=datetime(2026, 12, 14)) == expected


def test_exiftool_records(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Melbourne")
    time.tzset()
    try:
        photo = meta_from_exiftool({"EXIF:DateTimeOriginal": "2024:01:05 10:11:12", "EXIF:SubSecTimeOriginal": "45",
                                    "Composite:GPSLatitude": TRIP[0], "Composite:GPSLongitude": TRIP[1],
                                    "EXIF:Make": "Canon"}, "photo")
        assert photo.taken == "2024-01-05T10:11:12.450000" and photo.source == EXIF
        assert (photo.lat, photo.lon) == TRIP and photo.is_camera
        keys = meta_from_exiftool({"QuickTime:CreationDate": "2024:01:05 10:11:12+11:00",
                                   "QuickTime:CreateDate": "2024:01:04 23:11:12"}, "video")
        assert keys.taken == "2024-01-05T10:11:12" and keys.source == VIDEO
        utc = meta_from_exiftool({"QuickTime:CreateDate": "2024:01:04 23:11:12"}, "video")
        assert utc.taken == "2024-01-05T10:11:12"  # UTC -> Melbourne summer time (+11)
        winter = meta_from_exiftool({"QuickTime:CreateDate": "2024:07:04 23:11:12"}, "video")
        assert winter.taken == "2024-07-05T09:11:12"  # +10 in winter
        assert meta_from_exiftool({"QuickTime:CreateDate": "0000:00:00 00:00:00"}, "video").taken is None
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_choose_date_priority():
    assert choose_date(Meta(taken="2024-01-05T10:11:12", source=EXIF), "IMG_20990101_000000.jpg", 0)[1] == EXIF
    dt, src, guessed = choose_date(Meta(), "IMG_20240105_101112.jpg", 0)
    assert (dt, src, guessed) == (datetime(2024, 1, 5, 10, 11, 12), FILENAME, True)
    assert choose_date(Meta(), "holiday.jpg", 1_700_000_000 * 10**9)[1:] == (MTIME, True)


def test_pairing():
    files = [(f"/p/{n}", 1, 0) for n in ("IMG_1.JPG", "IMG_1.CR2", "IMG_1.CR2.xmp", "IMG_1.AAE", "IMG_2.HEIC",
                                         "IMG_2.MOV", "IMG_3.xmp", "VID_4.mp4", "a.jpg", "a.png", "C.MOV",
                                         "D.HEIC")]
    metas = {"/p/C.MOV": Meta(content_id="X1"), "/p/D.HEIC": Meta(content_id="X1")}
    groups = {g[0].path.rsplit("/", 1)[1]: [(m.path.rsplit("/", 1)[1], m.role) for m in g]
              for g in pair_files(files, metas)}
    assert groups["IMG_1.JPG"] == [("IMG_1.JPG", "main"), ("IMG_1.CR2", "raw"), ("IMG_1.CR2.xmp", "sidecar"),
                                   ("IMG_1.AAE", "sidecar")]
    assert groups["IMG_2.HEIC"] == [("IMG_2.HEIC", "main"), ("IMG_2.MOV", "live")]
    assert groups["D.HEIC"] == [("D.HEIC", "main"), ("C.MOV", "live")]  # same Live Photo id
    assert "IMG_3.xmp" not in groups and groups["VID_4.mp4"] == [("VID_4.mp4", "main")]
    assert "a.jpg" in groups and "a.png" in groups


def _item(when: str, gps=None, name=None) -> Item:
    path = f"/p/{name or when}.jpg"
    meta = Meta(taken=when, source=EXIF, lat=gps[0] if gps else None, lon=gps[1] if gps else None)
    return make_item([Member(path, "main")], {path: meta}, choose_date)


def test_events_split_by_time_and_distance():
    items = [_item("2024-01-05T09:00:00", HOME), _item("2024-01-05T10:00:00", HOME),
             _item("2024-01-05T11:00:00"),  # no GPS: stays, borrows the place
             _item("2024-01-05T12:00:00", TRIP),  # 170 km away, only an hour later: new event
             _item("2024-01-05T23:00:00", TRIP_B)]  # 11 h gap: new event
    events = split_events(items, gap_hours=6, distance_km=5, place_of=lambda la, lo: "Home" if la > -40.5 else "Trip")
    assert [len(e.items) for e in events] == [3, 1, 1]
    assert [e.folder for e in events] == ["2024-01-05 Home", "2024-01-05 Trip", "2024-01-05 Trip"]


def test_bad_gps_jump_is_ignored():
    items = [_item("2024-01-05T09:00:00", HOME), _item("2024-01-05T09:10:00", TRIP),
             _item("2024-01-05T09:20:00", HOME), _item("2024-01-05T09:30:00", (0.0, 0.0))]
    assert len(split_events(items, 6, 5)) == 1


def test_home_area_joins_trip_days_only():
    def place(la, lo):
        return "Home" if km(la, lo, *HOME) < 10 else "Trip"
    trip = [_item("2024-01-05T10:00:00", TRIP), _item("2024-01-06T09:00:00", TRIP_B),
            _item("2024-01-07T20:00:00", TRIP)]   # 35 h after the last: still joined
    at_home = [_item("2024-02-01T10:00:00", HOME), _item("2024-02-02T10:00:00", HOME)]
    home = Home(*HOME, radius_km=10)
    events = split_events(trip + at_home, 6, 5, home=home, place_of=place)
    assert [(e.folder, len(e.items), e.days) for e in events] == [
        ("2024-01-05 Trip", 3, 3), ("2024-02-01 Home", 1, 1), ("2024-02-02 Home", 1, 1)]
    assert len(split_events(trip, 6, 5, home=None, place_of=place)) == 3  # no home set: no joining


def test_event_edits_rename_merge_split_survive_sliders():
    def place(la, lo):
        return "Home" if km(la, lo, *HOME) < 10 else "Trip"
    items = [_item("2024-01-05T09:00:00", HOME), _item("2024-01-05T10:00:00", HOME),
             _item("2024-01-05T18:00:00", HOME),   # 8 h later: a new event with a 6 h gap
             _item("2024-01-06T10:00:00", TRIP), _item("2024-01-06T11:00:00", TRIP_B)]
    edits = EventEdits()
    events = split_events(items, 6, 5, place_of=place, edits=edits)
    assert [len(e.items) for e in events] == [2, 1, 2]
    edits.merge(events[0:2])
    edits.split(items[4])
    edits.rename(split_events(items, 6, 5, place_of=place, edits=edits)[1], "Lake Fake")
    for gap in (6, 1, 48):   # edits stick whatever the slider says
        events = split_events(items, gap, 5, place_of=place, edits=edits)
        assert [len(e.items) for e in events] == [3, 1, 1], gap
        assert [e.place for e in events] == ["Home", "Lake Fake", "Trip"]
        assert [e.renamed for e in events] == [False, True, False]
    # home joining doesn't undo a split
    events = split_events(items, 6, 5, Home(*HOME, radius_km=10), place, edits)
    assert [len(e.items) for e in events] == [3, 1, 1]
    edits.rename(events[1], "")   # empty: back to the automatic name
    assert split_events(items, 6, 5, place_of=place, edits=edits)[1].place == "Trip"


def test_duplicates_marked_against_library_and_batch(photos, tmp_path):
    d, root, reader = photos
    library = root / "Library"
    write(library / "2024" / "x" / "old.jpg", "a.jpg")          # same bytes as Camera/a.jpg
    write(root / "Camera" / "again" / "c-copy.jpg", "c.jpg")     # same bytes as Camera/c.jpg
    found = sorter.find_media([str(root / "Camera")], [d], reader, library=str(library))
    assert sorter.mark_duplicates(found, str(library), [d]) == 2
    dup = {os.path.basename(i.path): i.duplicate_of for i in found.items if i.duplicate_of}
    assert dup == {"a.jpg": str(library / "2024" / "x" / "old.jpg"), "c-copy.jpg": str(root / "Camera" / "c.jpg")}
    events = split_events(found.items, 6, 5)
    plan = sorter.build_sort_plan(events, str(library), [d])
    rows = {os.path.basename(m.src): m for m in plan.moves}
    assert not rows["a.jpg"].checked and "already in your library" in rows["a.jpg"].problems[0]
    assert not rows["c-copy.jpg"].checked and "sorted once" in rows["c-copy.jpg"].problems[0]
    assert rows["c.jpg"].checked and rows["c.CR2"].checked and rows["b.jpg"].checked
    assert (library / "2024" / "x" / "old.jpg").read_text() == "a.jpg"   # read-only


# --- offline places -------------------------------------------------------------------

def _geonames_zip(path):
    rows = [["1", "Fakeham", "Fakeham", "", "-41.0", "151.5", "P", "PPL", "ZZ", "", "", "", "", "", "800"],
            ["2", "Lake Nowhere", "Lake Nowhere", "", "-41.0", "151.6", "H", "LK", "ZZ", "", "", "", "", "", "0"]]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("cities500.txt", "\n".join("\t".join(r + ["0", "", "UTC", "2024-01-01"]) for r in rows) + "\n")


def _sal_zip(path):
    import shapefile
    shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    w = shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POLYGON)
    w.field("SAL_NAME21", "C", 60)
    w.field("STE_NAME21", "C", 40)
    w.poly([[(149.9, -40.1), (150.1, -40.1), (150.1, -39.9), (149.9, -39.9), (149.9, -40.1)]])
    w.record("Testville (Vic.)", "Victoria")
    w.close()
    with zipfile.ZipFile(path, "w") as z:
        for ext, buf in ((".shp", shp), (".shx", shx), (".dbf", dbf)):
            z.writestr("SAL_2021_AUST_GDA2020" + ext, buf.getvalue())


def test_places_offline(tmp_path):
    p = Places(str(tmp_path / "places.db"))
    assert not p.ready and p.name_for(*HOME) is None
    _geonames_zip(tmp_path / "g.zip")
    _sal_zip(tmp_path / "s.zip")
    assert p.import_geonames(str(tmp_path / "g.zip")) == 1  # the lake isn't a populated place
    assert p.import_abs_sal(str(tmp_path / "s.zip")) == 1
    assert p.name_for(*HOME) == "Testville"           # inside the suburb polygon
    assert p.name_for(-41.05, 151.55) == "Fakeham"      # nearest town within 15 km
    assert p.name_for(-45.0, 160.0) is None              # nowhere near anything
    assert p.search("Test")[0][0] == "Testville, Victoria"
    p.close()


# --- end to end ----------------------------------------------------------------------

def _fake_exiftool(records):
    def run(paths):
        return [{"SourceFile": p, **records.get(os.path.basename(p), {})} for p in paths]
    return run


@pytest.fixture
def photos(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    cam = root / "Camera"
    for n in ("a.jpg", "b.jpg", "c.jpg", "c.CR2", "c.CR2.xmp", "IMG_20240210_080000.jpg", "VID_20240210_090000.mp4"):
        write(cam / n, n)
    write(root / "Downloads" / "The.Matrix.1999.mkv", "movie")
    write(root / "code" / "site" / "package.json", "{}")
    write(root / "code" / "site" / "img" / "logo.png", "icon")
    write(root / "Pictures" / "wallpaper.png", "x")
    os.utime(root / "Pictures" / "wallpaper.png", (1_700_000_000, 1_700_000_000))
    recs = {
        "a.jpg": {"EXIF:DateTimeOriginal": "2024:01:05 10:11:12", "Composite:GPSLatitude": TRIP[0],
                  "Composite:GPSLongitude": TRIP[1]},
        "b.jpg": {"EXIF:DateTimeOriginal": "2024:01:05 10:11:12", "Composite:GPSLatitude": TRIP_B[0],
                  "Composite:GPSLongitude": TRIP_B[1]},  # same second as a.jpg: a burst
        "c.CR2": {"EXIF:DateTimeOriginal": "2024:01:05 14:00:00", "EXIF:Make": "Canon"},
    }
    reader = MetaReader(str(tmp_path / "meta.db"), runner=_fake_exiftool(recs))
    yield d, root, reader
    reader.close()


def test_sort_end_to_end(photos, tmp_path):
    d, root, reader = photos
    library = str(root / "Library")
    found = sorter.find_media([str(root)], [d], reader, library=library)
    assert [p.rsplit("/", 1)[1] for p in found.skipped_videos] == ["The.Matrix.1999.mkv"]
    assert found.skipped_projects == 1  # logo.png in a folder with package.json
    events = split_events(found.items, 6, 5, place_of=lambda la, lo: "Fakeham")
    plan = sorter.build_sort_plan(events, library, [d])
    rows = {m.src.rsplit("/", 1)[1]: m for m in plan.moves}
    ev = "Library/2024/2024-01-05 Fakeham/"
    assert rows["a.jpg"].dst_rel == ev + "2024-01-05_10-11-12_01.jpg"
    assert rows["b.jpg"].dst_rel == ev + "2024-01-05_10-11-12_02.jpg"
    assert rows["c.jpg"].dst_rel == ev + "2024-01-05_14-00-00.jpg"   # date from its RAW, place from its event
    assert rows["c.CR2"].dst_rel == ev + "2024-01-05_14-00-00.cr2"
    assert rows["c.CR2.xmp"].dst_rel == ev + "2024-01-05_14-00-00.cr2.xmp"
    assert rows["IMG_20240210_080000.jpg"].dst_rel == "Library/2024/2024-02-10/2024-02-10_08-00-00.jpg"
    assert rows["VID_20240210_090000.mp4"].dst_rel == "Library/2024/2024-02-10/2024-02-10_09-00-00.mp4"
    assert rows["IMG_20240210_080000.jpg"].checked  # guessed from the name: ticked, but marked
    assert "guessed" in rows["IMG_20240210_080000.jpg"].info["details"]
    wall = rows["wallpaper.png"]
    assert not wall.checked and wall.info["unsure"]  # only the file's modified time: never ticked

    rows["c.jpg"].checked = False
    assert sorter.prepare_apply(plan) == 2  # its RAW and sidecar stay with it
    rows["c.jpg"].checked = True
    rows["c.CR2"].checked = rows["c.CR2.xmp"].checked = True

    h = History(tmp_path / "h.db")
    rep = apply_plan(plan, h)
    assert rep.done == 7 and not rep.failed
    assert (root / ev / "2024-01-05_14-00-00.cr2.xmp").read_text() == "c.CR2.xmp"
    again = sorter.find_media([str(root)], [d], reader, library=library)
    assert {i.path.rsplit("/", 1)[1] for i in again.items} == {"wallpaper.png"}  # library isn't re-sorted
    undo = undo_batch(h, rep.batch_id, [d])
    assert undo.undone == 7 and not undo.problems
    assert (root / "Camera" / "a.jpg").exists() and not (root / "Library").exists()
    h.close()


def test_meta_cache_skips_exiftool_second_time(photos):
    d, root, reader = photos
    calls = []
    run = reader.runner
    reader.runner = lambda paths: calls.append(len(paths)) or run(paths)
    sorter.find_media([str(root / "Camera")], [d], reader)
    sorter.find_media([str(root / "Camera")], [d], reader)
    assert len(calls) == 1


@pytest.mark.skipif(not __import__("shutil").which("exiftool"), reason="exiftool not installed")
def test_real_exiftool_reads_date_and_gps(tmp_path):
    import subprocess

    from PySide6.QtGui import QImage
    from conftest import make_drive as _md
    from mediasweep.core.scanner import scan

    d = _md(tmp_path / "disk", "DISK-1")
    p = tmp_path / "disk" / "x.jpg"
    QImage(8, 8, QImage.Format_RGB32).save(str(p), "JPG")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=2024:01:05 10:11:12",
                    f"-GPSLatitude={abs(TRIP[0])}", "-GPSLatitudeRef=S", f"-GPSLongitude={TRIP[1]}",
                    "-GPSLongitudeRef=E", str(p)], check=True)  # writes only to this temp test file
    entries = scan([str(tmp_path / "disk")], [d], []).entries
    reader = MetaReader(str(tmp_path / "m.db"))
    m = reader.read(entries)[str(p)]
    reader.close()
    assert m.taken == "2024-01-05T10:11:12" and abs(m.lat - TRIP[0]) < 1e-6 and abs(m.lon - TRIP[1]) < 1e-6


def _towns(la, lo):
    """Made-up towns: west of 151.51 is Fakeham, east Testville, far south Mockford."""
    if la < -41.5:
        return "Mockford"
    return "Fakeham" if lo < 151.51 else "Testville"


def test_event_named_after_two_places_in_visiting_order():
    day = [_item(f"2024-01-05T{h:02d}:00:00", TRIP_B, name=f"b{h}") for h in (9, 10)]       # Testville first
    day += [_item(f"2024-01-05T{h:02d}:00:00", TRIP, name=f"a{h}") for h in (11, 12, 13)]  # then Fakeham
    (e,) = split_events(day, gap_hours=6, distance_km=5, place_of=_towns)
    assert e.place == "Testville & Fakeham" and e.folder == "2024-01-05 Testville & Fakeham"


def test_one_stray_photo_or_small_share_keeps_one_name():
    stray = [_item(f"2024-01-05T{h:02d}:00:00", TRIP, name=f"a{h}") for h in range(9, 15)]
    stray.append(_item("2024-01-05T15:00:00", TRIP_B, name="b"))                     # 1 photo: not enough
    assert split_events(stray, 6, 5, place_of=_towns)[0].place == "Fakeham"
    small = [_item(f"2024-01-05T{h:02d}:00:00", TRIP, name=f"a{h}") for h in range(9, 21)]
    small += [_item(f"2024-01-05T21:{m:02d}:00", TRIP_B, name=f"b{m}") for m in (0, 30)]  # 2 of 14: under 20 %
    assert split_events(small, 6, 5, place_of=_towns)[0].place == "Fakeham"


def test_name_follows_the_photos_not_the_centre():
    # most photos in Testville, a few further west: the centre can land in Fakeham, the name must not
    items = [_item(f"2024-01-05T{h:02d}:00:00", (-41.0, 151.515), name=f"t{h}") for h in range(9, 15)]
    items += [_item("2024-01-05T15:00:00", (-41.0, 151.40), name="w")]
    (e,) = split_events(items, 6, 12, place_of=_towns)
    assert len(e.items) == 7 and _towns(e.lat, e.lon) == "Fakeham"   # the centre is pulled into Fakeham
    assert e.place == "Testville"


def test_three_places_name_the_two_biggest_and_rename_still_wins():
    items = [_item(f"2024-01-05T0{h}:00:00", TRIP, name=f"a{h}") for h in (1, 2)]
    items += [_item(f"2024-01-05T0{h}:00:00", (-41.6, 151.5), name=f"m{h}") for h in (3, 4, 5)]
    items += [_item(f"2024-01-05T0{h}:00:00", TRIP_B, name=f"b{h}") for h in (6, 7, 8, 9)]
    edits = EventEdits()
    (e,) = split_events(items, 6, 500, place_of=_towns, edits=edits)
    assert e.place == "Mockford & Testville"
    edits.rename(e, "Road trip")
    assert split_events(items, 6, 500, place_of=_towns, edits=edits)[0].place == "Road trip"


def test_no_located_photo_falls_back_to_nothing():
    items = [_item("2024-01-05T09:00:00"), _item("2024-01-05T10:00:00")]
    assert split_events(items, 6, 5, place_of=_towns)[0].place == ""


# Made-up "island": Fakeham and Testville, with a second, far-away Testville elsewhere.
ISLE = [{"name": "Fake Isle", "places": [{"name": "Fakeham", "lat": TRIP[0], "lon": 151.49},
                                          {"name": "Testville", "lat": TRIP_B[0], "lon": 151.53}]}]


def test_area_names_replace_member_places_only_nearby():
    from mediasweep.core.photos.places import with_area_names

    named = with_area_names(_towns, ISLE)
    assert named(*TRIP) == "Fake Isle" and named(*TRIP_B) == "Fake Isle"
    assert named(-41.6, 151.5) == "Mockford"                          # not in the area
    far = with_area_names(lambda la, lo: "Testville", ISLE)
    assert far(-30.0, 140.0) == "Testville"                            # same name, 1,500 km away: not the one picked
    assert with_area_names(_towns, []) is _towns and with_area_names(None, ISLE) is None


def test_area_name_makes_two_places_one_and_joins_trip_days():
    from mediasweep.core.photos.places import with_area_names

    day1 = [_item(f"2024-01-05T{h:02d}:00:00", TRIP_B, name=f"b{h}") for h in (9, 10)]
    day1 += [_item(f"2024-01-05T{h:02d}:00:00", TRIP, name=f"a{h}") for h in (11, 12, 13)]
    assert split_events(day1, 6, 5, place_of=_towns)[0].place == "Testville & Fakeham"
    (e,) = split_events(day1, 6, 5, place_of=with_area_names(_towns, ISLE))
    assert e.place == "Fake Isle" and e.folder == "2024-01-05 Fake Isle"

    # away from home: a day in Fakeham then a day 4 km+ away in Testville join as one trip (same area name)
    trip = [_item("2024-01-05T10:00:00", (-41.0, 151.47), name="d1"),
            _item("2024-01-06T10:00:00", (-41.0, 151.55), name="d2")]
    home = Home(*HOME, radius_km=10)
    assert len(split_events(trip, 6, 3, home=home, place_of=_towns)) == 2
    joined = split_events(trip, 6, 3, home=home, place_of=with_area_names(_towns, ISLE))
    assert [(e.place, e.days) for e in joined] == [("Fake Isle", 2)]


def test_area_names_saved_in_config():
    from mediasweep.core.config import Config

    cfg = Config()
    cfg.area_names = ISLE
    cfg.save()
    assert Config.load().area_names == ISLE
