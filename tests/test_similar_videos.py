"""Similar videos: the same clip re-encoded or resized, found by length + frames at five points."""

import shutil
import subprocess

import numpy as np
import pytest
from conftest import make_drive, present, write

from mediasweep.core.cache import HashCache
from mediasweep.core.dupes import similar_videos as sv
from mediasweep.core.dupes.rules import LastCopyError, validate_selection
from mediasweep.core.scanner import scan

needs_ffmpeg = pytest.mark.skipif(not sv.available(), reason="ffmpeg not installed")


# Fake "videos": the file says which clip it is, how long, and how noisy this encode is ("clip:seconds:noise:w:h").
def _parse(path):
    clip, secs, noise, w, h = open(path).read().split(":")
    return int(clip), float(secs), int(noise), int(w), int(h)


def fake_probe(path):
    _, secs, _, w, h = _parse(path)
    return secs, w, h


def fake_grab(calls):
    def grab(path, at):
        clip, secs, noise, _, _ = _parse(path)
        calls.append((path, round(at, 2)))
        if clip < 0:
            return bytes(sv.GRAB * sv.GRAB * 3)            # a black video
        rng = np.random.default_rng(clip * 1000 + int(at / secs * 10))   # the same moment looks the same
        img = rng.integers(0, 256, (8, 8, 3)).repeat(4, 0).repeat(4, 1).astype(np.int16)
        img += np.random.default_rng(noise).integers(-noise, noise + 1, img.shape) if noise else 0
        return np.clip(img, 0, 255).astype(np.uint8).tobytes()
    return grab


@pytest.fixture
def videos(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Videos")
    v = root / "Videos"
    write(v / "beach.mp4", "1:42.0:0:1920:1080")            # the original
    write(v / "beach-whatsapp.mp4", "1:42.3:6:848:480")     # re-encoded, smaller, a little longer
    write(v / "other-42s.mp4", "2:42.1:0:1920:1080")        # another clip of the same length
    write(v / "long.mkv", "1:90.0:0:1920:1080")             # same start, different length: not a copy
    write(v / "black-a.mp4", "-1:10.0:0:640:480")           # too plain to compare
    write(v / "black-b.mp4", "-1:10.0:0:640:480")
    write(v / "tiny.mp4", "3:0.4:0:640:480")                # under a second
    write(root / "notes.txt", "not a video")
    return root, d


def test_finds_reencoded_copy_and_ranks_best_first(videos):
    root, d = videos
    calls = []
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], None, drive_present=present,
                                 prober=fake_probe, grabber=fake_grab(calls), workers=2)
    assert [[f.path.rsplit("/", 1)[1] for f in g.files] for g in res.groups] == [["beach.mp4", "beach-whatsapp.mp4"]]
    g = res.groups[0]
    assert g.kind == "similar" and sv.is_video_group(g)
    assert g.files[0].details.startswith("1080p · 0:42 · ")
    assert g.files[1].details.startswith("480p · 0:42 · ")
    assert res.skipped == 1                                   # tiny.mp4
    # frames only for videos with a partner of about the same length: never long.mkv or tiny.mp4
    taken = {p.rsplit("/", 1)[1] for p, _ in calls}
    assert taken == {"beach.mp4", "beach-whatsapp.mp4", "other-42s.mp4", "black-a.mp4", "black-b.mp4"}
    assert len(calls) == 5 * len(sv.POSITIONS)
    with pytest.raises(LastCopyError):
        validate_selection(g, {f.path for f in g.files})   # never both: the last-copy guard


def test_cache_means_no_ffmpeg_second_time_and_change_refreshes(videos):
    root, d = videos
    cache = HashCache()
    entries = scan([str(root)], [d], []).entries
    first, again = [], []
    sv.find_similar_videos(entries, [d], cache, prober=fake_probe, grabber=fake_grab(first), drive_present=present)
    probes = []
    res = sv.find_similar_videos(entries, [d], cache, drive_present=present, grabber=fake_grab(again),
                                 prober=lambda p: probes.append(p) or fake_probe(p))
    assert first and not again and not probes and len(res.groups) == 1
    write(root / "Videos" / "beach-whatsapp.mp4", "2:42.3:6:848:480 ")   # now it's a different clip
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], cache, prober=fake_probe,
                                 grabber=fake_grab(again), drive_present=present)
    assert {p.rsplit("/", 1)[1] for p, _ in again} == {"beach-whatsapp.mp4"}
    assert [len(g.files) for g in res.groups] == [2]          # it now pairs with other-42s.mp4
    assert {f.path.rsplit("/", 1)[1] for f in res.groups[0].files} == {"beach-whatsapp.mp4", "other-42s.mp4"}
    cache.close()


def test_compare_rules():
    def frames(hashes, detail=None, colour=0):
        detail = detail or [True] * len(hashes)
        return b"".join(sv._FRAME.pack(h, dt, bytes([colour]) * 27) for h, dt in zip(hashes, detail))

    a = frames([0, 0, 0, 0, 0])
    assert sv.compare(a, frames([0b11, 0b1, 0, 0, 0]), 8) == 1
    assert sv.compare(a, frames([0, 0, 0, 0, (1 << 20) - 1]), 8) == 0        # one frame may differ (a fade)
    assert sv.compare(a, frames([0, 0, 0, (1 << 20) - 1, (1 << 20) - 1]), 8) is None
    assert sv.compare(a, frames([0] * 5, [True, True, False, False, False]), 8) is None   # too few with detail
    assert sv.compare(a, frames([0] * 5, colour=200), 8) is None              # same shapes, other colours
    assert sv.same_length(42.0, 42.4) and not sv.same_length(42.0, 42.6)
    assert sv.same_length(600.0, 605.0) and not sv.same_length(600.0, 607.0)


@needs_ffmpeg
def test_real_reencode_found_and_other_clip_not(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    v = root / "Videos"
    v.mkdir(parents=True)
    run = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    subprocess.run(run + ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6", "-pix_fmt", "yuv420p",
                          str(v / "clip.mp4")], check=True)
    subprocess.run(run + ["-i", str(v / "clip.mp4"), "-vf", "scale=320:-2", "-crf", "35", str(v / "clip-small.mp4")],
                   check=True)
    subprocess.run(run + ["-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25", "-t", "6", "-pix_fmt", "yuv420p",
                          str(v / "fractal.mp4")], check=True)
    before = {p: p.read_bytes() for p in v.iterdir()}
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], HashCache(), drive_present=present)
    assert [sorted(f.path.rsplit("/", 1)[1] for f in g.files) for g in res.groups] == [["clip-small.mp4", "clip.mp4"]]
    assert res.groups[0].files[0].path.endswith("/clip.mp4")      # more pixels first
    assert {p: p.read_bytes() for p in v.iterdir()} == before      # read-only
    assert shutil.which("ffmpeg")


@needs_ffmpeg
@pytest.mark.ui
def test_scan_job_shows_video_groups_with_photos(qtbot, tmp_path):
    from mediasweep.core.config import Config
    from mediasweep.core.scanner import ScanControl
    from mediasweep.ui.main_window import MainWindow
    from mediasweep.ui.workers import DuplicateScanJob

    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    (root / "Videos").mkdir(parents=True)
    run = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    subprocess.run(run + ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=4", "-pix_fmt", "yuv420p",
                          str(root / "Videos" / "a.mp4")], check=True)
    subprocess.run(run + ["-i", str(root / "Videos" / "a.mp4"), "-vf", "scale=320:-2", str(root / "Videos" / "b.mkv")],
                   check=True)
    job = DuplicateScanJob([str(root)], [d], [], 1, ScanControl(), similar=True, similar_videos=True)
    got = []
    job.signals.finished.connect(lambda s, r: got.append(r))
    job.run()
    res = got[0].similar
    assert [sv.noun(g) for g in res.groups] == ["videos"]

    cfg = Config()
    w = MainWindow(cfg)
    qtbot.addWidget(w)
    assert w.opt_videos.isEnabled() and not w.opt_videos.isChecked()    # off until asked for
    w.opt_videos.setChecked(True)
    assert Config.load().find_similar_videos
    w.similar.set_drives([d])
    w.similar.set_result(res)
    w.similar.set_mode("list")
    assert w.similar.tree.topLevelItem(0).text(0).startswith("2 similar videos")
    assert w.dup_tabs.tabText(1) == "Similar photos && videos"
