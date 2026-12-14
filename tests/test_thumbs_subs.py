"""Video/RAW thumbnails, ffprobe quality, and subtitles trashed (and restored) with their movie."""

import os
import shutil
import subprocess

import pytest
from conftest import fake_topdirs, make_drive, write

from mediasweep.core.dupes.rules import apply_rule
from mediasweep.core.dupes.trash_runner import plan_trash, restore_batch, run_trash
from mediasweep.core.dupes.versions import companion_subtitles, find_versions
from mediasweep.core.history import History
from mediasweep.core.media import thumbs
from mediasweep.core.scanner import scan
from mediasweep.core.trash import Trasher

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg not installed")


def _clip(path, size="640x360", seconds=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size={size}:rate=10:duration={seconds}", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@needs_ffmpeg
def test_video_thumbnail_and_probe(tmp_path, monkeypatch):
    clip = _clip(tmp_path / "phone" / "VID_20240105_101112.mp4")
    before = (clip.stat().st_size, clip.stat().st_mtime_ns)
    out = thumbs.make(str(clip))
    from PIL import Image

    assert out and out.startswith(thumbs.thumb_dir()) and Image.open(out).size == (426, 240)
    assert (clip.stat().st_size, clip.stat().st_mtime_ns) == before          # source never touched
    assert os.listdir(tmp_path / "phone") == ["VID_20240105_101112.mp4"]      # nothing written next to it
    assert thumbs.probe(str(clip)) == {"width": 640, "height": 360, "duration": 3.0, "codec": "h264"}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("should come from the cache"))
    assert thumbs.make(str(clip)) == out


@needs_ffmpeg
def test_broken_video_is_remembered(tmp_path, monkeypatch):
    bad = write(tmp_path / "broken.mp4", "not a video")
    assert thumbs.make(str(bad)) is None
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("failure should be cached"))
    assert thumbs.make(str(bad)) is None and thumbs.cached(str(bad))


def test_raw_preview_via_exiftool(tmp_path, monkeypatch):
    from io import BytesIO

    from PIL import Image

    raw = write(tmp_path / "IMG_0001.CR2", "raw data")
    buf = BytesIO()
    Image.new("RGB", (600, 400), "orange").save(buf, "JPEG")
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        if "-b" in args:
            return subprocess.CompletedProcess(args, 0, buf.getvalue() if "-PreviewImage" in args else b"", b"")
        return subprocess.CompletedProcess(args, 0, b"6\n", b"")   # Orientation: rotate 90° clockwise

    monkeypatch.setattr(thumbs.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(thumbs.subprocess, "run", fake_run)
    out = thumbs.make(str(raw))
    assert out and Image.open(out).size == (240, 360)      # 360x240 preview, turned upright
    assert all(str(raw) == a[-1] for a in calls)           # only ever reads the RAW


@needs_ffmpeg
def test_versions_use_ffprobe(tmp_path):
    root = tmp_path / "m"
    d = make_drive(root, "M-1")
    _clip(root / "Movies" / "Fakefilm (2001)" / "Fakefilm (2001).mkv", "1280x720")   # renamed: no quality in name
    _clip(root / "Downloads" / "Fakefilm.2001.480p.mkv", "854x480")
    res = find_versions(scan([str(root)], [d], []).entries, [d])
    g = res.groups[0]
    assert g.auto_ok and g.files[0].details.startswith("720p") and g.files[0].path.endswith("Fakefilm (2001).mkv")


@needs_ffmpeg
def test_loader_and_preview_pane(qtbot, tmp_path):
    from PySide6.QtCore import QSize

    from mediasweep.core.dupes.exact import DupFile
    from mediasweep.ui.dupes_view import PreviewPane
    from mediasweep.ui.thumb_loader import ThumbLoader, loader

    clip = _clip(tmp_path / "clip.mp4")
    ld = ThumbLoader()
    assert ld.pixmap(str(clip), QSize(72, 48)) is None and ld.pending(str(clip))
    with qtbot.waitSignal(ld.ready, timeout=20000):
        pass
    pix = ld.pixmap(str(clip), QSize(72, 48))
    assert pix is not None and pix.height() <= 48 and not ld.pending(str(clip))

    d = make_drive(tmp_path, "D-1")
    entry = scan([str(tmp_path)], [d], []).entries
    f = DupFile(next(e for e in entry if e.path == str(clip)))
    pane = PreviewPane()
    qtbot.addWidget(pane)
    pane.show_file(f, "Disk")
    if pane.image.pixmap().isNull():
        assert pane.image.text() == "Making a preview…"
        qtbot.waitUntil(lambda: not pane.image.pixmap().isNull(), timeout=20000)
    assert loader().pixmap(str(clip), QSize(320, 240)) is not None


def _movies(tmp_path):
    root = tmp_path / "media"
    d = make_drive(root, "MEDIA-1")
    write(root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.mkv", "low " * 300)
    write(root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.en.srt", "1\nsub en\n")
    write(root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.fr.forced.srt", "1\nsub fr\n")
    write(root / "Downloads/Other.Movie.2001.mkv", "other " * 50)
    write(root / "Downloads/stray.srt", "1\nwhose is this?\n")       # two videos here: belongs to neither
    write(root / "Movies/The Matrix (1999)/The Matrix (1999).1080p.mkv", "high " * 900)
    write(root / "Movies/The Matrix (1999)/The Matrix (1999).en.srt", "1\nkept movie's\n")
    return d, root


def test_subtitles_go_to_trash_with_their_movie_and_come_back(tmp_path):
    d, root = _movies(tmp_path)
    low = str(root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.mkv")
    assert sorted(os.path.basename(p) for p in companion_subtitles(low)) == [
        "The.Matrix.1999.720p.WEB-DL.x264-GRP.en.srt", "The.Matrix.1999.720p.WEB-DL.x264-GRP.fr.forced.srt"]
    res = find_versions(scan([str(root)], [d], []).entries, [d], prober=lambda p: {})
    selected = apply_rule(res.groups, "best")
    assert selected == {low}
    trasher = Trasher(topdir_of=fake_topdirs(root))
    plan = plan_trash(res.groups, selected, [d], trasher=trasher)
    assert plan.total_files == 3 and plan.drives["MEDIA-1"].files == 3
    h = History()
    rep = run_trash(plan, selected, [d], h, trasher=trasher, what="lower-quality video")
    assert rep.trashed == 3
    left = sorted(p.name for p in (root / "Downloads").iterdir())
    assert left == ["Other.Movie.2001.mkv", "stray.srt"]
    assert (root / "Movies/The Matrix (1999)/The Matrix (1999).en.srt").exists()
    restore_batch(h, rep.batch_id, [d], trasher)
    assert (root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.fr.forced.srt").read_text() == "1\nsub fr\n"
    assert os.path.exists(low)
    h.close()


def test_subtitle_stays_if_its_movie_is_skipped(tmp_path):
    d, root = _movies(tmp_path)
    res = find_versions(scan([str(root)], [d], []).entries, [d], prober=lambda p: {})
    selected = apply_rule(res.groups, "best")
    trasher = Trasher(topdir_of=fake_topdirs(root))
    plan = plan_trash(res.groups, selected, [d], trasher=trasher)
    low = root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.mkv"
    low.write_text("changed since the scan")
    h = History()
    rep = run_trash(plan, selected, [d], h, trasher=trasher)
    assert rep.trashed == 0 and low.exists()
    assert (root / "Downloads/The.Matrix.1999.720p.WEB-DL.x264-GRP.en.srt").exists()
    assert any("video wasn't moved" in why for _, why in rep.skipped)
    h.close()
