"""Phase 7: similar photos and the same movie/episode in different quality."""

import os

import pytest
from conftest import fake_topdirs, make_drive, present, write
from PIL import Image, ImageDraw

from mediasweep.core.cache import HashCache
from mediasweep.core.dupes import similar as sim
from mediasweep.core.dupes.rules import LastCopyError, apply_rule, choose_keeper, validate_selection
from mediasweep.core.dupes.trash_runner import plan_trash, run_trash
from mediasweep.core.dupes.versions import find_versions
from mediasweep.core.history import History
from mediasweep.core.scanner import scan
from mediasweep.core.trash import Trasher


def _scene(seed: int, size=(800, 600)) -> Image.Image:
    """A made-up picture: coloured shapes whose layout depends on `seed`."""
    im = Image.new("RGB", size, (30 + seed * 20 % 200, 80, 120))
    d = ImageDraw.Draw(im)
    w, h = size
    for k in range(6):
        x = (seed * 97 + k * 131) % w
        y = (seed * 53 + k * 71) % h
        d.ellipse([x - w // 8, y - h // 8, x + w // 8, y + h // 8], fill=((k * 70) % 255, (seed * 40) % 255, 200 - k * 30))
    d.rectangle([w // 10, h // 2, w // 3, h - h // 10], fill=(250, 240, 220))
    return im


@pytest.fixture
def photos(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Photos")
    pic = root / "Pictures"
    pic.mkdir(parents=True)
    a = _scene(1)
    a.save(pic / "beach.jpg", quality=95)
    a.resize((400, 300)).save(pic / "beach-small.jpg", quality=60)        # resized + re-saved
    a.save(pic / "beach.png")                                              # other format
    rotated = a.rotate(90, expand=True)                                    # stored sideways, EXIF says rotate back
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90° clockwise to view"
    rotated.save(pic / "beach-sideways.jpg", quality=90, exif=exif)
    _scene(7).save(pic / "mountain.jpg", quality=90)                       # a different picture
    Image.new("RGB", (800, 600), (12, 12, 12)).save(pic / "black.jpg")     # too plain to compare
    Image.new("RGB", (800, 600), (13, 13, 13)).save(pic / "black2.jpg")
    a.crop((0, 0, 800, 300)).resize((800, 600)).save(pic / "stretched.jpg")  # not the same picture
    (pic / "broken.jpg").write_bytes(b"not a jpeg")
    a.resize((200, 600)).save(pic / "squashed.jpg")                        # very different shape
    return d, root


def test_fingerprint_ignores_size_format_and_rotation(photos):
    d, root = photos
    p = root / "Pictures"
    h1, w1, ht1, _ = sim.fingerprint(str(p / "beach.jpg"))
    assert (w1, ht1) == (800, 600)
    for name in ("beach-small.jpg", "beach.png", "beach-sideways.jpg"):
        h2, w2, ht2, _ = sim.fingerprint(str(p / name))
        assert bin(h1 ^ h2).count("1") <= 4, name
    assert sim.fingerprint(str(p / "beach-sideways.jpg"))[1:3] == (800, 600)  # shown upright
    assert bin(h1 ^ sim.fingerprint(str(p / "mountain.jpg"))[0]).count("1") > 12   # well past the threshold
    assert sim.fingerprint(str(p / "black.jpg"))[0] is None


def test_find_similar_groups_and_cache(photos, tmp_path):
    d, root = photos
    entries = scan([str(root)], [d], []).entries
    cache = HashCache(tmp_path / "c.db")
    res = sim.find_similar(entries, [d], cache, threshold=8, drive_present=present)
    names = [sorted(os.path.basename(f.path) for f in g.files) for g in res.groups]
    assert names == [["beach-sideways.jpg", "beach-small.jpg", "beach.jpg", "beach.png"]]
    g = res.groups[0]
    assert g.kind == "similar" and g.files[0].details.startswith("800 × 600")
    assert res.skipped == 3   # two plain black photos and the broken file
    keeper = choose_keeper(g, "best")
    assert keeper.quality == (800 * 600,) and os.path.basename(keeper.path) != "beach-small.jpg"
    assert g.wasted == sum(f.entry.size for f in g.files) - keeper.entry.size

    calls = []
    res2 = sim.find_similar(entries, [d], cache, threshold=8, drive_present=present,
                            hasher=lambda p: calls.append(p) or (0, 1, 1, b""))
    assert calls == [] and len(res2.groups) == 1      # every fingerprint came from the cache
    cache.close()
    excl = {str(root / "Pictures" / "beach.png"), str(root / "Pictures" / "beach-sideways.jpg"),
            str(root / "Pictures" / "beach-small.jpg")}
    assert sim.find_similar(entries, [d], None, exclude=excl, drive_present=present).groups == []


def test_plain_cards_with_text_are_not_similar(tmp_path):
    """Flat colour cards with a line of text look alike to a shape-only hash: colour must match too."""
    d = make_drive(tmp_path / "disk", "DISK-1")
    for i, (colour, text) in enumerate([("#4682b4", "Home: park"), ("#ff8c00", "Cowes: arrived"),
                                        ("#9932cc", "City day"), ("#ba55d3", "City day")]):
        im = Image.new("RGB", (640, 480), colour)
        ImageDraw.Draw(im).text((40, 160), text, fill="white", font_size=110)
        im.save(tmp_path / "disk" / f"card{i}.jpg")
    im.save(tmp_path / "disk" / "card3-again.jpg", quality=50)   # a real re-save of the last card
    res = sim.find_similar(scan([str(tmp_path / "disk")], [d], []).entries, [d], None, drive_present=present)
    assert res.skipped == 0
    assert [sorted(os.path.basename(f.path) for f in g.files) for g in res.groups] == [["card3-again.jpg", "card3.jpg"]]


def test_similar_pairs_threshold_and_shape():
    import numpy as np

    hashes = np.array([0b0, 0b111, 0xFFFF_0000, 0b1], dtype=np.uint64)
    aspects = np.array([1.5, 1.5, 1.5, 0.5])
    assert sim.similar_pairs(hashes, aspects, 3) == [(0, 1, 3)]        # 0 and 3 are close, but a different shape
    assert sim.similar_pairs(hashes, aspects, 2) == []


def test_trash_similar_keeps_one_and_says_what(photos, tmp_path):
    d, root = photos
    res = sim.find_similar(scan([str(root)], [d], []).entries, [d], None, drive_present=present)
    g = res.groups[0]
    selected = apply_rule(res.groups, "best")
    assert len(selected) == 3 and choose_keeper(g, "best").path not in selected
    with pytest.raises(LastCopyError):
        validate_selection(g, {f.path for f in g.files})
    trasher = Trasher(topdir_of=fake_topdirs(root))
    h = History()
    plan = plan_trash(res.groups, selected, [d], trasher=trasher)
    rep = run_trash(plan, selected, [d], h, trasher=trasher, what="similar photo")
    assert rep.trashed == 3
    assert h.batch(rep.batch_id).title == "Trash 3 similar photo files"
    assert os.path.exists(choose_keeper(g, "best").path)
    h.close()


# --- same movie, different quality ----------------------------------------------------------

def _versions_disk(tmp_path):
    root = tmp_path / "media"
    d = make_drive(root, "MEDIA-1", label="Media")
    files = {
        "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.mkv": 700,
        "Movies/The Matrix (1999)/The Matrix (1999).mkv": 4000,
        "Movies/The Matrix (1999)/Featurettes/The Matrix (1999) - Making of.mkv": 300,  # an extra, not a version
        "Old/the matrix.avi": 500,                                                        # no year: joins 1999
        "Downloads/Fakeshow.S02E05.HDTV.x264.mkv": 300,
        "TV Shows/Fakeshow/Season 02/Fakeshow - S02E05 - 1080p.WEB.mkv": 900,
        "TV Shows/Fakeshow/Season 02/Fakeshow - S02E06 - 1080p.WEB.mkv": 900,             # another episode
        "Movies/Longfilm (2004)/Longfilm.2004.1080p.BluRay.mkv": 3000,
        "Downloads/Longfilm.2004.Extended.Cut.720p.WEB.mkv": 1500,                         # another edition
        "Movies/Twopart (1990)/Twopart.1990.CD1.avi": 700,
        "Movies/Twopart (1990)/Twopart.1990.CD2.avi": 700,                                 # parts, not versions
        "Downloads/Cutfilm.2011.1080p.BluRay.mkv": 3000,
        "Downloads/Old/Cutfilm.2011.720p.WEB.mkv": 1000,
        "Pictures/VID_20240105_101112.mp4": 100,                                           # a phone video
    }
    for rel, n in files.items():
        write(root / rel, "x" * n)
    (root / "Old/Seeding/Movies").mkdir(parents=True)
    os.link(root / "Movies/The Matrix (1999)/The Matrix (1999).mkv",
            root / "Old/Seeding/Movies/The.Matrix.1999.hardlinked.by.a.downloader.mkv")
    return d, root


def test_versions_grouping_quality_and_safety(tmp_path):
    d, root = _versions_disk(tmp_path)
    entries = scan([str(root)], [d], []).entries
    probes = {str(root / "Movies/The Matrix (1999)/The Matrix (1999).mkv"): {"height": 2160, "duration": 8160},
              str(root / "Old/the matrix.avi"): {"height": 480, "duration": 8150},
              str(root / "Downloads/Cutfilm.2011.1080p.BluRay.mkv"): {"height": 1080, "duration": 7200},
              str(root / "Downloads/Old/Cutfilm.2011.720p.WEB.mkv"): {"height": 720, "duration": 6000}}
    seen = []
    res = find_versions(entries, [d], prober=lambda paths: seen.extend(paths) or probes)
    by = {g.title: g for g in res.groups}
    assert set(by) == {"The Matrix (1999)", "Fakeshow S02E05", "Longfilm (2004)", "Cutfilm (2011)"}

    m = by["The Matrix (1999)"]
    assert [os.path.relpath(f.path, root) for f in m.files] == [
        "Movies/The Matrix (1999)/The Matrix (1999).mkv",       # 2160p from the file itself
        "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.mkv",
        "Old/the matrix.avi"]
    assert m.files[0].aliases == [str(root / "Old/Seeding/Movies/The.Matrix.1999.hardlinked.by.a.downloader.mkv")]
    assert m.files[0].details.startswith("2160p") and "2 h 16 min" in m.files[0].details
    assert m.auto_ok and choose_keeper(m, "best") is m.files[0]

    ep = by["Fakeshow S02E05"]
    assert choose_keeper(ep, "best").path.endswith("S02E05 - 1080p.WEB.mkv")
    assert not by["Longfilm (2004)"].auto_ok and "editions" in by["Longfilm (2004)"].note
    assert not by["Cutfilm (2011)"].auto_ok and "Lengths differ" in by["Cutfilm (2011)"].note
    picked = apply_rule(res.groups, "best")
    assert not any("Longfilm" in p or "Cutfilm" in p for p in picked)   # left for the user
    assert len(picked) == 3
    assert not any("VID_" in p or "CD" in p or "Featurettes" in p for p in seen)


def test_scan_job_runs_all_three(qtbot, tmp_path):
    from mediasweep.core.scanner import ScanControl
    from mediasweep.ui.workers import DuplicateScanJob

    d, root = _versions_disk(tmp_path)
    _scene(1).save(root / "Pictures" / "a.jpg")
    _scene(1).resize((400, 300)).save(root / "Pictures" / "a-small.jpg")
    write(root / "Pictures" / "a-copy.jpg", (root / "Pictures" / "a.jpg").read_bytes())  # exact copy
    job = DuplicateScanJob([str(root)], [d], [], 1, ScanControl(), similar=True, threshold=8, versions=True)
    job.setAutoDelete(False)
    with qtbot.waitSignal(job.signals.finished, timeout=20000) as sig:
        job.run()
    _, dup = sig.args
    assert any(len(g.files) == 2 for g in dup.groups)               # a.jpg + a-copy.jpg
    sim_names = [sorted(os.path.basename(f.path) for f in g.files) for g in dup.similar.groups]
    assert len(sim_names) == 1 and len(sim_names[0]) == 2 and "a-small.jpg" in sim_names[0]  # the exact copy isn't repeated
    assert {g.title for g in dup.versions.groups} >= {"The Matrix (1999)"}


def test_unknown_quality_is_left_for_the_user(tmp_path):
    d, root = _versions_disk(tmp_path)
    res = find_versions(scan([str(root)], [d], []).entries, [d], prober=lambda p: {})   # no exiftool
    m = next(g for g in res.groups if g.title == "The Matrix (1999)")
    assert not m.auto_ok and "quality of some versions is unknown" in m.note
    assert not any("Matrix" in p for p in apply_rule(res.groups, "best"))
    ep = next(g for g in res.groups if g.title == "Fakeshow S02E05")
    assert ep.auto_ok       # "HDTV" vs "1080p WEB": both say something about their quality


def test_views_show_quality_and_warning(qtbot, tmp_path):
    from mediasweep.ui.dupes_view import ExactDupesView

    d, root = _versions_disk(tmp_path)
    res = find_versions(scan([str(root)], [d], []).entries, [d], prober=lambda p: {})
    v = ExactDupesView(kind="versions")
    qtbot.addWidget(v)
    v.set_drives([d])
    v.set_result(res)
    assert v.rule.currentData() == "best" and v.tree.columnCount() == 6
    labels = [v.tree.topLevelItem(i).text(0) for i in range(v.tree.topLevelItemCount())]
    assert any(t.startswith("⚠ Longfilm (2004)") for t in labels)
    v.apply_rule()
    assert "2 groups marked ⚠ left for you to decide" in v.notice.text()   # Matrix (unknown) and Longfilm
    assert "not identical copies" in v.summary.text()
